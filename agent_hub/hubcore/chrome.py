"""Chrome для исполнителей Gemini (Argon/Neon) и Flow: аккаунты, профили, запуск окна с CDP."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import routing as _routing  # noqa: E402
import hidden_desktop  # noqa: E402


def gemini_port_open() -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.5)
        return sk.connect_ex(("127.0.0.1", 9222)) == 0


def _no_subscription_emails(acc_cfg: Optional[dict]) -> set:
    raw = (acc_cfg or {}).get("no_subscription_emails") or []
    return {str(e).strip().lower() for e in raw if str(e or "").strip()}


def _disabled_emails(acc_cfg: Optional[dict]) -> set:
    raw = (acc_cfg or {}).get("disabled_emails") or []
    return {str(e).strip().lower() for e in raw if str(e or "").strip()}


def _entry_is_disabled(entry: Optional[dict], disabled_emails: Optional[set] = None) -> bool:
    """True, если профиль/аккаунт полностью отключён (например, отключён в rules.json)."""
    if not isinstance(entry, dict):
        return False
    if entry.get("disabled") is True:
        return True
    email = (entry.get("email") or "").strip().lower()
    return bool(email and disabled_emails and email in disabled_emails)


def _entry_has_subscription(
    entry: Optional[dict],
    no_sub_emails: Optional[set] = None,
    disabled_emails: Optional[set] = None,
) -> bool:
    """True, если профиль/аккаунт не помечен флагом отсутствия подписки и не отключён."""
    if not isinstance(entry, dict):
        return True
    if _entry_is_disabled(entry, disabled_emails):
        return False
    if entry.get("has_subscription") is False or entry.get("subscription") is False:
        return False
    email = (entry.get("email") or "").strip().lower()
    if email and no_sub_emails and email in no_sub_emails:
        return False
    return True


def _active_account_index(acc_cfg: Optional[dict], list_key: str = "argon_list", idx_key: str = "argon") -> Optional[int]:
    """Выбирает индекс стартового аккаунта: приоритет аккаунтам с подпиской, затем без подписки (бесплатные лимиты)."""
    acc_cfg = acc_cfg or {}
    no_sub = _no_subscription_emails(acc_cfg)
    disabled = _disabled_emails(acc_cfg)
    entries = [e for e in (acc_cfg.get(list_key) or []) if isinstance(e, dict) and e.get("index") is not None]
    if not entries:
        raw = acc_cfg.get(idx_key)
        return int(raw) if raw is not None else 0
    usable = [e for e in entries if not _entry_is_disabled(e, disabled)]
    if not usable:
        return None
    sub = [e for e in usable if _entry_has_subscription(e, no_sub, disabled)]
    pool = sub if sub else usable
    target_idx = acc_cfg.get(idx_key)
    if target_idx is not None:
        for e in pool:
            if int(e["index"]) == int(target_idx):
                return int(target_idx)
    return int(pool[0]["index"])


def _find_chrome() -> Optional[str]:
    import shutil
    if _paths.cfg.CHROME_EXE.is_file():
        return str(_paths.cfg.CHROME_EXE)
    chrome = shutil.which("chrome")
    if chrome and os.path.isfile(chrome):
        return chrome
    for cand in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ):
        if os.path.isfile(cand):
            return cand
    return None


def _detect_chrome_profiles_in(user_data_dir: str, existing_list: Optional[list] = None,
                               no_sub_emails: Optional[set] = None,
                               disabled_emails: Optional[set] = None) -> list:
    """Читает авторизованные Google-профили из Local State, сохраняя флаги подписки и блокировки."""
    local_state = os.path.join(user_data_dir, "Local State")
    if not os.path.isfile(local_state):
        return []
    try:
        with open(local_state, encoding="utf-8") as f:
            data = json.load(f)
        cache = ((data.get("profile") or {}).get("info_cache")) or {}
    except Exception:
        return []

    prev_by_email = {}
    prev_by_dir = {}
    for item in (existing_list or []):
        if not isinstance(item, dict):
            continue
        em = (item.get("email") or "").strip().lower()
        pd = (item.get("profile_dir") or "").strip().lower()
        if em:
            prev_by_email[em] = item
        if pd:
            prev_by_dir[pd] = item

    def _sort_key(item):
        key = item[0]
        if key == "Default":
            return (0, 0, "")
        m = re.match(r"^Profile\s+(\d+)$", key, re.I)
        if m:
            return (1, int(m.group(1)), "")
        return (2, 0, key.lower())

    found = []
    for prof_dir, info in sorted(cache.items(), key=_sort_key):
        if not isinstance(info, dict):
            continue
        email = (info.get("user_name") or "").strip()
        if not email:
            continue
        name = (info.get("gaia_name") or info.get("name") or "").strip() or prof_dir
        em_low = email.lower()
        prev = prev_by_email.get(em_low) or prev_by_dir.get(prof_dir.lower()) or {}
        is_disabled = bool(prev.get("disabled") is True or (disabled_emails and em_low in disabled_emails))
        if is_disabled or (no_sub_emails and em_low in no_sub_emails):
            has_sub = False
        elif "has_subscription" in prev:
            has_sub = bool(prev.get("has_subscription"))
        elif prev.get("subscription") is False:
            has_sub = False
        else:
            has_sub = True
        row = {
            "index": len(found),
            "email": email,
            "name": name,
            "profile_dir": prof_dir,
            "has_subscription": has_sub,
        }
        if is_disabled:
            row["disabled"] = True
        if (not has_sub or is_disabled) and prev.get("subscription_note"):
            row["subscription_note"] = prev["subscription_note"]
        found.append(row)
    return found


def detect_chrome_profiles() -> list:
    """Читает авторизованные Google-профили из C:\\ArgonGeminiData\\Local State без запросов к Google."""
    try:
        acc_cfg = (_routing.load_rules().get("accounts") or {})
    except Exception:
        acc_cfg = {}
    return _detect_chrome_profiles_in(
        _paths.ARGON_CHROME_PROFILE,
        existing_list=acc_cfg.get("argon_list") or [],
        no_sub_emails=_no_subscription_emails(acc_cfg),
        disabled_emails=_disabled_emails(acc_cfg),
    )


def detect_flow_profiles() -> list:
    """Читает авторизованные Google-профили из C:\\FlowStudioData\\Local State без запросов к Google."""
    try:
        acc_cfg = (_routing.load_rules().get("accounts") or {})
    except Exception:
        acc_cfg = {}
    return _detect_chrome_profiles_in(
        _paths.FLOW_CHROME_PROFILE,
        existing_list=acc_cfg.get("flow_list") or [],
        no_sub_emails=_no_subscription_emails(acc_cfg),
        disabled_emails=_disabled_emails(acc_cfg),
    )


def _chrome_matches_user_data_dir(args: list, target_dir: str) -> bool:
    """True, если в аргументах Chrome передан --user-data-dir=<target_dir> (с учётом кавычек)."""
    want = os.path.normcase(os.path.normpath(target_dir))
    for i, raw in enumerate(args or []):
        s = str(raw).strip()
        low = s.lower()
        val = None
        if low.startswith("--user-data-dir="):
            val = s.split("=", 1)[1]
        elif low == "--user-data-dir" and i + 1 < len(args):
            val = str(args[i + 1])
        if val is not None:
            norm = os.path.normcase(os.path.normpath(val.strip().strip('"').strip("'")))
            if norm == want:
                return True
    return False


def _active_chrome_profile_dir(user_data_dir: str) -> Optional[str]:
    """Возвращает --profile-directory главного процесса Chrome для указанного user-data-dir."""
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name != "chrome.exe":
                    continue
                args = proc.info.get("cmdline") or []
                # Дочерние процессы (--type=crashpad-handler, renderer, gpu) не содержат --profile-directory=
                if any(str(a).strip().lower().startswith("--type=") for a in args):
                    continue
                if not _chrome_matches_user_data_dir(args, user_data_dir):
                    continue
                for i, arg in enumerate(args):
                    s = str(arg).strip()
                    low = s.lower()
                    if low.startswith("--profile-directory="):
                        return s.split("=", 1)[1].strip('"').strip("'")
                    if low == "--profile-directory" and i + 1 < len(args):
                        return str(args[i + 1]).strip('"').strip("'")
                return "Default"
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        pass
    return None


def _kill_chrome_by_user_data_dir(user_data_dir: str) -> None:
    """Закрывает все процессы Chrome с указанным --user-data-dir."""
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name != "chrome.exe":
                    continue
                if _chrome_matches_user_data_dir(proc.info.get("cmdline") or [], user_data_dir):
                    proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        time.sleep(0.5)
    except Exception:
        pass


def _active_argon_profile_dir() -> Optional[str]:
    """Возвращает значение --profile-directory для живого Chrome-профиля Argon, если передан."""
    return _active_chrome_profile_dir(_paths.ARGON_CHROME_PROFILE)


def _kill_argon_chrome_without_port() -> None:
    """Закрывает все процессы Chrome с профилем C:\\ArgonGeminiData (при закрытом порте или смене профиля)."""
    _kill_chrome_by_user_data_dir(_paths.ARGON_CHROME_PROFILE)


def ensure_gemini_running(wait_seconds: int = 40, profile_dir: Optional[str] = None, via_service: bool = True) -> bool:
    """Запускает отдельный Chrome-профиль Argon (C:\\ArgonGeminiData) с портом 9222, при необходимости с заданным profile_dir."""
    if profile_dir is None:
        try:
            acc_cfg = (_routing.load_rules().get("accounts") or {})
            target_idx = _active_account_index(acc_cfg, "argon_list", "argon")
            if target_idx is not None:
                for entry in (acc_cfg.get("argon_list") or []):
                    if isinstance(entry, dict) and entry.get("index") is not None and int(entry["index"]) == int(target_idx):
                        profile_dir = entry.get("profile_dir")
                        break
        except Exception:
            profile_dir = None

    if via_service and os.environ.get("HUB_PC_BRIDGE_SERVER") != "1" and (os.environ.get("USERNAME") or "").strip().lower() == "jio":
        if gemini_port_open():
            if not profile_dir:
                return True
            cur_prof = _active_argon_profile_dir()
            if cur_prof and cur_prof.lower() == profile_dir.lower():
                return True
        launch_resp = {}
        try:
            import urllib.request
            req = urllib.request.Request(
                f"{_paths.cfg.PC_BRIDGE_URL}/api/launch",
                data=json.dumps({"agent": "argon", "profile_dir": profile_dir}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=max(20, int(wait_seconds) + 20)) as resp:
                launch_resp = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
        except Exception:
            pass
        if gemini_port_open() and profile_dir and "profile_dir" not in launch_resp:
            # Старый процесс pc_bridge_service без поддержки переключения профилей — не зависаем в ожидании
            return True
        launch_prof = launch_resp.get("profile_dir") if launch_resp.get("ok") else None
        end = time.time() + wait_seconds
        while time.time() < end:
            if gemini_port_open():
                if not profile_dir:
                    return True
                cur_prof = _active_argon_profile_dir()
                if cur_prof and cur_prof.lower() == profile_dir.lower():
                    return True
                if cur_prof is None and launch_prof and str(launch_prof).lower() == profile_dir.lower():
                    return True
            time.sleep(1)
        return gemini_port_open()

    if gemini_port_open():
        if not profile_dir:
            return True
        cur_prof = _active_argon_profile_dir()
        if cur_prof and cur_prof.lower() == profile_dir.lower():
            return True
        _kill_argon_chrome_without_port()
        time.sleep(2.5)

    chrome = _find_chrome()
    if not chrome:
        return False
    _kill_argon_chrome_without_port()
    os.makedirs(_paths.ARGON_CHROME_PROFILE, exist_ok=True)
    cmd = [
        chrome,
        "--remote-debugging-port=9222",
        "--remote-allow-origins=*",
        f"--user-data-dir={_paths.ARGON_CHROME_PROFILE}",
        "--no-first-run",
        "--lang=en-US",
        "--accept-lang=en-US,ja-JP,ja,en",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
        "--disable-features=CalculateNativeWinOcclusion",
    ]
    if profile_dir:
        cmd.append(f"--profile-directory={profile_dir}")
    cmd.append("https://gemini.google.com/app")
    hidden_desktop.launch_background(cmd)
    end = time.time() + wait_seconds
    while time.time() < end:
        if gemini_port_open():
            time.sleep(6)  # окно и страница Gemini догружаются
            return True
        time.sleep(1)
    return False
