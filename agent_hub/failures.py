"""failures — что делает мост при каждом виде отказа агента. Одно место для всех.

Хаб (hub.ask → run_chain) спрашивает classify(текст ошибки) и поступает по таблице: повторить,
перейти к запасной модели или агенту, или отказать. Каждый повтор и переход пишется в журнал
(события retry и fallback) с причиной. Исполнители в окне браузера (argon, neon, flow) свои отказы
(закрытое окно, потерянное соединение CDP, вопрос вместо ответа) разбирают сами в gemini_bridge и
flow_bridge — повтор на уровне хаба мог бы отправить задачу в Gemini или Flow дважды.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Failure:
    kind: str
    title: str
    retries: int        # сколько раз повторить тот же вызов
    retry_delay: float  # пауза перед повтором, с
    fallback: bool      # переходить ли к следующей модели этого агента (иначе — к запасному агенту)
    cooldown: bool      # ставить ли модель на паузу
    keys: tuple

    def matches(self, text: str) -> bool:
        s = (text or "").lower()
        return any(k in s for k in self.keys)


# Порядок важен: первая подходящая строка таблицы.
TABLE = (
    Failure("quota", "лимит или оплата", 0, 0, True, True,
            ("402", "403", "429", "quota", "usage limit", "rate limit", "resource_exhausted",
             "resource has been exhausted", "exhausted", "insufficient balance", "balance")),
    Failure("transient", "временный сбой сервиса или сети", 2, 5, False, False,
            ("incomplete json", "pi_ai_error", "503", "502", "unavailable", "high demand", "econnreset",
             "econnrefused", "connection reset", "connection aborted", "timed out", "overloaded",
             "remote end closed", "temporarily")),
    Failure("timeout", "агент не ответил за отведённое время", 0, 0, False, False,
            ("не ответил за",)),
    Failure("no_answer", "агент завершился без ответа", 1, 3, False, False,
            ("не ответил.", "не ответил ", "пустой ответ", "empty response")),
)
OTHER = Failure("other", "ошибка в задаче или агенте", 0, 0, False, False, ())


def classify(text: str) -> Failure:
    for f in TABLE:
        if f.matches(text):
            return f
    return OTHER


def describe() -> str:
    """Таблица отказов для людей (hub_cli.py failures, README)."""
    rows = ["| Отказ | Повтор | Дальше |", "|---|---|---|"]
    for f in TABLE + (OTHER,):
        again = f"{f.retries} раз через {f.retry_delay:g} с" if f.retries else "нет"
        nxt = ("пауза модели, следующая модель или запасной агент" if f.cooldown
               else "запасной агент из rules.json (fallback.agents), иначе ошибка")
        rows.append(f"| {f.title} (`{f.kind}`) | {again} | {nxt} |")
    return "\n".join(rows)
