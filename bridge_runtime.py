"""bridge_runtime — версия кода мостов, «процесс на старом коде», пульс службы.

Процесс считается работающим на старом коде, если он запущен раньше последней правки любого
.py мостов (корень, agent_hub, claude_bridge, gemini_bridge). Это то же правило, что у
`bridge.ps1 restart`: такие процессы нужно перезапустить, чтобы правка подействовала.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Optional

import bridge_config as cfg

CODE_DIRS = (cfg.BRIDGE_ROOT, cfg.HUB_DIR, cfg.CLAUDE_BRIDGE_DIR, cfg.GEMINI_BRIDGE_DIR)
HEARTBEAT_PATH = cfg.HUB_DIR / "state" / "pc_bridge_heartbeat.json"
HEARTBEAT_EVERY = 30  # с


def newest_code_file() -> tuple[float, str]:
    """(время последней правки, имя файла) среди .py мостов."""
    best = (0.0, "")
    for d in CODE_DIRS:
        try:
            for entry in os.scandir(d):
                if entry.is_file() and entry.name.endswith(".py"):
                    m = entry.stat().st_mtime
                    if m > best[0]:
                        best = (m, entry.name)
        except OSError:
            continue
    return best


def git_commit() -> str:
    """Короткий хэш HEAD репозитория мостов, «+» — есть незакоммиченные правки."""
    try:
        kw = dict(cwd=str(cfg.BRIDGE_ROOT), capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], **kw).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], **kw).stdout.strip()
        return (head or "?") + ("+" if dirty else "")
    except Exception as exc:  # noqa: BLE001
        return f"? ({type(exc).__name__})"


def is_stale(started_at: float, code_mtime: Optional[float] = None) -> bool:
    if code_mtime is None:
        code_mtime = newest_code_file()[0]
    return code_mtime > started_at + 1


def describe_process(started_at: float, name: str = "процесс") -> dict:
    """Сведения о себе для MCP-инструмента bridge_status: запущен когда и на каком коде."""
    mtime, fname = newest_code_file()
    stale = is_stale(started_at, mtime)
    return {
        "name": name,
        "pid": os.getpid(),
        "started_at": time.strftime("%d.%m %H:%M:%S", time.localtime(started_at)),
        "code_changed_at": time.strftime("%d.%m %H:%M:%S", time.localtime(mtime)) if mtime else "?",
        "code_changed_file": fname,
        "commit": git_commit(),
        "stale": stale,
        "advice": ("Работаю на старом коде: перезапустите мосты (bridge.ps1 restart) и переподключите этот "
                   "MCP-сервер." if stale else "Работаю на свежем коде."),
    }


# ---------------------------------------------------------------- пульс службы

def pid_alive(pid: int, started_at: Optional[float] = None) -> bool:
    """Жив ли процесс; при started_at — тот ли это процесс (после перезагрузки номер PID занимают другие)."""
    try:
        import psutil
        proc = psutil.Process(pid)
        return started_at is None or abs(proc.create_time() - started_at) < 5
    except Exception:  # noqa: BLE001
        return False


def read_heartbeat(path: Path = HEARTBEAT_PATH) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_heartbeat(data: dict, path: Path = HEARTBEAT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def previous_run_verdict(hb: Optional[dict], alive=None) -> Optional[str]:
    """Что случилось с прошлым запуском службы, судя по её пульсу (None — сказать нечего).

    Если прошлый процесс записал причину остановки — она; если он мёртв без записи — значит,
    его остановили снаружи (снятие задачи, выход из сеанса, сбой питания) или он упал так, что
    не успел записать.
    """
    alive = alive or pid_alive
    if not hb or not hb.get("pid"):
        return None
    when = time.strftime("%d.%m %H:%M:%S", time.localtime(hb.get("last_beat") or 0))
    started = time.strftime("%d.%m %H:%M:%S", time.localtime(hb.get("started_at") or 0))
    if hb.get("stopped"):
        return f"прошлый запуск (PID {hb['pid']}, старт {started}) остановлен: {hb['stopped']}"
    if alive(int(hb["pid"]), hb.get("started_at")):
        return None
    return (f"прошлый запуск (PID {hb['pid']}, старт {started}) пропал без записи о причине; "
            f"последний признак жизни — {when}. Процесс остановили снаружи (Диспетчер задач, "
            f"выход из сеанса, сбой питания) или он упал, не успев записать.")
