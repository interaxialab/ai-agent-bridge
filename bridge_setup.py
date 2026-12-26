"""bridge_setup — установщик и «доктор» точек подключения мостов.

Мосты подключены к программам вне этой папки. Все такие места собраны здесь, а нужные значения
строятся из bridge_config.py, поэтому после переезда папки или смены Python достаточно `install`.

    python bridge_setup.py doctor            # показать расхождения (код 1, если они есть)
    python bridge_setup.py install           # привести всё к нужному виду (с копией изменяемых файлов)
    python bridge_setup.py install --dry-run # показать, что будет изменено, ничего не меняя

Точки подключения:
  claude_mcp       ~/.claude.json → mcpServers.team_bridge, mcpServers.gemini_desktop (Claude Code)
  antigravity_mcp  ~/.gemini/config/mcp_config.json → agent_hub, gemini_desktop, bridge_browser (основной Antigravity и Jio)
  hermes_mcp       hermes/config.yaml → mcp_servers.agent_hub
  codex_mcp        ~/.codex/config.toml → mcp_servers.agent_hub (приложение и CLI Codex)
  jio_access       права пользователя Jio на Python и браузер моста (только проверка)
  gemini_md        ~/.gemini/GEMINI.md — раздел ролей Jio между метками (шаблон agent_hub/antigravity_rules.md);
                   копия у Jio (окно Jio само копирует файл владельца при старте, install делает это сразу)
  startup_vbs      автозагрузка службы pc_bridge_service (через agent_hub/run_pc_bridge.vbs)
  desktop_bat      ярлык «Хаб агентов» на рабочем столе
  python_path      agent_hub/state/python_path.txt — каким Python запускать службу (его читают .vbs и bridge.ps1)
  backup_task      задача «Agent AI Backup» в Планировщике (ежедневная копия настроек)
  stale_paths      старые пути agent_media\\agent_hub|claude_bridge|gemini_bridge в этих файлах и в ~/.agents/AGENTS.md

Точки из bridge_config.INSTALL_SKIP пропускаются: программы нет или человек отказался (bridge_onboard.py).
Если подключения уже ведут в другую папку мостов, install останавливается (--takeover — забрать их себе).

Остальные ключи в этих файлах не трогаются. Перед записью копия файла кладётся в
bridge_config.SETUP_BACKUP_DIR/<время>/.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge_config as cfg  # noqa: E402

BEGIN = "<!-- bridge:begin -->"
END = "<!-- bridge:end -->"
LEGACY_HEADING = "## Модель и роли рабочего Antigravity (Jio)"
STALE_RX = re.compile(r"agent_media(\\\\|\\|/)(agent_hub|claude_bridge|gemini_bridge)", re.I)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class Finding:
    point: str
    problem: str


@dataclass
class Point:
    name: str
    title: str
    check: Callable[[], list[str]]          # список проблем (пусто — всё верно)
    fix: Optional[Callable[["Ctx"], list[str]]] = None  # что изменено


@dataclass
class Ctx:
    dry_run: bool = False
    stamp: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S"))
    changed: list[str] = field(default_factory=list)

    def backup(self, path: Path) -> None:
        if self.dry_run or not path.is_file():
            return
        dst = cfg.SETUP_BACKUP_DIR / self.stamp
        dst.mkdir(parents=True, exist_ok=True)
        target = dst / re.sub(r"[:\\/]+", "_", str(path)).strip("_")  # полный путь в имени: два GEMINI.md не спутать
        if not target.exists():
            shutil.copy2(path, target)

    def write_text(self, path: Path, text: str, encoding: str = "utf-8", bom: bool = False) -> None:
        if self.dry_run:
            return
        self.backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode(encoding)
        if bom and encoding == "utf-16-le":
            data = b"\xff\xfe" + data
        tmp = path.with_name(path.name + ".bridge_tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)


# ---------------------------------------------------------------- нужные значения

def python_exe() -> str:
    return str(cfg.PYTHON_EXE)


def pythonw_exe() -> str:
    w = cfg.PYTHON_EXE.with_name("pythonw.exe")
    return str(w if w.is_file() else cfg.PYTHON_EXE)


def _wanted(servers: dict, owner: str) -> dict:
    """Без серверов, от которых отказались: INSTALL_SKIP — "<программа>:<сервер>"."""
    return {n: v for n, v in servers.items() if f"{owner}:{n}" not in cfg.INSTALL_SKIP}


def claude_servers() -> dict:
    return _wanted({
        "team_bridge": {"command": python_exe(), "args": [str(cfg.CLAUDE_BRIDGE_DIR / "claude_unified_mcp.py")]},
        "gemini_desktop": {"command": python_exe(), "args": [str(cfg.GEMINI_BRIDGE_DIR / "gemini_desktop_mcp.py")]},
    }, "claude")


def antigravity_servers() -> dict:
    return _wanted({
        "gemini_desktop": {"command": python_exe(), "args": [str(cfg.GEMINI_BRIDGE_DIR / "gemini_desktop_mcp.py")]},
        "agent_hub": {
            "command": python_exe(),
            "args": [str(cfg.HUB_DIR / "hub_mcp.py")],
            "env": {"HUB_SENDER": "antigravity", "PYTHONIOENCODING": "utf-8"},
        },
        "bridge_browser": browser_server(),
    }, "antigravity")


def browser_server() -> dict:
    """Браузеры фоновых задач Antigravity: отдельный Chrome без окна на каждую задачу (agent_hub/browser_mcp.py)."""
    return {
        "command": python_exe(),
        "args": [str(cfg.HUB_DIR / "browser_mcp.py")],
        "env": {"PYTHONIOENCODING": "utf-8"},
    }


def hermes_server() -> dict:
    return {
        "args": [str(cfg.HUB_DIR / "hub_mcp.py")],
        "command": python_exe(),
        "enabled": True,
        "env": {"HUB_SENDER": "hermes", "PYTHONIOENCODING": "utf-8"},
    }


def rules_block() -> str:
    tpl = (cfg.HUB_DIR / "antigravity_rules.md").read_text(encoding="utf-8").strip("\n")
    body = tpl.replace("{jio_roles_path}", (cfg.HUB_DIR / "jio_roles.json").as_posix())
    return f"{BEGIN}\n<!-- Раздел ведёт bridge_setup.py из agent_hub/antigravity_rules.md; правьте шаблон, не этот текст. -->\n{body}\n{END}"


def startup_vbs_text() -> str:
    target = str(cfg.HUB_DIR / "run_pc_bridge.vbs").replace('"', '""')
    return ("' Автозагрузка службы мостов pc_bridge_service. Создано bridge_setup.py — не править вручную.\r\n"
            "Dim sh\r\n"
            'Set sh = CreateObject("WScript.Shell")\r\n'
            f'sh.Run "wscript.exe """ & "{target}" & """", 0, False\r\n')


def _env_path(p: Path) -> str:
    """Путь для .bat: внутри профиля владельца — через %USERPROFILE% (без кириллицы в файле)."""
    s, home = str(p), str(cfg.OWNER_HOME)
    if s.lower().startswith(home.lower() + os.sep):
        return "%USERPROFILE%" + s[len(home):]
    return s


def desktop_bat_text() -> str:
    return ("@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "rem Хаб агентов. Создано bridge_setup.py — не править вручную.\r\n"
            "set PYTHONIOENCODING=utf-8\r\n"
            f'cd /d "{_env_path(cfg.HUB_DIR)}"\r\n'
            f'start "" "{_env_path(Path(pythonw_exe()))}" hub_app.py\r\n')


def show_bat_text() -> str:
    return ("@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "rem Показать скрытый рабочий стол агентов. Создано bridge_setup.py — не править вручную.\r\n"
            f'start "" "{_env_path(Path(pythonw_exe()))}" "{_env_path(cfg.BRIDGE_ROOT / "hidden_desktop.py")}" show\r\n')


def backup_task_action() -> dict:
    return {
        "command": pythonw_exe(),
        "arguments": f'"{cfg.HUB_DIR / "backup_ai_setup.py"}" --no-secrets',
        "workdir": str(cfg.HUB_DIR),
    }


# ---------------------------------------------------------------- JSON (MCP)

def _load_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig")
    data = json.loads(text) if text.strip() else {}  # Antigravity создаёт mcp_config.json пустым
    if not isinstance(data, dict):
        raise ValueError("ожидался объект {…}")
    return data


def _json_check(path: Path, servers: dict) -> list[str]:
    if not path.is_file():
        return [f"нет файла {path}"]
    try:
        data = _load_json(path)
    except ValueError as exc:
        return [f"{path} не разбирается как JSON: {exc}"]
    have = data.get("mcpServers") or {}
    probs = []
    for name, want in servers.items():
        got = have.get(name)
        if got is None:
            probs.append(f"{path.name}: нет сервера {name}")
            continue
        for key, val in want.items():
            if got.get(key) != val:
                probs.append(f"{path.name}: {name}.{key} = {got.get(key)!r}, нужно {val!r}")
    return probs


def _json_fix(path: Path, servers: dict, ctx: Ctx) -> list[str]:
    if _json_check(path, servers) == []:
        return []
    data = _load_json(path) if path.is_file() else {}
    block = data.setdefault("mcpServers", {})
    for name, want in servers.items():
        entry = block.get(name) if isinstance(block.get(name), dict) else {}
        entry.update(want)
        block[name] = entry
    ctx.write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
    return [f"{path}: серверы {', '.join(servers)}"]


# ---------------------------------------------------------------- Hermes (YAML)

def _hermes_block_text() -> str:
    import yaml

    body = yaml.safe_dump({"agent_hub": hermes_server()}, allow_unicode=True, sort_keys=True,
                          default_flow_style=False)
    return "".join("  " + ln + "\n" for ln in body.splitlines())


def _hermes_check() -> list[str]:
    import yaml

    path = cfg.HERMES_CONFIG
    if not path.is_file():
        return [f"нет файла {path}"]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return [f"{path.name} не разбирается: {exc}"]
    got = (data.get("mcp_servers") or {}).get("agent_hub")
    if got is None:
        return [f"{path.name}: нет mcp_servers.agent_hub"]
    want = hermes_server()
    return [f"{path.name}: agent_hub.{k} = {got.get(k)!r}, нужно {v!r}" for k, v in want.items() if got.get(k) != v]


def _hermes_fix(ctx: Ctx) -> list[str]:
    if _hermes_check() == []:
        return []
    path = cfg.HERMES_CONFIG
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = text.splitlines(keepends=True)
    block = _hermes_block_text()
    try:
        top = next(i for i, ln in enumerate(lines) if ln.rstrip() == "mcp_servers:")
    except StopIteration:
        if text and not text.endswith("\n"):
            text += "\n"
        new = text + "mcp_servers:\n" + block
    else:
        end = top + 1
        while end < len(lines) and (lines[end].startswith(" ") or not lines[end].strip()):
            end += 1
        start = next((i for i in range(top + 1, end) if lines[i].rstrip() == "  agent_hub:"), None)
        if start is None:
            new = "".join(lines[:end]) + block + "".join(lines[end:])
        else:
            stop = start + 1
            while stop < end and (lines[stop].startswith("    ") or not lines[stop].strip()):
                stop += 1
            new = "".join(lines[:start]) + block + "".join(lines[stop:])
    ctx.write_text(path, new)
    return [f"{path}: mcp_servers.agent_hub"]


# ---------------------------------------------------------------- Codex (TOML)

def codex_server(name: str = "codex") -> dict:
    if str(cfg.HUB_DIR) not in sys.path:
        sys.path.insert(0, str(cfg.HUB_DIR))
    from agents import codex
    return codex.hub_server(name)


def _codex_configs() -> list[tuple[str, Path]]:
    """config.toml обоих Codex: второй — только если его папка уже есть (приложение или вход под Jio)."""
    second = cfg.CODEX_JIO_HOME / "config.toml"
    return [("codex", cfg.CODEX_CONFIG)] + ([("codex_jio", second)] if cfg.CODEX_JIO_HOME.is_dir() else [])


def _toml(text: str) -> dict:
    try:
        import tomllib as toml  # Python 3.11+
    except ImportError:
        from pip._vendor import tomli as toml
    return toml.loads(text)


def _codex_check_one(name: str, path: Path) -> list[str]:
    if not path.is_file():
        return [f"нет файла {path}"]
    try:
        got = (_toml(path.read_text(encoding="utf-8")).get("mcp_servers") or {}).get("agent_hub")
    except ValueError as exc:
        return [f"{path} не разбирается: {exc}"]
    if got is None:
        return [f"{path}: нет mcp_servers.agent_hub"]
    return [f"{path}: agent_hub.{k} = {got.get(k)!r}, нужно {v!r}" for k, v in codex_server(name).items() if got.get(k) != v]


def _codex_check() -> list[str]:
    return [e for name, path in _codex_configs() for e in _codex_check_one(name, path)]


def _codex_render(text: str, name: str) -> str:
    """Меняется только таблица mcp_servers.agent_hub: остальное в файле ведёт само приложение Codex."""
    from agents import codex
    keep, ours = [], False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("["):
            ours = bool(re.match(r"\s*\[mcp_servers\.agent_hub(\.[^\]]+)?\]", line))
        if not ours:
            keep.append(line)
    body = "".join(f"{k} = {codex.toml_value(v)}\n" for k, v in codex_server(name).items())
    head = "".join(keep).rstrip()
    return (head + "\n\n" if head else "") + "[mcp_servers.agent_hub]\n" + body


def _codex_fix(ctx: Ctx) -> list[str]:
    out = []
    for name, path in _codex_configs():
        if not _codex_check_one(name, path):
            continue
        old = path.read_text(encoding="utf-8") if path.is_file() else ""
        before = _toml(old)  # сломанный файл не трогаем: здесь будет ошибка
        codex_server()
        new = _codex_render(old, name)
        after = _toml(new)
        for d in (before, after):
            (d.get("mcp_servers") or {}).pop("agent_hub", None)
        if (before.pop("mcp_servers", None) or {}) != (after.pop("mcp_servers", None) or {}) or before != after:
            raise RuntimeError(f"{path}: правка задела бы чужие настройки, файл не изменён")
        ctx.write_text(path, new)
        out.append(f"{path}: mcp_servers.agent_hub")
    return out


# ---------------------------------------------------------------- права второго пользователя Windows

def _icacls(path: Path) -> str:
    return subprocess.run(["icacls", str(path)], capture_output=True, timeout=20,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.decode("ascii", "replace")


def _jio_access_check() -> list[str]:
    """Без этих прав MCP моста у Jio не запускается: «Access is denied», и он никому не может написать."""
    if cfg.JIO_HOME == cfg.OWNER_HOME or not cfg.JIO_HOME.is_dir():
        return []
    user = cfg.JIO_HOME.name
    rx = re.compile(rf"\\{re.escape(user)}:((?:\([^)]*\))+)", re.I)
    out = []
    for path in (cfg.PYTHON_EXE, cfg.PLAYWRIGHT_MCP_JS):
        if not Path(path).is_file():
            continue
        rights = [m[1] for m in rx.finditer(_icacls(Path(path)))]
        if not any(re.search(r"\((F|M|RX)\)", r) and "DENY" not in r and "(IO)" not in r for r in rights):
            out.append(f"{user} не может запустить {path}: выдайте ему право на папку этой программы (icacls, (OI)(CI)M)")
    return out


# ---------------------------------------------------------------- GEMINI.md

def _gemini_render(text: str) -> str:
    block = rules_block()
    if BEGIN in text and END in text:
        pre, rest = text.split(BEGIN, 1)
        post = rest.split(END, 1)[1]
        return pre + block + post
    if LEGACY_HEADING in text:
        pre, rest = text.split(LEGACY_HEADING, 1)
        m = re.search(r"\n## ", rest)
        post = rest[m.start():] if m else "\n"
        return pre + block + post
    sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    return text + sep + block + "\n"


def _gemini_check() -> list[str]:
    path = cfg.OWNER_GEMINI_MD
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    probs = []
    if _gemini_render(text) != text:
        probs.append(f"{path}: раздел ролей не совпадает с agent_hub/antigravity_rules.md")
    jio = cfg.JIO_GEMINI_MD
    if jio != path and jio.parent.is_dir() and path.is_file() \
            and (not jio.is_file() or jio.read_bytes() != path.read_bytes()):
        probs.append(f"{jio}: отличается от GEMINI.md владельца (окно Jio скопирует его при старте; install — сразу)")
    return probs


def _gemini_fix(ctx: Ctx) -> list[str]:
    if _gemini_check() == []:
        return []
    out = []
    path = cfg.OWNER_GEMINI_MD
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    new = _gemini_render(text)
    if new != text:
        ctx.write_text(path, new)
        out.append(f"{path}: раздел ролей")
    jio = cfg.JIO_GEMINI_MD
    if jio != path and jio.parent.is_dir():
        data = new.encode("utf-8")
        if not jio.is_file() or jio.read_bytes() != data:
            if not ctx.dry_run:
                ctx.backup(jio)
                jio.write_bytes(data)
            out.append(f"{jio}: копия GEMINI.md владельца")
    return out


# ---------------------------------------------------------------- таблицы «Кто кому пишет»

TABLE_BEGIN = "<!-- agents-table:begin -->"
TABLE_END = "<!-- agents-table:end -->"


def agent_table_docs() -> list[Path]:
    """Документы агентов с таблицей «Кто кому пишет» (GEMINI.md Jio получает копию через gemini_md)."""
    # С личными правилами (rules.local.json) файлы из git не правим: иначе обновление репозитория упрётся в конфликт.
    shared = [] if cfg.RULES_PATH.name == "rules.local.json" else [cfg.BRIDGE_ROOT / "README.md", cfg.HUB_DIR / "RULES.md"]
    return [*shared, cfg.OWNER_GEMINI_MD, cfg.AGENTS_MD,
            cfg.HUB_DIR / "work" / "deepseek" / "AGENTS.md", cfg.HUB_DIR / "work" / "hermes" / "AGENTS.md",
            cfg.HUB_DIR / "work" / "codex" / "AGENTS.md",
            cfg.HUB_DIR / "work" / "codex_jio" / "AGENTS.md"]


def _guide(hub) -> str:
    table = hub.agent_guide()
    return (f"\n**Кому какую задачу и на какой модели**\n\n{table}\n\n{hub.SAVE_LIMITS}\n"
            f"\n{hub.codex_model_help()} Лимиты: `jio_quota` или `hub_cli.py quota`.\n" if table else "")


def agent_table_block() -> str:
    sys.path.insert(0, str(cfg.HUB_DIR))
    import hub
    return (f"{TABLE_BEGIN}\n<!-- Таблицу строит bridge_setup.py из agent_hub/rules.json (allow) и agent_hub/agents/; "
            f"правьте их, не этот текст. -->\n{hub.who_writes_whom_table()}\n{_guide(hub)}{TABLE_END}")


def _table_render(text: str) -> Optional[str]:
    block = agent_table_block()
    if TABLE_BEGIN in text and TABLE_END in text:
        pre, rest = text.split(TABLE_BEGIN, 1)
        return pre + block + rest.split(TABLE_END, 1)[1]
    start = text.find("Кто кому пишет")
    if start < 0:
        return None
    lines = text[start:].split("\n")
    nxt = next((i for i, ln in enumerate(lines) if i and ln.startswith("#")), len(lines))
    first = next((i for i, ln in enumerate(lines[:nxt]) if ln.startswith("|")), None)
    if first is None:  # заголовок есть, таблицы нет — ставим сразу под заголовком
        return text[:start] + "\n".join(lines[:1] + [block] + lines[1:])
    last = first
    while last + 1 < len(lines) and lines[last + 1].startswith("|"):
        last += 1
    return text[:start] + "\n".join(lines[:first] + [block] + lines[last + 1:])


def _tables_check() -> list[str]:
    probs = []
    for path in agent_table_docs():
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new = _table_render(text)
        if new is not None and new != text:  # документ без раздела «Кто кому пишет» не трогаем
            probs.append(f"{path}: таблица «Кто кому пишет» не совпадает с rules.json")
    return probs


def _tables_fix(ctx: Ctx) -> list[str]:
    out = []
    for path in agent_table_docs():
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new = _table_render(text)
        if new is not None and new != text:
            ctx.write_text(path, new)
            out.append(f"{path}: таблица «Кто кому пишет»")
    return out


# ---------------------------------------------------------------- git-хук перед коммитом

HOOK_MARK = "# bridge:pre-commit"


def precommit_hook_path() -> Path:
    return cfg.BRIDGE_ROOT / ".git" / "hooks" / "pre-commit"


def precommit_hook_text() -> str:
    py = Path(python_exe()).as_posix()
    return (f"#!/bin/sh\n{HOOK_MARK} — ставит bridge_setup.py (точка precommit_hook); правьте его, не этот файл.\n"
            "# Быстрые проверки мостов перед коммитом. Пропустить один раз: git commit --no-verify.\n"
            'root="$(git rev-parse --show-toplevel)"\n'
            'log="$root/agent_hub/state/precommit_last.txt"\n'
            'mkdir -p "$root/agent_hub/state"\n'
            f'PYTHONIOENCODING=utf-8 "{py}" "$root/agent_hub/bridge_audit_tests.py" --fast > "$log" 2>&1\n'
            'rc=$?\n'
            'if [ $rc -ne 0 ]; then grep -E "^\\[FAIL\\]|BRIDGE_AUDIT" "$log" | head -20; '
            'echo "Быстрые проверки мостов не прошли, полный вывод: $log"; fi\n'
            'exit $rc\n')


def _hook_check() -> list[str]:
    path = precommit_hook_path()
    if not path.parent.is_dir():
        return []  # не git-копия — хук не нужен
    if not path.is_file():
        return [f"нет git-хука {path}"]
    text = path.read_text(encoding="utf-8", errors="replace")
    if HOOK_MARK not in text:
        return [f"{path}: чужой хук — install его не заменит, перенесите вручную"]
    return [] if text == precommit_hook_text() else [f"{path}: хук устарел"]


def _hook_fix(ctx: Ctx) -> list[str]:
    path = precommit_hook_path()
    probs = _hook_check()
    if not probs or "чужой хук" in probs[0]:
        return []
    ctx.write_text(path, precommit_hook_text())
    return [f"{path}: быстрые проверки перед коммитом"]


# ---------------------------------------------------------------- файлы запуска

def _file_check(path: Path, want: bytes, label: str) -> list[str]:
    if not path.is_file():
        return [f"нет {label}: {path}"]
    return [] if path.read_bytes() == want else [f"{label} отличается от нужного: {path}"]


def _startup_bytes() -> bytes:
    return b"\xff\xfe" + startup_vbs_text().encode("utf-16-le")


def _startup_fix(ctx: Ctx) -> list[str]:
    if _file_check(cfg.STARTUP_VBS, _startup_bytes(), "автозагрузка") == []:
        return []
    ctx.write_text(cfg.STARTUP_VBS, startup_vbs_text(), encoding="utf-16-le", bom=True)
    return [f"{cfg.STARTUP_VBS}"]


def _pypath_bytes() -> bytes:
    return b"\xff\xfe" + (python_exe() + "\r\n").encode("utf-16-le")


def _pypath_fix(ctx: Ctx) -> list[str]:
    if _file_check(cfg.PYTHON_PATH_FILE, _pypath_bytes(), "путь к Python") == []:
        return []
    ctx.write_text(cfg.PYTHON_PATH_FILE, python_exe() + "\r\n", encoding="utf-16-le", bom=True)
    return [f"{cfg.PYTHON_PATH_FILE}"]


def _bat_bytes() -> bytes:
    return desktop_bat_text().encode("utf-8")


def _bat_check() -> list[str]:
    return (_file_check(cfg.DESKTOP_HUB_BAT, _bat_bytes(), "ярлык хаба")
            + _file_check(cfg.DESKTOP_SHOW_BAT, show_bat_text().encode("utf-8"), "ярлык окон агентов"))


def _bat_fix(ctx: Ctx) -> list[str]:
    if _bat_check() == []:
        return []
    ctx.write_text(cfg.DESKTOP_HUB_BAT, desktop_bat_text())
    ctx.write_text(cfg.DESKTOP_SHOW_BAT, show_bat_text())
    return [f"{cfg.DESKTOP_HUB_BAT}", f"{cfg.DESKTOP_SHOW_BAT}"]


# ---------------------------------------------------------------- Планировщик

def _ps(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=60, creationflags=CREATE_NO_WINDOW)


def _ps_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _task_action() -> Optional[dict]:
    name = cfg.BACKUP_TASK_NAME
    r = _ps("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
            f"$t = Get-ScheduledTask -TaskName {_ps_str(name)} -ErrorAction SilentlyContinue; "
            "if ($t) { $a = $t.Actions[0]; @{command=$a.Execute; arguments=$a.Arguments; workdir=$a.WorkingDirectory} "
            "| ConvertTo-Json -Compress }")
    out = r.stdout.strip()
    return json.loads(out) if out else None


def _task_check() -> list[str]:
    if not cfg.BACKUP_TASK_NAME:
        return []
    got = _task_action()
    if got is None:
        return [f"нет задачи «{cfg.BACKUP_TASK_NAME}» в Планировщике"]
    want = backup_task_action()
    return [f"задача «{cfg.BACKUP_TASK_NAME}»: {k} = {got.get(k)!r}, нужно {v!r}"
            for k, v in want.items() if (got.get(k) or "") != v]


def _task_fix(ctx: Ctx) -> list[str]:
    probs = _task_check()
    if not probs:
        return []
    if ctx.dry_run:
        return [f"задача «{cfg.BACKUP_TASK_NAME}»"]
    a = backup_task_action()
    name = _ps_str(cfg.BACKUP_TASK_NAME)
    action = (f"$a = New-ScheduledTaskAction -Execute {_ps_str(a['command'])} -Argument {_ps_str(a['arguments'])} "
              f"-WorkingDirectory {_ps_str(a['workdir'])}; ")
    desc = _ps_str("Ежедневная копия настроек ИИ-агентов и мостов (без секретов). Скрипт: "
                   + str(cfg.HUB_DIR / "backup_ai_setup.py"))
    script = (action + f"if (Get-ScheduledTask -TaskName {name} -ErrorAction SilentlyContinue) "
              f"{{ Set-ScheduledTask -TaskName {name} -Action $a | Out-Null }} else {{ "
              "$tr = New-ScheduledTaskTrigger -Daily -At 14:00; "
              "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
              "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew; "
              f"Register-ScheduledTask -TaskName {name} -Action $a -Trigger $tr -Settings $s -Description {desc} | Out-Null }}")
    r = _ps(script)
    if r.returncode != 0:
        raise RuntimeError(f"Планировщик: {r.stderr.strip()[:300]}")
    return [f"задача «{cfg.BACKUP_TASK_NAME}»"]


# ---------------------------------------------------------------- старые пути

def _stale_files() -> list[Path]:
    return [cfg.CLAUDE_JSON, cfg.ANTIGRAVITY_MCP_CONFIG, cfg.HERMES_CONFIG, cfg.OWNER_GEMINI_MD,
            cfg.JIO_GEMINI_MD, cfg.AGENTS_MD, cfg.STARTUP_VBS, cfg.DESKTOP_HUB_BAT, cfg.DESKTOP_SHOW_BAT]


def _stale_check() -> list[str]:
    probs = []
    for path in _stale_files():
        if not path.is_file():
            continue
        raw = path.read_bytes()
        text = raw.decode("utf-16") if raw.startswith(b"\xff\xfe") else raw.decode("utf-8", "replace")
        if path == cfg.CLAUDE_JSON:
            # В .claude.json проверяем только серверы MCP: история и проекты могут хранить старые пути.
            try:
                data = json.loads(text)
            except ValueError:
                continue
            parts = [json.dumps(data.get("mcpServers") or {}, ensure_ascii=False)]
            parts += [json.dumps(p.get("mcpServers") or {}, ensure_ascii=False)
                      for p in (data.get("projects") or {}).values() if isinstance(p, dict)]
            text = "\n".join(parts)
        n = len(STALE_RX.findall(text))
        if n:
            probs.append(f"{path}: {n} старых путей agent_media\\agent_hub|claude_bridge|gemini_bridge")
    return probs


# ---------------------------------------------------------------- реестр

SCRIPT_RX = re.compile(r"([A-Za-z]:[\\/][^\"'\n]*?)[\\/]+(?:agent_hub|claude_bridge|gemini_bridge)[\\/]+(\w+\.(?:py|vbs))")


def foreign_copies() -> list[str]:
    """Подключения, которые ведут в другую, живую папку мостов. Переехавшая папка (файла больше нет) — не чужая."""
    found = []
    for path in (cfg.CLAUDE_JSON, cfg.ANTIGRAVITY_MCP_CONFIG, cfg.HERMES_CONFIG, cfg.CODEX_CONFIG, cfg.STARTUP_VBS):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        text = raw.decode("utf-16") if raw.startswith(b"\xff\xfe") else raw.decode("utf-8", "replace")
        if path == cfg.CLAUDE_JSON:
            try:
                text = json.dumps(json.loads(text).get("mcpServers") or {}, ensure_ascii=False)
            except ValueError:
                continue
        text = text.replace("\\\\", "\\")
        for m in SCRIPT_RX.finditer(text):
            root = os.path.normcase(os.path.normpath(m.group(1)))
            if root != os.path.normcase(str(cfg.BRIDGE_ROOT)) and os.path.isfile(m.group(0)):
                line = f"{path} → {os.path.normpath(m.group(1))}"
                if line not in found:
                    found.append(line)
    return found


def points() -> list[Point]:
    return [p for p in _all_points() if p.name not in cfg.INSTALL_SKIP]


def _all_points() -> list[Point]:
    return [
        Point("claude_mcp", "MCP в Claude Code",
              lambda: _json_check(cfg.CLAUDE_JSON, claude_servers()),
              lambda c: _json_fix(cfg.CLAUDE_JSON, claude_servers(), c)),
        Point("antigravity_mcp", "MCP в Antigravity (основной и Jio)",
              lambda: _json_check(cfg.ANTIGRAVITY_MCP_CONFIG, antigravity_servers()),
              lambda c: _json_fix(cfg.ANTIGRAVITY_MCP_CONFIG, antigravity_servers(), c)),
        Point("hermes_mcp", "MCP в Hermes", _hermes_check, _hermes_fix),
        Point("codex_mcp", "MCP в Codex", _codex_check, _codex_fix),
        Point("jio_access", "Доступ Jio к программам моста", lambda: _jio_access_check(), None),
        Point("agent_tables", "Таблицы «Кто кому пишет»", _tables_check, _tables_fix),
        Point("gemini_md", "Раздел ролей в GEMINI.md", _gemini_check, _gemini_fix),
        Point("python_path", "Python для службы",
              lambda: _file_check(cfg.PYTHON_PATH_FILE, _pypath_bytes(), "файла с путём к Python"), _pypath_fix),
        Point("startup_vbs", "Автозагрузка службы", lambda: _file_check(cfg.STARTUP_VBS, _startup_bytes(), "автозагрузка"),
              _startup_fix),
        Point("desktop_bat", "Ярлыки «Хаб агентов» и «Окна агентов»", _bat_check, _bat_fix),
        Point("backup_task", "Задача резервной копии", _task_check, _task_fix),
        Point("precommit_hook", "Проверки перед коммитом", _hook_check, _hook_fix),
        Point("stale_paths", "Старые пути", _stale_check, None),
    ]


def doctor(verbose: bool = True) -> list[Finding]:
    found: list[Finding] = []
    for p in points():
        try:
            probs = p.check()
        except Exception as exc:  # noqa: BLE001
            probs = [f"проверка упала: {type(exc).__name__}: {exc}"]
        found += [Finding(p.name, pr) for pr in probs]
        if verbose:
            print(f"[{'OK' if not probs else '!!'}] {p.title}")
            for pr in probs:
                print(f"     - {pr}")
    return found


def install(dry_run: bool = False, verbose: bool = True) -> list[str]:
    ctx = Ctx(dry_run=dry_run)
    changed: list[str] = []
    for p in points():
        if p.fix is None:
            continue
        try:
            done = p.fix(ctx)
        except Exception as exc:  # noqa: BLE001  одна повреждённая настройка не должна срывать остальные
            print(f"не получилось: {p.title}: {type(exc).__name__}: {exc}")
            continue
        changed += done
        if verbose:
            for d in done:
                print(f"{'будет изменено' if dry_run else 'изменено'}: {d}")
    if verbose:
        if not changed:
            print("Изменений не нужно.")
        elif not dry_run:
            print(f"Копии прежних файлов: {cfg.SETUP_BACKUP_DIR / ctx.stamp}")
    return changed


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Установщик и проверка точек подключения мостов")
    ap.add_argument("command", choices=["doctor", "install"])
    ap.add_argument("--dry-run", action="store_true", help="для install: только показать изменения")
    ap.add_argument("--takeover", action="store_true",
                    help="для install: забрать подключения у другой папки мостов на этом ПК")
    args = ap.parse_args(argv)
    if args.command == "install":
        foreign = foreign_copies()
        if foreign and not args.takeover:
            print("На этом ПК уже подключены мосты из другой папки — ничего не меняю, чтобы агенты не потеряли к ним доступ:")
            print("\n".join("  " + f for f in foreign))
            print("Обновите ту копию. Заменить её этой: install --takeover.")
            return 2
        install(dry_run=args.dry_run)
        if args.dry_run:
            return 0
        print()
    return 1 if doctor() else 0


if __name__ == "__main__":
    raise SystemExit(main())
