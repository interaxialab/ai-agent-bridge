"""Мост к Google Flow Music: описание → фоновый трек без слов (WAV) ровно под нужную длину.

  python flow_music.py login [почта]                  открыть окно входа: входит и принимает условия человек
  python flow_music.py check                          вход, поле запроса, кредиты; ничего не генерирует
  python flow_music.py make "ТЕМА" --slug rain        сгенерировать (тратит кредиты)
  python flow_music.py add  "ТЕМА" --slug rain        только поставить в очередь
  python flow_music.py fit трек.wav --duration 36.6   готовый трек → ровно под длину, без генерации
  python flow_music.py refit <id> --duration 38       уже скачанный трек задачи под другую длину, без генерации
  python flow_music.py run | list | retry <id>        выполнить очередь | показать | сгенерировать заново

Работает в том же Chrome и под тем же замком «flow», что и видео Flow. Нужен ffmpeg. Аккаунт — FLOW_MUSIC_ACCOUNT в
bridge_local.json, иначе активный аккаунт Flow из правил моста. Настройки: docs/media.md.
Статусы: queued → submitted → done; blocked — нужен человек (вход, условия, кредиты, регион); failed — трек не найти.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge_config as cfg  # noqa: E402

URL = "https://www.flowmusic.app/"
ACCOUNT = os.environ.get("FLOW_MUSIC_ACCOUNT") or str(cfg.setting("FLOW_MUSIC_ACCOUNT", ""))   # пусто — активный аккаунт Flow
HOME = Path(os.environ.get("FLOW_MUSIC_HOME") or cfg.HUB_DIR / "state" / "flow_music")   # очередь, исходники, снимки ошибок
MIN_SONG_S = 45          # Lyria 4 не делает треки короче ~45 с: просим длиннее и обрезаем
FADE_S = 2.0
CROSS_S = 1.5            # перекрытие на стыке повторов
TIMEOUT_S = 600
LOGIN_LIMIT_S = 25 * 60  # меньше 30 минут, которые другие задачи ждут замок

STYLES = {
    "calm": (
        "Calm, warm, modern ambient electronic background for a short video. Soft analog pads, gentle muted plucks, light round "
        "sub bass, very soft minimal percussion, about 90 BPM. It sits under a voice-over: no lead melody, nothing bright or busy "
        "in the vocal midrange, steady low dynamics, no drops, no risers, no sudden hits. Starts immediately, without a long intro."),
    "playful": (
        "Playful, witty, light background groove for a short video. Pizzicato strings, soft round bass, muted clarinet accents, "
        "about 112 BPM. It sits under a voice-over: sparse midrange, steady level, no drops, no big hits. Starts immediately."),
    "none": "",
}
# Без этой просьбы Lyria отдаёт последнюю треть трека под затухание, и для петли остаётся мало музыки.
NO_OUTRO = "Keep the same groove and level to the very end: no outro, no fade-out, no ending."
NO_VOCALS = ("Instrumental only: no vocals, no lyrics, no choir, no humming, no vocal chops, no spoken words. "
             "Do not imitate any existing song or artist.")


def _rx(names: str):
    """Точная подпись кнопки; перед ней бывает имя значка («add Новый проект»)."""
    return re.compile(rf"^\s*(?:[a-z_]+\s+)?(?:{names})\s*$", re.I)


# Подписи интерфейса.
UI = {
    "chats": _rx("Chats"),                 # панель чатов; в ней «+» — New side chat
    "send": _rx("Send message"),           # при пустом поле на её месте «Make another with your last prompt»: её не трогаем
    "menu": _rx("Settings menu"),          # меню профиля: там остаток кредитов
    "close": _rx("Close|No thanks|Got it|Not now|Maybe later|Skip|Закрыть|Понятно|Не сейчас|Позже|Пропустить"),
    "login": _rx("Sign in|Log in|Sign in with Google|Continue with Google|Войти|Войти через Google"),
}
# Карточки треков в чате: <div id="song-<uuid>" data-quote-role="producer">, сверху старые.
SONGS = """() => [...document.querySelectorAll('[data-quote-role="producer"][id^="song-"]')].map(e => e.id.slice(5))"""
MONEY = re.compile(r"upgrade|subscri|\bbuy\b|purchase|checkout|top.?up|подписк|купить|оплат|пополн", re.I)
# Границы у нуля обязательны: шаблон моста Flow «0 credits» срабатывает и на «10,000 credits».
NO_CREDITS = re.compile(r"out of credits|not enough credits|insufficient credits|no credits (?:left|remaining)|"
                        r"(?<![\d.,])0\s+(?:credits|кредит)|недостаточно кредитов|кредиты закончились", re.I)
REGION = re.compile(r"(?:not|isn.t) (?:yet )?available in your (?:country|region)|недоступ\w+ в ваш\w+ (?:стране|регионе)", re.I)
CREDITS = re.compile(r"(\d[\d., \u00a0\u202f]*)\s*(?:credits|кредит)", re.I)


# Готовый трек сайт сразу проигрывает: в колонках ему звучать незачем.
MUTE = """const play = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () { this.muted = true; return play.call(this); };"""


class Blocked(RuntimeError):
    """Нужен человек. Очередь останавливается, кредиты не тратятся."""


class NotReady(RuntimeError):
    """Запрос отправлен, но файл не получен. Следующий run заберёт его из той же сессии."""


# ── задача и очередь ────────────────────────────────────────────────────────

def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def save(job: dict, **changes) -> dict:
    job.update(changes, updated_at=now())
    path = HOME / "jobs" / f"{job['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return job


def jobs() -> list:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((HOME / "jobs").glob("*.json"))]


def get_job(job_id: str) -> dict:
    path = HOME / "jobs" / f"{job_id}.json"
    if not path.is_file():
        raise SystemExit(f"Нет задачи {job_id}. Список: flow_music.py list")
    return json.loads(path.read_text(encoding="utf-8"))


def new_job(prompt: str, slug: str, date: str = None, duration: int = 30, style: str = "calm") -> dict:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", slug):
        raise SystemExit("--slug: только латиница в нижнем регистре, цифры, «-» и «_»")
    if style not in STYLES:
        raise SystemExit(f"--style: {', '.join(STYLES)}")
    if not 5 <= duration <= 300:
        raise SystemExit("--duration: от 5 до 300 секунд")
    if not prompt.strip() and not STYLES[style]:
        raise SystemExit("Со стилем none нужен промт")
    date = date or datetime.now().astimezone().strftime("%Y-%m-%d")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise SystemExit("--date: ГГГГ-ММ-ДД")
    return save({"id": f"{datetime.now().astimezone():%Y%m%d-%H%M%S-%f}_{slug}", "slug": slug, "date": date,
                 "prompt": prompt.strip(), "style": style, "duration_s": duration, "status": "queued",
                 "created_at": now(), "session_url": None, "submitted_at": None, "result": None, "error": None})


def full_prompt(job: dict) -> str:
    length = round(max(MIN_SONG_S, job["duration_s"] + 5))
    parts = [f"Create exactly one instrumental background track, about {length} seconds long.", STYLES[job["style"]],
             f"Theme and mood of this video: {job['prompt']}" if job["prompt"] else "", NO_OUTRO, NO_VOCALS]
    return " ".join(p for p in parts if p)


# ── файл: проверка, обрезка, укладка в папку ────────────────────────────────

def probe(path: Path) -> float:
    """Длительность звука; 0 — не звук или битый файл."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    try:
        data = json.loads(r.stdout)
        return float(data["format"]["duration"]) if data["streams"] else 0.0
    except (ValueError, KeyError):
        return 0.0


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def loop_points(x, sr: int, cross: float) -> tuple:
    """(конец музыки, шаг повтора) в секундах. Lyria заканчивает трек долгим затуханием (на живом треке 13 с из 45): его не
    берём. Шаг — где рисунок громкости лучше всего совпадает с началом трека, чтобы стык попадал в ритм."""
    import numpy as np
    hop = sr // 100
    env = np.sqrt(np.mean(x[:len(x) // hop * hop].reshape(-1, hop) ** 2, axis=1) + 1e-12)      # громкость по 10 мс
    lvl = 10 * np.log10(np.convolve(env ** 2, np.ones(200) / 200, "valid"))                    # по окнам 2 с
    end = (np.flatnonzero(lvl > np.median(lvl) - 6)[-1] + 200) / 100
    w = int(min(4.0, end / 4) * 100)
    head = env[:w] - env[:w].mean()
    lo, hi = int(end * 60), int((end - max(cross, w / 100)) * 100)
    best = max(range(lo, hi + 1), default=hi, key=lambda k: float(
        np.dot(head, env[k:k + w] - env[k:k + w].mean()) / (np.std(env[k:k + w]) + 1e-9)))
    return end, best / 100


def fit(raw: Path, target: float, dest: Path) -> int:
    """Трек ровно на target секунд: длинный обрезается, короткий повторяется по кругу с кроссфейдом. Возвращает число повторов.
    Сведение — в numpy: цепочки acrossfade и amix в ffmpeg на части треков теряли второй повтор."""
    import numpy as np
    sr = 48000
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(raw), "-map", "0:a:0", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-"],
                         capture_output=True).stdout
    x = np.frombuffer(pcm, np.float32).reshape(-1, 2)
    raw_s, size = len(x) / sr, round(target * sr)
    end, step = loop_points(x.mean(axis=1), sr, CROSS_S) if raw_s >= 9 else (raw_s, 0)
    if end >= target:
        out, n = x[:size].copy(), 1
    elif raw_s < 9:
        raise NotReady(f"Трек {raw_s:.1f} с слишком короткий, чтобы повторять его по кругу.")
    else:
        cross, hop = round(CROSS_S * sr), round(step * sr)
        ramp = np.sin(np.linspace(0, np.pi / 2, cross, dtype=np.float32))[:, None]       # равная мощность
        out, n = np.zeros((size + hop + cross, 2), np.float32), 0
        for start in range(0, size, hop):
            part = x[:hop + cross].copy()
            if start:
                part[:cross] *= ramp
            part[-cross:] *= ramp[::-1]
            out[start:start + len(part)] += part
            n += 1
        out = out[:size]
    fade_in, fade_out = round(0.05 * sr), round(min(FADE_S, target / 4) * sr)
    out[:fade_in] *= np.linspace(0, 1, fade_in, dtype=np.float32)[:, None]
    out[-fade_out:] *= np.linspace(1, 0, fade_out, dtype=np.float32)[:, None]
    if (peak := float(np.abs(out).max())) > 0.99:         # на стыке сумма двух громких мест может выйти за предел
        out *= 0.99 / peak
    part = dest.with_name(dest.name + ".part")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "-", "-c:a", "pcm_s16le",
                        "-f", "wav", str(part)], input=out.tobytes(), capture_output=True)
    if r.returncode:
        part.unlink(missing_ok=True)
        raise NotReady(f"ffmpeg не записал трек: {r.stderr[-300:]!r}")
    os.replace(part, dest)
    return n


def deliver(job: dict, raw: Path, out_dir: Path, credits: int = None, balance: int = None) -> dict:
    """Подгоняет трек под длину ролика и кладёт рядом WAV, карточку .card.md и .json. JSON пишется последним: он есть — трек готов."""
    raw_s = probe(raw)
    target = job["duration_s"]
    base = f"{job['date']}_{job['slug']}_flowmusic_{round(target):02d}s"
    v = 1
    while list(out_dir.glob(f"{base}_v{v:02d}.*")):      # старую версию не перезаписываем
        v += 1
    stem = f"{base}_v{v:02d}"
    wav = out_dir / f"{stem}.wav"
    loops = fit(raw, target, wav)
    meta = {"file": wav.name, "kind": "background_music", "status": "DRAFT_NOT_APPROVED", "service": "Google Flow Music",
            "url": URL, "prompt": job["prompt"], "style": job["style"], "full_prompt": full_prompt(job),
            "duration_s": round(probe(wav), 2), "requested_duration_s": job["duration_s"], "source_duration_s": round(raw_s, 2), "loops": loops,
            "generated_at": job["submitted_at"], "delivered_at": now(), "credits_spent": credits, "balance_after": balance,
            "bundle": f"{job['date']}_{job['slug']}",
            "session_url": job["session_url"], "song_id": job.get("song_id"), "job_id": job["id"], "sha256": sha256(wav), "source_sha256": sha256(raw),
            "ai_generated": True, "synthid": "заявлен Google, мостом не проверялся"}
    (out_dir / f"{stem}.card.md").write_text(card(meta), encoding="utf-8", newline="\n")
    tmp = out_dir / f"{stem}.json.part"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, out_dir / f"{stem}.json")
    return meta


def card(m: dict) -> str:
    credits = "null" if m["credits_spent"] is None else m["credits_spent"]
    balance = "null" if m["balance_after"] is None else m["balance_after"]
    return f"""---
id: gen-{m['job_id']}
bundle: {m['bundle']}
status: {m['status']}
approved_by: null
approved_at: null
tool: {m['service']}
settings: {{duration_s: {m['duration_s']}, source_duration_s: {m['source_duration_s']}, loops: {m['loops']}, style: {m['style']}}}
credits_spent: {credits}
balance_after: {balance}
created_at: {m['generated_at']}
file: {m['file']}
sha256: {m['sha256']}
mount: {{role: background_music, audio: under_voice, loop: {str(m['loops'] > 1).lower()}}}
---

# {m['file']}

- **Статус:** {m['status']}
- **Назначение:** фоновая музыка под ролик, без вокала
- **Сгенерировано:** {m['generated_at']}
- **Длительность:** {m['duration_s']} с (исходник {m['source_duration_s']} с, {'повторён по кругу ×' + str(m['loops']) + ' с кроссфейдом' if m['loops'] > 1 else 'обрезан'}, в конце затухание)
- **Кредиты:** {m['credits_spent'] if m['credits_spent'] is not None else 'не определены, посмотреть на сайте'}
- **Стиль:** {m['style']}
- **Сессия:** {m['session_url'] or 'адрес не определён'}

## Промт

```text
{m['full_prompt']}
```

## Проверить на слух

- [ ] нет вокала, слов и напева
- [ ] не спорит с голосом
- [ ] не похоже на известную песню
- [ ] начало без паузы, конец без обрыва
"""


# ── страница Flow Music ─────────────────────────────────────────────────────

class MusicPage:
    def __init__(self, page, poll_s: float = 10.0):
        self.page, self.poll = page, poll_s

    async def _visible(self, key: str) -> list:
        """Видимые кнопки с подписью UI[key]. Кнопки про деньги не возвращаем никогда."""
        loc = self.page.get_by_role("button", name=UI[key])
        out = []
        for i in range(await loc.count()):
            el = loc.nth(i)
            label = f"{await el.get_attribute('aria-label') or ''} {await el.text_content() or ''}"
            if await el.is_visible() and not MONEY.search(label):
                out.append(el)
        return out

    async def _box(self):
        loc = self.page.locator("textarea:not([readonly]), [contenteditable=true], [role=textbox]")
        for i in range(await loc.count()):
            if await loc.nth(i).is_visible():
                return loc.nth(i)
        return None

    async def _text(self) -> str:
        return await self.page.inner_text("body")

    async def guard(self, credits: bool = True) -> None:
        if "accounts.google.com" in self.page.url or await self._visible("login"):
            raise Blocked("Нужен вход в Flow Music: python gemini_bridge/flow_music.py login, войти в открывшемся окне самому.")
        text = await self._text()
        if REGION.search(text):
            raise Blocked("Flow Music пишет, что недоступен в этом регионе.")
        if credits and NO_CREDITS.search(text):
            raise Blocked("Кредиты Flow Music закончились. Ничего не покупаем, ждём обновления лимита.")

    async def credits(self, wait_s: float = 10.0):
        """Остаток кредитов: он только в меню профиля («10530 credits») и обновляется после перезагрузки страницы."""
        end = time.time() + wait_s
        while not (menu := await self._visible("menu")):
            if time.time() > end:
                return None
            await asyncio.sleep(min(self.poll, 0.5))
        await menu[0].click(timeout=5000)
        await asyncio.sleep(min(self.poll, 1.5))
        m = CREDITS.search(await self._text())
        await self.page.keyboard.press("Escape")
        await asyncio.sleep(min(self.poll, 0.5))
        digits = re.sub(r"\D", "", m.group(1)) if m else ""
        return int(digits) if digits else None

    async def songs(self) -> list:
        return await self.page.evaluate(SONGS)

    async def _side_chat(self) -> None:
        """Главная всегда открывает один и тот же чат. Отдельный чат на задачу — чтобы прошлые треки не влияли на новый."""
        from playwright.async_api import Error as PwError
        url = self.page.url
        plus = self.page.locator('button[aria-label="New side chat"]:not([tabindex="-1"])')
        try:
            # Панель закрыта — «+» есть, но не нажимается; открытую панель повторный клик по Chats закрыл бы.
            if await plus.last.evaluate("e => getComputedStyle(e).pointerEvents === 'none'", timeout=5000):
                for el in (await self._visible("chats"))[-1:]:
                    await el.click(timeout=3000)
                    await asyncio.sleep(min(self.poll, 1.0))
            await plus.last.click(timeout=5000)
        except PwError as e:
            print(f"  New side chat: {str(e)[:120]}", flush=True)
        end = time.time() + 8
        while self.page.url == url and time.time() < end:
            await asyncio.sleep(min(self.poll, 0.5))
        if self.page.url == url:
            print("  отдельный чат не открылся, работаю в общем", flush=True)
        await asyncio.sleep(min(self.poll, 1.5))

    async def open_new(self, side_chat: bool = True, wait_s: float = 30.0):
        """Чат → видимое поле запроса. Условия использования мост не принимает: это решает человек."""
        await self.page.goto(URL, wait_until="domcontentloaded", timeout=45000)
        end = time.time() + wait_s
        while time.time() < end:
            await asyncio.sleep(min(self.poll, 1.0))
            await self.guard()
            for el in await self._visible("close"):
                await el.click(timeout=2000)
            if await self._box() is not None and await self.session_url(0) is not None:
                if side_chat:
                    await self._side_chat()
                box = await self._box()
                if box is not None:
                    return box
        dialog = self.page.locator("[role=dialog]:visible")
        if await dialog.count():
            raise Blocked(f"Открыто окно, которое должен прочитать человек: {(await dialog.first.inner_text())[:200]!r}")
        raise Blocked("Не нашёл поле запроса: интерфейс другой, поправить UI в flow_music.py.")

    async def submit(self, box, prompt: str, before_click) -> None:
        await box.click()
        await self.page.keyboard.insert_text(prompt)
        await asyncio.sleep(min(self.poll, 0.5))
        send = [b for b in await self._visible("send") if await b.is_enabled()]
        if not send:
            raise Blocked("Не нашёл активную кнопку отправки: интерфейс другой, поправить UI в flow_music.py.")
        before_click()                     # сначала запись в очередь: после сбоя второй раз кредиты не потратим
        await send[-1].click()

    async def session_url(self, wait_s: float = 20.0):
        """Адрес чата: по нему трек забирается после сбоя."""
        end = time.time() + wait_s
        while True:
            if re.search(r"/session/[\w-]{8,}", self.page.url):
                return self.page.url
            if time.time() >= end:
                return None
            await asyncio.sleep(min(self.poll, 0.5))

    async def _item(self, name: str):
        loc = self.page.get_by_role("menuitem", name=re.compile(rf"^\s*{name}\s*$", re.I))
        await loc.first.wait_for(state="visible", timeout=5000)
        return loc.first

    async def download(self, song: str, dest: Path) -> None:
        """⋮ этого трека → Download → WAV. Рядом в меню Publish и Delete, поэтому только точные подписи."""
        row = self.page.locator(f'[data-quote-role="producer"][id="song-{song}"]')
        await row.scroll_into_view_if_needed(timeout=5000)
        await row.hover(timeout=5000)
        await row.get_by_role("button", name=re.compile(r"^More options", re.I)).first.click(timeout=5000)
        # Клавишами, а не мышью: подменю закрывается, когда курсор едет к нему через соседние пункты.
        await (await self._item("Download")).press("ArrowRight", timeout=5000)
        wav = await self._item("WAV")
        async with self.page.expect_download(timeout=90000) as info:
            await wav.press("Enter", timeout=5000)
        await (await info.value).save_as(str(dest))

    async def collect(self, dest: Path, job: dict, timeout_s: float) -> Path:
        """Ждёт трек этой задачи и скачивает его. Трек задачи — первый в чате, которого не было до отправки и который
        не принадлежит другой задаче."""
        from playwright.async_api import Error as PwError
        others = [j for j in jobs() if j["id"] != job["id"]]
        foreign = set(job.get("songs_before") or []) | {j.get("song_id") for j in others}
        seen = {j["result"]["source_sha256"] for j in others if j.get("result")}
        end, last = time.time() + timeout_s, "готового трека на странице нет"
        while time.time() < end:
            await self.guard(credits=False)          # ноль после отправки — норма: последний трек уже оплачен
            if not job.get("song_id"):
                if new := [s for s in await self.songs() if s not in foreign]:
                    save(job, song_id=new[0], tracks_in_chat=len(new))
            if job.get("song_id"):
                try:
                    await self.download(job["song_id"], dest)
                    if probe(dest) < 5:
                        last = "скачан не звук или обрывок"
                    elif sha256(dest) in seen:
                        last = "скачался трек из прошлой задачи"
                    else:
                        return dest
                except PwError as e:
                    last = f"скачать не вышло: {str(e)[:160]}"
                    await self.page.keyboard.press("Escape")
                    await self.page.keyboard.press("Escape")
            await asyncio.sleep(self.poll)
        text = await self._text()
        if NO_CREDITS.search(text):
            last += "; на странице сообщение, что кредитов нет"
        raise NotReady(f"За {timeout_s:.0f} с файл не получен ({last}). Чат: {text.split('Producer is AI')[0][-200:]!r}")

    async def dump(self, name: str) -> Path:
        """Снимок экрана и подписи всех кнопок — по ним правится UI."""
        folder = HOME / "debug"
        folder.mkdir(parents=True, exist_ok=True)
        await self.page.screenshot(path=str(folder / f"{name}.png"))
        labels = await self.page.evaluate("""() => [...document.querySelectorAll(
            'button,[role=button],[role=menuitem],[role=textbox],textarea,[contenteditable=true]')]
            .filter(e => e.getBoundingClientRect().width > 0)
            .map(e => [e.tagName, e.getAttribute('role'), e.getAttribute('aria-label'),
                       (e.innerText || e.placeholder || '').replace(/\\s+/g, ' ').slice(0, 80)].join(' | '))""")
        (folder / f"{name}.txt").write_text("\n".join([self.page.url, *labels]), encoding="utf-8")
        return folder / f"{name}.png"


# ── выполнение ──────────────────────────────────────────────────────────────

async def run_job(mp: MusicPage, job: dict, out_dir: Path, timeout_s: float = TIMEOUT_S) -> dict:
    if job["status"] == "submitted":                       # запрос уже отправлен: только забрать
        if not job["session_url"]:
            return save(job, status="failed", error="Запрос отправлен, но адрес сессии неизвестен. Найти трек на сайте "
                        "вручную или retry (потратит кредиты).")
        await mp.page.goto(job["session_url"], wait_until="domcontentloaded", timeout=45000)
    else:
        box = await mp.open_new()
        before, songs, url = await mp.credits(), await mp.songs(), await mp.session_url(0)
        await mp.submit(box, full_prompt(job), lambda: save(
            job, status="submitted", submitted_at=now(), session_url=url, songs_before=songs, credits_before=before, error=None))
        if url is None:                                   # отдельный чат получает адрес только после отправки
            save(job, session_url=await mp.session_url())
    raw = HOME / "raw" / f"{job['id']}.wav"
    raw.parent.mkdir(parents=True, exist_ok=True)
    await mp.collect(raw, job, timeout_s)
    if job["session_url"]:                                # остаток кредитов обновляется только с перезагрузкой
        await mp.page.goto(job["session_url"], wait_until="domcontentloaded", timeout=45000)
    before, after = job.get("credits_before"), await mp.credits()
    spent = before - after if before is not None and after is not None and before > after else None
    return save(job, status="done", error=None, result=deliver(job, raw, out_dir, spent, after))


async def run_queue(mp: MusicPage, out_dir: Path, only: str = None, timeout_s: float = TIMEOUT_S) -> int:
    """Выполняет очередь по порядку. Возвращает число незавершённых задач."""
    bad = 0
    for job in jobs():
        if job["status"] not in ("queued", "blocked", "submitted") or (only and job["id"] != only):
            continue
        print(f"{job['id']}: {job['status']}…", flush=True)
        stop = False
        try:
            await run_job(mp, job, out_dir, timeout_s)
        except Exception as e:  # noqa: BLE001  причина остаётся в задаче
            # Отправленный запрос не теряем: статус submitted сохраняется, следующий run заберёт трек без новой траты.
            stop = isinstance(e, Blocked)
            status = "submitted" if job["status"] == "submitted" else "blocked" if stop else "queued"
            save(job, status=status, error=f"{type(e).__name__}: {str(e)[:400]}")
            try:
                print("  снимок:", await mp.dump(job["id"]))
            except Exception:  # noqa: BLE001
                pass
        if job["status"] == "done":
            print("  готово:", out_dir / job["result"]["file"])
        else:
            bad += 1
            print(f"  {job['status']}: {job['error']}")
        if stop:
            print("Очередь остановлена: нужен человек.")
            break
    return bad


def load_bridge():
    cfg.add_bridge_paths()
    import flow_bridge as fb
    return fb


def pick_profile(fb, account: str = "") -> tuple:
    try:
        return fb.account_profile(account or ACCOUNT)
    except RuntimeError as e:
        raise SystemExit(str(e))


def output_dir() -> Path:
    out = Path(os.environ.get("FLOW_MUSIC_OUT") or cfg.MEDIA_ROOT / "videos")
    out.mkdir(parents=True, exist_ok=True)
    return out


async def with_page(action):
    """Очередь «flow» → Chrome Flow Studio с нужным профилем → своя вкладка → action(MusicPage, папка)."""
    fb = load_bridge()
    (email, profile), out = pick_profile(fb), output_dir()
    for tool in ("ffmpeg", "ffprobe"):
        try:
            subprocess.run([tool, "-version"], capture_output=True, check=True)
        except (OSError, subprocess.CalledProcessError):
            raise SystemExit(f"Не найден {tool}: без него трек не обрезать. Генерацию не начинаю.")
    from hub import AsyncResourceLock
    from playwright.async_api import async_playwright
    b = fb.GoogleFlowBridge()
    async with AsyncResourceLock("flow", who="flow_music"):       # окно одно на видео и музыку
        async with async_playwright() as p:
            browser = await b.connect_browser(p, profile_dir=profile)
            active = fb._active_flow_profile_dir()
            if (active or "").lower() != profile.lower():
                raise SystemExit(f"Открыт профиль {active}, нужен {profile} ({email}). Генерацию не начинаю.")
            page = await browser.contexts[0].new_page()           # вкладку видеомоста не трогаем
            await page.add_init_script(MUTE)
            cdp = await b._enable_background_emulation(page)
            try:
                await b._ensure_flow_visible(page)
                return await action(MusicPage(page), out)
            finally:
                if cdp:
                    await cdp.detach()
                await page.close()


async def login(emails: list) -> int:
    """Окна входа на обычном рабочем столе, по одному на аккаунт; входит человек. Замок «flow» держим, пока окна открыты:
    иначе видеомост закрыл бы Chrome посреди входа. Чужую генерацию не прерываем — ждём очередь."""
    fb = load_bridge()
    import hidden_desktop
    from hub import AsyncResourceLock
    profiles = [pick_profile(fb, e) for e in emails or [""]]
    print("Жду очередь Flow…", flush=True)
    async with AsyncResourceLock("flow", who="flow_music_login"):
        await asyncio.to_thread(fb._kill_flow_chrome)          # как мост при смене профиля: Chrome простаивает, замок у нас
        await asyncio.sleep(2)
        for i, (email, profile) in enumerate(profiles):        # без порта отладки: это обычный Chrome для человека
            handle, _ = hidden_desktop.spawn(
                [fb.CHROME_EXE, f"--user-data-dir={fb.FLOW_DATA_DIR}", f"--profile-directory={profile}", "--no-first-run",
                 "--new-window", URL],
                hidden_desktop.DEFAULT, flags=subprocess.DETACHED_PROCESS)
            handle.Close()
            print(f"Открываю окно: {email} ({profile})", flush=True)
            await asyncio.sleep(4)
        if not fb._find_flow_hwnds():
            print("Окна Chrome не появились.")
            return 1
        print("Окна открыты. Закончив, закрыть их все: очередь Flow ждёт.", flush=True)
        end, empty = time.time() + LOGIN_LIMIT_S, 0
        while time.time() < end and empty < 3:
            await asyncio.sleep(2)
            empty = 0 if await asyncio.to_thread(fb._find_flow_hwnds) else empty + 1
    print("Окна закрыты." if empty else "Время вышло: очередь Flow отпущена, окна может закрыть следующая задача.")
    return 0


async def check(mp: MusicPage, out: Path) -> int:
    try:
        await mp.open_new(side_chat=False)
        left = await mp.credits()
        print(f"Вход есть, поле запроса найдено. Кредиты: {left if left is not None else 'на странице не видны'}. Папка: {out}")
        return 0
    except Blocked as e:
        print("Не готово:", e)
        return 1
    finally:
        print("Снимок и подписи кнопок:", await mp.dump("check"))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Мост к Google Flow Music")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("make", "add"):
        s = sub.add_parser(name)
        s.add_argument("prompt", nargs="?", default="", help="тема и настроение, лучше по-английски; пусто — только стиль")
        s.add_argument("--slug", required=True, help="короткое имя темы: teplovoy-balans")
        s.add_argument("--date", help="дата выхода ролика, ГГГГ-ММ-ДД; по умолчанию сегодня")
        s.add_argument("--duration", type=float, default=30, help="длина ролика в секундах, по умолчанию 30")
        s.add_argument("--style", default="calm", choices=list(STYLES))
    s = sub.add_parser("fit", help="подогнать готовый трек под длину ролика: повтор по кругу с кроссфейдом, без генерации")
    s.add_argument("track", type=Path)
    s.add_argument("--duration", type=float, required=True, help="длина ролика в секундах")
    s.add_argument("--out", type=Path, help="по умолчанию <трек>_<длина>s.wav рядом")
    s = sub.add_parser("refit", help="уложить скачанный трек задачи заново, новой версией: без генерации и сайта")
    s.add_argument("id")
    s.add_argument("--duration", type=float, help="длина ролика; по умолчанию прежняя")
    for name in ("run", "list", "check"):
        sub.add_parser(name)
    sub.add_parser("retry", help="сгенерировать заново: тратит кредиты").add_argument("id")
    s = sub.add_parser("login", help="открыть окна входа в Flow Music: входит человек")
    s.add_argument("emails", nargs="*", help="аккаунты; по умолчанию активный")
    a = ap.parse_args()

    if a.cmd == "list":
        for j in jobs():
            print(f"{j['id']}  {j['status']:<9}  {(j['result'] or {}).get('file') or j['error'] or ''}")
        return 0
    if a.cmd == "refit":
        job = get_job(a.id)
        if job["status"] != "done":
            raise SystemExit("Трек этой задачи ещё не скачан: сначала run.")
        old = job["result"]
        job["duration_s"] = a.duration or job["duration_s"]
        new = deliver(job, HOME / "raw" / f"{job['id']}.wav", output_dir(), old["credits_spent"], old["balance_after"])
        save(job, result=new)
        print("готово:", new["file"])
        return 0
    if a.cmd == "fit":
        if not a.track.is_file() or not probe(a.track):
            raise SystemExit(f"Не звуковой файл: {a.track}")
        if not 5 <= a.duration <= 300:
            raise SystemExit("--duration: от 5 до 300 секунд")
        dest = a.out or a.track.with_name(f"{a.track.stem}_{a.duration:g}s.wav")
        if dest.exists():
            raise SystemExit(f"Уже есть, не перезаписываю: {dest}")
        try:
            print(f"{dest}  повторов: {fit(a.track, a.duration, dest)}")
        except NotReady as e:
            raise SystemExit(str(e))
        return 0
    if a.cmd == "check":
        return asyncio.run(with_page(check))
    if a.cmd == "login":
        return asyncio.run(login(a.emails))
    only = None
    if a.cmd in ("make", "add"):
        only = new_job(a.prompt, a.slug, a.date, a.duration, a.style)["id"]
        print("В очереди:", only)
        if a.cmd == "add":
            return 0
    elif a.cmd == "retry":
        only = save(get_job(a.id), status="queued", session_url=None, submitted_at=None, song_id=None, result=None, error=None)["id"]
    return 1 if asyncio.run(with_page(lambda mp, out: run_queue(mp, out, only))) else 0


if __name__ == "__main__":
    sys.exit(main())
