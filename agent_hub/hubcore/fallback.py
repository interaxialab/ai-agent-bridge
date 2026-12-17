"""Запасные модели и агенты: паузы после лимита (cooldown), порядок моделей, классификация отказов."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import failures  # noqa: E402
from hubcore import base as _base  # noqa: E402
from hubcore import registry as _registry  # noqa: E402
from hubcore import routing as _routing  # noqa: E402


QUOTA_KEYS = next(x for x in failures.TABLE if x.kind == "quota").keys
TRANSIENT_KEYS = next(x for x in failures.TABLE if x.kind == "transient").keys


def is_quota_error(text: str) -> bool:
    return failures.classify(text).kind == "quota"


def is_transient_error(text: str) -> bool:
    return failures.classify(text).kind == "transient"


def _cd_key(agent: str, model_cfg: Optional[dict]) -> str:
    return agent + ("/" + model_cfg["model"] if model_cfg and model_cfg.get("model") else "")


def _cooldowns() -> dict:
    try:
        with open(_paths.COOLDOWN_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: v for k, v in data.items() if v > now}


def on_cooldown(agent: str, model_cfg: Optional[dict] = None) -> bool:
    return _cd_key(agent, model_cfg) in _cooldowns()


def set_cooldown(agent: str, model_cfg: Optional[dict], minutes: float) -> None:
    data = _cooldowns()
    data[_cd_key(agent, model_cfg)] = time.time() + minutes * 60
    os.makedirs(os.path.dirname(_paths.COOLDOWN_PATH), exist_ok=True)
    tmp = _paths.COOLDOWN_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _paths.COOLDOWN_PATH)


def model_chain(agent: str, rules: Optional[dict] = None) -> list:
    """Модели агента по порядку: rules.fallback.models[agent], иначе одна модель из rules.models (или None)."""
    if agent == "antigravity":
        return [{"provider": "antigravity", "model": _base.ANTIGRAVITY_MODEL}]
    rules = rules or _routing.load_rules()
    chain = (rules.get("fallback", {}).get("models", {}) or {}).get(agent)
    if chain:
        return [dict(m) for m in chain]
    one = (rules.get("models", {}) or {}).get(agent)
    return [dict(one) if one else None]


def agent_chain(sender: str, target: str, rules: Optional[dict] = None) -> list:
    """Цель и запасные агенты, которым отправитель может писать (не он сам, не claude, не Argon/Flow)."""
    rules = rules or _routing.load_rules()
    extra = (rules.get("fallback", {}).get("agents", {}) or {}).get(target, [])
    allowed = set(_registry.AGENTS) if sender in _base.HUMAN_SENDERS else set(_routing.allowed_targets(sender, rules))
    out = [target]
    for a in extra:
        if a not in out and a != sender and a in allowed and a not in _registry.EXECUTE_ONLY and a in _registry.AGENTS:
            out.append(a)
    return out


def retry_minutes(text: str) -> Optional[float]:
    """Срок из ответа провайдера: «retry in 2h23m11s», «retryDelay": "8577s"»."""
    t = text or ""
    m = re.search(r"retry in\s+((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", t, re.I)
    if m and m.group(1):
        part = m.group(1)
        h = re.search(r"(\d+)h", part); mi = re.search(r"(\d+)m(?!s)", part); se = re.search(r"([\d.]+)s", part)
        total = (int(h.group(1)) * 60 if h else 0) + (int(mi.group(1)) if mi else 0) + (float(se.group(1)) / 60 if se else 0)
        if total > 0:
            return total + 1
    m = re.search(r"retryDelay\W+(\d+)s", t)
    if m:
        return int(m.group(1)) / 60 + 1
    return None


def cooldown_minutes(rules: Optional[dict] = None) -> float:
    rules = rules or _routing.load_rules()
    return float(rules.get("fallback", {}).get("cooldown_minutes", 30))
