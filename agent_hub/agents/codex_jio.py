"""Второй Codex: та же программа, но вход в другой аккаунт ChatGPT (папка .codex в профиле Jio). См. codex.py."""

from __future__ import annotations

from . import Agent
from . import codex as _codex
from .codex import cfg

AGENT = Agent(name="codex_jio", kind="direct", call=lambda c, m=None: _codex._ask("codex_jio", cfg.CODEX_JIO_HOME, c, m), order=14,
              not_ready=lambda: _codex.not_ready("codex_jio"), label=lambda c: _codex.served_label("codex_jio", c),
              aliases=("codex2", "gpt_jio"), title="GPT Codex (Jio)", app_kind="агент", color="#0d8a6a",
              description="GPT Codex (OpenAI): код, отладка, ревью, второе независимое мнение. Пишите ему в первую очередь. Пишет только в cwd, "
                          "интернета у его команд нет. session — номер из конца прошлого ответа, чтобы продолжить.")
