"""Состояние Argon: паузы аккаунтов, контекст рабочей вкладки, метка вкладки моста, разбор адресов Gemini."""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Optional
from urllib.parse import urlsplit

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path


def _read_argon_state() -> dict:
    """Весь файл argon_cooldown.json: активные cooldown аккаунтов (ключи-индексы) и контекст вкладки (_context)."""
    try:
        data = json.loads(_config.ARGON_COOLDOWN_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    now = time.time()
    out: dict = {}
    for k, v in data.items():
        key = str(k)
        if key == _config.ARGON_CONTEXT_KEY:
            if isinstance(v, dict):
                out[key] = v
            continue
        if key.startswith("_"):
            continue
        try:
            if isinstance(v, dict) and float(v.get("until", 0)) > now:
                out[key] = v
        except (TypeError, ValueError):
            continue
    return out


def _read_argon_cooldowns() -> dict:
    """Только активные cooldown аккаунтов (без служебного _context)."""
    return {k: v for k, v in _read_argon_state().items() if not k.startswith("_")}


def _write_argon_cooldowns(data: dict) -> None:
    try:
        _config.ARGON_COOLDOWN_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _config.ARGON_COOLDOWN_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _config.ARGON_COOLDOWN_PATH)
    except Exception:
        pass


def _mark_argon_cooldown(account_index: int, reason: str, minutes: float = _config.ARGON_DOWNGRADE_COOLDOWN_MIN) -> None:
    data = _read_argon_state()  # сохраняем cooldown других аккаунтов и _context
    data[str(account_index)] = {
        "until": time.time() + minutes * 60.0,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "reason": (reason or "")[:200],
    }
    _write_argon_cooldowns(data)


def _clear_argon_cooldown(account_index: int) -> None:
    data = _read_argon_state()
    if str(account_index) in data:
        data.pop(str(account_index), None)
        _write_argon_cooldowns(data)


def _read_argon_tab_context() -> Optional[dict]:
    ctx = _read_argon_state().get(_config.ARGON_CONTEXT_KEY)
    return dict(ctx) if isinstance(ctx, dict) else None


def _same_account_context(a: Optional[dict], b: Optional[dict]) -> bool:
    if not a or not b:
        return False
    try:
        if int(a.get("account_index")) != int(b.get("account_index")):
            return False
    except (TypeError, ValueError):
        return False
    return (a.get("profile_dir") or "").lower() == (b.get("profile_dir") or "").lower()


def _record_argon_tab_context(ctx: dict) -> tuple[bool, Optional[dict]]:
    """Записывает подтверждённый контекст вкладки (аккаунт/профиль).

    При смене аккаунта или профиля прежний контекст (его модель, уровень рассуждений, вкладка)
    заменяется целиком; cooldown аккаунтов не трогаются. Возвращает (сменился_ли_контекст, прежний).
    """
    data = _read_argon_state()
    prev = data.get(_config.ARGON_CONTEXT_KEY) if isinstance(data.get(_config.ARGON_CONTEXT_KEY), dict) else None
    changed = not _same_account_context(prev, ctx)
    base = {} if changed else dict(prev or {})
    base.update(ctx)
    base["confirmed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data[_config.ARGON_CONTEXT_KEY] = base
    _write_argon_cooldowns(data)
    return changed, prev


def _update_argon_tab_context(**fields) -> None:
    """Дополняет текущий контекст (например, подтверждённой моделью), не меняя аккаунт."""
    data = _read_argon_state()
    ctx = data.get(_config.ARGON_CONTEXT_KEY)
    if not isinstance(ctx, dict):
        return
    ctx.update(fields)
    data[_config.ARGON_CONTEXT_KEY] = ctx
    _write_argon_cooldowns(data)


def _is_gemini_host(url: str) -> bool:
    try:
        return (urlsplit(url or "").hostname or "").lower() == "gemini.google.com"
    except Exception:
        return False


def _parse_gemini_app_url(url: str) -> Optional[dict]:
    """Разбирает /app, /app/<chat_id>, /u/<n>/app, /u/<n>/app/<chat_id> на gemini.google.com.

    Возвращает {"url_index", "explicit_index", "chat_id"} или None для других адресов
    (accounts.google.com, google.com/sorry, /gem/…, чужие сайты). Без /u/<n> Google открывает /u/0.
    """
    try:
        parts = urlsplit(url or "")
    except Exception:
        return None
    if parts.scheme not in ("https", "http") or (parts.hostname or "").lower() != "gemini.google.com":
        return None
    m = _config._GEMINI_APP_PATH_RE.match(parts.path or "")
    if not m:
        return None
    return {
        "url_index": int(m.group(1)) if m.group(1) else 0,
        "explicit_index": bool(m.group(1)),
        "chat_id": m.group(2),
    }


def _gemini_url_path(url: str) -> str:
    """Только путь адреса (без запроса и фрагмента) — для сообщений об ошибках."""
    try:
        parts = urlsplit(url or "")
        return f"{parts.hostname or ''}{parts.path or ''}"
    except Exception:
        return ""


def _read_bridge_tab_state() -> dict:
    try:
        data = json.loads(_config.BRIDGE_TAB_STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_bridge_tab_state(data: dict) -> None:
    try:
        _config.BRIDGE_TAB_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _config.BRIDGE_TAB_STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _config.BRIDGE_TAB_STATE_PATH)
    except Exception:
        pass


def _new_bridge_tab_id() -> str:
    return _config.BRIDGE_TAB_MARKER_PREFIX + uuid.uuid4().hex[:16]


def _pick_marked_tab(marked: list, preferred_tab_id: Optional[str], cached_target_id: Optional[str]):
    """Выбирает вкладку моста среди помеченных: (page, marker, target_id).

    Дубликат вкладки копирует sessionStorage, поэтому при совпадении метки решает CDP target из кэша.
    """
    if not marked:
        return None
    if cached_target_id:
        for item in marked:
            if item[2] and item[2] == cached_target_id:
                return item
    if preferred_tab_id:
        for item in marked:
            if item[1] == preferred_tab_id:
                return item
    return marked[0]
