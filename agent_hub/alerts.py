"""alerts — уведомления о сбоях мостов в Telegram.

Служба pc_bridge_service читает новые строки журнала log/ГГГГ-ММ-ДД.jsonl и по ним решает, что
сообщить: ошибка агента (result со status=error) и исчерпанный лимит модели (fallback с причиной
«лимит»/quota). Одинаковые сообщения про одного агента — не чаще раза в REPEAT_MIN минут, остальные
считаются и упоминаются в следующем. Задачи из Telegram сюда не попадают: их результат служба
и так присылает.

Здесь только чистая логика (тестируется без сети); чтение журнала и отправку делает служба.
"""

from __future__ import annotations

import os
import re
import time
from typing import Optional

REPEAT_MIN = int(os.environ.get("HUB_ALERT_REPEAT_MIN", "30"))
TELEGRAM_SENDERS = {"telegram_miniapp", "miniapp", "telegram", "webapp", "bot"}
_QUOTA_RX = re.compile(r"quota|exhaust|limit|лимит|квот|429|rate", re.I)


def classify(event: dict) -> Optional[tuple]:
    """(вид, агент, текст) для записи журнала, о которой стоит сообщить, иначе None."""
    ev = event.get("event")
    if ev == "result" and event.get("status") == "error":
        if (event.get("from") or "") in TELEGRAM_SENDERS:
            return None
        answer = (event.get("answer") or "").strip().replace("\n", " ")
        if "Рекурсия" in answer or "пересылать её через мост нельзя" in answer:
            return None  # отказ моста по правилам — не сбой
        return ("error", event.get("to") or "?",
                f"{event.get('from')} → {event.get('to')}: {answer[:300]}")
    if ev == "fallback" and _QUOTA_RX.search(event.get("reason") or ""):
        failed = event.get("failed") or event.get("to") or "?"
        return ("quota", failed, f"{failed}: {(event.get('reason') or '')[:200]}")
    return None


def collect(events: list, state: dict, now: Optional[float] = None) -> list[str]:
    """Тексты уведомлений по новым записям; state (dict) обновляется: last[ключ], suppressed[ключ]."""
    now = time.time() if now is None else now
    last = state.setdefault("last", {})
    supp = state.setdefault("suppressed", {})
    out = []
    for e in events:
        c = classify(e)
        if not c:
            continue
        kind, agent, text = c
        key = f"{kind}:{agent}"
        if key in last and now - last[key] < REPEAT_MIN * 60:
            supp[key] = supp.get(key, 0) + 1
            continue
        extra = supp.pop(key, 0)
        head = "Сбой агента" if kind == "error" else "Исчерпан лимит"
        task = e.get("task") or e.get("id") or ""
        msg = f"Мост agent_hub — {head}\n{text}"
        if task:
            msg += f"\nЗадача: {task} (hub_cli.py chain {task})"
        if extra:
            msg += f"\nЕщё {extra} таких же за последние {REPEAT_MIN} мин."
        last[key] = now
        out.append(msg)
    return out
