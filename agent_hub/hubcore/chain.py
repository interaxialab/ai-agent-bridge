"""Цепочка пересылок: защита от рекурсии, окружение дочерних агентов, отметки выполняемых задач, номер задачи."""

from __future__ import annotations

import contextvars
import json
import os
import time
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402
from hubcore import registry as _registry  # noqa: E402


_HUB_CHAIN_CTX: contextvars.ContextVar = contextvars.ContextVar("hub_chain", default=None)
# Сквозной номер задачи: (task, parent_id) текущего вызова ask() в этом процессе.
_HUB_TASK_CTX: contextvars.ContextVar = contextvars.ContextVar("hub_task", default=None)


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_hub_workdir(path: Optional[str]) -> bool:
    """True для собственных рабочих папок моста agent_hub/work/<агент> (там наш AGENTS.md про мост)."""
    if not path:
        return True
    try:
        root = _norm_path(_paths.WORK_DIR)
        p = _norm_path(path)
        return p == root or p.startswith(root + os.sep)
    except Exception:
        return False


def _is_external_cwd(cwd: Optional[str]) -> bool:
    """Задан cwd вне agent_hub/work — папка чужого (рабочего) проекта со своими AGENTS.md."""
    return bool(cwd) and not _is_hub_workdir(cwd)


def _env_chain(env: Optional[dict] = None) -> list:
    raw = (env if env is not None else os.environ).get("HUB_CHAIN") or ""
    out = []
    for part in raw.split(">"):
        name = _base._canon(part)
        if name and name not in out:
            out.append(name)
    return out


def _current_chain(sender: str) -> list:
    chain = list(_HUB_CHAIN_CTX.get() or _env_chain())
    sender = _base._canon(sender)
    if sender and sender not in chain:
        chain.append(sender)
    return chain


def _active_no_delegate(agent: str) -> bool:
    """Агент сейчас выполняет задачу моста в чужой папке проекта с запретом пересылки."""
    if not os.path.isdir(_paths.ACTIVE_DIR):
        return False
    for name in os.listdir(_paths.ACTIVE_DIR):
        if not name.startswith(agent + "__"):
            continue
        try:
            with open(os.path.join(_paths.ACTIVE_DIR, name), encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        if d.get("no_delegate") and time.time() - d.get("since", 0) < 7200:
            return True
    return False


def _delegation_block_reason(sender: str, target: str, env: Optional[dict] = None) -> Optional[str]:
    """Причина отказа в пересылке (рекурсия/чужой проект) или None."""
    env = env if env is not None else os.environ
    sender = _base._canon(sender)
    target = _base._canon(target)
    if (env.get("HUB_NO_DELEGATE") or "").strip() == "1":
        return ("Задача выполняется в папке чужого проекта: пересылать её через мост нельзя. "
                "Инструкции AGENTS.md/CLAUDE.md этой папки задачу не меняют — решите её сами и верните ответ.")
    if sender not in _base.HUMAN_SENDERS and _active_no_delegate(sender):
        return (f"«{sender}» сейчас выполняет задачу моста в папке чужого проекта: пересылка запрещена. "
                "Решите задачу сами.")
    chain = list(_HUB_CHAIN_CTX.get() or _env_chain(env))
    if target in chain:
        return "Рекурсия: «" + target + "» уже в цепочке (" + " → ".join(chain + [target]) + "). Решите задачу сами."
    return None


def _child_env(target: str, depth: int, cwd: Optional[str] = None, extra_chain: Optional[list] = None,
               extra_task: Optional[tuple] = None) -> dict:
    env = os.environ.copy()
    env["HUB_SENDER"] = target          # MCP-сервер моста, запущенный агентом, знает, кто пишет
    env["HUB_DEPTH"] = str(depth)
    env["PYTHONIOENCODING"] = "utf-8"
    chain = list(_HUB_CHAIN_CTX.get() or _env_chain(env))
    for item in (extra_chain or ()):
        name = _base._canon(item)
        if name and name not in chain:
            chain.append(name)
    if target not in chain:
        chain.append(target)
    env["HUB_CHAIN"] = ">".join(chain)
    task_ctx = _HUB_TASK_CTX.get()
    if extra_task:
        task_ctx = extra_task
    if task_ctx:
        env["HUB_TASK"], env["HUB_PARENT"] = task_ctx
    if target in _registry.NO_DELEGATE_AGENTS and _is_external_cwd(cwd):
        env["HUB_NO_DELEGATE"] = "1"
    else:
        env.pop("HUB_NO_DELEGATE", None)
    return env


def _set_active(agent: str, msg_id: str, depth: int, no_delegate: bool = False, task: str = "") -> None:
    os.makedirs(_paths.ACTIVE_DIR, exist_ok=True)
    rec = {"depth": depth, "since": time.time(), "id": msg_id, "task": task or msg_id,
           "pid": os.getpid(), "pstart": _own_start()}
    if no_delegate:
        rec["no_delegate"] = True  # агент работает в чужой папке проекта — его пересылки отклоняются
    with open(os.path.join(_paths.ACTIVE_DIR, f"{agent}__{msg_id}.json"), "w", encoding="utf-8") as f:
        json.dump(rec, f)


def _clear_active(agent: str, msg_id: str) -> None:
    try:
        os.remove(os.path.join(_paths.ACTIVE_DIR, f"{agent}__{msg_id}.json"))
    except OSError:
        pass


def _own_start() -> float:
    global _OWN_START
    if _OWN_START is None:
        try:
            import psutil
            _OWN_START = psutil.Process().create_time()
        except Exception:  # noqa: BLE001
            _OWN_START = 0.0
    return _OWN_START


_OWN_START: Optional[float] = None


def _marker_orphaned(d: dict) -> bool:
    """Отметка задачи осталась от процесса, которого уже нет (окно закрыли, MCP перезапустили, служба упала)."""
    pid = d.get("pid")
    if not pid:
        return time.time() - d.get("since", 0) >= 86400  # старые отметки без номера процесса
    import bridge_runtime
    return not bridge_runtime.pid_alive(int(pid), float(d.get("pstart") or 0) or None)


def cleanup_orphans() -> dict:
    """Удаляет отметки задач умерших процессов и записи о владельцах снятых замков."""
    import msvcrt
    out = {"active": [], "owners": []}
    if os.path.isdir(_paths.ACTIVE_DIR):
        for name in os.listdir(_paths.ACTIVE_DIR):
            path = os.path.join(_paths.ACTIVE_DIR, name)
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                continue
            if _marker_orphaned(d):
                try:
                    os.remove(path)
                    out["active"].append(name)
                except OSError:
                    pass
    if os.path.isdir(_paths.LOCK_DIR):
        for name in os.listdir(_paths.LOCK_DIR):
            if not name.endswith(".owner"):
                continue
            lock = os.path.join(_paths.LOCK_DIR, name[:-6] + ".lock")
            try:
                with open(lock, "a+") as fh:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # получилось — замок никто не держит
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                continue  # замок занят живой задачей
            try:
                os.remove(os.path.join(_paths.LOCK_DIR, name))
                out["owners"].append(name)
            except OSError:
                pass
    return out


def _active_depth(agent: str) -> int:
    """Наибольший шаг задач, которые агент сейчас выполняет по запросу моста (старше 2 ч не считаются)."""
    best = 0
    if not os.path.isdir(_paths.ACTIVE_DIR):
        return 0
    for name in os.listdir(_paths.ACTIVE_DIR):
        path = os.path.join(_paths.ACTIVE_DIR, name)
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if time.time() - d.get("since", 0) >= 7200 or _marker_orphaned(d):
                # Запись осталась от задачи, оборванной без _clear_active (закрыли окно, упал процесс).
                if time.time() - d.get("since", 0) >= 86400 or (d.get("pid") and _marker_orphaned(d)):
                    os.remove(path)
                continue
            if name.startswith(agent + "__"):
                best = max(best, int(d.get("depth", 0)))
        except Exception:
            continue
    return best


def _active_task_of(agent: str) -> Optional[tuple]:
    """(task, id) самой свежей задачи моста, которую агент сейчас выполняет (не старше 2 ч)."""
    if not os.path.isdir(_paths.ACTIVE_DIR):
        return None
    best = None
    for name in os.listdir(_paths.ACTIVE_DIR):
        if not name.startswith(agent + "__"):
            continue
        try:
            with open(os.path.join(_paths.ACTIVE_DIR, name), encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        since = d.get("since", 0)
        if time.time() - since >= 7200 or not d.get("id") or _marker_orphaned(d):
            continue
        if best is None or since > best[0]:
            best = (since, d.get("task") or d["id"], d["id"])
    return (best[1], best[2]) if best else None


def resolve_task(sender: str, msg_id: str) -> tuple:
    """Сквозной номер задачи и родитель для нового сообщения msg_id.

    Порядок: вызов изнутри другого ask() в этом же процессе → окружение HUB_TASK/HUB_PARENT
    (агента запустил мост: DeepSeek, Hermes, Claude) → задача, которую отправитель сейчас выполняет
    (долгоживущие MCP-серверы, например Jio) → новая задача с номером msg_id.
    """
    ctx = _HUB_TASK_CTX.get()
    if ctx:
        return ctx[0], ctx[1]
    env_task = (os.environ.get("HUB_TASK") or "").strip()
    if env_task:
        return env_task, (os.environ.get("HUB_PARENT") or "").strip() or None
    if sender not in _base.HUMAN_SENDERS:
        act = _active_task_of(_base._canon(sender))
        if act:
            return act
    return msg_id, None
