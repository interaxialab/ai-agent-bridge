"""Google Flow Music: фоновый трек без слов под длину ролика → WAV. Только исполняет задачи.
Свой инструмент — FLOW_MUSIC_TOOL в bridge_local.json, иначе gemini_bridge/flow_music.py."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import Agent, Call
from . import _media


def _work(c: Call) -> str:
    t = _media.task(c.prompt, "prompt")
    out = _media.target(c.save_as, ".wav", "music")
    slug = re.sub(r"[^a-z0-9_-]+", "-", out.stem.lower()).strip("-_") or "music"
    tool = _media.tool("FLOW_MUSIC_TOOL", "flow_music.py")
    args = [tool, "make", "--slug", slug, "--duration", str(t.get("duration", 30)),
            *(["--style", str(t["style"])] if t.get("style") else []), "--", str(t.get("prompt", ""))]
    text = _media.script(args, c.timeout + _media.QUEUE_S, FLOW_MUSIC_OUT=str(_media.OUT))
    m = re.search(r"готово:\s*(.+\.wav)", text)
    if not m:
        _media.fail(f"Flow Music не вернул файл: {text[-400:]}")
    made = Path(m[1].strip())
    if c.save_as:
        shutil.copyfile(made, out)
        return f"{out}\nКарточка трека: {made.with_suffix('.card.md')}"
    return str(made)


AGENT = Agent(name="music", kind="web", call=_media.runner("music", _work), order=54,
              title="Music", app_kind="исполнитель · музыка", color="#f59e0b",
              description="Google Flow Music: фоновая музыка без слов → WAV ровно под длину. prompt — тема и настроение (лучше по-английски) или "
                          'JSON {"prompt", "duration": 5–300 с, "style": calm | playful | none}. Каждый вызов тратит кредиты.')
