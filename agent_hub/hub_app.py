"""
Хаб агентов — локальное приложение моста agent_hub.

Запуск:  python hub_app.py         (откроет браузер)
Адрес:   http://127.0.0.1:8765/?t=<пропуск>   — сервер слушает только этот компьютер,
         запросы к /api без пропуска отклоняются (чужая вкладка браузера не сможет ничего сделать).
"""
import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HUB_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HUB_DIR)
import hub  # noqa: E402
import hidden_desktop  # noqa: E402  (корень мостов в sys.path добавляет hub)
import keyring_hub  # noqa: E402
import improver  # noqa: E402
import sessions_hub  # noqa: E402

PORT = int(os.environ.get("HUB_APP_PORT", "8765"))
TOKEN = secrets.token_urlsafe(18)
UI_PATH = os.path.join(HUB_DIR, "ui", "index.html")

# Карточки агентов — из реестра agents/ (порядок, имя, подпись, цвет).
AGENT_META = {a.name: {"title": a.title or a.name, "kind": a.app_kind, "color": a.color}
              for a in hub.REGISTRY.values() if a.in_app}

JOBS = {}
JOBS_LOCK = threading.Lock()


# ------------------------------------------------------------------ состояние

def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


_PROC_CACHE = {"t": 0, "names": set()}


def _processes() -> set:
    if time.time() - _PROC_CACHE["t"] < 10:
        return _PROC_CACHE["names"]
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=8,
                             encoding="cp866", errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        names = {line.split('","')[0].strip('"').lower() for line in out.splitlines() if line}
    except Exception:
        names = set()
    _PROC_CACHE.update(t=time.time(), names=names)
    return names


def agent_status(name: str) -> dict:
    procs = _processes()
    if name == "deepseek":
        ok = os.path.isfile(hub.DSH_EXE)
        return {"online": ok, "detail": "запуск без окна" if ok else "DeepSeek Harness не найден"}
    if name in ("codex", "codex_jio"):
        home = hub.cfg.CODEX_HOME if name == "codex" else hub.cfg.CODEX_JIO_HOME
        ok = hub.cfg.CODEX_EXE.is_file() and (home / "auth.json").is_file()
        return {"online": ok, "detail": "запуск без окна" if ok else "Codex не установлен или нет входа в ChatGPT"}
    if name == "hermes":
        ok = os.path.isfile(hub.HERMES_EXE)
        gw = any(p.startswith("hermes") for p in procs)
        return {"online": ok, "detail": ("Telegram-шлюз работает" if gw else "Telegram-шлюз не запущен") if ok
                else "Hermes не найден"}
    if name == "antigravity":
        sys.path.insert(0, str(hub.cfg.CLAUDE_BRIDGE_DIR))
        import antigravity_client
        ok = antigravity_client.is_jio_running()
        return {"online": ok, "detail": "Antigravity Jio открыт" if ok else "откройте ярлык «Antigravity Jio»"}
    if name == "argon":
        ok = _port_open(9222)
        return {"online": ok, "detail": "приложение Gemini на связи" if ok else "приложение Gemini закрыто — мост откроет его сам",
                "can_start": not ok}
    if name == "flow":
        ok = _port_open(9223)
        return {"online": ok, "detail": "окно Flow открыто" if ok else "окно Flow откроется при задаче"}
    return {"online": False, "detail": ""}


def _day_events(days: int = 1) -> list:
    out = []
    now = time.time()
    for d in range(days):
        p = hub._log_path(now - 86400 * d)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    return out


def usage_today() -> dict:
    start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    ev = [e for e in _day_events(1) if e.get("ts", 0) >= start]
    by_agent, by_label, errors, last = {}, {}, {}, {}
    for e in ev:
        if e.get("event") == "result":
            to = e.get("to")
            a = by_agent.setdefault(to, {"ok": 0, "error": 0, "seconds": 0.0})
            a["ok" if e.get("status") == "ok" else "error"] += 1
            a["seconds"] += float(e.get("seconds") or 0)
            last[to] = {"ts": e.get("ts"), "status": e.get("status"), "seconds": e.get("seconds")}
            if e.get("status") != "ok":
                errors[to] = (e.get("answer") or "")[:300]
        elif e.get("event") == "served":
            by_label[e.get("label")] = by_label.get(e.get("label"), 0) + 1
        elif e.get("event") == "fallback":
            k = e.get("failed")
            by_label.setdefault(k, by_label.get(k, 0))
    return {"by_agent": by_agent, "by_label": by_label, "errors": errors, "last": last}


def state() -> dict:
    rules = hub.load_rules()
    use = usage_today()
    cds = hub._cooldowns()
    limits = rules.get("daily_limits", {})
    agents = []
    off = hub.owner("load_rules").disabled_agents(rules)
    for name in (n for n in AGENT_META if n not in off):
        chain = hub.model_chain(name, rules) if name not in hub.EXECUTE_ONLY else [None]
        models = []
        for m in chain:
            label = hub._cd_key(name, m)
            model = (m or {}).get("model")
            models.append({"label": label, "model": model or "по умолчанию агента",
                           "provider": (m or {}).get("provider"),
                           "used": use["by_label"].get(label, 0),
                           "limit": limits.get(model) if model else None,
                           "cooldown_until": cds.get(label)})
        agents.append({
            "id": name, **AGENT_META[name], "about": hub.AGENTS[name], **agent_status(name),
            "execute_only": name in hub.EXECUTE_ONLY,
            "models": models,
            "cooldown_until": cds.get(name),
            "today": use["by_agent"].get(name, {"ok": 0, "error": 0, "seconds": 0}),
            "last": use["last"].get(name), "last_error": use["errors"].get(name),
            "fallback_agents": (rules.get("fallback", {}).get("agents", {}) or {}).get(name, []),
            "sent_last_hour": hub._count_recent(name, 3600),
        })
    acc = (rules.get("accounts", {}) or {})
    no_sub = hub._no_subscription_emails(acc)
    disabled_emails = hub._disabled_emails(acc)
    argon_idx = hub._active_account_index(acc, "argon_list", "argon")
    cur = next((x for x in acc.get("argon_list", []) if argon_idx is not None and x.get("index") == int(argon_idx)), None)
    flow_idx = hub._active_account_index(acc, "flow_list", "flow")
    flow_list = acc.get("flow_list") or []
    cur_flow = next((x for x in flow_list if flow_idx is not None and x.get("index") == int(flow_idx)), None)
    for ag in agents:
        if ag["id"] == "argon":
            if cur:
                tag = " · аккаунт: " if hub._entry_has_subscription(cur, no_sub, disabled_emails) else " · аккаунт (беспл. лимит): "
                ag["detail"] += tag + (cur.get("name") or cur.get("email"))
            elif acc.get("argon_list"):
                ag["detail"] += " · нет доступных аккаунтов"
            else:
                ag["detail"] += f" · аккаунт: /u/{acc.get('argon', 0)}"
        elif ag["id"] == "flow":
            if cur_flow:
                tag = " · аккаунт: " if hub._entry_has_subscription(cur_flow, no_sub, disabled_emails) else " · аккаунт (беспл. лимит): "
                ag["detail"] += tag + (cur_flow.get("name") or cur_flow.get("email"))
            elif flow_list:
                disabled_f = [x.get("email") or x.get("name") for x in flow_list if hub._entry_is_disabled(x, disabled_emails)]
                ag["detail"] += " · отключено (" + (", ".join(disabled_f[:2]) or "нет доступных") + ")"
    return {
        "agents": agents,
        "allow": rules.get("allow", {}),
        "per_sender_per_hour": rules.get("per_sender_per_hour", 30),
        "max_depth": rules.get("max_depth", 3),
        "cooldown_minutes": rules.get("fallback", {}).get("cooldown_minutes", 30),
        "model_options": rules.get("model_options", {}),
        "accounts": rules.get("accounts", {"argon": 1}),
        "pipelines": rules.get("pipelines", []),
        "improver": {"engine": (rules.get("improver") or {}).get("engine", "auto"),
                     "model": (rules.get("improver") or {}).get("model", "gemini-3.5-flash-lite"),
                     "has_key": bool(keyring_hub.candidates("hub", "google"))},
        "keys": keyring_hub.summary(),
        "keys_path": _keys_source(),
        "cooldowns": cds,
        "now": time.time(),
    }


def log_items(limit: int = 80) -> list:
    ev = _day_events(3)
    sends = {e["id"]: e for e in ev if e.get("event") == "send" and e.get("id")}
    served = {e["id"]: e.get("label") for e in ev if e.get("event") == "served"}
    per_task: dict = {}
    for s in sends.values():
        t = s.get("task") or s["id"]
        per_task[t] = per_task.get(t, 0) + 1
    items = []
    for e in ev:
        if e.get("event") == "result":
            s = sends.get(e.get("id"), {})
            items.append({"id": e.get("id"), "ts": e.get("ts"), "from": e.get("from"), "to": e.get("to"),
                          "status": e.get("status"), "seconds": e.get("seconds"),
                          "prompt": (s.get("prompt") or "")[:600], "answer": (e.get("answer") or "")[:1500],
                          "served": served.get(e.get("id")),
                          "task": s.get("task") or e.get("id"),
                          "chain": per_task.get(s.get("task") or e.get("id"), 1)})
        elif e.get("event") == "fallback":
            items.append({"id": e.get("id"), "ts": e.get("ts"), "from": e.get("from"), "to": e.get("to"),
                          "status": "fallback", "answer": f"{e.get('failed')}: {(e.get('reason') or '')[:300]}"})
    items.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    return items[:limit]


# ------------------------------------------------------------------ изменения

def save_rules(mutate) -> dict:
    with hub.resource_lock("rules", wait_seconds=30, who="hub_app"):
        rules = hub.load_rules()
        mutate(rules)
        tmp = hub.RULES_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rules, f, ensure_ascii=False, indent=2)
        os.replace(tmp, hub.RULES_PATH)
    return rules


def set_models(agent: str, chain: list) -> None:
    if agent == "antigravity":
        clean = [{"provider": "antigravity", "model": hub.ANTIGRAVITY_MODEL}]
    else:
        clean = [{"provider": (m.get("provider") or "").strip(), "model": (m.get("model") or "").strip()}
                 for m in chain if (m.get("model") or "").strip()]
        clean = [{k: v for k, v in m.items() if v} for m in clean]

    def mut(r):
        r.setdefault("fallback", {}).setdefault("models", {})[agent] = clean
        if clean:
            r.setdefault("models", {})[agent] = clean[0]
        else:
            r.get("models", {}).pop(agent, None)
    save_rules(mut)


def set_allow(allow: dict) -> None:
    valid = set(hub.AGENTS)
    clean = {}
    for s, targets in allow.items():
        if s not in valid:
            continue
        clean[s] = [] if s in hub.EXECUTE_ONLY else sorted({t for t in targets if t in valid and t != s})
    save_rules(lambda r: r.__setitem__("allow", clean))


def set_fallback_agents(agent: str, order: list) -> None:
    order = [a for a in order if a in hub.AGENTS and a not in hub.EXECUTE_ONLY and a != agent]
    save_rules(lambda r: r.setdefault("fallback", {}).setdefault("agents", {}).__setitem__(agent, order))


def set_settings(d: dict) -> None:
    def mut(r):
        if "per_sender_per_hour" in d:
            r["per_sender_per_hour"] = max(1, int(d["per_sender_per_hour"]))
        if "max_depth" in d:
            r["max_depth"] = max(1, min(6, int(d["max_depth"])))
        if "cooldown_minutes" in d:
            r.setdefault("fallback", {})["cooldown_minutes"] = max(1, float(d["cooldown_minutes"]))
        if "argon_account" in d:
            r.setdefault("accounts", {})["argon"] = max(0, int(d["argon_account"]))
        if "flow_account" in d:
            r.setdefault("accounts", {})["flow"] = max(0, int(d["flow_account"]))
        if "toggle_subscription" in d and isinstance(d["toggle_subscription"], dict):
            ts = d["toggle_subscription"]
            agent_key = "flow_list" if ts.get("agent") == "flow" else "argon_list"
            has_sub = bool(ts.get("has_subscription"))
            acc = r.setdefault("accounts", {})
            entries = acc.setdefault(agent_key, [])
            no_sub = [str(e).strip().lower() for e in (acc.get("no_subscription_emails") or []) if str(e or "").strip()]
            toggled_email = None
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if entry.get("index") is not None and ts.get("index") is not None and int(entry["index"]) == int(ts["index"]):
                    entry["has_subscription"] = has_sub
                    if has_sub:
                        entry.pop("subscription_note", None)
                    else:
                        entry["subscription_note"] = time.strftime("Подписка отключена (%Y-%m-%d)")
                    if entry.get("email"):
                        toggled_email = entry["email"].strip().lower()
            if toggled_email:
                # Синхронизируем один и тот же email во втором списке и в no_subscription_emails
                for other_key in ("argon_list", "flow_list"):
                    for entry in acc.get(other_key, []):
                        if isinstance(entry, dict) and (entry.get("email") or "").strip().lower() == toggled_email:
                            entry["has_subscription"] = has_sub
                            if has_sub:
                                entry.pop("subscription_note", None)
                            else:
                                entry["subscription_note"] = time.strftime("Подписка отключена (%Y-%m-%d)")
                if has_sub:
                    no_sub = [e for e in no_sub if e != toggled_email]
                elif toggled_email not in no_sub:
                    no_sub.append(toggled_email)
                acc["no_subscription_emails"] = no_sub
            if agent_key == "argon_list":
                active_idx = hub._active_account_index(acc, "argon_list", "argon")
                if active_idx is not None:
                    acc["argon"] = active_idx
            else:
                active_idx = hub._active_account_index(acc, "flow_list", "flow")
                if active_idx is not None:
                    acc["flow"] = active_idx
        if "improver_engine" in d or "improver_model" in d:
            imp = r.setdefault("improver", {})
            if d.get("improver_engine") in ("auto", "argon"):
                imp["engine"] = d["improver_engine"]
            if (d.get("improver_model") or "").strip():
                imp["model"] = d["improver_model"].strip()
        if "daily_limits" in d:
            r["daily_limits"] = {k: int(v) for k, v in d["daily_limits"].items() if str(v).strip()}
    save_rules(mut)


def set_pipelines(items: list) -> None:
    clean = []
    for p in items[:20]:
        steps = [{"agent": s.get("agent"), "instruction": (s.get("instruction") or "")[:2000]}
                 for s in p.get("steps", []) if s.get("agent") in hub.AGENTS][:4]
        if (p.get("name") or "").strip() and steps:
            clean.append({"name": p["name"].strip()[:60], "steps": steps})
    save_rules(lambda r: r.__setitem__("pipelines", clean))


def clear_cooldown(label: str) -> None:
    data = hub._cooldowns()
    data.pop(label, None)
    os.makedirs(os.path.dirname(hub.COOLDOWN_PATH), exist_ok=True)
    with open(hub.COOLDOWN_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f)


# ---- ключи

def _keys_source() -> str:
    import local_secrets
    return local_secrets.keys_source()


def _keys_doc() -> dict:
    import local_secrets
    return {"keys": local_secrets.load_keys()}


def _keys_save(doc: dict) -> None:
    import local_secrets  # пишет только в зашифрованное хранилище (secret_store)
    local_secrets.save_keys(doc.get("keys", []))


def _filled(doc):
    return [(i, k) for i, k in enumerate(doc.get("keys", [])) if (k.get("key") or "").strip()]


def keys_add(d: dict) -> None:
    key = (d.get("key") or "").strip()
    if len(key) < 10 or any(c.isspace() for c in key):
        raise ValueError("Ключ выглядит неполным.")
    purpose = (d.get("purpose") or "").strip()
    if not purpose:
        raise ValueError("Укажите, для кого ключ.")
    doc = _keys_doc()
    rows = doc.setdefault("keys", [])
    if any((k.get("key") or "").strip() == key for k in rows):
        raise ValueError("Такой ключ уже есть.")
    rows.append({"purpose": purpose, "provider": d.get("provider") or "google", "key": key,
                 "paid": bool(d.get("paid")), "note": (d.get("note") or "")[:80]})
    _keys_save(doc)


def keys_update(index: int, d: dict) -> None:
    doc = _keys_doc()
    filled = _filled(doc)
    if not 0 <= index < len(filled):
        raise ValueError("Нет такого ключа.")
    i, row = filled[index]
    if d.get("delete"):
        doc["keys"].pop(i)
    else:
        for f in ("purpose", "note", "provider"):
            if f in d:
                row[f] = str(d[f])[:80]
        if "paid" in d:
            row["paid"] = bool(d["paid"])
        if d.get("reset_bad"):
            bad = keyring_hub._bad()
            bad.pop(keyring_hub._fp(row["key"].strip()), None)
            with open(keyring_hub.BAD_PATH, "w", encoding="utf-8") as f:
                json.dump(bad, f)
    _keys_save(doc)


def keys_test(index: int) -> dict:
    doc = _keys_doc()
    filled = _filled(doc)
    if not 0 <= index < len(filled):
        raise ValueError("Нет такого ключа.")
    row = filled[index][1]
    key, provider = row["key"].strip(), row.get("provider") or "google"
    try:
        if provider == "google":
            req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                         headers={"x-goog-api-key": key})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
            names = [m["name"].split("/")[-1] for m in data.get("models", [])
                     if "generateContent" in m.get("supportedGenerationMethods", [])]
            return {"ok": True, "text": f"Ключ рабочий, доступно моделей: {len(names)}", "models": names}
        if provider == "deepseek":
            req = urllib.request.Request("https://api.deepseek.com/user/balance",
                                         headers={"Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
            bal = ", ".join(f"{b.get('total_balance')} {b.get('currency')}" for b in data.get("balance_infos", []))
            return {"ok": True, "text": f"Ключ рабочий. Баланс: {bal or 'нет данных'}"}
        return {"ok": False, "text": f"Проверка для «{provider}» не умею."}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        if any(k in body.lower() for k in keyring_hub.INVALID_KEYS) or e.code in (400, 401, 403):
            keyring_hub.mark_bad(key, f"{e.code} {body}")
            return {"ok": False, "text": f"Ключ не принят ({e.code}). Помечен нерабочим."}
        return {"ok": False, "text": f"Ответ {e.code}: {body}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "text": f"Нет связи: {e}"}


def keys_apply_hermes() -> str:
    r = subprocess.run([sys.executable, os.path.join(HUB_DIR, "hub_cli.py"), "keys", "apply-hermes"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return (r.stdout + r.stderr).strip()


def detect_argon_accounts(max_n: int = 15) -> list:
    """Определяет аккаунты Argon из профилей Chrome (Local State) или обходом /u/0…/u/N."""
    found_profiles = hub.detect_chrome_profiles()
    if found_profiles:
        def mut_profiles(r):
            acc = r.setdefault("accounts", {})
            acc["argon_list"] = found_profiles
            active_idx = hub._active_account_index(acc, "argon_list", "argon")
            if active_idx is not None:
                acc["argon"] = active_idx
            else:
                valid_indices = {int(x["index"]) for x in found_profiles}
                if int(acc.get("argon", 0)) not in valid_indices:
                    acc["argon"] = 0
        save_rules(mut_profiles)
        return found_profiles

    import re as _re
    from playwright.sync_api import sync_playwright
    if not hub.ensure_gemini_running():
        raise ValueError("Не удалось запустить Chrome-профиль Argon.")
    found = []
    with hub.resource_lock("gemini_app", wait_seconds=600, who="hub_app detect accounts"):
        with sync_playwright() as p:
            br = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
            pages = [pg for c in br.contexts for pg in c.pages if "gemini.google" in pg.url]
            if not pages:
                raise ValueError("В приложении Gemini не открыта страница Gemini.")
            page = pages[0]
            back = page.url
            try:
                for i in range(max_n):
                    page.goto(f"https://gemini.google.com/u/{i}/app", wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2500)
                    m = _re.search(r"/u/(\d+)/", page.url)
                    real = int(m.group(1)) if m else 0
                    if real != i:
                        break  # такого номера нет — Google вернул на /u/0
                    label = page.evaluate("""() => {
                        for (const el of document.querySelectorAll('[aria-label]')) {
                            const t = el.getAttribute('aria-label');
                            if (t && t.includes('@')) return t;
                        }
                        return '';
                    }""")
                    em = _re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", label or "")
                    nm = _re.search(r":\s*([^(]+)\(", label or "")
                    found.append({"index": i, "email": em.group(0) if em else "",
                                  "name": (nm.group(1).strip() if nm else "")})
            finally:
                try:
                    page.goto(back, wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass
    def mut(r):
        r.setdefault("accounts", {})["argon_list"] = found
    save_rules(mut)
    return found


def detect_flow_accounts() -> list:
    """Читает профили Google Flow из C:\\FlowStudioData\\Local State, сохраняя флаги подписки."""
    found_profiles = hub.detect_flow_profiles()
    if found_profiles:
        def mut_flow(r):
            acc = r.setdefault("accounts", {})
            acc["flow_list"] = found_profiles
            active_idx = hub._active_account_index(acc, "flow_list", "flow")
            if active_idx is not None:
                acc["flow"] = active_idx
        save_rules(mut_flow)
    return found_profiles


def open_flow_window() -> str:
    sys.path.insert(0, str(hub.cfg.GEMINI_BRIDGE_DIR))
    from flow_bridge import GoogleFlowBridge
    GoogleFlowBridge().ensure_flow_studio_running()
    hidden_desktop.show_detached()
    return "Окно Flow открыто на столе агентов; вернуться — кнопкой вверху. Аккаунт меняется там: аватар справа сверху → другой аккаунт."


# ------------------------------------------------------------------ задачи

def _job_update(jid, **kw):
    with JOBS_LOCK:
        JOBS[jid].update(kw)


def _run_job(jid: str, steps: list, task: str, opts: dict):
    answers = []
    try:
        for i, st in enumerate(steps):
            _job_update(jid, step=i, status="running")
            if i > 0 and st["agent"] == "flow":
                prompt = answers[-1]  # Flow получает готовое описание сцены без обвязки
            elif i == 0:
                prompt = (st.get("instruction") + "\n\n" if st.get("instruction") else "") + task
            else:
                prev = steps[i - 1]["agent"]
                prompt = ((st.get("instruction") or "Проверь и улучши результат предыдущего агента. "
                           "Верни итоговый вариант целиком.") +
                          f"\n\nИсходная задача:\n{task}\n\nРезультат агента «{prev}»:\n{answers[-1]}")
            kw = {"sender": hub.USER, "depth": 1, "timeout": int(opts.get("timeout") or 900)}
            if st["agent"] == "flow":
                kw.update(aspect_ratio=opts.get("aspect_ratio") or "9:16", save_as=opts.get("save_as") or None)
            agent, chat = st["agent"], (st.get("chat") or "new")
            chat_cwd, chat_title = st.get("chat_cwd") or None, st.get("chat_title") or ""
            if chat == "last":
                last = sessions_hub.last_hub_chat(agent)
                chat = last["id"] if last else "new"
                chat_cwd = (last or {}).get("cwd")
                chat_title = (last or {}).get("title") or ""
            if agent in sessions_hub.SUPPORTED and chat != "new":
                if agent == "antigravity":
                    kw["conversation_id"] = chat
                else:
                    kw["session"] = chat
                    if agent == "deepseek" and chat_cwd:
                        kw["cwd"] = chat_cwd
            proj_path = st.get("project_path") or ""
            if agent in sessions_hub.SUPPORTED and chat == "new":
                # новый чат — в выбранном проекте: папка для DeepSeek/Hermes, проект приложения для Antigravity
                if agent == "antigravity" and st.get("project_id"):
                    kw["project_id"] = st["project_id"]
                elif agent != "antigravity" and proj_path and os.path.isdir(proj_path):
                    kw["cwd"] = proj_path
            t_start = time.time()
            ans = asyncio.run(hub.ask(agent, prompt, **kw))
            if agent in sessions_hub.SUPPORTED:
                if chat == "new":
                    wd = kw.get("cwd") or os.path.join(hub.WORK_DIR, agent)
                    got = sessions_hub.newest_after(agent, t_start, wd if agent == "deepseek" else None)
                    if got:
                        sessions_hub.remember(agent, got["id"], task, got.get("cwd"))
                else:
                    sessions_hub.remember(agent, chat, chat_title or task, chat_cwd)
            answers.append(ans)
            with JOBS_LOCK:
                JOBS[jid]["results"].append({"agent": st["agent"], "ok": True, "text": ans})
        _job_update(jid, status="done", finished=time.time())
    except Exception as e:  # noqa: BLE001
        with JOBS_LOCK:
            JOBS[jid]["results"].append({"agent": steps[len(answers)]["agent"], "ok": False, "text": str(e)})
        _job_update(jid, status="error", finished=time.time())


def start_job(d: dict) -> str:
    task = (d.get("task") or "").strip()
    steps = d.get("steps") or []
    steps = [{"agent": s["agent"], "instruction": (s.get("instruction") or "")[:4000],
              "chat": str(s.get("chat") or "new")[:200], "chat_cwd": s.get("chat_cwd"),
              "chat_title": (s.get("chat_title") or "")[:120],
              "project_path": (s.get("project_path") or "")[:500], "project_id": (s.get("project_id") or "")[:80]}
             for s in steps if s.get("agent") in hub.AGENTS][:4]
    if not steps:
        raise ValueError("Выберите агента.")
    if not task and not steps[0]["instruction"].strip():
        raise ValueError("Напишите задачу или указание первому шагу.")
    jid = time.strftime("%H%M%S") + secrets.token_hex(2)
    with JOBS_LOCK:
        JOBS[jid] = {"id": jid, "task": task, "steps": steps, "status": "queued", "step": 0,
                     "results": [], "started": time.time()}
    threading.Thread(target=_run_job, args=(jid, steps, task, d), daemon=True).start()
    return jid


# ------------------------------------------------------------------ HTTP

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        return secrets.compare_digest(self.headers.get("X-Hub-Token") or "", TOKEN)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200_000:
            raise ValueError("Слишком большой запрос.")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(UI_PATH, encoding="utf-8") as f:
                return self._send(200, f.read().encode("utf-8"), "text/html; charset=utf-8")
        if not self._authed():
            return self._send(403, {"error": "нет пропуска"})
        try:
            if path == "/api/state":
                return self._send(200, state())
            if path == "/api/log":
                return self._send(200, log_items())
            if path == "/api/jobs":
                with JOBS_LOCK:
                    jobs = sorted(JOBS.values(), key=lambda j: j["started"], reverse=True)[:20]
                return self._send(200, jobs)
            if path == "/api/chats":
                from urllib.parse import parse_qs, urlparse
                agent = (parse_qs(urlparse(self.path).query).get("agent") or [""])[0]
                if agent not in sessions_hub.SUPPORTED:
                    return self._send(200, {"chats": [], "last": None})
                chats = sessions_hub.list_chats(agent)
                return self._send(200, {"chats": chats, "projects": sessions_hub.list_projects(chats),
                                        "last": sessions_hub.last_hub_chat(agent)})
            if path == "/api/status":
                import bridge_control
                rep = bridge_control.build_report()
                return self._send(200, {"commit": rep.commit, "code_changed_at": rep.code_changed_at,
                                        "code_file": rep.code_file,
                                        "rows": [{"item": r.item, "state": r.state, "detail": r.detail}
                                                 for r in rep.rows]})
            if path.startswith("/api/chain/"):
                ref = path.rsplit("/", 1)[-1]
                if not ref or not all(c.isalnum() or c == "-" for c in ref):
                    return self._send(400, {"error": "bad id"})
                return self._send(200, {"text": hub.format_task_chain(ref)})
            if path.startswith("/api/message/"):
                mid = path.rsplit("/", 1)[-1]
                if not all(c.isalnum() or c == "-" for c in mid):
                    return self._send(400, {"error": "bad id"})
                p = os.path.join(hub.MSG_DIR, mid + ".md")
                with open(p, encoding="utf-8") as f:
                    return self._send(200, {"text": f.read()})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": str(e)})
        return self._send(404, {"error": "нет такого адреса"})

    def do_POST(self):
        if not self._authed():
            return self._send(403, {"error": "нет пропуска"})
        path = self.path.split("?")[0]
        try:
            d = self._body()
            if path == "/api/models":
                set_models(d["agent"], d.get("chain", []))
            elif path == "/api/allow":
                set_allow(d.get("allow", {}))
            elif path == "/api/fallback":
                set_fallback_agents(d["agent"], d.get("order", []))
            elif path == "/api/settings":
                set_settings(d)
            elif path == "/api/pipelines":
                set_pipelines(d.get("pipelines", []))
            elif path == "/api/cooldown/clear":
                clear_cooldown(d.get("label", ""))
            elif path == "/api/keys/add":
                keys_add(d)
            elif path == "/api/keys/update":
                keys_update(int(d["index"]), d)
            elif path == "/api/keys/test":
                return self._send(200, keys_test(int(d["index"])))
            elif path == "/api/keys/apply-hermes":
                return self._send(200, {"text": keys_apply_hermes()})
            elif path == "/api/argon/start":
                ok = hub.ensure_gemini_running()
                return self._send(200, {"text": "Приложение Gemini запущено." if ok else "Не удалось запустить Gemini."})
            elif path == "/api/argon/detect":
                found = detect_argon_accounts()
                return self._send(200, {"text": f"Найдено аккаунтов: {len(found)}", "accounts": found})
            elif path == "/api/flow/open":
                return self._send(200, {"text": open_flow_window()})
            elif path == "/api/desktop/show":
                hidden_desktop.show_detached()
                return self._send(200, {"text": "Открываю стол агентов. Вернуться — кнопкой вверху экрана."})
            elif path == "/api/flow/detect":
                found = detect_flow_accounts()
                return self._send(200, {"text": f"Найдено профилей Flow: {len(found)}", "accounts": found})
            elif path == "/api/improve":
                return self._send(200, improver.improve(d.get("task", ""),
                                                        [s.get("agent") for s in d.get("steps", [])],
                                                        d.get("engine") or None))
            elif path == "/api/send":
                return self._send(200, {"job": start_job(d)})
            else:
                return self._send(404, {"error": "нет такого адреса"})
            return self._send(200, {"ok": True})
        except (ValueError, KeyError, hub.HubError) as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})


def hub_port_busy() -> bool:
    return _port_open(PORT)


def main():
    url_file = os.path.join(HUB_DIR, "state", "app_url.txt")
    if hub_port_busy():
        # хаб уже запущен — просто открыть его
        if os.path.exists(url_file) and "--no-browser" not in sys.argv:
            webbrowser.open(open(url_file, encoding="utf-8").read().strip())
        return
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/?t={TOKEN}"
    with open(os.path.join(HUB_DIR, "state", "app_url.txt"), "w", encoding="utf-8") as f:
        f.write(url)
    if sys.stdout:
        print("Хаб агентов:", url, flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


if __name__ == "__main__":
    os.makedirs(os.path.join(HUB_DIR, "state"), exist_ok=True)
    main()
