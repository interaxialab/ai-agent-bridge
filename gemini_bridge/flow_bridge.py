import os
import sys
import re
import json
import time
import ctypes
import asyncio
from pathlib import Path
from typing import Optional, Literal, Dict, List
from playwright.async_api import async_playwright

FLOW_URL = "https://flow.google"
import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
import hidden_desktop  # noqa: E402
CHROME_EXE = str(cfg.CHROME_EXE)
FLOW_DATA_DIR = str(cfg.FLOW_DATA_DIR)
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flow_quota_state.json")
HUB_DIR = cfg.HUB_DIR
RULES_PATH = getattr(cfg, "RULES_PATH", cfg.HUB_DIR / "rules.json")  # getattr: модуль могут загрузить процессы, начатые до обновления моста
FLOW_COOLDOWN_PATH = HUB_DIR / "state" / "flow_cooldown.json"
FLOW_COOLDOWN_MIN = 30.0
# У аккаунта без подписки 50 кредитов в месяц: кончились — раньше суток пробовать незачем
# (каждая попытка — перезапуск профиля Chrome). Платные остывают по-прежнему FLOW_COOLDOWN_MIN.
FLOW_FREE_NO_CREDITS_COOLDOWN_MIN = 24 * 60.0
_FLOW_CREDITS_RE = re.compile(r"кредит|credit|лимит|limit", re.I)

_FLOW_UNAVAILABLE_RE = re.compile(
    r"(?:out\s+of\s+credits|no\s+credits(?:\s+left|\s+remaining)?|not\s+enough\s+credits|insufficient\s+credits|"
    r"0\s+credits|credit\s+limit|reached\s+(?:your\s+)?(?:usage\s+)?limit|"
    r"not\s+available\s+in\s+your\s+(?:country|region)|"
    r"недостаточно\s+кредитов|закончились\s+кредиты|лимит\s+исчерпан|нужна\s+подписка|"
    r"недоступн\w*\s+в\s+ваш\w*\s+(?:стране|регионе))",
    re.I,
)
_FLOW_UPGRADE_DIALOG_RE = re.compile(
    r"(?:upgrade\s+to\s+(?:pro|ai)|получить\s+(?:pro|подписку))",
    re.I,
)


class FlowAccountUnavailableError(RuntimeError):
    """Аккаунт Flow не авторизован или исчерпал лимит/кредиты."""


def _read_flow_cooldowns() -> dict:
    try:
        data = json.loads(FLOW_COOLDOWN_PATH.read_text(encoding="utf-8"))
        now = time.time()
        return {
            str(k): v
            for k, v in (data or {}).items()
            if isinstance(v, dict) and float(v.get("until", 0)) > now
        }
    except Exception:
        return {}


def _mark_flow_cooldown(key: str, reason: str, minutes: float = FLOW_COOLDOWN_MIN) -> None:
    try:
        data = _read_flow_cooldowns()
        data[str(key)] = {
            "until": time.time() + minutes * 60.0,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": (reason or "")[:200],
        }
        FLOW_COOLDOWN_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = FLOW_COOLDOWN_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FLOW_COOLDOWN_PATH)
    except Exception:
        pass


def _clear_flow_cooldown(key: str) -> None:
    try:
        data = _read_flow_cooldowns()
        if str(key) in data:
            data.pop(str(key), None)
            tmp = FLOW_COOLDOWN_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, FLOW_COOLDOWN_PATH)
    except Exception:
        pass


def _read_flow_local_profiles() -> list[dict]:
    """Читает профили из C:\\FlowStudioData\\Local State (profile_dir, email, name)."""
    ls_path = Path(FLOW_DATA_DIR) / "Local State"
    if not ls_path.is_file():
        return []
    try:
        data = json.loads(ls_path.read_text(encoding="utf-8"))
        cache = ((data.get("profile") or {}).get("info_cache")) or {}
    except Exception:
        return []
    out = []
    for prof_dir, info in cache.items():
        if not isinstance(info, dict):
            continue
        email = (info.get("user_name") or "").strip()
        if not email:
            continue
        name = (info.get("gaia_name") or info.get("name") or "").strip() or prof_dir
        out.append({"profile_dir": prof_dir, "email": email, "name": name})
    return out


def account_profile(email: str = "") -> tuple:
    """(почта, папка профиля Chrome) для Vids и Flow Music; без почты — активный аккаунт Flow. Запасных нет: проекты и права — у одного."""
    plan = _resolve_flow_account_plan()
    if not email:
        if not plan.get("profile_dir"):
            raise RuntimeError("В Chrome Flow Studio нет ни одного аккаунта: войдите в нём в Google.")
        return plan.get("email") or "", plan["profile_dir"]
    if email.lower() in [e.lower() for e in plan.get("disabled_emails") or []]:
        raise RuntimeError(f"{email} отключён в правилах моста")
    for p in _read_flow_local_profiles():
        if p["email"].lower() == email.lower():
            return p["email"], p["profile_dir"]
    raise RuntimeError(f"В Chrome Flow Studio нет профиля {email}: войдите в нём один раз вручную.")


def _ensure_hub_imported():
    hub_dir_str = str(HUB_DIR)
    if hub_dir_str not in sys.path:
        sys.path.insert(0, hub_dir_str)
    import hub
    return hub


def _active_flow_profile_dir() -> Optional[str]:
    """Возвращает --profile-directory для живого Chrome Flow Studio, если запущен."""
    return _ensure_hub_imported()._active_chrome_profile_dir(FLOW_DATA_DIR)


def _kill_flow_chrome() -> None:
    """Закрывает Chrome Flow Studio при смене профиля."""
    _ensure_hub_imported()._kill_chrome_by_user_data_dir(FLOW_DATA_DIR)
    time.sleep(0.3)


def _resolve_flow_account_plan() -> dict:
    """Строит очередь профилей Flow: сначала с активной подпиской, затем без подписки (бесплатные лимиты).
    Профили с disabled=true / из disabled_emails полностью исключаются."""
    rules = {}
    try:
        if RULES_PATH.is_file():
            rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    except Exception:
        rules = {}

    acc_cfg = (rules.get("accounts") or {}) if isinstance(rules, dict) else {}
    no_sub_emails = {
        str(e).strip().lower()
        for e in (acc_cfg.get("no_subscription_emails") or [])
        if str(e or "").strip()
    }
    disabled_emails = {
        str(e).strip().lower()
        for e in (acc_cfg.get("disabled_emails") or [])
        if str(e or "").strip()
    }
    for entry in (acc_cfg.get("argon_list") or []):
        if isinstance(entry, dict) and entry.get("email"):
            em = entry["email"].strip().lower()
            if entry.get("disabled") is True:
                disabled_emails.add(em)
            if entry.get("has_subscription") is False or entry.get("subscription") is False:
                no_sub_emails.add(em)

    flow_list = [e for e in (acc_cfg.get("flow_list") or []) if isinstance(e, dict)]
    for entry in flow_list:
        if entry.get("email"):
            em = entry["email"].strip().lower()
            if entry.get("disabled") is True:
                disabled_emails.add(em)
            if entry.get("has_subscription") is False or entry.get("subscription") is False:
                no_sub_emails.add(em)

    def _is_disabled(entry: dict) -> bool:
        if entry.get("disabled") is True:
            return True
        em = (entry.get("email") or "").strip().lower()
        return bool(em and em in disabled_emails)

    def _has_sub(entry: dict) -> bool:
        if _is_disabled(entry):
            return False
        if entry.get("has_subscription") is False or entry.get("subscription") is False:
            return False
        em = (entry.get("email") or "").strip().lower()
        return not (em and em in no_sub_emails)

    local_profiles = _read_flow_local_profiles()
    local_by_dir = {p["profile_dir"].lower(): p for p in local_profiles}

    sub_candidates = [dict(e, has_subscription=True) for e in flow_list if not _is_disabled(e) and _has_sub(e)]
    free_candidates = [dict(e, has_subscription=False) for e in flow_list if not _is_disabled(e) and not _has_sub(e)]

    preferred_idx = acc_cfg.get("flow")
    if preferred_idx is not None:
        sub_candidates.sort(key=lambda e: 0 if (e.get("index") is not None and int(e["index"]) == int(preferred_idx)) else 1)
        free_candidates.sort(key=lambda e: 0 if (e.get("index") is not None and int(e["index"]) == int(preferred_idx)) else 1)

    # Дополняем профилями из Local State, если они ещё не перечислены в flow_list
    seen_dirs = {
        str(e.get("profile_dir") or "").lower()
        for e in (sub_candidates + free_candidates)
        if e.get("profile_dir")
    }
    disabled_dirs = {
        str(e.get("profile_dir") or "").lower()
        for e in flow_list
        if _is_disabled(e) and e.get("profile_dir")
    }
    for lp in local_profiles:
        pdir_low = lp["profile_dir"].lower()
        em_low = lp["email"].lower()
        if pdir_low in seen_dirs or pdir_low in disabled_dirs or em_low in disabled_emails:
            continue
        if em_low in no_sub_emails:
            free_candidates.append(dict(lp, has_subscription=False))
        else:
            sub_candidates.append(dict(lp, has_subscription=True))
        seen_dirs.add(pdir_low)

    if sub_candidates or free_candidates:
        cooldowns = _read_flow_cooldowns()
        def _cd_id(c: dict) -> str:
            return str(c.get("profile_dir") or c.get("email") or c.get("index"))

        sub_healthy = [c for c in sub_candidates if _cd_id(c) not in cooldowns]
        sub_cooled = [c for c in sub_candidates if _cd_id(c) in cooldowns]
        free_healthy = [c for c in free_candidates if _cd_id(c) not in cooldowns]
        free_cooled = [c for c in free_candidates if _cd_id(c) in cooldowns]
        ordered = sub_healthy + free_healthy + sub_cooled + free_cooled
        return {
            "ok": True,
            "profile_dir": ordered[0].get("profile_dir"),
            "email": ordered[0].get("email"),
            "candidates": ordered,
            "no_sub_emails": sorted(no_sub_emails),
            "disabled_emails": sorted(disabled_emails),
        }

    disabled_found = []
    for e in flow_list:
        if e.get("email") and _is_disabled(e):
            disabled_found.append(e["email"])
    for lp in local_profiles:
        if lp["email"].lower() in disabled_emails and lp["email"] not in disabled_found:
            disabled_found.append(lp["email"])
    if not flow_list and not local_by_dir:
        return {"ok": True, "profile_dir": None, "email": None, "candidates": [{}], "no_sub_emails": sorted(no_sub_emails)}

    return {
        "ok": False,
        "profile_dir": None,
        "email": None,
        "candidates": [],
        "disabled_emails": disabled_found,
        "no_sub_emails": sorted(no_sub_emails),
    }


def _find_flow_hwnds():
    """Возвращает список (hwnd, is_iconic) видимых окон Chrome-профиля Flow Studio."""
    try:
        import psutil
        pids = set()
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            name = (p.info.get("name") or "").lower()
            if name == "chrome.exe":
                cmdline = " ".join(p.info.get("cmdline") or []).lower()
                if "flowstudiodata" in cmdline:
                    pids.add(p.info["pid"])
    except Exception:
        pids = set()

    if not pids:
        return []

    found = []
    for desk in (hidden_desktop.NAME, hidden_desktop.DEFAULT):
        try:
            found += [w["hwnd"] for w in hidden_desktop.windows(desk) if w["pid"] in pids and w["title"]]
        except Exception:  # noqa: BLE001
            continue
    return [(h, bool(ctypes.windll.user32.IsIconic(h))) for h in found]


def _restore_flow_if_minimized_sync() -> bool:
    """Если окно Flow свёрнуто, мягко разворачивает его без перехвата фокуса (SW_SHOWNOACTIVATE)."""
    u32 = ctypes.windll.user32
    restored = False
    for hwnd, iconic in _find_flow_hwnds():
        if iconic:
            u32.ShowWindowAsync(hwnd, 4)  # SW_SHOWNOACTIVATE
            restored = True
    return restored


class GoogleFlowBridge:
    def __init__(self, cdp_port=9223):
        self.cdp_port = cdp_port
        self.default_save_dir = str(cfg.MEDIA_ROOT / "videos")

    def ensure_flow_studio_running(self, profile_dir: Optional[str] = None, wait_seconds: int = 25):
        """Проверяет запущен ли Flow Studio на порту 9223 (с нужным профилем), и если нет — запускает."""
        import socket

        def _port_up() -> bool:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(1.0)
                return sock.connect_ex(("127.0.0.1", self.cdp_port)) == 0

        if profile_dir is None:
            plan = _resolve_flow_account_plan()
            if plan.get("ok"):
                profile_dir = plan.get("profile_dir")

        if os.environ.get("HUB_PC_BRIDGE_SERVER") != "1" and (os.environ.get("USERNAME") or "").strip().lower() == "jio":
            if _port_up():
                if not profile_dir:
                    return
                cur_prof = _active_flow_profile_dir()
                if cur_prof and cur_prof.lower() == profile_dir.lower():
                    return
            launch_resp = {}
            try:
                import urllib.request
                req = urllib.request.Request(
                    f"{cfg.PC_BRIDGE_URL}/api/launch",
                    data=json.dumps({"agent": "flow", "profile_dir": profile_dir}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=max(20, int(wait_seconds) + 20)) as resp:
                    launch_resp = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            except Exception:
                pass
            if _port_up() and profile_dir and "profile_dir" not in launch_resp:
                return
            launch_prof = launch_resp.get("profile_dir") if launch_resp.get("ok") else None
            end = time.time() + max(4, int(wait_seconds))
            while time.time() < end:
                if _port_up():
                    if not profile_dir:
                        return
                    cur_prof = _active_flow_profile_dir()
                    if cur_prof and cur_prof.lower() == profile_dir.lower():
                        return
                    if cur_prof is None and launch_prof and str(launch_prof).lower() == profile_dir.lower():
                        return
                time.sleep(0.8)
            return

        if _port_up():
            if not profile_dir:
                return
            cur_prof = _active_flow_profile_dir()
            if cur_prof and cur_prof.lower() == profile_dir.lower():
                return
            _kill_flow_chrome()
            time.sleep(1.5)

        if not _port_up() and os.path.isfile(CHROME_EXE):
            _kill_flow_chrome()
            os.makedirs(FLOW_DATA_DIR, exist_ok=True)
            args = [
                CHROME_EXE,
                f"--remote-debugging-port={self.cdp_port}",
                "--remote-allow-origins=*",
                f"--user-data-dir={FLOW_DATA_DIR}",
                "--no-first-run",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--disable-features=CalculateNativeWinOcclusion",
                "--lang=en-US",
                "--accept-lang=en-US,ja-JP,ja,en",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ]
            if profile_dir:
                args.append(f"--profile-directory={profile_dir}")
            args.append(FLOW_URL)
            hidden_desktop.launch_background(args)
            end = time.time() + max(4, int(wait_seconds))
            while time.time() < end:
                if _port_up():
                    time.sleep(3.5)
                    return
                time.sleep(0.8)

    async def connect_browser(self, p, profile_dir: Optional[str] = None):
        """Подключается к Chrome Flow Studio по CDP."""
        await asyncio.to_thread(self.ensure_flow_studio_running, profile_dir)
        try:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{self.cdp_port}")
            return browser
        except Exception as e:
            raise ConnectionError(
                f"Не удалось подключиться к Flow Studio на порту {self.cdp_port}. Ошибка: {e}"
            )

    async def auto_dismiss_dialogs(self, page) -> bool:
        """Автоматически закрывает модальные окна, соглашения и подсказки Google Labs."""
        selectors = [
            "button:has-text('Accept')",
            "button:has-text('Agree')",
            "button:has-text('Принять')",
            "button:has-text('Согласен')",
            "button:has-text('Continue')",
            "button:has-text('Продолжить')",
            "button:has-text('Got it')",
            "button:has-text('Понятно')",
            "button:has-text('I understand')",
            "button:has-text('Get started')",
            "button:has-text('Начать')",
            "div[role='dialog'] button:not([disabled])",
        ]
        clicked = False
        try:
            for sel in selectors:
                try:
                    btns = await page.locator(sel).all()
                    for b in reversed(btns):
                        if await b.is_visible() and await b.is_enabled():
                            already = await b.evaluate("el => el.dataset.flowBridgeClicked === '1'")
                            if already:
                                continue
                            await b.evaluate("el => { el.dataset.flowBridgeClicked = '1'; }")
                            await b.click(force=True, timeout=1200)
                            clicked = True
                            await asyncio.sleep(0.4)
                except Exception:
                    pass
        finally:
            try:
                await page.evaluate(
                    "() => document.querySelectorAll('[data-flow-bridge-clicked]').forEach(el => delete el.dataset.flowBridgeClicked)"
                )
            except Exception:
                pass
        return clicked

    async def _enable_background_emulation(self, page):
        """Включает CDP focus-emulation, чтобы фоновое окно Flow не усыплялось Chromium."""
        try:
            cdp = await page.context.new_cdp_session(page)
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
            return cdp
        except Exception:
            return None

    async def _ensure_flow_visible(self, page):
        """Мягко разворачивает свёрнутое окно Chrome Flow позади активных окон без перехвата фокуса."""
        await asyncio.to_thread(_restore_flow_if_minimized_sync)

    async def get_or_create_flow_page(self, browser):
        """Находит уже открытую вкладку Flow или открывает ее."""
        for ctx in browser.contexts:
            for page in ctx.pages:
                if any(domain in page.url for domain in ("flow.google", "labs.google/fx", "labs.google/flow")):
                    await self._ensure_flow_visible(page)
                    return page

        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await ctx.new_page()
        await page.goto(FLOW_URL, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.0)
        await self._ensure_flow_visible(page)
        return page

    async def generate_video(self, *args, **kwargs):
        """Общая очередь agent_hub: окно одно на всех (team_bridge, gemini_desktop, другие агенты)."""
        cfg.add_bridge_paths(cfg.HUB_DIR)
        from hub import AsyncResourceLock
        async with AsyncResourceLock("flow", who="generate_video"):
            return await self.generate_video_unlocked(*args, **kwargs)

    async def _click_text(self, page, pattern, timeout_s: float = 6.0) -> bool:
        """Нажимает видимую кнопку/элемент с ТОЧНОЙ подписью (регулярное выражение)."""
        rx = re.compile(pattern, re.I)
        end = time.time() + timeout_s
        while time.time() < end:
            for loc in (page.get_by_role("button", name=rx), page.get_by_text(rx)):
                try:
                    n = await loc.count()
                    for i in range(n):
                        el = loc.nth(i)
                        if await el.is_visible():
                            await el.click()
                            return True
                except Exception:
                    pass
            await asyncio.sleep(0.5)
        return False

    async def _dismiss_promo(self, page):
        """Закрывает плашки Flow (например «Introducing Gemini Omni…») крестиком (кнопка с текстом close) и окна согласий."""
        for _ in range(3):
            try:
                closed = False
                for sel in ("button[aria-label='Закрыть']", "button[aria-label='Close']", "button:has-text('close')"):
                    loc = page.locator(sel)
                    for i in range(await loc.count()):
                        el = loc.nth(i)
                        if await el.is_visible():
                            await el.click(timeout=1500)
                            closed = True
                            await asyncio.sleep(0.6)
                if not closed:
                    break
            except Exception:
                break
        await self.auto_dismiss_dialogs(page)

    async def _open_new_project(self, page):
        """Главная Flow (всегда заново: вкладка могла остаться в проекте прошлого вызова) → закрыть плашки → «Новый проект»."""
        await page.goto(FLOW_URL, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(4.0)
        await self._dismiss_promo(page)
        # В имени кнопки бывает значок: «add Новый проект».
        new_project = r"^\s*(?:add\s*)?(Новый проект|New project)\s*$"
        if not await self._click_text(page, new_project, 5):
            # С декабря 2026 кнопка — на вкладке «Проекты»; плашка могла загрузиться позже и закрыть вкладку.
            await self._dismiss_promo(page)
            await self._click_text(page, r"^\s*(?:grid_view\s*)?(Проекты|Projects)\s*$", 10)
            if not await self._click_text(page, new_project, 15):
                raise RuntimeError("Flow: не нашёл кнопку «Новый проект» (не выполнен вход или изменился интерфейс).")
        for _ in range(30):
            if "/project/" in page.url:
                break
            await asyncio.sleep(0.5)
        await asyncio.sleep(4.0)
        await self._dismiss_promo(page)

    async def _radio(self, page, pattern: str) -> bool:
        """Нажать радиокнопку панели настроек по части подписи (в подписи есть имя значка: «videocamВидео», «crop_9_169:16»)."""
        loc = page.get_by_role("radio", name=re.compile(pattern, re.I))
        for i in range(await loc.count()):
            el = loc.nth(i)
            if await el.is_visible():
                if (await el.get_attribute("aria-checked")) != "true":
                    await el.click()
                    await asyncio.sleep(0.5)
                return True
        return False

    async def _configure_agent(self, page, aspect_ratio: str) -> bool:
        """Flow с агентом (интерфейс с 21.11.2026): у поля запроса кнопка «Настройки агента» открывает боковую панель
        проекта — «Подтверждать перед созданием: Всегда/Никогда» и «Настройки видео по умолчанию» (модель, 16:9 / 9:16,
        x1…x4). Ставим «Никогда» (иначе агент ждёт разрешения), формат и один результат; модель — по умолчанию.
        False — кнопки «Настройки агента» нет (старый интерфейс)."""
        btn = page.get_by_role("button", name=re.compile(r"^(Настройки агента|Agent settings)$", re.I))
        if await btn.count() == 0:
            return False
        await btn.last.click()
        await asyncio.sleep(1.2)
        await self._radio(page, r"Никогда|Never")
        video = page.get_by_role("button", name=re.compile(r"Настройки видео по умолчанию|Default video settings", re.I))
        if await video.count() == 0:
            raise RuntimeError("Flow: в настройках агента нет «Настройки видео по умолчанию».")
        await video.last.click()
        await asyncio.sleep(1.2)
        ar = "9:16" if aspect_ratio == "9:16" else "16:9"
        if not await self._radio(page, re.escape(ar)):
            raise RuntimeError(f"Flow: в настройках видео нет формата {ar}.")
        await self._radio(page, r"^x1$")
        chk = page.get_by_role("radio", name=re.compile(re.escape(ar)))
        if not any([(await chk.nth(i).get_attribute("aria-checked")) == "true" for i in range(await chk.count())]):
            raise RuntimeError(f"Flow: не удалось выбрать формат {ar}.")
        # закрыть панель: «Назад» к настройкам агента, второй «Назад» закрывает панель; пока она открыта, поле запроса скрыто
        for _ in range(3):
            gen_btn = page.get_by_role("button", name=re.compile(r"^(Начать генерацию|Start generating|Generate)$", re.I))
            if await gen_btn.count():
                vis = gen_btn.last
                if await vis.is_visible():
                    break
            await self._click_text(page, r"^(Назад|Back)$", 3)
            await asyncio.sleep(0.8)
        return True

    async def _configure_generation(self, page, aspect_ratio: str):
        """Новый Flow (с ноября 2026): внизу чип «Триггер настроек» открывает панель — режим «Видео» (по умолчанию стоит
        «Изображение»: Nano Banana, из-за этого вместо клипа получались картинки), формат 9:16 или 16:9, 720p, один клип.
        Модель — семейство по умолчанию (Omni 1.2 Flash). С 21.11.2026 вместо чипа — агент проекта (`_configure_agent`)."""
        if await self._configure_agent(page, aspect_ratio):
            return
        trig = page.get_by_role("button", name=re.compile(r"Триггер настроек|Generation settings|Settings", re.I))
        if await trig.count() == 0:
            raise RuntimeError("Flow: нет чипа настроек генерации (изменился интерфейс).")
        await trig.last.click()
        await asyncio.sleep(1.2)
        if not await self._radio(page, r"Видео|Video"):
            raise RuntimeError("Flow: в настройках нет режима «Видео».")
        # у видео только 16:9 и 9:16; 1:1 — ближайший горизонтальный
        ar = "9:16" if aspect_ratio == "9:16" else "16:9"
        await self._radio(page, re.escape(ar))
        await self._radio(page, r"720p")
        await self._radio(page, r"^x1$|(?<![0-9])x1$")
        # проверка: «Видео» выбрано
        chk = page.get_by_role("radio", name=re.compile(r"Видео|Video", re.I))
        ok = False
        for i in range(await chk.count()):
            if (await chk.nth(i).get_attribute("aria-checked")) == "true":
                ok = True
        if not ok:
            raise RuntimeError("Flow: не удалось включить режим «Видео».")
        await self._close_overlays(page)

    async def _close_overlays(self, page):
        """Закрыть открытые панели и меню (настройки, список моделей): иначе они перехватывают клики по полю запроса."""
        for _ in range(4):
            try:
                n = await page.locator(".cdk-overlay-pane:visible, [role=menu]:visible, [role=dialog]:visible, [role=listbox]:visible").count()
            except Exception:
                n = 0
            if n == 0:
                break
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.6)

    async def _try_download(self, page, project_url: str, path: str) -> bool:
        """Открывает первый клип проекта и скачивает 720p. False — клип ещё не готов."""
        # Новый Flow (ноябрь 2026): проект → плитка готового видео (img «Значок сгенерированного видео») → страница клипа /edit/…
        # → «⋮» → «Скачать медиаконтент» → «720p Исходный размер». Всегда начинаем со страницы проекта.
        if "/edit/" in page.url or page.url.split("?")[0].rstrip("/") != project_url.rstrip("/"):
            await page.goto(project_url, wait_until="domcontentloaded", timeout=45000)
            await asyncio.sleep(5.0)
        pos = await page.evaluate("""() => {
            const imgs = [...document.querySelectorAll('img')].filter(e => {
                const r = e.getBoundingClientRect();
                const alt = (e.getAttribute('alt') || '');
                return e.offsetParent && r.width > 60 && (/сгенерированного видео|generated video/i.test(alt) || /\\/asb\\//.test(e.src));
            });
            if (!imgs.length) return null;
            const r = imgs[0].getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2];
        }""")
        if not pos:
            return False
        await page.mouse.click(pos[0], pos[1])
        for _ in range(20):
            if "/edit/" in page.url:
                break
            await asyncio.sleep(0.5)
        # Скачивание собирается из уже загруженного в плеер ролика (blob): сразу после открытия файл пустой — ждём и повторяем.
        for _ in range(4):
            await asyncio.sleep(8.0)
            # С 21.11.2026: в верхней панели клипа отдельная кнопка «Скачать медиаконтент» → меню «270p / 720p / 1080p / 4K».
            try:
                dl_btn = page.get_by_role("button", name=re.compile(r"^(Скачать медиаконтент|Download media)$"))
                idx = [i for i in range(await dl_btn.count()) if await dl_btn.nth(i).is_visible()]
                if idx:
                    async with page.expect_download(timeout=90000) as info:
                        await dl_btn.nth(idx[0]).click()
                        await asyncio.sleep(1.0)
                        await page.get_by_role("menuitem", name=re.compile(r"720p")).first.click()
                    dl = await info.value
                    await dl.save_as(path)
                    if os.path.isfile(path) and os.path.getsize(path) > 10000:
                        return True
                    continue
            except Exception:
                # Escape здесь не жмём: на странице клипа он выходит из редактора в проект
                pass
            try:
                more = page.get_by_role("button", name=re.compile(r"Дополнительные параметры|More options"))
                idx = [i for i in range(await more.count()) if await more.nth(i).is_visible()]
                if not idx:
                    continue
                async with page.expect_download(timeout=90000) as info:
                    await more.nth(idx[-1]).click()
                    await asyncio.sleep(0.9)
                    await page.get_by_role("menuitem", name=re.compile(r"Скачать медиаконтент|Download")).first.click()
                    await asyncio.sleep(1.0)
                    await page.get_by_role("menuitem", name=re.compile(r"720p")).first.click()
                dl = await info.value
                await dl.save_as(path)
                if os.path.isfile(path) and os.path.getsize(path) > 10000:
                    return True
            except Exception:
                await page.keyboard.press("Escape")
        return False

    async def _check_flow_unavailable(self, page, acc_label: str) -> None:
        """Проверяет страницу и всплывающие уведомления/диалоги Flow на исчерпание кредитов или блокировку региона."""
        try:
            body_txt = (await page.inner_text("body") or "")[:3000]
            if _FLOW_UNAVAILABLE_RE.search(body_txt):
                raise FlowAccountUnavailableError(f"На аккаунте {acc_label} закончились кредиты или недоступен Flow.")
        except FlowAccountUnavailableError:
            raise
        except Exception:
            pass
        try:
            overlay_txt = await page.evaluate("""() => {
                const sels = "[role='dialog'], [role='alertdialog'], [role='alert'], simple-snack-bar, mat-snack-bar-container, .cdk-overlay-pane";
                return [...document.querySelectorAll(sels)]
                    .filter(e => e.getBoundingClientRect().width > 0)
                    .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())
                    .filter(Boolean)
                    .join(' | ')
                    .slice(0, 1200);
            }""")
            if overlay_txt and (_FLOW_UNAVAILABLE_RE.search(overlay_txt) or _FLOW_UPGRADE_DIALOG_RE.search(overlay_txt)):
                raise FlowAccountUnavailableError(f"На аккаунте {acc_label} закончились кредиты/лимит Flow ({overlay_txt[:160]}).")
        except FlowAccountUnavailableError:
            raise
        except Exception:
            pass

    async def generate_video_unlocked(
        self,
        prompt: str,
        reference_image_path: Optional[str] = None,
        aspect_ratio: Literal["9:16", "16:9", "1:1"] = "16:9",
        save_as: Optional[str] = None,
        output_dir: Optional[str] = None,
        timeout_seconds: int = 600
    ) -> str:
        """
        Генерирует видео через Google Flow (агент проекта, модель по умолчанию — Omni 1.1 Flash) и сохраняет MP4:
        1. Окно Flow Studio (Chrome, порт 9223) → «Новый проект».
        2. Настройки агента: без подтверждения, одно видео 9:16 или 16:9.
        3. Запрос в чат агента → «Начать генерацию».
        4. Ждёт готовности клипа (Flow может держать его в очереди), скачивает 720p.
        """
        plan = _resolve_flow_account_plan()
        if not plan.get("ok"):
            disabled = ", ".join(plan.get("disabled_emails") or []) or "текущий профиль"
            raise RuntimeError(
                f"Google Flow временно отключён: все доступные профили ({disabled}) отключены "
                "(disabled=true в agent_hub/rules.json)."
            )

        target_dir = output_dir or self.default_save_dir
        os.makedirs(target_dir, exist_ok=True)
        filename = save_as or f"flow_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        if not filename.lower().endswith(".mp4"):
            filename += ".mp4"
        final_video_path = os.path.join(target_dir, filename)

        candidates = plan.get("candidates") or [{}]
        failures: list[str] = []
        async with async_playwright() as p:
            for cand in candidates:
                prof_dir = cand.get("profile_dir")
                acc_label = cand.get("email") or prof_dir or "default"
                cd_key = str(prof_dir or cand.get("email") or cand.get("index") or "default")
                browser = await self.connect_browser(p, profile_dir=prof_dir)
                page = await self.get_or_create_flow_page(browser)
                await self._ensure_flow_visible(page)
                cdp = await self._enable_background_emulation(page)
                try:
                    cur_url = page.url or ""
                    if "accounts.google.com" in cur_url or "ServiceLogin" in cur_url:
                        raise FlowAccountUnavailableError(f"Аккаунт Flow {acc_label} требует входа (ServiceLogin).")
                    try:
                        await self._open_new_project(page)
                    except RuntimeError as exc:
                        raise FlowAccountUnavailableError(str(exc)) from exc
                    await self._check_flow_unavailable(page, acc_label)

                    project_url = page.url
                    await self._configure_generation(page, aspect_ratio)

                    if reference_image_path and os.path.isfile(reference_image_path):
                        try:
                            async with page.expect_file_chooser(timeout=8000) as fc:
                                await page.get_by_role("button", name=re.compile(r"Добавить ингредиенты|Add ingredients")).last.click()
                                await asyncio.sleep(0.8)
                                await self._click_text(page, r"^\s*(Загрузить|Upload).*$", 3)
                            chooser = await fc.value
                            await chooser.set_files(reference_image_path)
                            await asyncio.sleep(4.0)
                        except Exception:
                            pass

                    await self._close_overlays(page)
                    box = None
                    for _ in range(40):
                        cand_box = page.locator("[contenteditable=true]")
                        for i in range(await cand_box.count()):
                            if await cand_box.nth(i).is_visible():
                                box = cand_box.nth(i)
                                break
                        if box is not None:
                            break
                        await self._close_overlays(page)
                        await asyncio.sleep(0.5)
                    if box is None:
                        raise RuntimeError("Flow: не нашёл видимое поле запроса «Что вы хотите создать?».")
                    await box.click()
                    await page.keyboard.insert_text(prompt)
                    await asyncio.sleep(0.5)
                    await page.get_by_role("button", name=re.compile(r"Начать генерацию|Start generating|Generate")).last.click()

                    start = time.time()
                    await asyncio.sleep(3.5)
                    await self._check_flow_unavailable(page, acc_label)
                    await asyncio.sleep(26.5)
                    ok = False
                    while time.time() - start < timeout_seconds:
                        await self._check_flow_unavailable(page, acc_label)
                        busy = await page.get_by_role("button", name=re.compile(r"^(Остановить|Stop)$")).count()
                        if not busy and await self._try_download(page, project_url, final_video_path):
                            ok = True
                            break
                        await asyncio.sleep(20.0)

                    _clear_flow_cooldown(cd_key)
                    if ok:
                        size = os.path.getsize(final_video_path)
                        norm_p = final_video_path.replace("\\", "/")
                        return (f"Видео сгенерировано в Google Flow ({acc_label}) и сохранено:\n"
                                f"- Файл: [{filename}](file:///{norm_p})\n"
                                f"- Размер: {size} байт\n- Проект Flow: {project_url}")
                    return (f"Flow ({acc_label}) не отдал видео за {timeout_seconds} с (возможна очередь из-за высокого спроса). "
                            f"Проект: {project_url} — клип можно скачать позже вручную или повторным вызовом.")
                except FlowAccountUnavailableError as exc:
                    reason = str(exc)
                    free_no_credits = cand.get("has_subscription") is False and bool(_FLOW_CREDITS_RE.search(reason))
                    _mark_flow_cooldown(
                        cd_key, reason,
                        FLOW_FREE_NO_CREDITS_COOLDOWN_MIN if free_no_credits else FLOW_COOLDOWN_MIN,
                    )
                    failures.append(f"{acc_label}: {reason}")
                    print(f"[flow_bridge] Профиль {acc_label} недоступен ({reason}); пробую следующий...", flush=True)
                    try:
                        await browser.close()
                    except Exception:
                        pass
                    continue
                finally:
                    if cdp:
                        try:
                            await cdp.detach()
                        except Exception:
                            pass

        raise RuntimeError("Ни один из активных профилей Flow не сгенерировал видео: " + "; ".join(failures))

if __name__ == "__main__":
    bridge = GoogleFlowBridge()
    print("GoogleFlowBridge готов. Папка FlowStudioData:", FLOW_DATA_DIR)
