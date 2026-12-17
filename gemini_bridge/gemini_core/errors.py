"""Ошибки моста к веб-Gemini: сброс модели, недоступный аккаунт или модель, окно Chrome без видимых окон."""

from __future__ import annotations

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path


class ArgonDowngradedError(RuntimeError):
    """Gemini отклонил Argon, сбросил чат на Flash или сообщил о перегрузке серверов."""


class ArgonAccountUnavailableError(ArgonDowngradedError):
    """Аккаунт в /u/<index>/ не авторизован или недоступен."""


class ArgonModelUnavailableError(ArgonDowngradedError):
    """Ни одной нужной модели (Neon/Carbon/Argon; на аккаунте без подписки — Hydrogen в режиме «Задача»)
    нет на аккаунте: запрос не отправляется вслепую."""


class GeminiBridgeWindowError(RuntimeError):
    """Профиль Chrome моста работает в фоне без видимых окон: автоматизация не запускается."""
