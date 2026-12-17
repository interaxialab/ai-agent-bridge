"""Hermes Agent (hermes -z). Задачи по очереди, модель — из rules.json → models."""

from __future__ import annotations

import json
import os
import uuid
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402
from hubcore import chain as _chain  # noqa: E402
from hubcore import procs as _procs  # noqa: E402
from hubcore import routing as _routing  # noqa: E402
from . import Agent, Call  # noqa: E402


def _ask_hermes_local(prompt: str, depth: int, timeout: int, cwd: Optional[str], session: Optional[str],
                      model_cfg: Optional[dict] = None, hub_chain: Optional[str] = None,
                      hub_task: Optional[str] = None, hub_parent: Optional[str] = None) -> str:
    extra_chain = _chain._env_chain({"HUB_CHAIN": hub_chain}) if hub_chain else None
    extra_task = (hub_task, hub_parent or "") if hub_task else None
    env = _chain._child_env("hermes", depth, cwd, extra_chain=extra_chain, extra_task=extra_task)
    wd = _procs._workdir("hermes", cwd)
    m = model_cfg if model_cfg is not None else (_routing.load_rules().get("models", {}).get("hermes") or {})
    model_args = (["--provider", m["provider"]] if m.get("provider") else []) + (["-m", m["model"]] if m.get("model") else [])
    if session:
        pf = os.path.join(_paths.MSG_DIR, f"hermes_prompt_{uuid.uuid4().hex[:8]}.txt")
        os.makedirs(_paths.MSG_DIR, exist_ok=True)
        with open(pf, "w", encoding="utf-8") as f:
            f.write(prompt)
        cmd = [_paths.HERMES_EXE, "chat", "--query-file", pf, "--oneshot", "-Q", "--resume", session, "--in", wd] + model_args
    else:
        pf = None
        cmd = [_paths.HERMES_EXE, "--in", wd] + model_args + ["-z", prompt]
    try:
        res = _procs._run(cmd, env=env, cwd=wd, timeout=timeout)
    finally:
        if pf:
            try:
                os.remove(pf)
            except OSError:
                pass
    out = (res.stdout or "").strip()
    if res.returncode != 0 or not out:
        raise _base.HubError("Hermes не ответил. " + _procs._tail_error(res.stderr + "\n" + res.stdout))
    return out


def _ask_hermes(prompt: str, depth: int, timeout: int, cwd: Optional[str], session: Optional[str],
                model_cfg: Optional[dict] = None) -> str:
    if os.environ.get("HUB_PC_BRIDGE_SERVER") != "1" and (os.environ.get("USERNAME") or "").strip().lower() == "jio":
        # Под Jio встроенный python в C:\Users\Owner\AppData\Local\hermes\tools может быть закрыт по ACL;
        # делегируем локальный запуск службе pc_bridge_service (под владельцем) без повторного захвата resource_lock.
        import urllib.error
        import urllib.request
        chain_str = ">".join(list(_chain._HUB_CHAIN_CTX.get() or _chain._env_chain()))
        payload = json.dumps({
            "prompt": prompt,
            "depth": depth,
            "timeout": timeout,
            "cwd": cwd,
            "session": session,
            "model_cfg": model_cfg,
            "hub_chain": chain_str,
            "hub_task": (_chain._HUB_TASK_CTX.get() or (None, None))[0],
            "hub_parent": (_chain._HUB_TASK_CTX.get() or (None, None))[1],
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{_paths.cfg.PC_BRIDGE_URL}/api/hermes",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=max(30, int(timeout) + 15)) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if data.get("ok") and data.get("answer"):
                return str(data["answer"])
            raise _base.HubError(data.get("error") or "Hermes через pc_bridge_service не ответил.")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(body)
                msg = data.get("error") or body
            except Exception:
                msg = body
            if exc.code != 404:
                raise _base.HubError(f"Hermes ({exc.code}): {msg}")
        except _base.HubError:
            raise
        except Exception:
            pass
    return _ask_hermes_local(prompt, depth, timeout, cwd, session, model_cfg)


def _call(c: Call, model_cfg=None) -> str:
    return _ask_hermes(c.prompt, c.depth, c.timeout, c.cwd, c.session, model_cfg)


AGENT = Agent(name="hermes", kind="local", call=_call, no_delegate_outside=True, order=30,
              title="Hermes", app_kind="агент · Telegram", color="#f59e0b",
              description="Hermes Agent (Gemini/DeepSeek, Telegram-бот, cron, kanban): быстрые ответы, планирование, рутина.")
