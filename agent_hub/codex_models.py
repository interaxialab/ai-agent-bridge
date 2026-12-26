"""codex_models — какой моделью и с каким уровнем рассуждений работает Codex и сколько лимита осталось у аккаунтов.

Обычная модель — Sol, лёгкие задачи — Luna, картинки и тексты — Terra. Astra дорогая: только по просьбе владельца или
когда Sol не справилась, и с причиной (model_reason) — она попадает в журнал. Список и пороги — rules.json → "codex_models".
Набор моделей зависит от подписки: на бесплатном аккаунте есть только Luna. Мост смотрит список аккаунта (models_cache.json)
и берёт лучшую из доступных, поэтому работает и без подписки, а после её оформления сам переходит на Sol.
Остаток лимита Codex сам пишет в журнал каждой сессии, поэтому проверка ничего не тратит.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402

AGENTS = ("codex_jio", "codex")  # в порядке приоритета
FULL_DAY_MIN = 24 * 60
MODELS_FRESH_S = 600  # список моделей аккаунта старше — обновить: после оплаты подписки он меняется
NO_MODEL_RX = re.compile(r"model[^\n]{0,60}(not supported|not available|not found|does not exist|unsupported)", re.IGNORECASE)
DEFAULTS = {"default": "sol", "min_left": 0.15, "reason_min_chars": 20, "families": {
    "sol": {"model": "gpt-6.2-sol", "efforts": ["low", "medium", "high"], "effort": "medium", "free": True, "when": "все задачи"}}}


class ModelChoiceError(RuntimeError):
    """Модель выбрана не по правилам или на неё не хватает лимита."""


def home_of(agent: str) -> Path:
    return cfg.CODEX_JIO_HOME if agent == "codex_jio" else cfg.CODEX_HOME


def settings(rules: Optional[dict] = None) -> dict:
    return {**DEFAULTS, **((rules or {}).get("codex_models") or {})}


def family_of(model: str, s: dict) -> Optional[str]:
    return next((n for n, f in s["families"].items() if model in (n, f["model"])), None)


def check_choice(model: Optional[str], reason: Optional[str], effort: Optional[str], *, need_reason: bool = True,
                 rules: Optional[dict] = None) -> tuple:
    """(полное имя модели, уровень). Без model — обычная модель: иначе Codex взял бы самую дорогую."""
    s = settings(rules)
    name = family_of((model or s["default"]).strip().lower(), s)
    if name is None:
        raise ModelChoiceError(f"Модели «{model}» нет в списке. Есть: {', '.join(s['families'])} (model можно не указывать).")
    f = s["families"][name]
    effort = (effort or "").strip().lower() or f["effort"]
    if effort not in f["efforts"]:
        raise ModelChoiceError(f"У {name} нет уровня «{effort}». Есть: {', '.join(f['efforts'])}.")
    costly = not f.get("free") or effort in (f.get("reason_efforts") or [])
    if need_reason and costly and len((reason or "").strip()) < s["reason_min_chars"]:
        raise ModelChoiceError(f"Для {name} ({effort}) нужен model_reason: владелец попросил или почему не хватает обычной модели. "
                               f"{name} — {f['when']}. Обычную задачу отправьте без model.")
    return f["model"], effort


def _refresh_models(home: Path) -> None:
    """Попросить Codex обновить список моделей аккаунта. Задачу не запускает и лимит не тратит."""
    try:
        subprocess.run([str(cfg.CODEX_EXE), "debug", "models"], env={**os.environ, "CODEX_HOME": str(home)}, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def available(agent: str, force: bool = False) -> Optional[list]:
    """Модели, которые есть у аккаунта; None — узнать нельзя (тогда считаем, что есть все)."""
    home = home_of(agent)
    path = home / "models_cache.json"
    try:
        if not (home / "auth.json").is_file():
            return None
        if force or not path.is_file() or time.time() - path.stat().st_mtime > MODELS_FRESH_S:
            _refresh_models(home)
        models = json.loads(path.read_text(encoding="utf-8")).get("models") or []
        return [m["slug"] for m in models if m.get("visibility") == "list"] or None
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return None


def has_model(agent: str, model: Optional[str], rules: Optional[dict] = None) -> bool:
    s = settings(rules)
    name = family_of((model or s["default"]).strip().lower(), s)
    have = available(agent)
    return name is None or have is None or s["families"][name]["model"] in have


def fit(agent: str, model: str, effort: Optional[str], rules: Optional[dict] = None, missing: tuple = ()) -> tuple:
    """(модель, уровень), которые есть у аккаунта. Нет нужной — ближайшая слабее, нет и такой — самая простая из доступных.
    missing — модели, от которых аккаунт только что отказался."""
    have = available(agent)
    if model not in missing and (have is None or model in have):
        return model, effort
    s = settings(rules)
    fams = list(s["families"].values())  # в rules.json — от простой к сильной
    ok = [f for f in fams if f["model"] not in missing and (have is None or f["model"] in have)]
    pos = next((i for i, f in enumerate(fams) if f["model"] == model), len(fams))
    pick = next((f for f in reversed(fams[:pos]) if f in ok), ok[0] if ok else None)
    if pick:
        return pick["model"], effort if effort in pick["efforts"] else pick["efforts"][-1]
    rest = [m for m in have or [] if m not in missing]
    return (rest[-1] if rest else model), effort if effort in ("low", "medium", "high") else "medium"


def read_limits(home: Path) -> Optional[dict]:
    """{'left': 0…1, 'reset': время, когда освободится самое занятое окно, 'windows': […]} по последней сессии; None — неизвестно."""
    try:
        files = sorted((home / "sessions").glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]
        for path in files:
            with open(path, "rb") as f:
                f.seek(max(0, path.stat().st_size - 400_000))
                lines = f.read().decode("utf-8", "replace").splitlines()
            for line in reversed(lines):
                if '"rate_limits":{' not in line:
                    continue
                try:
                    rl = (json.loads(line).get("payload") or {}).get("rate_limits") or {}
                except ValueError:
                    continue
                if rl.get("plan_type") == "free" and _upgraded(home):
                    return None  # запись сделана до оплаты подписки, теперь лимит другой
                windows = []
                for w in (rl.get("primary"), rl.get("secondary")):
                    if w and w.get("used_percent") is not None:
                        reset = w.get("resets_at") or 0
                        fresh = reset > time.time()  # окно уже сбросилось — лимит снова полный
                        windows.append({"minutes": w.get("window_minutes") or 0, "reset": reset if fresh else 0,
                                        "left": max(0.0, 1 - w["used_percent"] / 100) if fresh else 1.0})
                if windows:
                    left = min(w["left"] for w in windows)
                    return {"left": left, "windows": windows, "reset": max(w["reset"] for w in windows if w["left"] == left)}
    except OSError:
        pass
    return None


def _upgraded(home: Path) -> bool:
    """У аккаунта уже есть обычная платная модель."""
    agent = next((a for a in AGENTS if home_of(a) == home), None)
    return any("-sol" in m or "-astra" in m for m in (agent and available(agent)) or [])


def not_ready(agent: str) -> Optional[str]:
    """Почему этот Codex сейчас не ответит; None — готов или неизвестно."""
    home = home_of(agent)
    if not (home / "auth.json").is_file():
        return "нет входа в ChatGPT"
    lim = read_limits(home)
    if lim and lim["left"] <= 0:
        return f"лимит исчерпан до {_when(lim['reset'])}"
    return None


def check_budget(agent: str, model: Optional[str], rules: Optional[dict] = None) -> None:
    """Последние min_left лимита оставлены недорогим моделям."""
    s = settings(rules)
    name = family_of(model or "", s)
    lim = read_limits(home_of(agent))
    if name and lim and lim["left"] < s["min_left"] and not s["families"][name].get("free"):
        raise ModelChoiceError(f"У {agent} осталось {lim['left']:.0%}: этот запас не для {name}. "
                               "Отправьте задачу без model или дождитесь сброса.")


def retry_hint(agent: str) -> str:
    """«retry in 2h5m» для паузы моста, когда лимит кончился."""
    lim = read_limits(home_of(agent))
    if not lim or lim["left"] > 0 or not lim["reset"]:
        return ""
    minutes = min(int((lim["reset"] - time.time()) / 60) + 1, FULL_DAY_MIN)
    if any(w["minutes"] > 7 * FULL_DAY_MIN for w in lim["windows"]):
        minutes = min(minutes, 60)  # месячный лимит бесплатного аккаунта: подписку могут оформить в любой момент
    return f" (retry in {minutes // 60}h{minutes % 60}m)" if minutes > 0 else ""


def session_owner(session: str) -> Optional[str]:
    """В каком из двух Codex лежит эта сессия."""
    if not re.fullmatch(r"[0-9a-fA-F-]{20,64}", session or ""):
        return None
    for agent in AGENTS:
        try:
            if next((home_of(agent) / "sessions").glob(f"*/*/*/rollout-*{session}*.jsonl"), None):
                return agent
        except OSError:
            continue
    return None


def _when(ts: float) -> str:
    t = time.localtime(ts)
    return time.strftime("%H:%M" if t[:3] == time.localtime()[:3] else "%d.%m %H:%M", t)


def _rows(s: dict) -> list:
    return [f"{n} ({'/'.join(f['efforts'])}, обычно {f['effort']}) — {f['when']}" for n, f in s["families"].items()]


def choices_help(rules: Optional[dict] = None) -> str:
    s = settings(rules)
    names = [a for a in ("codex", "codex_jio") if a not in ((rules or {}).get("disabled_agents") or [])]
    if not names:
        return ""
    return (f"Модели {' и '.join(names)} (model, effort): " + "; ".join(_rows(s)) + f". Без model — {s['default']}. "
            "Начинайте с дешёвой; astra и уровень xhigh — только с model_reason." + ("" if len(names) < 2 else
            " Без подписки у codex_jio есть только luna: задача без model "
            "пойдёт на ней, а с явно указанной другой моделью — в codex; если и он недоступен, ответит luna с пометкой."))


def report(rules: Optional[dict] = None) -> str:
    rows = []
    for agent in AGENTS:
        try:
            signed = (home_of(agent) / "auth.json").is_file()
        except OSError:
            signed = True
        lim = read_limits(home_of(agent)) if signed else None
        if not signed:
            text = "нет входа в ChatGPT"
        elif not lim:
            text = "остаток неизвестен (станет виден после первой задачи)"
        else:
            text = ", ".join((f"{w['minutes'] // 60} ч" if w["minutes"] < 1440 else f"{w['minutes'] // 1440} дн.") + f" {w['left']:.0%}"
                             + (f" (сброс {_when(w['reset'])})" if w["left"] < 1 else "") for w in lim["windows"])
        have = available(agent) if signed else None
        if have:
            text += "; модели: " + (", ".join(n for n, f in settings(rules)["families"].items() if f["model"] in have) or have[-1])
        rows.append(f"{agent}: {text}")
    return "Лимиты Codex (по последней задаче):\n" + "\n".join(f"- {r}" for r in rows + _rows(settings(rules)))
