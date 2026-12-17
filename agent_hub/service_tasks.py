"""service_tasks — задачи службы pc_bridge_service (из Telegram и мини-приложения) переживают её перезапуск.

Каждая задача — файл state/service_tasks/<task_id>.json: запрос (агент, текст, параметры hub.ask),
состояние и номер процесса службы, которая её выполняет. Если служба пропала посреди задачи,
новая служба при старте запускает её заново (не больше MAX_ATTEMPTS раз) с пометкой для агента,
что прошлый запуск оборвался, — иначе отмечает ошибкой. Готовые задачи хранятся 7 дней.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable, Optional

TASKS_DIR = Path(__file__).resolve().parent / "state" / "service_tasks"
MAX_ATTEMPTS = 2
KEEP_DONE_SECONDS = 7 * 86400
RESUME_NOTE = ("[мост: прошлый запуск этой задачи оборвался — служба моста перезапускалась. Сначала проверьте, "
               "что из задачи уже сделано (файлы, коммиты), и не повторяйте сделанное.]\n\n")


def _path(task_id: str, base: Optional[Path] = None) -> Path:
    if not task_id or not all(c.isalnum() or c in "_-" for c in task_id):
        raise ValueError(f"плохой номер задачи: {task_id!r}")
    return (base or TASKS_DIR) / f"{task_id}.json"


def save(task_id: str, rec: dict, base: Optional[Path] = None) -> None:
    p = _path(task_id, base)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def load_all(base: Optional[Path] = None) -> dict:
    out = {}
    d = base or TASKS_DIR
    if not d.is_dir():
        return out
    for p in d.glob("*.json"):
        try:
            out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return out


def plan_restart(records: dict, alive: Callable[[int, float], bool], now: Optional[float] = None) -> dict:
    """Что делать с задачами после старта службы: {"resume": [...], "fail": [...], "drop": [...]}."""
    now = time.time() if now is None else now
    plan = {"resume": [], "fail": [], "drop": []}
    for tid, rec in records.items():
        st = rec.get("status")
        if st == "running":
            if alive(int(rec.get("service_pid") or 0), float(rec.get("service_started") or 0)):
                continue  # её ещё выполняет живая служба (вторая копия) — не трогаем
            if int(rec.get("attempts") or 1) < MAX_ATTEMPTS:
                plan["resume"].append(tid)
            else:
                plan["fail"].append(tid)
        elif st in ("done", "error") and now - float(rec.get("finished_at") or now) > KEEP_DONE_SECONDS:
            plan["drop"].append(tid)
    return plan


def remove(task_id: str, base: Optional[Path] = None) -> None:
    try:
        _path(task_id, base).unlink()
    except OSError:
        pass
