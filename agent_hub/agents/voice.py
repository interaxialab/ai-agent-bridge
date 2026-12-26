"""Озвучка русского текста голосом из ваших настроек → MP3. Только исполняет задачи."""

from __future__ import annotations

import tempfile
from pathlib import Path

from . import Agent, Call
from . import _media

MAX_CHARS = 3000


def _work(c: Call) -> str:
    t = _media.task(c.prompt, "text")
    text, preset = str(t.get("text", "")).strip(), str(t.get("preset", "cat"))
    if not text or len(text) > MAX_CHARS:
        _media.fail(f"Нужен текст для озвучки, до {MAX_CHARS} знаков (сейчас {len(text)}). Озвучивается всё, что в prompt.")
    out = _media.target(c.save_as, ".mp3", "voice")
    tool = _media.cfg.MEDIA_ROOT / "promo/templates/toolkit/voice.py"
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "text.txt"
        src.write_text(text, encoding="utf-8")
        _media.script([tool, "--file", src, "--out", out, "--preset", preset], max(c.timeout, 240), cwd=tool.parent)
    return str(out)


AGENT = Agent(name="voice", kind="web", call=_media.runner("voice", _work), order=56,
              title="Voice", app_kind="исполнитель · озвучка", color="#14b8a6",
              description="Озвучка по-русски голосом из ваших настроек (Google) → MP3. prompt — только сам текст, без пояснений: прочитается всё; "
                          'или JSON {"text", "preset": cat | george}. george (ElevenLabs) — запасной, у него мало лимита.')
