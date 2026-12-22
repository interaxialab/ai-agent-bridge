"""
jio_idle.py — закрывает простаивающий Antigravity Jio, чтобы не держать ~1 ГБ памяти.

Antigravity Jio (рабочий субагент моста) поднимается по требованию:
antigravity_client.ensure_jio_running() запускает его сам, когда приходит задача.
Поэтому долго простаивающее окно можно закрыть, а при следующей задаче оно откроется снова.

Окно закрывается мягко (WM_CLOSE, как кнопкой «Закрыть»), процессы не убиваются.
Не закрываем, если хоть что-то говорит о работе:
  - есть диалог Jio не в статусе IDLE или с not_fully_idle;
  - любой диалог Jio менялся меньше IDLE_HOURS назад (в том числе ручная работа в окне);
  - хаб сейчас выполняет задачу для antigravity (agent_hub/active/antigravity__*.json);
  - окно запущено меньше IDLE_HOURS назад.
"""

import ctypes
import ctypes.wintypes as wintypes
import glob
import json
import os
import sys
import shutil
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime
from typing import Iterable, Optional

IDLE_HOURS = float(os.environ.get("JIO_IDLE_HOURS", "3"))
import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
JIO_DB = str(cfg.JIO_CONVERSATIONS_DB)
JIO_EXE_MARK = cfg.JIO_MARK
HUB_ACTIVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "active")


def _parse_ts(value: str) -> Optional[float]:
    """'2026-12-02 18:17:24.9390929+00:00' -> unix time (дробь секунд режется до микросекунд)."""
    if not value:
        return None
    s = value.strip().replace("T", " ")
    try:
        head, tz = s[:-6], s[-6:]
        if "." in head:
            base, frac = head.split(".", 1)
            head = f"{base}.{frac[:6]}"
        else:
            head = head + ".000000"
        return datetime.strptime(head + tz, "%Y-%m-%d %H:%M:%S.%f%z").timestamp()
    except ValueError:
        return None


def should_close(now: float, process_started: Optional[float], last_activity: Optional[float],
                 busy: bool, idle_hours: float = IDLE_HOURS) -> bool:
    """Чистое правило: закрывать ли окно Jio."""
    limit = idle_hours * 3600
    if busy or process_started is None:
        return False
    if now - process_started < limit:
        return False
    if last_activity is not None and now - last_activity < limit:
        return False
    return True


def read_jio_conversations(db_path: str = JIO_DB) -> tuple[Optional[float], bool]:
    """(время последнего изменения любого диалога, есть ли незавершённый диалог). Читает копию базы."""
    if not os.path.isfile(db_path):
        return None, False
    tmp = tempfile.mkdtemp(prefix="jio_idle_")
    try:
        copy = os.path.join(tmp, "c.db")
        shutil.copy2(db_path, copy)
        for suffix in ("-wal", "-shm"):
            if os.path.isfile(db_path + suffix):
                shutil.copy2(db_path + suffix, copy + suffix)
        db = sqlite3.connect(copy)
        try:
            last, busy = None, False
            for modified, status, not_idle, killed in db.execute(
                "select last_modified_time, status, not_fully_idle, killed from conversation_summaries"
            ):
                ts = _parse_ts(modified or "")
                if ts is not None and (last is None or ts > last):
                    last = ts
                if not killed and (not_idle or (status and status != "CASCADE_RUN_STATUS_IDLE")):
                    busy = True
            return last, busy
        finally:
            db.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def hub_task_running(active_dir: str = HUB_ACTIVE_DIR, now: Optional[float] = None) -> bool:
    now = now or time.time()
    for path in glob.glob(os.path.join(active_dir, "antigravity__*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                if now - float(json.load(f).get("since", 0)) < 7200:
                    return True
        except Exception:  # noqa: BLE001
            return True  # непонятная запись — лучше не закрывать
    return False


def jio_processes() -> list[tuple[int, float]]:
    """[(pid, время запуска)] процессов Antigravity Jio без --type= (главные процессы окна)."""
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='Antigravity.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{JIO_EXE_MARK}*' }} | "
        "ForEach-Object { \"$($_.ProcessId) $($_.CreationDate.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss'))\" }"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    rows = []
    for line in out.split("\n"):
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            try:
                started = datetime.strptime(parts[1] + "+0000", "%Y-%m-%dT%H:%M:%S%z").timestamp()
            except ValueError:
                continue
            rows.append((int(parts[0]), started))
    return rows


def close_windows(pids: Iterable[int]) -> int:
    """Посылает WM_CLOSE видимым окнам этих процессов. Возвращает число окон."""
    user32 = ctypes.windll.user32
    pidset = set(pids)
    hwnds = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pidset and user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            hwnds.append(hwnd)
        return True

    user32.EnumWindows(_cb, 0)
    WM_CLOSE = 0x0010
    for hwnd in hwnds:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return len(hwnds)


def check_once(logger=None, now: Optional[float] = None) -> str:
    """Один проход сторожа. Возвращает, что сделано (для журнала и тестов)."""
    if cfg.ANTIGRAVITY_SHARED:
        return "окно человека не закрываем"
    now = now or time.time()
    procs = jio_processes()
    if not procs:
        return "jio не запущен"
    started = min(t for _, t in procs)
    last, busy_conv = read_jio_conversations()
    busy = busy_conv or hub_task_running(now=now)
    if not should_close(now, started, last, busy):
        return "jio занят или недавно работал"
    n = close_windows(pid for pid, _ in procs)
    msg = f"Antigravity Jio простаивает больше {IDLE_HOURS:g} ч — закрыто окон: {n} (откроется сам при задаче)"
    if logger:
        logger.info(msg)
    return msg


def free_for_screen(wait_s: float = 12.0) -> bool:
    """Перед запуском Jio ярлыком: вторая копия не стартует, пока первая работает на скрытом столе.
    Закрывает скрытую, чтобы новая открылась на экране. False — Jio занят задачей, запускать не нужно."""
    import hidden_desktop as hd
    import win32api
    import win32con
    import win32service

    here = win32service.GetUserObjectInformation(win32service.GetThreadDesktop(win32api.GetCurrentThreadId()),
                                                 win32con.UOI_NAME)
    if cfg.ANTIGRAVITY_SHARED or here == hd.NAME or not hd.exists():
        return True  # нас запустил сам мост на скрытом столе — так и задумано
    pids = {pid for pid, _ in jio_processes()}
    hidden = [w for w in hd.windows(hd.NAME) if w["pid"] in pids]
    if not hidden:
        return True
    last, busy = read_jio_conversations()
    if hub_task_running() or (busy and last and time.time() - last < 180):
        ctypes.windll.user32.MessageBoxW(
            0, "Antigravity Jio сейчас выполняет задачу агентов на скрытом столе.\n\nПосмотреть на него — ярлык "
               "«Окна_агентов». Открыть здесь — запустите этот ярлык ещё раз, когда задача закончится.",
            "Antigravity Jio занят", 0x40 | 0x10000)
        return False
    for w in hidden:
        hd.run_on(hd.NAME, lambda h=w["hwnd"]: ctypes.windll.user32.PostMessageW(h, 0x10, 0, 0))
    deadline = time.time() + wait_s
    while time.time() < deadline and any(p in pids for p, _ in jio_processes()):
        time.sleep(1)
    for pid, _ in jio_processes():
        if pid in pids:  # осталась в фоне без окна
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return True


if __name__ == "__main__" and "to-screen" in sys.argv:
    raise SystemExit(0 if free_for_screen() else 1)
