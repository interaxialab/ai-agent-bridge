"""Межпроцессные замки: одна задача за раз на агента или окно браузера."""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import contextmanager

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402


@contextmanager
def resource_lock(name: str, wait_seconds: int = 1800, who: str = ""):
    """Межпроцессный замок: одна задача за раз на агента/окно. Снимается и при падении процесса."""
    import msvcrt
    os.makedirs(_paths.LOCK_DIR, exist_ok=True)
    path = os.path.join(_paths.LOCK_DIR, name + ".lock")
    fh = open(path, "a+")
    start = time.time()
    while True:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if time.time() - start > wait_seconds:
                fh.close()
                raise _base.HubError(f"«{name}» занят другой задачей больше {wait_seconds // 60} мин. Попробуйте позже.")
            time.sleep(2)
    try:
        info = os.path.join(_paths.LOCK_DIR, name + ".owner")
        with open(info, "w", encoding="utf-8") as f:
            f.write(json.dumps({"pid": os.getpid(), "who": who, "since": time.time()}, ensure_ascii=False))
        yield
    finally:
        try:
            os.remove(info)
        except OSError:
            pass
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            fh.close()


class AsyncResourceLock:
    """Тот же замок для async-кода (окна Gemini и Flow): ждёт очередь в отдельном потоке."""

    def __init__(self, name: str, wait_seconds: int = 1800, who: str = ""):
        self._cm = resource_lock(name, wait_seconds, who)

    async def __aenter__(self):
        await asyncio.to_thread(self._cm.__enter__)
        return self

    async def __aexit__(self, *exc):
        self._cm.__exit__(*exc)
        return False
