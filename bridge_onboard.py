"""bridge_onboard — первая настройка мостов на новом ПК. Обычно её ведёт агент по INSTALL_AGENT.md:
он смотрит detect, задаёт человеку вопросы из questions, записывает ответы в файл и применяет их.

    python bridge_onboard.py detect                        # что есть на этом ПК (JSON), ничего не меняет
    python bridge_onboard.py questions                     # вопросы человеку под этот ПК (JSON)
    python bridge_onboard.py apply answers.json --dry-run  # что получится, без записи
    python bridge_onboard.py apply answers.json            # записать bridge_local.json и agent_hub/rules.local.json
    python bridge_onboard.py rights                        # таблица «кто кому пишет» сейчас

После apply — bridge.ps1 install -DryRun, install, start. Программы агентов apply не трогает.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge_config as cfg  # noqa: E402

LOCAL_JSON = cfg.BRIDGE_ROOT / "bridge_local.json"
RULES_BASE = cfg.HUB_DIR / "rules.json"
RULES_LOCAL = cfg.HUB_DIR / "rules.local.json"

# Кто бывает в мостах: senders могут сами отправлять задачи, workers только выполняют.
SENDERS = ("claude", "antigravity", "codex", "codex_jio", "deepseek", "hermes")
GOOGLE = ("argon", "neon", "flow", "vids", "music")   # работают через вход Google в отдельном Chrome
WORKERS = (*GOOGLE, "voice")
FFMPEG = ("vids", "music", "voice")
TITLES = {"claude": "Claude Code", "antigravity": "Antigravity", "codex": "GPT Codex", "codex_jio": "Второй GPT Codex (отдельный вход в ChatGPT)", "deepseek": "DeepSeek Harness", "hermes": "Hermes",
          "argon": "Gemini Argon (в Chrome)", "neon": "Gemini Neon (в Chrome)", "flow": "Google Flow, видео (в Chrome)",
          "vids": "Google Vids, монтаж роликов (в Chrome)", "music": "Google Flow Music, музыка (в Chrome)",
          "voice": "Озвучка текста (Gemini или ElevenLabs, нужен ключ API)"}
PIP = {"mcp": "mcp", "playwright": "playwright", "psutil": "psutil", "win32api": "pywin32", "PIL": "pillow",
       "uiautomation": "uiautomation", "requests": "requests", "numpy": "numpy", "yaml": "pyyaml"}


def _run(cmd: list, timeout: int = 30) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _desktop_dir() -> Path:
    """Настоящий рабочий стол: OneDrive часто переносит его из профиля."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            return Path(os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0]))
    except OSError:
        return cfg.DESKTOP


def detect() -> dict:
    npm = shutil.which("npm")
    npm_root = Path(_run([npm, "root", "-g"]) or cfg.OWNER_APPDATA / "npm" / "node_modules") if npm else None
    node = shutil.which("node")
    sys.path.insert(0, str(cfg.HUB_DIR))
    import claude_client
    from hubcore import paths

    own_agy = cfg.OWNER_LOCALAPPDATA / "Programs" / "antigravity"
    second_agy = cfg.PUBLIC_DIR / "Antigravity_Jio_Bin"
    ad = npm_root / "agent-desktop" / "bin" / "agent-desktop-win32-x64.exe" if npm_root else None
    pw = npm_root / "@playwright" / "mcp" / "cli.js" if npm_root else None
    claude = claude_client.get_claude_exe()
    import bridge_setup
    chrome = str(cfg.CHROME_EXE) if cfg.CHROME_EXE.is_file() else None
    ffmpeg = shutil.which("ffmpeg") if shutil.which("ffprobe") else None
    codex = str(cfg.CODEX_EXE) if cfg.CODEX_EXE.is_file() else None
    return {
        "windows": sys.getwindowsversion().build,
        "python": {"path": str(cfg._this_python()), "version": sys.version.split()[0], "ok": sys.version_info >= (3, 10),
                   "from_store": "windowsapps" in sys.executable.lower()},
        "missing_pip": sorted(p for m, p in PIP.items() if importlib.util.find_spec(m) is None),
        "node": node, "chrome": chrome, "ffmpeg": ffmpeg,
        "agent_desktop": str(ad) if ad and ad.is_file() else None,
        "playwright_mcp": str(pw) if pw and pw.is_file() else None,
        "desktop_dir": str(_desktop_dir()),
        "agents": {
            "claude": claude or (str(cfg.CLAUDE_JSON) if cfg.CLAUDE_JSON.is_file() else None),
            "antigravity": next((str(p) for p in (second_agy, own_agy)
                                 if (p / "resources" / "bin" / "language_server.exe").is_file()), None),
            "codex": codex, "codex_jio": codex,
            "deepseek": paths.DSH_EXE if os.path.isfile(paths.DSH_EXE) else None,
            "hermes": paths.HERMES_EXE if os.path.isfile(paths.HERMES_EXE) else None,
            **{w: chrome if w not in FFMPEG else chrome and ffmpeg for w in GOOGLE}, "voice": ffmpeg,
        },
        "antigravity_second_user": (second_agy / "resources" / "bin" / "language_server.exe").is_file(),
        "other_bridge_copies": bridge_setup.foreign_copies(),
        "configured": RULES_LOCAL.is_file(),
    }


def questions(found: Optional[dict] = None) -> list:
    """Вопросы человеку. default — безопасный ответ, его и предлагать первым."""
    found = found or detect()
    have = [a for a, p in found["agents"].items() if p]
    senders = [a for a in have if a in SENDERS]
    qs = [
        {"id": "agents", "ask": "Каких агентов подключить к мосту?",
         "options": {a: TITLES[a] for a in have}, "multiple": True, "default": [a for a in senders if a != "codex_jio"],
         "note": "Gemini, Flow, Vids и Music работают через ваш вход Google в отдельном окне Chrome; проверьте условия сервиса. "
                 "Flow, Vids, Music и озвучка тратят лимиты или деньги сервисов. Что умеет каждый — docs/media.md, "
                 "docs/gemini_browser.md, второй Codex — docs/second_profile.md."},
        {"id": "rights", "ask": "Кто кому может давать задачи?", "default": "claude_only",
         "options": {"claude_only": "Только Claude Code и вы сами: остальные агенты лишь выполняют",
                     "everyone": "Все агенты, кроме чисто исполнителей, могут давать задачи друг другу",
                     "custom": "Настроить по каждому агенту отдельно"}},
        {"id": "custom_rights", "if": "rights == custom",
         "ask": "Спросить отдельно про каждого отправителя: кому он может давать задачи?",
         "senders": {a: [b for b in have if b != a and b != "claude"] for a in senders},
         "note": "Пустой список — никому."},
        {"id": "claude_inbound", "default": [],
         "ask": "Разрешить другим агентам давать задачи самому Claude Code? Кому именно?",
         "options": {a: TITLES[a] for a in senders if a != "claude"}, "multiple": True,
         "note": "Он правит файлы и расходует ваш лимит, поэтому по умолчанию закрыт."},
        {"id": "max_depth", "ask": "Сколько раз подряд задачу можно пересылать от агента к агенту?", "default": 2,
         "note": "1 — пересылать нельзя, 3 — длинные цепочки."},
        {"id": "per_hour", "ask": "Сколько задач в час может отправить один агент?", "default": 20},
        {"id": "project_dir", "ask": "В какой папке Claude Code должен работать по задачам моста, если она не указана?",
         "default": ""},
        {"id": "autostart", "ask": "Запускать службу моста вместе с Windows?", "default": True},
        {"id": "shortcuts", "ask": "Положить на рабочий стол ярлыки «Хаб агентов» и «Окна агентов»?", "default": True},
    ]
    if found["agents"].get("antigravity") and not found["antigravity_second_user"]:
        qs.insert(1, {"id": "antigravity_shared", "default": True,
                      "ask": "Antigravity один на вас и на мост: задачи агентов появятся в нём отдельными чатами и будут "
                             "расходовать вашу квоту. Подходит?", "note": "Нет — агент antigravity останется выключен."})
    if "codex_jio" in have:
        qs.append({"id": "codex_second", "if": "среди агентов есть codex_jio", "default": "folder",
                   "ask": "Где будет вход второго Codex?",
                   "options": {"folder": "Отдельная папка .codex-2 у того же пользователя Windows: проще всего",
                               "windows_user": "Второй пользователь Windows «Jio»: полностью отдельное окно и браузер"},
                   "note": "Для отдельного рабочего аккаунта, а не для обхода лимитов. Входит человек сам."})
    if "voice" in have:
        qs.append({"id": "voice_engine", "if": "среди агентов есть voice", "default": "gemini",
                   "ask": "Чем озвучивать текст?", "options": {"gemini": "Google Gemini TTS", "elevenlabs": "ElevenLabs"},
                   "note": "Ключ человек добавит сам в «Хабе агентов» → «Ключи»: для кого — tts. В чат его не просить."})
    if any(found["agents"].get(w) for w in GOOGLE):
        qs.append({"id": "google_account", "if": "среди агентов есть argon, neon, flow, vids или music",
                   "ask": "Какая почта Google открыта в Chrome моста и есть ли у неё подписка Google AI?",
                   "default": {"email": "", "subscription": False},
                   "note": "Пароль не спрашивать: человек войдёт сам в открывшемся окне."})
    if len(senders) < 2:
        qs = [q for q in qs if q["id"] not in ("claude_inbound",)]
    return qs


class AnswerError(ValueError):
    pass


def guide_for(rows: list, agents: list) -> list:
    """Таблица «кому какую задачу» под подключённых агентов. Задачи второго Codex записаны на codex: мост сам решает, кому из двух отдать."""
    out = []
    for task, who, how in rows:
        if "codex_jio" in who:
            who = who.replace("codex_jio", "codex")
        if "codex" in who:
            how = re.sub(r" (\(|— ).*", "", how)
        names = [n for n in re.findall(r"[a-z_]+", who) if n in SENDERS + WORKERS]
        have = [n for n in names if n in agents]
        if who.startswith("другая семья"):
            if len(have) == len(names):
                out.append([task, who, how])
        elif have:
            out.append([task, " или ".join(have), how])
    return out


def build(ans: dict, found: dict, rules: dict) -> tuple:
    """Ответы → (добавить в bridge_local.json, новые правила). Ошибка в ответах — AnswerError, ничего не пишется."""
    known = SENDERS + WORKERS
    agents = list(dict.fromkeys(ans.get("agents") or []))
    bad = [a for a in agents if a not in known]
    if bad or not agents:
        raise AnswerError(f"agents: неизвестные {bad}" if bad else "agents: не выбран ни один агент")
    if "antigravity" in agents and not found["antigravity_second_user"] and not ans.get("antigravity_shared", False):
        agents.remove("antigravity")
    absent = [a for a in agents if not found["agents"].get(a)]
    if absent:
        raise AnswerError(f"agents: на этом ПК не найдены {absent}")
    if "codex_jio" in agents and "codex" not in agents:
        raise AnswerError("codex_jio: это второй Codex, выберите и первый (codex)")
    senders = [a for a in agents if a in SENDERS]

    def choice(key: str, *options: str) -> str:
        if (value := ans.get(key, options[0])) not in options:
            raise AnswerError(f"{key}: нужно одно из {', '.join(options)}")
        return value

    def targets(sender: str, names) -> list:
        wrong = [n for n in names if n not in agents or n == sender or n == "claude"]
        if wrong:
            raise AnswerError(f"{sender}: нельзя разрешить {wrong} (не подключён, это он сам или claude — для него claude_inbound)")
        return sorted(set(names))

    mode = ans.get("rights", "claude_only")
    if mode not in ("claude_only", "everyone", "custom"):
        raise AnswerError(f"rights: {mode!r}")
    allow = {a: [] for a in known if a != "claude"}
    if mode == "everyone":
        for s in senders:
            if s != "claude":
                allow[s] = targets(s, [a for a in agents if a not in (s, "claude")])
    elif mode == "custom":
        custom = ans.get("custom_rights") or {}
        for s, names in custom.items():
            if s not in senders:
                raise AnswerError(f"custom_rights: {s} не подключён или только выполняет задачи")
            allow[s] = targets(s, names)
    inbound = ans.get("claude_inbound") or []
    if inbound and "claude" not in agents:
        raise AnswerError("claude_inbound: Claude Code не подключён")
    for s in inbound:
        if s not in senders or s == "claude":
            raise AnswerError(f"claude_inbound: {s} не подключён или только выполняет задачи")
        allow[s] = sorted({*allow[s], "claude"})

    def number(key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(ans.get(key, default))
        except (TypeError, ValueError):
            value = 0
        if not low <= value <= high:
            raise AnswerError(f"{key}: нужно число от {low} до {high}")
        return value

    new = json.loads(json.dumps(rules))
    new.update(allow=allow, disabled_agents=sorted({"antigravity_main", *(a for a in (*known, *rules.get("allow", {})) if a not in agents)}),
               agent_guide=guide_for(rules.get("agent_guide") or [], agents),
               open_inbound=["claude"] if inbound else [],
               max_depth=number("max_depth", 2, 1, 5), per_sender_per_hour=number("per_hour", 20, 1, 1000))
    g = ans.get("google_account") or {}
    entry = {"index": 0, "email": g.get("email", ""), "name": "Аккаунт 1", "profile_dir": "Default",
             "has_subscription": bool(g.get("subscription"))}
    new["accounts"] = {"argon": 0, "disabled_emails": [], "no_subscription_emails": [], "argon_list": [entry],
                       "flow": 0, "flow_list": [dict(entry)]}

    web = any(a in agents for a in ("argon", "neon"))
    skip = ["backup_task", "precommit_hook"]
    skip += [] if "claude" in agents else ["claude_mcp"]
    skip += [] if "antigravity" in agents else ["antigravity_mcp", "gemini_md"]
    skip += [] if "hermes" in agents else ["hermes_mcp"]
    skip += [] if "codex" in agents else ["codex_mcp"]
    skip += [] if web and ("argon" in (allow.get("claude") or ["argon"])) else ["claude:gemini_desktop"]
    skip += [] if web and {"argon", "neon"} & set(allow["antigravity"]) else ["antigravity:gemini_desktop"]
    skip += [] if found.get("playwright_mcp") and found.get("chrome") else ["antigravity:bridge_browser"]
    skip += [] if ans.get("autostart", True) else ["startup_vbs"]
    skip += [] if ans.get("shortcuts", True) else ["desktop_bat"]
    local = {"INSTALL_SKIP": skip, "PYTHON_EXE": found["python"]["path"], "DESKTOP": found["desktop_dir"],
             "ANTIGRAVITY_SHARED": "antigravity" in agents and not found["antigravity_second_user"]}
    for name, key in (("NODE_JS_EXE", "node"), ("AGENT_DESKTOP_EXE", "agent_desktop"), ("PLAYWRIGHT_MCP_JS", "playwright_mcp"),
                      ("CHROME_EXE", "chrome")):
        if found.get(key):
            local[name] = found[key]
    if "codex_jio" in agents:
        own = choice("codex_second", "folder", "windows_user") == "folder"
        local["CODEX_JIO_HOME"] = str(cfg.OWNER_HOME / ".codex-2" if own else cfg.OWNER_HOME.parent / "Jio" / ".codex")
    if "voice" in agents:
        local["VOICE_ENGINE"] = choice("voice_engine", "gemini", "elevenlabs")
    second_start = cfg.BRIDGE_ROOT / "second_antigravity.ps1"
    if "antigravity" in agents and found["antigravity_second_user"] and second_start.is_file():
        local["JIO_START_SCRIPT"] = str(second_start)
    project = str(ans.get("project_dir") or "").strip()
    if project:
        if not Path(project).is_dir():
            raise AnswerError(f"project_dir: нет папки {project}")
        local["PROJECT_REPO"] = project
    return local, new


def _write(path: Path, data: dict) -> None:
    if path.is_file():
        dst = cfg.SETUP_BACKUP_DIR / time.strftime("%Y%m%d-%H%M%S")
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst / path.name)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def rights_text(rules: Optional[dict] = None) -> str:
    sys.path.insert(0, str(cfg.HUB_DIR))
    import hub
    rules = rules or hub.load_rules()
    return (hub.who_writes_whom_table(rules) + f"\n\nПересылок подряд: до {rules.get('max_depth')}, "
            f"задач в час от одного агента: до {rules.get('per_sender_per_hour')}.")


def main(argv: Optional[list] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Первая настройка мостов")
    ap.add_argument("command", choices=["detect", "questions", "apply", "rights"])
    ap.add_argument("answers", nargs="?", help="для apply: файл с ответами (JSON)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.command == "rights":
        print(rights_text())
        return 0
    if a.command in ("detect", "questions"):
        print(json.dumps(detect() if a.command == "detect" else questions(), ensure_ascii=False, indent=2))
        return 0
    if not a.answers:
        ap.error("apply: укажите файл с ответами")
    try:
        ans = json.loads(Path(a.answers).read_text(encoding="utf-8-sig"))
        local, rules = build(ans, detect(), json.loads(RULES_BASE.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        print(f"Ответы не приняты: {exc}")
        return 1
    print(rights_text(rules))
    if a.dry_run:
        print("\nПробный запуск: ничего не записано.")
        return 0
    old = json.loads(LOCAL_JSON.read_text(encoding="utf-8-sig")) if LOCAL_JSON.is_file() else {}
    _write(LOCAL_JSON, {**old, **local})
    _write(RULES_LOCAL, rules)
    print(f"\nЗаписано: {LOCAL_JSON.name}, agent_hub/{RULES_LOCAL.name}. Дальше: bridge.ps1 install -DryRun")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
