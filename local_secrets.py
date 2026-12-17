"""
local_secrets.py — секреты для мостов и скриптов роликов (единственная копия;
agent_media/local_secrets.py подключает этот файл).

Ключи и пароли не пишутся в код (папки — git-репозитории). Они лежат в зашифрованном хранилище
secret_store.py (DPAPI, bridge_config.SECRET_STORE_PATH), записи вида
    {"provider": "elevenlabs", "purpose": "tts", "key": "..."}
Пока хранилища нет, читается старый файл Desktop\\api_keys.json (BRIDGE_LEGACY_KEYS=0 — запретить).
Переменная окружения, если задана, главнее всего.
"""

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _cfg_keys_path():
    try:
        import bridge_config
    except ImportError:
        return None
    return str(bridge_config.API_KEYS_PATH)


def _paths() -> list:
    """Старый файл ключей (до переноса в хранилище): переменная, Desktop текущего пользователя, Desktop владельца."""
    return [
        os.environ.get("HUB_KEYS_PATH"),
        os.path.join(os.path.expanduser("~"), "Desktop", "api_keys.json"),
        _cfg_keys_path(),  # bridge_config.API_KEYS_PATH: если скрипт запущен из-под Jio
    ]


def _legacy_rows() -> list:
    if os.environ.get("BRIDGE_LEGACY_KEYS", "1") == "0":
        return []
    for path in _paths():
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8-sig") as f:
                return [r for r in json.load(f).get("keys", []) if isinstance(r, dict)]
        except (OSError, ValueError):
            continue
    return []


def load_keys() -> list:
    """Все записи ключей: из зашифрованного хранилища, а пока его нет — из старого api_keys.json."""
    import secret_store
    if secret_store.exists():
        return secret_store.load()
    return _legacy_rows()


def save_keys(rows: list) -> None:
    """Записать ключи (только в зашифрованное хранилище)."""
    import secret_store
    secret_store.save(rows)


def keys_source() -> str:
    """Откуда сейчас берутся ключи — для людей (без самих ключей)."""
    import secret_store
    if secret_store.exists():
        return f"зашифрованное хранилище {secret_store.store_path()}"
    for path in _paths():
        if path and os.path.isfile(path) and os.environ.get("BRIDGE_LEGACY_KEYS", "1") != "0":
            return f"файл открытым текстом {path} (перенести: python secret_store.py migrate)"
    return "ключей нет"


def get_secret(provider: str, purpose: str, env: str = "") -> str:
    if env and os.environ.get(env):
        return os.environ[env]
    for row in load_keys():
        if row.get("provider") == provider and row.get("purpose") == purpose:
            key = (row.get("key") or "").strip()
            if key:
                return key
    hint = f" или задайте переменную {env}" if env else ""
    raise RuntimeError(
        f"Нет секрета {provider}/{purpose}: добавьте его в «Хабе агентов» (вкладка «Ключи») — запись "
        f'{{"provider": "{provider}", "purpose": "{purpose}", "key": "..."}}{hint}.'
    )
