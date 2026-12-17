"""
Хранилище ключей API для моста и подпроектов владельца.

Ключи лежат в зашифрованном хранилище моста (secret_store.py, DPAPI); пока его нет — в старом
Desktop\\api_keys.json. Чтение и запись — через local_secrets. Здесь ключей нет.

Правила выдачи (purpose — для кого ключ: hermes, deepseek, имя бота или подпроекта):
- берётся первый рабочий бесплатный ключ этого purpose;
- ключ, который провайдер назвал неверным/отозванным, помечается и пропускается (state/bad_keys.json);
- при исчерпании лимита бесплатного ключа — платный ключ того же purpose (paid: true), если он есть;
- бесплатные ключи по кругу при исчерпании лимита НЕ перебираются: это обход квот, запрещённый условиями Google.

В подпроекте:
    import sys; sys.path.insert(0, r"C:\\Users\\Owner\\Desktop\\ai-agent-bridge\\agent_hub")
    from keyring_hub import get_key, call_with_key
    key = get_key("my_bot")                       # просто ключ
    text = call_with_key("my_bot", lambda k: ...)  # вызов с автозаменой отозванного ключа и переходом на платный
"""
import hashlib
import json
import os
import time
from typing import Callable, Optional

HUB_DIR = os.path.dirname(os.path.abspath(__file__))
KEYS_PATH = os.environ.get("HUB_KEYS_PATH") or os.path.join(os.path.expanduser("~"), "Desktop", "api_keys.json")
BAD_PATH = os.path.join(HUB_DIR, "state", "bad_keys.json")

INVALID_KEYS = ("api_key_invalid", "api key not valid", "invalid api key", "invalid_api_key", "incorrect api key",
                "401", "unauthenticated", "permission_denied", "has been reported as leaked", "api key expired")
QUOTA_KEYS = ("429", "402", "quota", "resource_exhausted", "rate limit", "insufficient balance", "insufficient_quota")


class KeyError_(RuntimeError):
    pass


def _fp(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _load() -> list:
    """Ключи — из зашифрованного хранилища (secret_store), пока его нет — из api_keys.json (local_secrets)."""
    import sys as _s
    _s.path.insert(0, os.path.dirname(HUB_DIR))
    import local_secrets
    try:
        rows = local_secrets.load_keys()
    except (OSError, ValueError) as e:
        raise KeyError_(f"Хранилище ключей не читается: {e}")
    return [k for k in rows if isinstance(k, dict) and (k.get("key") or "").strip()]


def _bad() -> dict:
    try:
        with open(BAD_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def mark_bad(key: str, reason: str) -> None:
    data = _bad()
    data[_fp(key)] = {"at": time.strftime("%Y-%m-%d %H:%M"), "reason": reason[:200]}
    os.makedirs(os.path.dirname(BAD_PATH), exist_ok=True)
    with open(BAD_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def candidates(purpose: str, provider: str = "google", paid: Optional[bool] = None) -> list:
    """Рабочие ключи purpose: сначала бесплатные, потом платные (в порядке файла)."""
    bad = _bad()
    rows = [k for k in _load()
            if k.get("purpose") == purpose and (k.get("provider") or "google") == provider
            and _fp(k["key"].strip()) not in bad]
    if paid is not None:
        rows = [k for k in rows if bool(k.get("paid")) == paid]
    rows.sort(key=lambda k: bool(k.get("paid")))
    return [k["key"].strip() for k in rows]


def get_key(purpose: str, provider: str = "google") -> Optional[str]:
    c = candidates(purpose, provider)
    return c[0] if c else None


def call_with_key(purpose: str, fn: Callable[[str], object], provider: str = "google"):
    """fn(key) с заменой отозванного ключа и переходом на платный при исчерпании лимита бесплатного."""
    free, paid = candidates(purpose, provider, False), candidates(purpose, provider, True)
    last = None
    for pool in (free, paid):
        for key in pool:
            try:
                return fn(key)
            except Exception as e:  # noqa: BLE001 — решаем по тексту ошибки провайдера
                s = str(e).lower()
                last = e
                if any(k in s for k in INVALID_KEYS):
                    mark_bad(key, str(e))
                    continue
                if any(k in s for k in QUOTA_KEYS):
                    break  # бесплатные дальше не перебираем — сразу к платным
                raise
    if last:
        raise last
    raise KeyError_(f"Нет ключей для «{purpose}» ({provider}) в хранилище ключей моста.")


def summary() -> list:
    """Список назначений без самих ключей: purpose, provider, платный ли, в порядке, помечен ли неверным."""
    bad = _bad()
    return [{"purpose": k.get("purpose"), "provider": k.get("provider") or "google", "paid": bool(k.get("paid")),
             "ok": _fp(k["key"].strip()) not in bad, "note": k.get("note", ""), "tail": k["key"].strip()[-4:]}
            for k in _load()]
