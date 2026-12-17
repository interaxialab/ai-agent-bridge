"""Аккаунты Gemini для Argon: профили Chrome, подписки, порядок перебора (rules.json → accounts)."""

from __future__ import annotations

import json
from typing import Optional

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path
from gemini_core import state as _state  # noqa: E402


def _get_account_profile_dir(account_index: int) -> Optional[str]:
    """Возвращает имя папки профиля Chrome (profile_dir) для аккаунта из rules.json, если задано."""
    try:
        rules = json.loads(_config.RULES_PATH.read_text(encoding="utf-8"))
        for entry in (rules.get("accounts", {}) or {}).get("argon_list", []) or []:
            if isinstance(entry, dict) and entry.get("index") is not None and int(entry["index"]) == int(account_index):
                prof = entry.get("profile_dir")
                return str(prof) if prof else None
    except Exception:
        pass
    return None


def _get_account_email(account_index: int) -> Optional[str]:
    """Почта аккаунта из rules.json (только для сверки со страницей, в журнал не пишется)."""
    try:
        rules = json.loads(_config.RULES_PATH.read_text(encoding="utf-8"))
        for entry in (rules.get("accounts", {}) or {}).get("argon_list", []) or []:
            if isinstance(entry, dict) and entry.get("index") is not None and int(entry["index"]) == int(account_index):
                email = (entry.get("email") or "").strip().lower()
                return email or None
    except Exception:
        pass
    return None


def _account_url_index(account_index: int) -> int:
    """В режиме отдельных профилей Chrome аккаунт всегда в /u/0, иначе — /u/<index>."""
    return 0 if _get_account_profile_dir(account_index) else int(account_index)


def _entry_is_disabled(entry: dict, disabled_emails: Optional[set[str]] = None) -> bool:
    """Возвращает True, если аккаунт жёстко отключён (например, отключён в rules.json)."""
    if not isinstance(entry, dict):
        return False
    if entry.get("disabled") is True:
        return True
    email = (entry.get("email") or "").strip().lower()
    return bool(email and disabled_emails and email in disabled_emails)


def _entry_has_subscription(
    entry: dict,
    no_sub_emails: Optional[set[str]] = None,
    disabled_emails: Optional[set[str]] = None,
) -> bool:
    """Возвращает False, если аккаунт в rules.json помечен без подписки или отключён."""
    if not isinstance(entry, dict):
        return True
    if _entry_is_disabled(entry, disabled_emails):
        return False
    if entry.get("has_subscription") is False or entry.get("subscription") is False:
        return False
    email = (entry.get("email") or "").strip().lower()
    if email and no_sub_emails and email in no_sub_emails:
        return False
    return True


def _read_argon_account_tiers() -> dict:
    """Аккаунты argon_list из rules.json по уровням: с подпиской, без подписки, отключённые.

    Одна классификация и для очереди, и для выбора модели: аккаунт из free получает Hydrogen
    в режиме «Задача» (GEMINI_WEB_FREE_TIER_PREFERENCE)."""
    default_idx: Optional[int] = None
    sub_indices: list[int] = []
    free_indices: list[int] = []
    disabled_indices: set[int] = set()
    has_configured_list = False
    try:
        rules = json.loads(_config.RULES_PATH.read_text(encoding="utf-8"))
        accounts_cfg = rules.get("accounts", {}) or {}
        no_sub_emails = {
            str(e).strip().lower()
            for e in (accounts_cfg.get("no_subscription_emails") or [])
            if str(e or "").strip()
        }
        disabled_emails = {
            str(e).strip().lower()
            for e in (accounts_cfg.get("disabled_emails") or [])
            if str(e or "").strip()
        }
        raw_list = accounts_cfg.get("argon_list") or []
        has_configured_list = len(raw_list) > 0
        for entry in raw_list:
            if isinstance(entry, dict) and entry.get("index") is not None:
                idx = int(entry["index"])
                if _entry_is_disabled(entry, disabled_emails):
                    disabled_indices.add(idx)
                elif _entry_has_subscription(entry, no_sub_emails, disabled_emails):
                    sub_indices.append(idx)
                else:
                    free_indices.append(idx)
            elif isinstance(entry, (int, str)) and str(entry).isdigit():
                sub_indices.append(int(entry))
        if accounts_cfg.get("argon") is not None:
            cand_default = int(accounts_cfg["argon"])
            if cand_default not in disabled_indices:
                default_idx = cand_default
    except Exception:
        pass
    return {
        "default": default_idx,
        "sub": sub_indices,
        "free": free_indices,
        "disabled": disabled_indices,
        "has_list": has_configured_list,
    }


def _argon_free_account_indices() -> set[int]:
    """Индексы аккаунтов без подписки (не отключённых)."""
    return set(_read_argon_account_tiers()["free"])


def _load_argon_account_order(requested_account: Optional[int]) -> list[int]:
    """Строит очередь аккаунтов Argon: сначала с активной подпиской, затем без подписки (бесплатные лимиты).
    Внутри каждого уровня свежие аккаунты без cooldown идут раньше остывающих; disabled-аккаунты исключаются."""
    tiers = _read_argon_account_tiers()
    default_idx: Optional[int] = tiers["default"]
    sub_indices: list[int] = tiers["sub"]
    free_indices: list[int] = tiers["free"]
    disabled_indices: set[int] = tiers["disabled"]
    has_configured_list = tiers["has_list"]

    if default_idx is None:
        default_idx = (
            sub_indices[0]
            if sub_indices
            else (free_indices[0] if free_indices else (None if has_configured_list else 1))
        )

    def _order_tier(tier_indices: list[int]) -> list[int]:
        tier_set = set(tier_indices)
        out: list[int] = []
        for idx in (requested_account, default_idx):
            if idx is not None and int(idx) in tier_set and int(idx) not in out:
                out.append(int(idx))
        for idx in tier_indices:
            if idx not in out:
                out.append(idx)
        return out

    if has_configured_list:
        sub_ordered = _order_tier(sub_indices)
        free_ordered = _order_tier(free_indices)
        if not sub_ordered and not free_ordered:
            return []
    else:
        base = [1, 0, 2, 3, 4, 5, 6, 7, 8]
        sub_ordered = []
        for idx in ([requested_account] if requested_account is not None else []) + (
            [default_idx] if default_idx is not None else []
        ) + base:
            if idx is not None and int(idx) not in disabled_indices and int(idx) not in sub_ordered:
                sub_ordered.append(int(idx))
        free_ordered = []

    cooldowns = _state._read_argon_cooldowns()
    sub_healthy = [i for i in sub_ordered if str(i) not in cooldowns]
    sub_cooled = [i for i in sub_ordered if str(i) in cooldowns]
    free_healthy = [i for i in free_ordered if str(i) not in cooldowns]
    free_cooled = [i for i in free_ordered if str(i) in cooldowns]
    return sub_healthy + free_healthy + sub_cooled + free_cooled
