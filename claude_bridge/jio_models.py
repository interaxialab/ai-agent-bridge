"""jio_models — какой моделью работает Antigravity Jio и сколько у него осталось лимитов.

Основная модель — для всех задач. Остальные агент выбирает сам, только когда основной не хватает, и пишет зачем
(model_reason): причина попадает в журнал. Список и пороги — rules.json → "jio_models".

У аккаунта два отдельных лимита: Gemini (все модели Gemini вместе) и Claude (модели Claude). Каждый — на 5 часов и на
неделю, поэтому замена одной Gemini на другую при пустом лимите Gemini не помогает.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

import bridge_config as cfg

SERVICE = "exa.language_server_pb.LanguageServerService"
GEMINI, CLAUDE = "gemini", "3p"  # так группы лимитов называет сам Antigravity
GROUP_TITLES = {GEMINI: "Gemini", CLAUDE: "Claude"}
WINDOW_TITLES = {"5h": "5 часов", "weekly": "неделя"}

DEFAULTS = {
    "default": "gemini-helium-xhigh",
    "fallback": "gemini-4-hydrogen-xhigh",
    "min_left": 0.15,
    "reason_min_chars": 20,
    "choices": {},
}


class ModelChoiceError(RuntimeError):
    """Модель выбрана не по правилам или на неё не хватает лимита."""


def settings(rules: Optional[dict] = None) -> dict:
    """Раздел jio_models из rules.json поверх значений по умолчанию."""
    if rules is None:
        path = Path(getattr(cfg, "RULES_PATH", cfg.HUB_DIR / "rules.json"))
        try:
            rules = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rules = {}
    return {**DEFAULTS, **(rules.get("jio_models") or {})}


def group_of(model: str) -> str:
    return GEMINI if model.startswith("gemini") else CLAUDE


def _when(iso: Optional[str]) -> str:
    """'2026-12-22T16:08:27Z' → '02:08' (сегодня) или '27.12 05:17' по местному времени."""
    if not iso:
        return ""
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return ""
    return t.strftime("%H:%M" if t.date() == datetime.now().astimezone().date() else "%d.%m %H:%M")


def parse_quota(data: dict) -> Dict[str, Dict[str, dict]]:
    """Ответ RetrieveUserQuotaSummary → {группа: {окно: {"left": 0…1, "reset": iso}}}.
    Нулевой остаток Antigravity может не прислать вовсе: нет числа — значит 0."""
    out: Dict[str, Dict[str, dict]] = {}
    for group in ((data.get("response") or data).get("groups") or []):
        for b in group.get("buckets") or []:
            name, _, window = str(b.get("bucketId") or "").rpartition("-")
            if name:
                out.setdefault(name, {})[window] = {"left": float(b.get("remainingFraction") or 0), "reset": b.get("resetTime")}
    return out


def read_quota(env: Dict[str, str], timeout: float = 6) -> Optional[Dict[str, Dict[str, dict]]]:
    """Остатки лимитов у запущенного Jio; None — не удалось узнать. Сам Jio не запускает и лимиты не тратит."""
    addr, tok = env.get("ANTIGRAVITY_LS_ADDRESS"), env.get("ANTIGRAVITY_CSRF_TOKEN")
    if not addr or not tok:
        return None
    req = urllib.request.Request(f"http://{addr}/{SERVICE}/RetrieveUserQuotaSummary", data=b"{}",
                                 headers={"Content-Type": "application/json", "x-codeium-csrf-token": tok})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return parse_quota(json.loads(resp.read().decode("utf-8", "replace"))) or None
    except Exception:  # noqa: BLE001  старая версия Antigravity или нет связи
        return None


def group_left(quota: Optional[dict], group: str) -> Optional[float]:
    """Сколько можно потратить сейчас: меньший из остатков группы."""
    windows = (quota or {}).get(group)
    return min(w["left"] for w in windows.values()) if windows else None


def group_reset(quota: dict, group: str) -> str:
    """Когда группа снова заработает: самый поздний сброс среди пустых окон."""
    empty = [w["reset"] for w in quota.get(group, {}).values() if w["left"] <= 0 and w["reset"]]
    return _when(max(empty)) if empty else ""


def exhausted_text(quota: Optional[dict], group: str, rules: Optional[dict] = None) -> Optional[str]:
    """Сообщение, если лимит группы кончился; иначе None. Слово quota нужно failures.classify."""
    left = group_left(quota, group)
    if left is None or left > 0:
        return None
    reset = group_reset(quota, group)
    text = f"Лимит {GROUP_TITLES.get(group, group)} у Antigravity Jio исчерпан (quota)" + (f", сброс {reset}" if reset else "")
    other = CLAUDE if group == GEMINI else GEMINI
    names = [m for m in settings(rules)["choices"] if group_of(m) == other]
    if names and (group_left(quota, other) or 0) > settings(rules)["min_left"]:
        text += (f". Если задача не может ждать — отдельный лимит {GROUP_TITLES[other]} свободен "
                 f"({group_left(quota, other):.0%}): model={names[0]} и model_reason")
    return text + "."


def check_choice(model: Optional[str], reason: Optional[str], *, need_reason: bool = True,
                 rules: Optional[dict] = None) -> Optional[str]:
    """Проверяет выбор до запуска. Возвращает модель (None — основная) или бросает ModelChoiceError."""
    s = settings(rules)
    model = (model or "").strip() or None
    if model in (None, s["default"]):
        return None
    if model not in s["choices"]:
        raise ModelChoiceError(f"Модели «{model}» нет в списке. Основная: {s['default']} (её можно не указывать); "
                               f"на выбор: {', '.join(s['choices'])}.")
    if need_reason and len((reason or "").strip()) < s["reason_min_chars"]:
        raise ModelChoiceError(f"Для {model} нужен model_reason: почему не хватает основной {s['default']}. "
                               f"Эта модель — {s['choices'][model]}. Обычную задачу отправьте без model.")
    return model


def check_budget(model: Optional[str], quota: Optional[dict], rules: Optional[dict] = None) -> None:
    """Хватает ли лимита. Последние min_left лимита Gemini оставлены основной модели."""
    s = settings(rules)
    group = group_of(model or s["default"])
    text = exhausted_text(quota, group, rules)
    if text:
        raise ModelChoiceError(text)
    left = group_left(quota, group)
    if model and model not in (s["default"], s["fallback"]) and left is not None and left < s["min_left"]:
        raise ModelChoiceError(f"Лимита {GROUP_TITLES[group]} осталось {left:.0%} (quota): он оставлен основной модели. "
                               f"Отправьте задачу без model или дождитесь сброса.")


def quota_text(quota: Optional[dict]) -> str:
    """Одна строка для status: «Gemini: 5 часов 0% (сброс 02:08), неделя 46%; Claude: …»."""
    if not quota:
        return "лимиты не прочитаны"
    parts = []
    for group, windows in quota.items():
        rows = []
        for w in sorted(windows, key=lambda k: k != "5h"):
            left, reset = windows[w]["left"], _when(windows[w]["reset"])
            rows.append(f"{WINDOW_TITLES.get(w, w)} {left:.0%}" + (f" (сброс {reset})" if reset and left < 1 else ""))
        parts.append(f"{GROUP_TITLES.get(group, group)}: " + ", ".join(rows))
    return "; ".join(parts)


def choices_help(rules: Optional[dict] = None) -> str:
    """Описание выбора модели для инструментов моста."""
    s = settings(rules)
    return (f"model — только для antigravity и только если основной модели ({s['default']}) не хватает; тогда обязателен "
            "model_reason (почему). Обычные задачи — без model. На выбор: "
            + "; ".join(f"{m} — {why}" for m, why in s["choices"].items())
            + ". Лимиты перед выбором — инструмент jio_quota.")


def report(quota: Optional[dict], running: bool, rules: Optional[dict] = None) -> str:
    """Ответ инструмента jio_quota."""
    s = settings(rules)
    if not running:
        head = "Antigravity Jio закрыт: лимиты станут видны, когда мост поднимет его для задачи."
    else:
        head = f"Лимиты Antigravity Jio на {time.strftime('%H:%M')} — {quota_text(quota)}."
    rows = [head, f"Основная модель: {s['default']} — её и берите, model не указывайте."]
    for group in (GEMINI, CLAUDE):
        text = exhausted_text(quota, group, rules)
        if text:
            rows.append(text)
    rows.append("Другие модели (нужен model_reason):")
    for m, why in s["choices"].items():
        left = group_left(quota, group_of(m))
        state = "" if left is None else " [лимит кончился]" if left <= 0 else " [мало лимита, мост откажет]" \
            if left < s["min_left"] and m != s["fallback"] else ""
        rows.append(f"- {m}{state} — {why}")
    return "\n".join(rows)
