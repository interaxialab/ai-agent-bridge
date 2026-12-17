"""Роли Antigravity Jio (jio_roles.json): разбор и вводная перед задачей."""

from __future__ import annotations

import json
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402


def load_jio_roles() -> dict:
    """Роли рабочего Antigravity Jio: {ключ: {title, preamble}}."""
    try:
        with open(_paths.JIO_ROLES_PATH, encoding="utf-8") as f:
            roles = (json.load(f) or {}).get("roles") or {}
    except (OSError, ValueError):
        return {}
    return {str(k).strip().lower(): v for k, v in roles.items()
            if isinstance(v, dict) and str(v.get("preamble") or "").strip()}


def normalize_jio_role(role) -> Optional[str]:
    """Ключ роли: None/пустая строка — без роли; не строка — ошибка моста."""
    if role is None:
        return None
    if not isinstance(role, str):
        raise _base.HubError(f"Роль должна быть строкой, получено: {type(role).__name__}.")
    return role.strip().lower() or None


def apply_jio_role(prompt: str, role: Optional[str]) -> str:
    """Вводная роли перед задачей. Неизвестная роль — ошибка, а не тихий пропуск."""
    key = normalize_jio_role(role)
    if not key:
        return prompt
    roles = load_jio_roles()
    if key not in roles:
        raise _base.HubError(f"Неизвестная роль Antigravity Jio: {role!r}. Доступны: {', '.join(sorted(roles)) or 'нет'}.")
    r = roles[key]
    return f"[{r.get('title') or key}]\n{r['preamble'].strip()}\n\nЗадача:\n{prompt}"
