"""Google Vids: ролик из клипов, надписей, звука и ИИ-клипов → MP4. Только исполняет задачи."""

from __future__ import annotations

import json
import re
import sys

from . import Agent, Call
from . import _media


async def _work(c: Call) -> str:
    sys.path.insert(0, str(_media.cfg.GEMINI_BRIDGE_DIR))
    import vids_bridge as vb
    plan = _media.task(c.prompt, "text")
    out = _media.target(c.save_as, ".mp4", "vids")
    if c.sender not in _media._base.HUMAN_SENDERS:
        plan.pop("gen_max", None)          # больше трёх ИИ-клипов за раз — только по слову владельца
    if plan.get("scenes"):
        job = vb.make(plan, out)
    elif m := re.search(vb.PROJECT, str(plan.get("export") or plan.get("text") or "")):
        job = vb.export_project(m[0], out)
    else:
        _media.fail('Нужен план JSON {"title": "…", "aspect": "9:16", "scenes": [{"media": "C:/…/клип.mp4", "title": "Надпись", '
                    '"audio": "C:/…/голос.mp3", "seconds": 4}, {"gen": {"prompt": "что в кадре, по-английски", "seconds": 5}}]} '
                    'или ссылка на готовый проект Vids.')
    try:
        return json.dumps(await job, ensure_ascii=False, indent=1)
    except vb.VidsError as e:
        _media.fail(f"Vids: {e}")


AGENT = Agent(name="vids", kind="web", call=_media.runner("vids", _work), order=52,
              title="Vids", app_kind="исполнитель · монтаж", color="#4f46e5",
              description="Google Vids: собрать MP4 1080p из клипов, картинок, надписей и звука. prompt — план JSON (scenes: media или gen, "
                          "title, audio, seconds) либо ссылка на проект Vids для выгрузки. gen тратит 500 с ИИ-видео в месяц: только когда нужен.")
