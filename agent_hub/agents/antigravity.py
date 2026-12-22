"""Antigravity Jio — фоновый субагент рабочего Antigravity под аккаунтом Jio (роли — jio_roles.json)."""

from __future__ import annotations

import sys
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402
from hubcore import base as _base  # noqa: E402
from . import Agent, Call  # noqa: E402


def _jio_label(meta: Optional[dict]) -> str:
    """Подпись для журнала: модель этого вызова (не общая переменная — вызовы Jio идут параллельно)."""
    meta = meta or {}
    if meta.get("chat"):
        return f"antigravity/чат {meta['chat']}"
    return f"antigravity/{meta.get('model') or _base.ANTIGRAVITY_MODEL}"


def _ask_antigravity(prompt: str, depth: int, timeout: int, conversation_id: Optional[str], model: Optional[str] = None,
                     project_id: Optional[str] = None, new_chat: bool = True, meta: Optional[dict] = None) -> str:
    """meta (если передан) получает фактическую модель вызова: meta["model"] или meta["chat"]."""
    sys.path.insert(0, str(cfg.CLAUDE_BRIDGE_DIR))
    import antigravity_client
    if meta is not None:
        meta.clear()
    if conversation_id:
        import sessions_hub  # пишем в существующий чат и ждём ответа в его журнале
        if meta is not None:
            meta["chat"] = conversation_id
        return sessions_hub.antigravity_chat(conversation_id, prompt, timeout)
    text, used = antigravity_client.run_subagent_ex(prompt, model or _base.ANTIGRAVITY_MODEL, timeout, project_id=project_id)
    if meta is not None:
        meta["model"] = used
    return text


def _call(c: Call, model_cfg=None) -> str:
    model = c.model or (model_cfg or {}).get("model") or _base.ANTIGRAVITY_MODEL
    return _ask_antigravity(c.prompt, c.depth, c.timeout, c.conversation_id, model, c.project_id,
                                c.new_chat, meta=c.meta)


def _label(c: Call) -> str:
    return _jio_label(c.meta)


AGENT = Agent(name="antigravity", kind="direct", call=_call, label=_label, order=10,
              aliases=("antigravity_jio", "antigravity-jio"),
              title="Antigravity (Jio)", app_kind="агент · код", color="#10b981",
              description="Antigravity Jio (рабочий субагент под аккаунтом Jio с подпиской, основная модель — Gemini Helium XHigh, другие — параметром model с причиной): код и поиск по репозиторию, ревью PR, аудит безопасности, планы и промты исполнителям, проверка физики и математики, ресерч, тест интерфейса, ревью роликов, координация агентов (роли — role в ask_agent).")
