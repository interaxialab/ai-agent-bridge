"""
Чаты агентов для хаба: список существующих, последний чат хаба, ответ из существующего чата Antigravity.

DeepSeek   — все чаты DeepSeek Harness, в том числе из приложения (~/.dsh), продолжение в той же папке.
Hermes     — все чаты Hermes (hermes sessions list), продолжение --resume.
Antigravity— все чаты приложения (conversation_summaries.db), сообщение в чат и ожидание ответа.
Argon, Flow — всегда новый чат/проект.
"""
import glob
import json
import os
import re
import sqlite3
import subprocess
import time
from typing import Optional

import hub

REG_PATH = os.path.join(hub.HUB_DIR, "state", "chats.json")
import bridge_config as cfg  # noqa: E402  (корень мостов в sys.path добавляет hub)

_DSH_HOME = os.path.expanduser("~")
if not os.path.isdir(os.path.join(_DSH_HOME, ".dsh")) and os.path.isdir(os.path.join(str(cfg.DSH_HOME), ".dsh")):
    _DSH_HOME = str(cfg.DSH_HOME)
DSH_CACHE = os.path.join(_DSH_HOME, ".dsh", "storages", "session_projcache", "sessions")
JIO_AG_DIR = str(cfg.JIO_APP_DATA_DIR)
AG_DB = os.path.join(JIO_AG_DIR, "conversation_summaries.db")
AG_BRAIN = os.path.join(JIO_AG_DIR, "brain")
SUPPORTED = ("deepseek", "hermes", "antigravity")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ------------------------------------------------------------------ реестр чатов хаба

def _reg() -> dict:
    try:
        with open(REG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def remember(agent: str, chat_id: str, title: str, cwd: Optional[str] = None) -> None:
    if not chat_id:
        return
    reg = _reg()
    rows = [r for r in reg.get(agent, []) if r.get("id") != chat_id]
    old = next((r for r in reg.get(agent, []) if r.get("id") == chat_id), None)
    rows.insert(0, {"id": chat_id, "title": (old or {}).get("title") or title[:90], "ts": time.time(),
                    "cwd": cwd or (old or {}).get("cwd")})
    reg[agent] = rows[:50]
    os.makedirs(os.path.dirname(REG_PATH), exist_ok=True)
    tmp = REG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, REG_PATH)


def last_hub_chat(agent: str) -> Optional[dict]:
    rows = _reg().get(agent, [])
    return rows[0] if rows else None


# ------------------------------------------------------------------ списки чатов агентов

BRIDGE_PROJECT = "мост"


def project_of(path: Optional[str]) -> tuple:
    """(ключ проекта, название) по папке чата."""
    p = (path or "").strip().rstrip("\/")
    if not p:
        return "", "Без проекта"
    norm = os.path.normcase(os.path.normpath(p))
    if norm.startswith(os.path.normcase(os.path.normpath(hub.WORK_DIR))):
        return BRIDGE_PROJECT, "Мост (хаб)"
    if norm.startswith(os.path.normcase(os.path.normpath(os.environ.get("TEMP", "~~")))) or             norm.startswith(os.path.normcase(os.path.normpath(os.path.join(os.environ.get("LOCALAPPDATA", "~"), "Temp")))):
        return "", "Без проекта"
    return os.path.normpath(p), os.path.basename(os.path.normpath(p))


def _with_project(row: dict, path: Optional[str], extra: Optional[dict] = None) -> dict:
    key, name = project_of(path)
    row.update(project=key, project_name=name)
    row.update(extra or {})
    return row


def _ag_path(uris: str) -> str:
    from urllib.parse import unquote, urlparse
    try:
        arr = json.loads(uris or "[]")
    except ValueError:
        return ""
    if not arr:
        return ""
    u = urlparse(arr[0])
    path = unquote(u.path).lstrip("/")
    return os.path.normpath(path)


def list_chats(agent: str, limit: int = 80) -> list:
    """[{id, title, ts, project, project_name, cwd?, project_id?}] — свежие сверху."""
    reg = {r["id"]: r for r in _reg().get(agent, [])}
    if agent == "deepseek":
        rows = []
        for f in glob.glob(os.path.join(DSH_CACHE, "*.json")):
            try:
                with open(f, encoding="utf-8") as fh:
                    rec = json.load(fh).get("record", {})
            except (OSError, ValueError):
                continue
            sid = os.path.basename(f)[:-5]
            if not sid.startswith("session-"):
                continue
            title = ((rec.get("rows") or {}).get("title") or {}).get("val") or reg.get(sid, {}).get("title") or ""
            cwd = (rec.get("identity") or {}).get("cwd") or ""
            rows.append(_with_project({"id": sid, "title": title or "Без названия", "ts": os.path.getmtime(f),
                                       "cwd": cwd}, cwd))
        rows.sort(key=lambda r: r["ts"], reverse=True)
        return rows[:limit]
    if agent == "hermes":
        # база Hermes только на чтение: полные названия, папка и источник (Telegram, мост, приложение)
        db = os.path.join(os.path.dirname(os.path.dirname(hub.HERMES_EXE)), "state.db")
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            cur = con.execute(
                "SELECT id, title, COALESCE(last_activity_at, started_at), source, COALESCE(git_repo_root, cwd) "
                "FROM sessions WHERE COALESCE(archived,0)=0 AND COALESCE(hidden,0)=0 AND parent_session_id IS NULL "
                "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT ?", (limit,))
            where = {"oneshot": "мост", "telegram": "Telegram", "cli": "терминал", "desktop": "приложение"}
            rows = []
            for sid, title, ts, src, cwd in cur.fetchall():
                title = reg.get(sid, {}).get("title") or title or "Без названия"
                row = {"id": sid, "title": title, "ts": float(ts or 0), "where": where.get(src, src or ""),
                       "cwd": cwd}
                if src == "telegram" and not cwd:
                    rows.append(_with_project(row, None, {"project": "telegram", "project_name": "Telegram"}))
                else:
                    rows.append(_with_project(row, cwd))
            return rows
        finally:
            con.close()
    if agent == "antigravity":
        if not os.path.exists(AG_DB):
            return []
        con = sqlite3.connect(f"file:{AG_DB}?mode=ro", uri=True)
        try:
            cur = con.execute(
                "SELECT conversation_id, title, last_modified_time, workspace_uris, project_id "
                "FROM conversation_summaries "
                "WHERE (parent_conversation_id IS NULL OR parent_conversation_id = '') "
                "ORDER BY last_modified_time DESC LIMIT ?", (limit,))
            rows = []
            for cid, title, lm, uris, pid in cur.fetchall():
                try:
                    ts = time.mktime(time.strptime(str(lm)[:19], "%Y-%m-%d %H:%M:%S")) - time.timezone
                except ValueError:
                    ts = 0
                t = title or "Без названия"
                rows.append(_with_project({"id": cid, "title": t, "ts": ts, "project_id": pid or "",
                                           "subagent": t.startswith("Claude Request")}, _ag_path(uris)))
            return rows
        finally:
            con.close()
    if agent == "claude":
        try:
            import claude_client
            raw_chats = claude_client.list_chats(limit)
            rows = []
            for c in raw_chats:
                rows.append(_with_project({
                    "id": c["id"],
                    "title": c["title"],
                    "ts": c["updated_at"],
                    "cwd": c["cwd"]
                }, c["cwd"]))
            return rows
        except Exception as e:
            return []

    if agent == "argon":
        return [
            {"id": "new", "title": "[+] Новый чат (Gemini Task Mode)", "project": "gemini", "project_name": "Google Gemini", "ts": time.time()},
            {"id": "current", "title": "[->] Текущий активный диалог в окне Gemini", "project": "gemini", "project_name": "Google Gemini", "ts": time.time() - 1}
        ]
    return []


def list_projects(chats: list) -> list:
    """Проекты из списка чатов: свежие сверху."""
    seen = {}
    for c in chats:
        k = c.get("project", "")
        if k not in seen:
            seen[k] = {"key": k, "name": c.get("project_name") or "Без проекта", "count": 0, "ts": c.get("ts", 0),
                       "project_id": c.get("project_id") or "",
                       "path": k if k not in ("", BRIDGE_PROJECT, "telegram") else ""}
        seen[k]["count"] += 1
        if not seen[k]["project_id"] and c.get("project_id"):
            seen[k]["project_id"] = c["project_id"]
    return sorted(seen.values(), key=lambda p: p["ts"], reverse=True)


# ------------------------------------------------------------------ какой чат создала последняя задача

def newest_after(agent: str, since: float, cwd: Optional[str] = None) -> Optional[dict]:
    """Чат, созданный агентом после since (задачи одного агента идут по очереди)."""
    try:
        rows = list_chats(agent, 10)
        for r in rows:
            if r["ts"] >= since - 5 and (agent != "deepseek" or not cwd or
                                          os.path.normcase(r.get("cwd") or "") == os.path.normcase(cwd)):
                return r
    except Exception:  # noqa: BLE001 — не нашли чат: просто не запомним
        return None
    return None


# ------------------------------------------------------------------ существующий чат Antigravity

def antigravity_chat(conv_id: str, prompt: str, timeout: int = 900) -> str:
    """Пишет в существующий чат Antigravity и ждёт финального ответа модели в его журнале."""
    import sys
    sys.path.insert(0, str(cfg.CLAUDE_BRIDGE_DIR))
    import antigravity_client
    logs_dir = os.path.join(AG_BRAIN, conv_id, ".system_generated", "logs")

    def lines():
        # transcript_full.jsonl — те же строки без обрезки длинных ответов («<truncated N bytes>»)
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            try:
                with open(os.path.join(logs_dir, name), encoding="utf-8", errors="replace") as f:
                    return [l for l in f if l.strip()]
            except OSError:
                continue
        return []

    before = len(lines())
    antigravity_client.send_chat_message(content=prompt, title="Хаб агентов", recipient_id=conv_id)
    start, stable, last = time.time(), 0, ""
    while time.time() - start < timeout:
        cur = lines()
        new = cur[before:]
        if new:
            try:
                obj = json.loads(new[-1])
            except ValueError:
                obj = {}
            if obj.get("source") == "MODEL" and obj.get("type") == "PLANNER_RESPONSE" \
                    and obj.get("content") and not obj.get("tool_calls"):
                if obj["content"] == last:
                    stable += 1
                else:
                    stable, last = 1, obj["content"]
                if stable >= 3:
                    return last.strip()
            else:
                stable = 0
        time.sleep(2)
    if last:
        return last.strip()
    raise hub.HubError(f"Antigravity не ответил в чате за {timeout} с (сообщение доставлено, ответ смотрите в приложении).")
