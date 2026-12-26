"""Google Flow Music: фоновый трек без слов под длину ролика → WAV. Только исполняет задачи."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from . import Agent, Call
from . import _media


def _tool() -> Path:
    """Мост музыки лежит в репозитории роликов; те же места, что у сборщика (templates/toolkit/generate.py)."""
    desk = _media.cfg.DESKTOP
    for d in (os.environ.get("FLOW_MUSIC_DIR"), desk / "agent_media_github/tools/flow_music", desk / "agent_media_flow_music/tools/flow_music"):
        if d and (Path(d) / "flow_music.py").is_file():
            return Path(d) / "flow_music.py"
    _media.fail("Нет моста Flow Music (agent_media_github/tools/flow_music)")


def _work(c: Call) -> str:
    t = _media.task(c.prompt, "prompt")
    out = _media.target(c.save_as, ".wav", "music")
    slug = re.sub(r"[^a-z0-9_-]+", "-", out.stem.lower()).strip("-_") or "music"
    args = [_tool(), "make", "--slug", slug, "--duration", str(t.get("duration", 30)), "--style", str(t.get("style", "academy_calm")),
            "--", str(t.get("prompt", ""))]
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
                          'JSON {"prompt", "duration": 5–300 с, "style": academy_calm | newton_series | none}. Каждый вызов тратит кредиты.')
