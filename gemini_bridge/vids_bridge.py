"""Мост к Google Vids: видеоредактор в браузере (docs.google.com/videos) → готовый MP4.

  python gemini_bridge/vids_bridge.py check                                 есть ли вход; ничего не создаёт
  python gemini_bridge/vids_bridge.py make план.json --out ролик.mp4        новый проект: сцены, ИИ-клипы, надписи, звук → MP4
  python gemini_bridge/vids_bridge.py export <ссылка на проект> --out a.mp4  выгрузить уже готовый проект

план.json: {"title": "Имя проекта", "aspect": "9:16", "scenes": [
    {"media": "C:/…/клип.mp4", "title": "Надпись", "title_y": 0.2, "audio": "C:/…/голос.mp3"},
    {"gen": {"prompt": "что в кадре, по-английски", "seconds": 5}}]}
Длина сцены — как у клипа; короче — "seconds": 2.5. Картинка стоит 5 с или сколько в seconds. Звук идёт с начала своей сцены.

Тот же Chrome и та же очередь «flow», что у Flow и Flow Music. Доступ к проекту не меняет, ничего не публикует и не удаляет.
ИИ-клипы — 500 секунд в месяц (AI Pro), отдельно от кредитов Flow. Клип, который не вставлен до закрытия вкладки, пропадает
вместе с секундами: поэтому вставляется сразу, а повторять генерацию сам мост не станет.
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge_config as cfg  # noqa: E402

HOME_URL = "https://docs.google.com/videos/u/0/"
PROJECT = re.compile(r"https://docs\.google\.com/videos/(?:u/\d+/)?d/[\w-]+")
ACCOUNT = os.environ.get("VIDS_ACCOUNT") or "user1@example.com"
ASPECTS = {"9:16": ("Создать вертикальное видео", "Вертикальное", (1080, 1920)),
           "16:9": ("Создать горизонтальное видео", "Горизонтальное", (1920, 1080))}
NO_FFMPEG = "нет программы ffprobe: установите ffmpeg (winget install --id Gyan.FFmpeg -e) и перезапустите мост"
GEN_MAX = 3                 # новых ИИ-клипов за один запуск
FONT = cfg.MEDIA_ROOT / "promo/templates/toolkit/assets/Bold.ttf"
MENU = "[role=menuitem]"
BTN = "button,[role=button],[role=radio]"
ELS = r"""sel => [...document.querySelectorAll(sel)].map(e => {const r = e.getBoundingClientRect();
  const n = s => (s || '').replace(/\s+/g, ' ').trim();
  return {al: n(e.getAttribute('aria-label')), t: n(e.innerText || e.value).slice(0, 120), v: e.checkVisibility({visibilityProperty: true}),
          off: e.getAttribute('aria-disabled') === 'true' || !!e.disabled, x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height}})
  .filter(e => e.v && e.w > 4 && e.h > 4)"""
MUTE = "const play = HTMLMediaElement.prototype.play; HTMLMediaElement.prototype.play = function () { this.muted = true; return play.apply(this, arguments); };"


MEDIA_EXT = {".mp4", ".mov", ".webm", ".png", ".jpg", ".jpeg", ".gif"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac"}


class VidsError(RuntimeError):
    pass


def log(*text):
    print(*text, file=sys.stderr, flush=True)      # stdout занят протоколом, когда мост работает внутри MCP-сервера


def check_plan(plan: dict) -> list:
    """Ошибки плана — до открытия браузера и до трат."""
    errs, scenes = [], plan.get("scenes") or []
    if plan.get("aspect", "9:16") not in ASPECTS:
        errs.append(f"aspect: {' или '.join(ASPECTS)}")
    if not scenes:
        errs.append("нет сцен")
    if sum(1 for s in scenes if s.get("gen")) > plan.get("gen_max", GEN_MAX):
        errs.append(f"ИИ-клипов больше gen_max = {plan.get('gen_max', GEN_MAX)}")
    for i, s in enumerate(scenes, 1):
        if bool(s.get("media")) == bool(s.get("gen")):
            errs.append(f"сцена {i}: нужно ровно одно из media и gen")
        for k, ext in (("media", MEDIA_EXT), ("audio", AUDIO_EXT)):
            if s.get(k) and not (Path(s[k]).is_absolute() and Path(s[k]).is_file()):
                errs.append(f"сцена {i}: нет файла {s[k]} (нужен полный путь)")
            elif s.get(k) and Path(s[k]).suffix.lower() not in ext:
                errs.append(f"сцена {i}: {k} — только {', '.join(sorted(ext))}")
        g = s.get("gen")
        if g and not str(g.get("prompt", "")).strip():
            errs.append(f"сцена {i}: в gen нужен prompt")
        if g and not 3 <= int(g.get("seconds", 5)) <= 15:
            errs.append(f"сцена {i}: gen.seconds — от 3 до 15")
    if not shutil.which("ffprobe"):
        errs.append(NO_FFMPEG)
    if errs:
        return errs
    ends = [0.0]
    for i, s in enumerate(scenes, 1):
        clip = probe(Path(s["media"]))["duration"] if s.get("media") else 0
        want = scene_seconds(s)
        if not 1 <= want <= 60 or (clip > 0.2 and want > clip + 0.05):
            errs.append(f"сцена {i}: длина {want} с не подходит (от 1 до 60 и не длиннее клипа, иначе в конце белый экран)")
        ends.append(ends[-1] + want)
    for i, s in enumerate(scenes, 1):
        if s.get("audio") and (over := ends[i - 1] + probe(Path(s["audio"]))["duration"] - ends[-1]) > 0.1:
            errs.append(f"сцена {i}: звук на {over:.1f} с длиннее ролика")
    return errs


def scene_seconds(s: dict) -> float:
    """Длина сцены: seconds из плана, иначе длина клипа; у картинки 5 с."""
    if s.get("seconds"):
        return float(s["seconds"])
    if s.get("gen"):
        return float(s["gen"].get("seconds", 5))
    d = probe(Path(s["media"]))["duration"]
    return d if d > 0.2 else 5.0


def title_png(text: str, size: tuple, y: float, dest: Path) -> Path:
    """Надпись прозрачной картинкой во весь кадр: в самом Vids заголовок в вертикаль не помещается."""
    from PIL import Image, ImageDraw, ImageFont
    w, h = size
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    px, box = 96, w * 0.77                                   # плашка целиком
    while True:
        pad = px * 0.45
        font, lines, cur = ImageFont.truetype(str(FONT) if FONT.is_file() else "arialbd.ttf", px), [], ""
        for word in text.split():
            if cur and d.textlength(f"{cur} {word}", font=font) > box - 2 * pad:
                lines.append(cur)
                cur = word
            else:
                cur = f"{cur} {word}".strip()
        lines.append(cur)
        width = max(d.textlength(ln, font=font) for ln in lines)
        if (width <= box - 2 * pad and len(lines) <= 3) or px <= 30:
            break
        px -= 6
    step = px * 1.2
    top, cx = h * y - step * len(lines) / 2, w * (0.463 if h > w else 0.5)      # в вертикали левее центра: справа кнопки TikTok
    d.rounded_rectangle([cx - width / 2 - pad, top - pad, cx + width / 2 + pad, top + step * len(lines) + pad], 28, fill=(6, 8, 13, 205))
    for i, ln in enumerate(lines):
        d.text((cx, top + step * (i + 0.5)), ln, font=font, fill="#F8FAFC", anchor="mm")
    im.save(dest)
    return dest


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True)
    d = json.loads(r.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    return {"duration": round(float(d.get("format", {}).get("duration", 0)), 2), "size": f"{v.get('width')}x{v.get('height')}",
            "audio": any(s.get("codec_type") == "audio" for s in d.get("streams", []))}


class Vids:
    """Один открытый проект. Элементы ищутся только среди видимых: в разметке есть скрытые копии кнопок."""

    def __init__(self, page):
        self.p = page

    async def els(self, sel=BTN):
        return await self.p.evaluate(ELS, sel)

    async def find(self, name, sel=BTN, wait=8.0, exact=False):
        end = time.time() + wait
        while True:
            for e in await self.els(sel):
                if not e["off"] and (name in (e["al"], e["t"]) if exact else e["al"].startswith(name) or e["t"].startswith(name)):
                    return e
            if time.time() >= end:
                return None
            await asyncio.sleep(0.4)

    async def click(self, name, sel=BTN, wait=8.0, exact=False):
        e = await self.find(name, sel, wait, exact)
        if not e:
            raise VidsError(f"На странице нет «{name}»: интерфейс Vids изменился или закрыт окном")
        for _ in range(8):                    # панели выезжают: щёлкать, когда кнопка остановилась
            await asyncio.sleep(0.25)
            now = await self.find(name, sel, 0, exact)
            if now and abs(now["x"] - e["x"]) + abs(now["y"] - e["y"]) < 2:
                break
            e = now or e
        await self.p.mouse.click(e["x"], e["y"])
        await asyncio.sleep(1.0)

    async def close_dialogs(self):
        """Подсказки и приветствие: только кнопка «Закрыть» внутри окна."""
        for _ in range(4):
            e = await self.find("Закрыть", "[role=dialog] button,[role=dialog] [role=button]", 0.5, exact=True)
            if not e:
                return
            await self.p.mouse.click(e["x"], e["y"])
            await asyncio.sleep(0.8)

    async def ready(self):
        if not await self.find("Сгенерировать видеоклип", wait=35):
            raise VidsError(f"Редактор Vids не открылся ({self.p.url.split('?')[0]}): нужен вход или нет доступа")
        await asyncio.sleep(2)

    async def scenes(self):
        return [e for e in await self.els("[role=button]") if re.match(r"Сцена \d+ из \d+", e["al"])]

    async def clock(self) -> tuple:
        """(где ползунок, длина ролика) в секундах — с экрана, «00:04.0 / 00:07.0»."""
        m = re.search(r"(\d+):(\d+\.\d)\s*/\s*(\d+):(\d+\.\d)", await self.p.evaluate("() => document.body.innerText"))
        return (int(m[1]) * 60 + float(m[2]), int(m[3]) * 60 + float(m[4])) if m else (0.0, 0.0)

    async def total(self) -> float:
        return (await self.clock())[1]

    async def seek_scene(self, i: int, start: float):
        """Ползунок на начало сцены i: звук Vids вставляет туда, где стоит ползунок."""
        for dx in (1, 2, 3, 1):                  # по линейке над сценой: у края самой сцены лежит кнопка перехода
            s = (await self.scenes())[i - 1]
            left = s["x"] - s["w"] / 2
            if left > 1400 or left < 0:
                await self.click("По ширине временной шкалы", "button")
                continue
            await self.p.mouse.click(left + dx, s["y"] - s["h"] / 2 - 14)
            await asyncio.sleep(1)
            if abs((await self.clock())[0] - start) <= 0.15:
                return
        raise VidsError(f"Ползунок не встал на начало сцены {i} ({start:.1f} с): звук ушёл бы мимо")

    async def fit_scene(self, i: int, seconds: float):
        """Длина сцены i (последней) — перетаскиванием её правого края. Без этого короткий клип кончается белым экраном."""
        for _ in range(4):
            scenes = await self.scenes()
            total = await self.total()
            s, whole = scenes[i - 1], sum(e["w"] for e in scenes)
            if s["x"] + s["w"] / 2 > 1400:
                await self.click("По ширине временной шкалы", "button")
                continue
            px = whole / total
            shift = (seconds - s["w"] / px) * px
            if abs(shift) < max(1.0, px * 0.06):
                return
            await self.p.mouse.click(s["x"], s["y"])
            await asyncio.sleep(0.8)
            x = s["x"] + s["w"] / 2 - 3
            await self.p.mouse.move(x, s["y"])
            await self.p.mouse.down()
            for k in range(1, 11):
                await self.p.mouse.move(x + shift * k / 10, s["y"])
                await asyncio.sleep(0.04)
            await asyncio.sleep(0.3)
            await self.p.mouse.up()
            await asyncio.sleep(1.2)
        raise VidsError(f"Не удалось выставить длину сцены {i}: нужно {seconds} с")

    async def upload(self, path: Path, wait=70):
        before = await self.p.evaluate("n => document.body.textContent.split(n).length", path.name)
        await self.click("Вставка", MENU)
        async with self.p.expect_file_chooser(timeout=10000) as fc:
            await self.click("Загрузить", MENU)
        await (await fc.value).set_files(str(path))
        end = time.time() + wait
        while time.time() < end:
            await asyncio.sleep(1.5)
            if await self.p.evaluate("n => document.body.textContent.split(n).length", path.name) > before:
                await asyncio.sleep(3)
                await self.close_dialogs()
                return
        raise VidsError(f"Файл {path.name} не появился на шкале за {wait} с")

    async def seconds_left(self):
        for e in await self.els("button"):
            if m := re.search(r"осталось (\d+) секунд", e["al"]):
                return int(m[1])
        return None

    async def generate(self, prompt: str, seconds: int, aspect: str, wait=240) -> int:
        """ИИ-клип в выбранную сцену. Возвращает остаток секунд до генерации."""
        await self.click("Сгенерировать видеоклип")
        await self.close_dialogs()
        box = await self.find("Опишите видео", "[role=textbox]")
        if not box:
            raise VidsError("Нет поля описания клипа")
        await self.p.mouse.click(box["x"], box["y"])
        await self.p.keyboard.press("Control+a")
        await self.p.keyboard.insert_text(prompt)
        for _ in range(3):
            await self.click("Настройки генерации")
            if await self.find(ASPECTS[aspect][1], "[role=dialog] [role=radio]", 2, exact=True):
                break
        await self.click(ASPECTS[aspect][1], "[role=dialog] [role=radio]", exact=True)
        await self.click("1 вариант", "[role=dialog] [role=radio]", exact=True)
        s = self.p.locator("input[type=range][aria-label='Длина видео']").first
        await s.focus()
        await self.p.keyboard.press("Home")
        for _ in range(seconds - 3):
            await self.p.keyboard.press("ArrowRight")
        got, left = int(await s.evaluate("e => e.value")), await self.seconds_left()
        if got != seconds:
            raise VidsError(f"Длина клипа не выставилась: {got} вместо {seconds}. Генерацию не начинаю")
        if left is not None and left < seconds:
            raise VidsError(f"Осталось {left} с ИИ-видео в этом месяце, нужно {seconds}. Генерацию не начинаю")
        await self.p.keyboard.press("Escape")
        await asyncio.sleep(0.8)
        old = len([e for e in await self.els("video") if e["al"].startswith("Сгенерированное видео")])
        await self.click("Сгенерировать", "button", exact=True)
        end = time.time() + wait
        while time.time() < end:
            await asyncio.sleep(4)
            if len([e for e in await self.els("video") if e["al"].startswith("Сгенерированное видео")]) > old:
                await self.close_dialogs()
                await self.click("Вставить", "button", exact=True)
                await asyncio.sleep(5)
                await self.click("Закрыть боковую панель")
                return left
        raise VidsError(f"Клип не готов за {wait} с; секунды лимита могли уже списаться, не повторяйте вслепую")

    async def rename(self, title: str):
        e = await self.find("Переименовать", "input", 5)
        if e:
            await self.p.mouse.click(e["x"], e["y"])
            await self.p.keyboard.press("Control+a")
            await self.p.keyboard.insert_text(title)
            await self.p.keyboard.press("Enter")
            await asyncio.sleep(1)

    async def export(self, dest: Path, wait=300) -> dict:
        await self.close_dialogs()
        await self.click("Файл", MENU)
        e = await self.find("Скачать", MENU)
        if not e:
            raise VidsError("В меню «Файл» нет «Скачать»")
        await self.p.mouse.move(e["x"], e["y"])
        await asyncio.sleep(1)
        async with self.p.expect_download(timeout=wait * 1000) as d:
            await self.click("Видео (MP4)", MENU)
        dest.parent.mkdir(parents=True, exist_ok=True)
        await (await d.value).save_as(str(dest))
        info = probe(dest)
        if not info["duration"]:
            raise VidsError(f"Скачан не ролик: {dest}")
        return info


async def session(action):
    """Очередь «flow» → Chrome Flow Studio с нужным профилем → своя вкладка → action(Vids)."""
    import flow_bridge as fb
    cfg.add_bridge_paths(cfg.HUB_DIR)
    from hub import AsyncResourceLock
    from playwright.async_api import async_playwright
    if ACCOUNT.lower() in [e.lower() for e in fb._resolve_flow_account_plan().get("disabled_emails") or []]:
        raise VidsError(f"{ACCOUNT} отключён в правилах моста")
    prof = next((p for p in fb._read_flow_local_profiles() if (p.get("email") or "").lower() == ACCOUNT.lower()), None)
    if not prof:
        raise VidsError(f"В Chrome Flow Studio нет профиля {ACCOUNT}")
    b = fb.GoogleFlowBridge()
    async with AsyncResourceLock("flow", who="vids"):
        async with async_playwright() as pw:
            browser = await b.connect_browser(pw, profile_dir=prof["profile_dir"])
            if (fb._active_flow_profile_dir() or "").lower() != prof["profile_dir"].lower():
                raise VidsError(f"Открыт другой профиль Chrome, нужен {ACCOUNT}")
            page = await browser.contexts[0].new_page()
            await page.add_init_script(MUTE)
            cdp = await b._enable_background_emulation(page)
            try:
                await page.set_viewport_size({"width": 1600, "height": 950})
                await b._ensure_flow_visible(page)
                return await action(Vids(page))
            except Exception:
                shot = Path(tempfile.gettempdir()) / "vids_error.png"
                try:
                    await page.screenshot(path=str(shot))
                    print(f"снимок экрана: {shot}", file=sys.stderr)
                except Exception:
                    pass
                raise
            finally:
                if cdp:
                    await cdp.detach()
                await page.close()


async def new_project(v: Vids, aspect: str) -> str:
    ctx = v.p.context
    await v.p.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
    before = set(ctx.pages)
    await v.click("Пустое видео", "button", 20)
    url = None
    for _ in range(40):
        await asyncio.sleep(0.5)
        for q in ctx.pages:
            if (q not in before or q is v.p) and (m := PROJECT.match(q.url)):
                url = m[0]
                if q is not v.p:
                    await q.close()
        if url:
            break
    if not url:
        raise VidsError("Новый проект не открылся")
    await v.p.goto(url, wait_until="domcontentloaded", timeout=45000)
    await v.ready()
    await v.click(ASPECTS[aspect][0], "button", 6)
    await v.close_dialogs()
    return url


async def make(plan: dict, out: Path) -> dict:
    if errs := check_plan(plan):
        raise VidsError("План:\n  " + "\n  ".join(errs))
    aspect = plan.get("aspect", "9:16")

    async def act(v):
        url = await new_project(v, aspect)
        log("проект:", url)
        made = 0
        try:
            await v.rename(plan.get("title") or out.stem)
            left = None
            with tempfile.TemporaryDirectory() as tmp:
                for i, s in enumerate(plan["scenes"], 1):
                    if i > 1:
                        await v.click("Новая сцена", "[role=button]")
                        for _ in range(20):
                            if len(await v.scenes()) == i:
                                break
                            await asyncio.sleep(0.5)
                        else:
                            raise VidsError(f"Сцена {i} не добавилась")
                    if s.get("media"):
                        await v.upload(Path(s["media"]))
                    else:
                        sec = int(s["gen"].get("seconds", 5))
                        before = await v.generate(s["gen"]["prompt"].strip(), sec, aspect)
                        left = before - sec if before is not None else None
                        made += 1
                    await v.fit_scene(i, scene_seconds(s))
                    if s.get("title"):
                        png = title_png(s["title"], ASPECTS[aspect][2], s.get("title_y", 0.2), Path(tmp) / f"title_{i}.png")
                        await v.upload(png)
                    if s.get("audio"):
                        await v.seek_scene(i, sum(scene_seconds(q) for q in plan["scenes"][:i - 1]))
                        await v.upload(Path(s["audio"]))
                    log(f"сцена {i} из {len(plan['scenes'])} готова, всего {await v.total():.1f} с")
                info = await v.export(out)
        except Exception as e:
            spent = f" ИИ-клипов уже сделано: {made}, они в проекте; весь план заново не запускайте." if made else ""
            raise VidsError(f"{e}. Проект: {url}.{spent}") from e
        want = sum(scene_seconds(s) for s in plan["scenes"])
        if abs(info["duration"] - want) > 0.15 * len(plan["scenes"]) + 0.2:
            raise VidsError(f"Ролик {info['duration']} с вместо {want:.1f}: проверь сцены в проекте {url}, файл {out}")
        return {"file": str(out), "project": url, **info, "ai_seconds_left": left}
    return await session(act)


async def export_project(url: str, out: Path) -> dict:
    m = PROJECT.match(url)
    if not m:
        raise VidsError("Нужна ссылка вида https://docs.google.com/videos/d/…")
    if not shutil.which("ffprobe"):
        raise VidsError(NO_FFMPEG)

    async def act(v):
        await v.p.goto(m[0], wait_until="domcontentloaded", timeout=45000)
        await v.ready()
        return {"file": str(out), "project": m[0], **await v.export(out)}
    return await session(act)


async def check() -> dict:
    async def act(v):
        await v.p.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
        ok = bool(await v.find("Пустое видео", "button", 20))
        return {"account": ACCOUNT, "ready": ok, "url": v.p.url.split("?")[0]}
    return await session(act)


def mp4_path(save_as: str) -> Path:
    p = Path(save_as)
    if not p.is_absolute() or p.suffix.lower() != ".mp4":
        raise ValueError("save_as: нужен полный путь к файлу .mp4")
    return p


async def tool(job) -> str:
    """Ответ для MCP: итог или понятная ошибка строкой."""
    try:
        return json.dumps(await job, ensure_ascii=False, indent=1)
    except Exception as e:
        return f"Ошибка Vids: {e}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Мост к Google Vids")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    for name, arg in (("make", "plan"), ("export", "url")):
        s = sub.add_parser(name)
        s.add_argument(arg)
        s.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    try:
        if a.cmd == "check":
            r = asyncio.run(check())
        elif a.cmd == "export":
            r = asyncio.run(export_project(a.url, a.out.resolve()))
        else:
            r = asyncio.run(make(json.loads(Path(a.plan).read_text(encoding="utf-8")), a.out.resolve()))
    except VidsError as e:
        print(f"Vids: {e}", file=sys.stderr)
        return 1
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
