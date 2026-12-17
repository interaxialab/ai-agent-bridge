"""Журнал моста: log/ГГГГ-ММ-ДД.jsonl, последние записи, сквозной номер задачи и дерево цепочки."""

from __future__ import annotations

import json
import os
import re
import time

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path


def _log_path(ts: float) -> str:
    os.makedirs(_paths.LOG_DIR, exist_ok=True)
    return os.path.join(_paths.LOG_DIR, time.strftime("%Y-%m-%d", time.localtime(ts)) + ".jsonl")


def _log(event: dict) -> None:
    event.setdefault("ts", time.time())
    with open(_log_path(event["ts"]), "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def _count_recent(sender: str, seconds: int) -> int:
    now = time.time()
    n = 0
    for day_ts in (now, now - 86400):
        p = _log_path(day_ts)
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if e.get("event") == "send" and e.get("from") == sender and now - e.get("ts", 0) < seconds:
                    n += 1
    return n


def recent(limit: int = 20) -> list:
    p = _log_path(time.time())
    if not os.path.exists(p):
        return []
    rows = []
    with open(p, encoding="utf-8") as f:
        for l in f:
            if not l.strip():
                continue
            try:
                rows.append(json.loads(l))
            except Exception:
                continue
    return rows[-limit:]


def format_log_event(e: dict) -> str:
    """Форматирует любую запись из журнала agent_hub/*.jsonl без падения на served/fallback/improve."""
    ev = e.get("event")
    eid = e.get("id") or ""
    if ev == "send":
        depth = e.get("depth")
        depth_part = f" (шаг {depth})" if depth is not None else ""
        prompt = (e.get("prompt") or "").replace("\r", " ").replace("\n", " ")[:100]
        role_part = f" [роль {e['role']}]" if e.get("role") else ""
        task_part = f" (задача {e['task']})" if e.get("task") and e.get("task") != eid else ""
        return f"{eid}  {e.get('from', '?')} → {e.get('to', '?')}{depth_part}{role_part}{task_part}: {prompt}"
    if ev == "result":
        return f"{eid}  {e.get('status', '?')}, {e.get('seconds')} с → {e.get('file') or ''}"
    if ev == "served":
        return f"{eid}  served → {e.get('label') or e.get('agent') or '?'}"
    if ev == "fallback":
        reason = (e.get("reason") or "").replace("\r", " ").replace("\n", " ")[:120]
        return f"{eid}  fallback {e.get('failed') or '?'}: {reason}"
    if ev == "retry":
        return f"{eid}  повтор {e.get('attempt')} {e.get('agent') or '?'} ({e.get('kind')}): {(e.get('reason') or '')[:160]}"
    if ev == "improve":
        return f"improve  {e.get('by') or '?'} ({e.get('seconds')} с)"
    return f"{eid or ev or 'event'}  {json.dumps(e, ensure_ascii=False)[:120]}"


def _log_files(days: int = 31) -> list:
    if not os.path.isdir(_paths.LOG_DIR):
        return []
    names = sorted((n for n in os.listdir(_paths.LOG_DIR) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.jsonl", n)), reverse=True)
    return [os.path.join(_paths.LOG_DIR, n) for n in names[:days]]


def task_events(ref: str, days: int = 31) -> list:
    """Все записи журнала одной задачи. ref — номер задачи или номер любого её сообщения."""
    events = []
    for path in _log_files(days):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if ref in line:
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        continue
    task = ref
    for e in events:
        if e.get("id") == ref and e.get("task"):
            task = e["task"]
            break
    if task != ref:
        return task_events(task, days)
    rows = [e for e in events if e.get("task") == task or e.get("id") == task]
    ids = {e.get("id") for e in rows}
    # served/fallback пишутся без task — берём их по id сообщений задачи
    for path in _log_files(days):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if any(i and i in line for i in ids):
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("id") in ids and e not in rows:
                        rows.append(e)
    return sorted(rows, key=lambda e: e.get("ts", 0))


def format_task_chain(ref: str, days: int = 31) -> str:
    """Дерево задачи: кто кому писал, роль, модель, статус, время и файл ответа."""
    events = task_events(ref, days)
    sends = [e for e in events if e.get("event") == "send"]
    if not sends:
        return f"Задача {ref} не найдена в журнале за {days} дн."
    by_id = {e["id"]: {"send": e, "served": None, "result": None, "fallback": []} for e in sends}
    for e in events:
        node = by_id.get(e.get("id"))
        if not node:
            continue
        if e.get("event") == "served":
            node["served"] = e
        elif e.get("event") == "result":
            node["result"] = e
        elif e.get("event") in ("fallback", "retry"):
            node["fallback"].append(e)
    children: dict = {}
    roots = []
    for e in sends:
        par = e.get("parent")
        (children.setdefault(par, []) if par in by_id else roots).append(e["id"])
    task = sends[0].get("task") or sends[0]["id"]
    lines = [f"Задача {task}: {len(sends)} сообщ."]

    def walk(mid: str, level: int) -> None:
        n = by_id[mid]
        s, r = n["send"], n["result"]
        label = (n["served"] or {}).get("label") or s.get("to")
        status = "выполняется" if not r else (f"{r.get('status')}, {r.get('seconds')} с")
        role = f" [роль {s['role']}]" if s.get("role") else ""
        when = time.strftime("%d.%m %H:%M:%S", time.localtime(s.get("ts", 0)))
        prompt = (s.get("prompt") or "").replace("\r", " ").replace("\n", " ")[:90]
        lines.append(f"{'  ' * level}- {when} {s.get('from')} → {label}{role}: {status} — {prompt}")
        for fb in n["fallback"]:
            if fb.get("event") == "retry":
                lines.append(f"{'  ' * level}    повтор {fb.get('attempt')} ({fb.get('kind')}): {(fb.get('reason') or '')[:100]}")
            else:
                lines.append(f"{'  ' * level}    запасной вариант: {fb.get('failed')} — {(fb.get('reason') or '')[:100]}")
        if r and r.get("file"):
            lines.append(f"{'  ' * level}    ответ: {r['file']}")
        for c in children.get(mid, []):
            walk(c, level + 1)

    for root in roots:
        walk(root, 0)
    return "\n".join(lines)
