"""Gemini 4 Neon в браузере (то же окно, что Argon). Только исполняет задачи."""
from . import Agent, Call
from . import argon as _a_argon


async def _call(c: Call) -> str:
    return await _a_argon._ask_argon(c.prompt, c.timeout, c.save_as, c.save_dir, new_chat=c.new_chat)


AGENT = Agent(name="neon", kind="web", call=_call, in_app=False, order=41,
              title="Neon", app_kind="исполнитель · Gemini", color="#a855f7",
              description="Gemini 4 Neon (Deeper analysis): глубокий анализ, сложная логика, исследования.")
