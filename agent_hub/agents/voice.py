"""Озвучка текста → MP3. Только исполняет задачи. Свой инструмент — VOICE_TOOL в bridge_local.json, иначе gemini_bridge/voice_tool.py."""

from __future__ import annotations

import tempfile
from pathlib import Path

from . import Agent, Call
from . import _media

MAX_CHARS = 3000


def _work(c: Call) -> str:
    t = _media.task(c.prompt, "text")
    text = str(t.get("text", "")).strip()
    if not text or len(text) > MAX_CHARS:
        _media.fail(f"Нужен текст для озвучки, до {MAX_CHARS} знаков (сейчас {len(text)}). Озвучивается всё, что в prompt.")
    out = _media.target(c.save_as, ".mp3", "voice")
    tool, preset = _media.tool("VOICE_TOOL", "voice_tool.py"), t.get("preset")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "text.txt"
        src.write_text(text, encoding="utf-8")
        _media.script([tool, "--file", src, "--out", out, *(["--preset", str(preset)] if preset else [])], max(c.timeout, 240), cwd=tool.parent)
    return str(out)


AGENT = Agent(name="voice", kind="web", call=_media.runner("voice", _work), order=56,
              title="Voice", app_kind="исполнитель · озвучка", color="#14b8a6",
              description="Озвучка текста → MP3. prompt — только сам текст, без пояснений: прочитается всё; "
                          'или JSON {"text", "preset": gemini | elevenlabs}. Каждый вызов тратит лимит ключа.')
