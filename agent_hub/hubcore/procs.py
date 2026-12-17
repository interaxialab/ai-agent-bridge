"""Запуск дочерних процессов агентов: таймаут, убийство дерева процессов, рабочие папки."""

from __future__ import annotations

import os
import subprocess
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=10,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run(cmd: list, *, env: dict, cwd: str, timeout: int, stdin_text: Optional[str] = None) -> subprocess.CompletedProcess:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass
        raise _base.HubError(f"Агент не ответил за {timeout} с.")
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _tail_error(text: str, n: int = 6) -> str:
    lines = [l for l in (text or "").splitlines() if l.strip()]
    keys = ("error", "ошибк", "limit", "quota", "402", "403", "429", "missing", "exhausted", "denied")
    hits = [l for l in lines if any(k in l.lower() for k in keys)]
    return "\n".join((hits or lines)[-n:])[:1500]


def _workdir(target: str, cwd: Optional[str]) -> str:
    d = cwd or os.path.join(_paths.WORK_DIR, target)
    os.makedirs(d, exist_ok=True)
    return d
