"""Основной (личный) Antigravity владельца. Входящие через мост закрыты."""
from . import Agent, Call


def _call(c: Call, model_cfg=None) -> str:
    from hubcore import base as _base
    raise _base.HubError("Писать в основной Antigravity через мост нельзя.")


AGENT = Agent(name="antigravity_main", kind="direct", call=_call, inbound=False, in_app=False, order=2,
              aliases=("antigravity-main", "antigravity_owner"),
              description="Основной Antigravity (личный ассистент владельца, как Claude Code): входящие запросы через мост запрещены.")
