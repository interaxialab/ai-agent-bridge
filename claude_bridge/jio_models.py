"""jio_models — какой моделью и с каким уровнем рассуждений работает Antigravity Jio и сколько у него лимитов.

Основная модель — для всех задач. Уровень рассуждений (effort) агент подбирает сам: ниже — быстрее и дешевле.
Модель сильнее берут, только когда основной не хватает, и пишут зачем (model_reason): причина попадает в журнал.
Список и пороги — rules.json → "jio_models".

Лимит у аккаунта один на все модели Gemini: на 5 часов и на неделю. Поэтому замена одной модели на другую при
пустом лимите не помогает. Модели Claude в Jio мост не предлагает: их лимит слишком мал (решение 2026-12-22).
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
GEMINI = "gemini"  # так группу лимитов называет сам Antigravity
WINDOW_TITLES = {"5h": "5 часов", "weekly": "неделя"}

DEFAULTS = {
    "default": "gemini-helium-xhigh",
    "fallback": "gemini-4-hydrogen-xhigh",
    "min_left": 0.15,
    "reason_min_chars": 20,
    "families": {
        "helium": {"model": "gemini-helium-{effort}", "efforts": ["low", "medium", "high", "xhigh"], "effort": "xhigh",
                   "free": True, "when": "все задачи"},
    },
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


def left_now(quota: Optional[dict]) -> Optional[float]:
    """Сколько можно потратить сейчас: меньший из остатков за 5 часов и за неделю."""
    windows = (quota or {}).get(GEMINI)
    return min(w["left"] for w in windows.values()) if windows else None


def exhausted_text(quota: Optional[dict]) -> Optional[str]:
    """Сообщение, если лимит кончился; иначе None. Слово quota нужно failures.classify."""
    left = left_now(quota)
    if left is None or left > 0:
        return None
    empty = [w["reset"] for w in quota[GEMINI].values() if w["left"] <= 0 and w["reset"]]
    reset = _when(max(empty)) if empty else ""  # самый поздний сброс среди пустых окон
    return ("Лимит Antigravity Jio исчерпан (quota)" + (f", сброс {reset}" if reset else "")
            + ". Он общий для всех моделей: другая модель или уровень не помогут.")


def all_ids(rules: Optional[dict] = None) -> tuple:
    """Полные имена всех разрешённых сочетаний модели и уровня."""
    s = settings(rules)
    ids = [f["model"].format(effort=e) for f in s["families"].values() for e in f["efforts"]]
    return tuple(dict.fromkeys([s["default"], s["fallback"], *ids]))


def signed_by(model: str, rules: Optional[dict] = None) -> tuple:
    """Кем ещё могут быть подписаны ответы этой модели: в режиме оркестрации рутину делает исполнитель."""
    for f in settings(rules)["families"].values():
        if model in [f["model"].format(effort=e) for e in f["efforts"]]:
            return tuple(f.get("signed_by") or ())
    return ()


def _split(model: str, families: dict) -> tuple:
    """'carbon' → (carbon, None); 'gemini-4-carbon-low' → (carbon, low); неизвестная → (None, None)."""
    if model in families:
        return model, None
    for name, f in families.items():
        for e in f["efforts"]:
            if model == f["model"].format(effort=e):
                return name, e
    return None, None


def check_choice(model: Optional[str], reason: Optional[str], effort: Optional[str] = None, *,
                 need_reason: bool = True, rules: Optional[dict] = None) -> Optional[str]:
    """Проверяет выбор до запуска. Возвращает полное имя модели (None — основная) или бросает ModelChoiceError."""
    s = settings(rules)
    families = s["families"]
    model, effort = (model or "").strip().lower(), (effort or "").strip().lower()
    if not model and not effort:
        return None
    name, level = _split(model or s["default"], families)
    if name is None:
        raise ModelChoiceError(f"Модели «{model}» нет в списке. Есть: {', '.join(families)} (model можно не указывать).")
    f = families[name]
    if model and level and effort and level != effort:
        raise ModelChoiceError(f"В model указан уровень {level}, а в effort — {effort}. Оставьте один.")
    effort = effort or level or f["effort"]
    if effort not in f["efforts"]:
        if f["efforts"] == ["auto"]:
            raise ModelChoiceError(f"У {name} уровень не выбирается: уберите effort.")
        raise ModelChoiceError(f"У {name} нет уровня «{effort}». Есть: {', '.join(f['efforts'])}.")
    if need_reason and not f.get("free") and len((reason or "").strip()) < s["reason_min_chars"]:
        raise ModelChoiceError(f"Для {name} нужен model_reason: почему не хватает основной модели. "
                               f"{name} — {f['when']}. Обычную задачу отправьте без model.")
    chosen = f["model"].format(effort=effort)
    return None if chosen == s["default"] else chosen


def check_budget(model: Optional[str], quota: Optional[dict], rules: Optional[dict] = None) -> None:
    """Хватает ли лимита. Последние min_left оставлены основной модели (на любом уровне)."""
    s = settings(rules)
    text = exhausted_text(quota)
    if text:
        raise ModelChoiceError(text)
    left = left_now(quota)
    if left is None or left >= s["min_left"] or model in (None, s["default"], s["fallback"]):
        return
    name, _ = _split(model, s["families"])
    if not name or not s["families"][name].get("free"):
        raise ModelChoiceError(f"Лимита осталось {left:.0%} (quota): он оставлен основной модели. "
                               "Отправьте задачу без model или дождитесь сброса.")


def quota_text(quota: Optional[dict]) -> str:
    """Одна строка для status: «5 часов 0% (сброс 02:08), неделя 46%»."""
    windows = (quota or {}).get(GEMINI)
    if not windows:
        return "лимиты не прочитаны"
    rows = []
    for w in sorted(windows, key=lambda k: k != "5h"):
        left, reset = windows[w]["left"], _when(windows[w]["reset"])
        rows.append(f"{WINDOW_TITLES.get(w, w)} {left:.0%}" + (f" (сброс {reset})" if reset and left < 1 else ""))
    return ", ".join(rows)


def _rows(s: dict) -> list:
    return [n + ("" if f["efforts"] == ["auto"] else f" ({'/'.join(f['efforts'])}, обычно {f['effort']})") + f" — {f['when']}" for n, f in s["families"].items()]


def choices_help(rules: Optional[dict] = None) -> str:
    """Описание выбора модели для инструментов моста."""
    s = settings(rules)
    return (f"model, effort — только для antigravity. Без них работает {s['default']}. effort — уровень рассуждений, выбирайте "
            "по задаче: low — найти, перечислить, переформатировать; medium — обычная правка или сводка; high — анализ и ревью; "
            "xhigh — трудное рассуждение. Чем ниже, тем быстрее и меньше расход. model — "
            + "; ".join(_rows(s))
            + ". Для модели сильнее основной обязателен model_reason: почему её не хватает. Лимиты — инструмент jio_quota.")


def report(quota: Optional[dict], running: bool, rules: Optional[dict] = None) -> str:
    """Ответ инструмента jio_quota."""
    s = settings(rules)
    if not running:
        rows = ["Antigravity Jio закрыт: лимиты станут видны, когда мост поднимет его для задачи."]
    else:
        rows = [f"Лимиты Antigravity Jio на {time.strftime('%H:%M')}: {quota_text(quota)}. Общие для всех моделей."]
    left = left_now(quota)
    if exhausted_text(quota):
        rows.append(exhausted_text(quota))
    elif left is not None and left < s["min_left"]:
        rows.append(f"Осталось меньше {s['min_left']:.0%}: доступна только основная модель; берите effort пониже.")
    rows.append(f"Основная: {s['default']} — model не указывайте. Модели (effort — уровень рассуждений):")
    return "\n".join(rows + [f"- {r}" for r in _rows(s)])
