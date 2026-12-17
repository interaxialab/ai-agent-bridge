"""Правила моста (rules.json): кто кому пишет, адресаты ask_agent, таблица «Кто кому пишет», проверка маршрута."""

from __future__ import annotations

import json
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402
from hubcore import journal as _journal  # noqa: E402
from hubcore import registry as _registry  # noqa: E402


def load_rules() -> dict:
    with open(_paths.RULES_PATH, encoding="utf-8") as f:
        return json.load(f)


def allowed_targets(sender: str, rules: Optional[dict] = None) -> list:
    rules = rules or load_rules()
    sender = _base._canon(sender)
    if sender in _base.HUMAN_SENDERS:
        return sorted(k for k in _registry.AGENTS if k != _base.ANTIGRAVITY_MAIN)
    return sorted(rules.get("allow", {}).get(sender, []))


def inbound_targets() -> list:
    """Адреса, которым можно писать через ask_agent: агенты с входящими и их псевдонимы."""
    out = []
    for a in _registry.REGISTRY.values():
        if a.inbound:
            out.append(a.name)
            out.extend(a.aliases)
    return out


def agents_help() -> str:
    """Список адресатов для описания инструмента ask_agent (из реестра)."""
    lines = []
    for a in _registry.REGISTRY.values():
        if not a.inbound:
            continue
        names = " / ".join((a.name,) + tuple(a.aliases))
        tail = " Только исполняет задачи." if a.execute_only else ""
        lines.append(f"- {names}: {a.description}{tail}")
    closed = ", ".join(a.name for a in _registry.REGISTRY.values() if not a.inbound)
    lines.append(f"Писать {closed} через мост нельзя; к одному агенту задачи идут по очереди.")
    return "\n".join(lines)


def who_writes_whom_table(rules: Optional[dict] = None) -> str:
    """Таблица «Отправитель | Может писать» по rules.json → allow (для документов агентов)."""
    rules = rules or load_rules()
    allow = rules.get("allow", {})
    closed = [a.name for a in _registry.REGISTRY.values() if not a.inbound and a.name != _base.CLAUDE]
    rows = ["| Отправитель | Может писать |", "|---|---|",
            "| Claude Code, владелец (через team_bridge и «Хаб агентов») | всем, кроме "
            + ", ".join(f"`{n}`" for n in closed) + " |"]
    groups: dict = {}
    for sender in sorted(allow, key=lambda n: (_registry.REGISTRY[n].order if n in _registry.REGISTRY else 999, n)):
        key = tuple(sorted(allow[sender]))
        groups.setdefault(key, []).append(sender)
    for targets, senders in groups.items():
        who = ", ".join(f"`{n}`" for n in senders)
        what = ", ".join(f"`{t}`" for t in targets) if targets else "никому — только выполняют задачи"
        rows.append(f"| {who} | {what} |")
    return "\n".join(rows)

def check_route(sender: str, target: str, depth: int, rules: Optional[dict] = None) -> None:
    """Бросает HubError, если правила запрещают отправку."""
    rules = rules or load_rules()
    sender = _base._canon(sender)
    target = _base._canon(target)
    if (target in (_base.CLAUDE, "claude_code", "claude-code") or target.startswith("claude")) and sender not in _base.HUMAN_SENDERS:
        raise _base.HubError("Писать Claude Code через мост другим агентам нельзя: Claude Code вызывается только человеком (владельцем).")
    if target in (_base.ANTIGRAVITY_MAIN, "antigravity-main", "antigravity_owner"):
        raise _base.HubError(
            "Писать в основной Antigravity (личный ассистент владельца) через мост нельзя, как и в Claude Code — "
            "отправляйте задачи в antigravity (Antigravity Jio)."
        )
    if target not in _registry.AGENTS:
        raise _base.HubError(f"Неизвестный агент «{target}». Есть: {', '.join(sorted(_registry.AGENTS))}.")
    if sender not in _base.HUMAN_SENDERS and sender not in _registry.AGENTS:
        raise _base.HubError(f"Неизвестный отправитель «{sender}».")
    if sender == target:
        raise _base.HubError("Нельзя отправить задачу самому себе.")
    if sender in _registry.EXECUTE_ONLY:
        raise _base.HubError(f"«{sender}» только исполняет задачи и писать другим не может.")
    if target not in allowed_targets(sender, rules):
        raise _base.HubError(f"Правила не разрешают «{sender}» писать «{target}».")
    max_depth = int(rules.get("max_depth", 3))
    if depth > max_depth:
        raise _base.HubError(f"Слишком длинная цепочка пересылок ({depth} > {max_depth}). Решите задачу сами.")
    if sender not in _base.HUMAN_SENDERS:
        per_hour = int(rules.get("per_sender_per_hour", 30))
        if _journal._count_recent(sender, 3600) >= per_hour:
            raise _base.HubError(f"Предел «{sender}»: не больше {per_hour} сообщений в час.")
