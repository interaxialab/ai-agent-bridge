"""Общее для медиаисполнителей vids, music и voice: разбор задачи, имя файла, запуск под владельцем.

Chrome Flow Studio и ключи есть только у владельца. Из-под другого пользователя (Jio) задача уходит в службу моста:
правила, цепочка и журнал те же.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402
from hubcore import base as _base  # noqa: E402
from hubcore import chain as _chain  # noqa: E402
from . import Call  # noqa: E402

OUT = cfg.MEDIA_ROOT / "videos"     # туда же кладёт видео Flow; папку читают все агенты
QUEUE_S = 1800                      # сколько ещё ждать очередь окна Flow


def fail(text: str):
    raise _base.HubError(text)


def task(prompt: str, key: str) -> dict:
    """Задача: JSON, путь к файлу .json или простой текст (он попадает в поле key)."""
    text = prompt.strip()
    if m := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S):
        text = m[1]
    if not text.startswith("{") and len(text) < 400 and "\n" not in text and text.lower().endswith(".json"):
        try:
            text = Path(text.strip('"')).read_text(encoding="utf-8-sig")
        except OSError as e:
            fail(f"Не прочитать файл задачи: {e}")
    if not text.startswith("{"):
        return {key: text}
    try:
        return json.loads(text)
    except ValueError as e:
        fail(f"Задача похожа на JSON, но не читается: {e}")


def target(save_as: str | None, ext: str, stem: str) -> Path:
    """Куда положить файл. Готовые файлы не перезаписываются: добавляется _v02, _v03…"""
    p = Path(save_as) if save_as else Path(f"{stem}_{time.strftime('%Y%m%d_%H%M%S')}{ext}")
    if not p.is_absolute():
        p = OUT / p.name
    p = p.with_suffix(ext)
    if p.parent == OUT:
        OUT.mkdir(parents=True, exist_ok=True)
    if not p.parent.is_dir():
        fail(f"Нет папки {p.parent}")
    first, n = p, 2
    while p.exists():
        p, n = first.with_name(f"{first.stem}_v{n:02d}{ext}"), n + 1
    return p


def tool(setting: str, bundled: str) -> Path:
    """Инструмент: свой из bridge_local.json (путь или список путей), иначе из gemini_bridge."""
    own = cfg.setting(setting, [])
    for p in [own] if isinstance(own, str) else own:
        if p and Path(p).is_file():
            return Path(p)
    return cfg.GEMINI_BRIDGE_DIR / bundled


def script(args: list, timeout: int, cwd: Path | None = None, **env) -> str:
    """Отдельный процесс: его вывод не попадает в канал MCP."""
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", *map(str, args)], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env={**os.environ, "BRIDGE_ROOT_DIR": str(cfg.BRIDGE_ROOT), "PYTHONIOENCODING": "utf-8", **env},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        fail(f"Не закончено за {timeout} с. Не отправляйте задачу повторно: сообщите владельцу.")
    if r.returncode:
        fail(((r.stdout or "")[-600:] + "\n" + (r.stderr or "")[-600:]).strip() or f"код {r.returncode}")
    return r.stdout


def own_pc_user() -> bool:
    return os.environ.get("HUB_PC_BRIDGE_SERVER") == "1" or Path.home() == cfg.OWNER_HOME


def _service(path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(cfg.PC_BRIDGE_URL + path, headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode("utf-8") if body is not None else None)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except ValueError:
            return {"error": f"служба моста ответила {e.code}"}
    except OSError as e:
        fail(f"Служба моста недоступна: {e}")


def _via_service(name: str, c: Call, chain: list) -> str:
    body = {"agent": name, "prompt": c.prompt, "sender": c.sender, "chain": chain, "depth": c.depth, "timeout": c.timeout,
            "notify_telegram": False}
    if c.save_as:
        body["save_as"] = c.save_as
    body.update({k: v for k, v in (("cwd", c.cwd), ("effort", c.effort), ("session", c.session), ("model", c.model),
                                 ("model_reason", c.extra.get("model_reason"))) if v})
    r = _service("/api/task", body)
    if not r.get("ok"):
        fail(r.get("error") or "служба моста не приняла задачу")
    end = time.time() + c.timeout + QUEUE_S
    while time.time() < end:
        t = _service("/api/task_status?id=" + r["task_id"])
        if t.get("status") == "done":
            return t.get("answer") or ""
        if t.get("status") == "error" or not t.get("ok"):
            fail(t.get("error") or "служба не знает такой задачи")
        time.sleep(3)
    fail(f"Задача {r['task_id']} ещё идёт в службе моста. Не отправляйте её повторно.")


def runner(name: str, work):
    """call для реестра: work(c) — обычная или async-функция, выполняется под владельцем."""
    async def call(c: Call) -> str:
        if not own_pc_user():
            return await asyncio.to_thread(_via_service, name, c, _chain._current_chain(c.sender))
        if asyncio.iscoroutinefunction(work):
            return await work(c)
        return await asyncio.to_thread(work, c)
    return call
