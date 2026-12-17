"""Claude Code на этом ПК. Пишет ему только человек (владелец) — входящих от агентов нет."""

from __future__ import annotations

from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import chain as _chain  # noqa: E402
from . import Agent, Call  # noqa: E402


def _ask_claude(prompt: str, depth: int, timeout: int, cwd: Optional[str], session: Optional[str],
                effort: Optional[str] = None, model: Optional[str] = None, **kw) -> str:
    import claude_client
    # Глубина и цепочка — дочернему Claude Code: его MCP (team_bridge) зовёт ask(depth=1),
    # а ask() не даст опустить шаг ниже HUB_DEPTH + 1 и вернуть задачу агенту из цепочки.
    child = _chain._child_env("claude", depth, cwd)
    kw.setdefault("extra_env", {k: child[k] for k in ("HUB_SENDER", "HUB_DEPTH", "HUB_CHAIN", "HUB_TASK", "HUB_PARENT")
                                if k in child})
    return claude_client.ask_claude(prompt, timeout=timeout, session_id=session, cwd=cwd,
                                   new_chat=not bool(session), effort=effort, model=model, **kw)


def _call(c: Call, model_cfg=None) -> str:
    return _ask_claude(c.prompt, c.depth, c.timeout, c.cwd, c.session, effort=c.effort, model=c.model, **c.extra)


AGENT = Agent(name="claude", kind="direct", call=_call, inbound=False, in_app=False, order=1,
              description="Claude Code (ПК • Исполнитель): правка кода, тесты, коммиты, PR.")
