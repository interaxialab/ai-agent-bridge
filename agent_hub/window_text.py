"""window_text — текст с картинки окна средством, встроенным в Windows (ocr_image.ps1), без интернета и установки.

Нужен программам, которые не показывают свои кнопки и надписи в дереве элементов.
Русский движок путает латиницу, английский — кириллицу, поэтому слова берутся из обоих (merge).
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = Path(__file__).with_name("ocr_image.ps1")
MAX_SIDE = 10000   # предел Windows.Media.Ocr
_CYR = re.compile(r"[а-яё]", re.I)
_LAT = re.compile(r"[a-z]", re.I)


def _without_background(image):
    """Тёмный текст на белом, каким бы ни был фон: иначе Windows пропускает светлые надписи на цветных кнопках."""
    from PIL import Image, ImageChops, ImageFilter, ImageOps

    gray = ImageOps.grayscale(image)
    half = gray.resize((max(1, gray.width // 2), max(1, gray.height // 2)))
    back = half.filter(ImageFilter.MedianFilter(9)).resize(gray.size, Image.Resampling.BILINEAR)
    return ImageChops.difference(gray, back).point(lambda v: 255 - min(255, v * 3))


def read(image) -> list:
    """Несколько проходов, каждый — (строки, чисто английское чтение): одним проходом Windows пропускает часть надписей."""
    plain, flat = image.convert("RGB"), _without_background(image)
    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(recognize, im, zoom) for im, zoom in ((plain, 3.0), (flat, 2.0), (flat, 3.0))]
        return [j.result() for j in jobs]


def _unite(passes: list) -> list:
    """Надписи первого прохода и те из остальных, которых на этом месте ещё не было."""
    out: list = []
    for boxes in passes:
        out += [b for b in boxes if all(_overlap(a, b) < 0.3 for a in out)]
    return out


def all_text(passes: list) -> list:
    return sorted(_unite([chunks(lines) for lines, _en in passes]), key=lambda b: (round(b["y"] / 10), b["x"]))


def locate(passes: list, query: str) -> list:
    found = [find(lines, query) for both in passes for lines in both]
    exact = [[b for b in boxes if not b.get("approx")] for boxes in found]
    return _unite(exact if any(exact) else found)


def recognize(image, zoom: float = 3.0, timeout: float = 40.0) -> tuple:
    """PIL-картинка → (строки, те же строки глазами английского движка); строка — список слов {t, x, y, w, h}."""
    scale = min(zoom, MAX_SIDE / max(image.size))   # мелкий текст интерфейса крупнее читается заметно лучше
    big = image.convert("RGB").resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), 1)
    fd, name = tempfile.mkstemp(suffix=".png", prefix="ocr_")
    os.close(fd)
    try:
        big.save(name)
        proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                               str(SCRIPT), "-Path", str(Path(name).resolve())], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode or not proc.stdout.strip():
            raise RuntimeError("Windows не распознала текст: " + proc.stderr.decode("utf-8", "replace").strip()[:300])
        data = json.loads(proc.stdout.decode("utf-8-sig"))
    finally:
        Path(name).unlink(missing_ok=True)
    results = data.get("results") or {}
    if not results:
        raise RuntimeError("В Windows нет языков распознавания текста: добавьте русский или английский язык в Параметрах")
    for lines in results.values():
        for line in lines:
            for w in line:
                for k in "xywh":
                    w[k] = w[k] / scale
    ru, en = results.get("ru") or [], results.get("en") or []
    return merge(ru, en), en


def _overlap(a: dict, b: dict) -> float:
    w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return w * h / max(1.0, min(a["w"] * a["h"], b["w"] * b["h"])) if w > 0 and h > 0 else 0.0


def merge(ru: list, en: list) -> list:
    """Строки русского движка; слова с латиницей, с цифрами или заглавными внутри («ГЧитЬег» — это Number) — из английского."""
    if not ru or not en:
        return ru or en
    pool = [w for line in en for w in line]
    out = []
    for line in ru:
        words = []
        for w in line:
            mixed = _CYR.search(w["t"]) and re.search(r"\d|[а-яё][А-ЯЁ]|[А-ЯЁ]{2}[а-яё]", w["t"])
            if _LAT.search(w["t"]) or mixed:
                best = max(pool, key=lambda p: _overlap(w, p), default=None)
                if best and _overlap(w, best) > 0.6 and _LAT.search(best["t"]):
                    w = best
            if w not in words:
                words.append(w)
        out.append(words)
    return out


def _box(words: list) -> dict:
    x, y = min(w["x"] for w in words), min(w["y"] for w in words)
    return {"text": " ".join(w["t"] for w in words), "x": x, "y": y,
            "w": max(w["x"] + w["w"] for w in words) - x, "h": max(w["y"] + w["h"] for w in words) - y}


def chunks(lines: list) -> list:
    """Надписи: строка, разрезанная по большим промежуткам (пункты меню в ряд — разные надписи)."""
    out = []
    for line in lines:
        part: list = []
        for w in line:
            if part and w["x"] - (part[-1]["x"] + part[-1]["w"]) > 1.2 * max(w["h"], part[-1]["h"]):
                out.append(_box(part))
                part = []
            part.append(w)
        if part:
            out.append(_box(part))
    return out


# Одинаковые на вид знаки движок путает («Row З» вместо «Row 3»), поэтому при поиске они равны.
_SAME = str.maketrans("ёеаорсхукмтвнзo", "eea0pcxykmtbh30")


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", "", text.lower().translate(_SAME))


def find(lines: list, query: str) -> list:
    """Места, где написано query: сначала точные (без учёта регистра, ё и знаков), если их нет — похожие (approx)."""
    want = _norm(query)
    if not want:
        return []
    exact, near = [], []
    digits = re.findall(r"\d+", query)
    for line in lines:
        i = 0
        while i < len(line):
            joined, hit = "", None
            for j in range(i, len(line)):
                joined += _norm(line[j]["t"])
                if want in joined:
                    hit = j
                    break
                if len(joined) > len(want) * 2 + 20:
                    break
            if hit is None:
                i += 1
                continue
            while i < hit and want in "".join(_norm(w["t"]) for w in line[i + 1:hit + 1]):
                i += 1
            exact.append(_box(line[i:hit + 1]))
            i = hit + 1
        n = len(query.split())
        for i in range(0, max(0, len(line) - n + 1)):
            near_text = " ".join(w["t"] for w in line[i:i + n])
            ratio = difflib.SequenceMatcher(None, want, _norm(near_text)).ratio()
            if ratio >= 0.75 and re.findall(r"\d+", near_text) == digits:  # «Урок 3» и «Урок 4» — не похожие, а разные
                near.append((ratio, _box(line[i:i + n])))
    if exact:
        return exact
    return [{**b, "approx": True} for _r, b in sorted(near, key=lambda p: -p[0])[:5]]
