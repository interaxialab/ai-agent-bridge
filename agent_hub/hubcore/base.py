"""Общие имена ядра: отправители-люди, адреса, HubError, приведение имени агента."""

from __future__ import annotations

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import registry as _registry  # noqa: E402


CLAUDE = "claude"
ANTIGRAVITY_MAIN = "antigravity_main"
USER = "owner"  # владелец через хаб: пишет всем, как Claude Code
HUMAN_SENDERS = (CLAUDE, USER, "telegram_miniapp", "telegram", "miniapp", "webapp", "bot")


def _canon(name: str) -> str:
    s = (name or "").strip().lower()
    return _registry.TARGET_ALIASES.get(s, s)


class HubError(RuntimeError):
    pass


ANTIGRAVITY_MODEL = "gemini-4-neon-high"  # основная модель Jio; запасная Hydrogen XHigh выбирает antigravity_client
