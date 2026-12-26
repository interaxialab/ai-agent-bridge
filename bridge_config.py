"""bridge_config — все пути и адреса мостов в одном месте.

Код мостов запускается и из-под владельца, и из-под Jio (окно Antigravity Jio, его MCP и сайдкар),
поэтому домашние папки обоих пользователей заданы явно, а не через ``~``. Любой путь можно
переопределить переменной окружения ``BRIDGE_<ИМЯ>`` (например ``BRIDGE_MEDIA_ROOT``) или строкой
``"MEDIA_ROOT": "..."`` в ``bridge_local.json`` (пример — ``bridge_local.example.json``).

Подключение из модуля в agent_hub / claude_bridge / gemini_bridge::

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import bridge_config as cfg

Новые пути добавлять сюда, а не в код: тест ``check_no_hardcoded_paths`` в
``agent_hub/bridge_audit_tests.py`` падает на строке ``C:\\Users\\...`` в любом другом файле
(кроме строк с пометкой ``# path-ok`` — данные для тестов).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _read_local() -> dict:
    """Личные настройки этого ПК: bridge_local.json рядом с этим файлом (в git не попадает)."""
    try:
        data = json.loads((Path(__file__).resolve().parent / "bridge_local.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_LOCAL = _read_local()


def setting(name: str, default=""):
    """Значение из переменной BRIDGE_<ИМЯ>, иначе из bridge_local.json, иначе default."""
    value = os.environ.get(f"BRIDGE_{name}")
    return value if value else _LOCAL.get(name, default)


def _p(name: str, default: Path | str) -> Path:
    return Path(setting(name, default))


def flag(name: str, default: bool = False) -> bool:
    return str(setting(name, default)).strip().lower() in ("1", "true", "yes")


def _first_file(*paths) -> Path:
    """Первый существующий файл, иначе первый путь списка."""
    return next((Path(p) for p in paths if Path(p).is_file()), Path(paths[0]))


def _this_python() -> Path:
    """Python, которым запущен этот процесс (для pythonw.exe — соседний python.exe)."""
    exe = Path(sys.executable or "python.exe")
    return _first_file(exe.with_name("python.exe"), exe)


# Корень мостов — там, где лежит этот файл (переезд папки ничего не ломает).
BRIDGE_ROOT = Path(__file__).resolve().parent
HUB_DIR = BRIDGE_ROOT / "agent_hub"
CLAUDE_BRIDGE_DIR = BRIDGE_ROOT / "claude_bridge"
GEMINI_BRIDGE_DIR = BRIDGE_ROOT / "gemini_bridge"

# Пользователи и общие папки Windows.
OWNER_HOME = _p("OWNER_HOME", Path.home())
# true — агент «antigravity» работает в обычном Antigravity этого пользователя (второго пользователя Windows нет).
# Тогда мост не закрывает и не перезапускает его окно.
ANTIGRAVITY_SHARED = flag("ANTIGRAVITY_SHARED")
JIO_HOME = _p("JIO_HOME", OWNER_HOME if ANTIGRAVITY_SHARED else r"C:\Users\Jio")
PUBLIC_DIR = _p("PUBLIC_DIR", r"C:\Users\Public")
DESKTOP = _p("DESKTOP", OWNER_HOME / "Desktop")
OWNER_LOCALAPPDATA = _p("OWNER_LOCALAPPDATA", OWNER_HOME / "AppData" / "Local")
OWNER_APPDATA = _p("OWNER_APPDATA", OWNER_HOME / "AppData" / "Roaming")
STARTUP_DIR = OWNER_APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"

# Соседние проекты (мосты их только читают или кладут туда результат).
MEDIA_ROOT = _p("MEDIA_ROOT", DESKTOP / "agent_media")        # ролики: videos, .env, озвучка
PROJECT_REPO = _p("PROJECT_REPO", DESKTOP / "project")      # сайт (правила проекта — его AGENTS.md)
AI_BACKUP_DIR = _p("AI_BACKUP_DIR", DESKTOP / "Agent_AI_Backup")

# Ключи и секреты (сам файл вне репозиториев).
API_KEYS_PATH = _p("API_KEYS_PATH", DESKTOP / "api_keys.json")
API_KEYS_TXT = _p("API_KEYS_TXT", DESKTOP / "Api key.txt")
# Ключи в зашифрованном виде (DPAPI, этап 8): secret_store.py; api_keys.json — только старый источник для переноса.
SECRET_STORE_PATH = _p("SECRET_STORE_PATH", HUB_DIR / "state" / "secrets.dpapi")
MEDIA_ENV = MEDIA_ROOT / ".env"

# Python, которым запускаются службы и MCP.
PYTHON_EXE = _p("PYTHON_EXE", _first_file(OWNER_LOCALAPPDATA / "Programs" / "Python" / "Python310" / "python.exe",
                                          _this_python()))

# Agents: Hermes, DeepSeek Harness, agent-desktop.
HERMES_DIR = _p("HERMES_DIR", OWNER_LOCALAPPDATA / "hermes")
# Codex (OpenAI): сам codex.exe, без обёртки npm — иначе по таймауту останется живой дочерний процесс.
CODEX_EXE = _p("CODEX_EXE", OWNER_APPDATA / "npm" / "node_modules" / "@openai" / "codex" / "node_modules" / "@openai"
               / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe")
CODEX_HOME = _p("CODEX_HOME", OWNER_HOME / ".codex")             # вход в ChatGPT, сессии и config.toml
CODEX_JIO_HOME = _p("CODEX_JIO_HOME", OWNER_HOME / ".codex-2" if JIO_HOME == OWNER_HOME else JIO_HOME / ".codex")  # второй аккаунт
CODEX_CONFIG = _p("CODEX_CONFIG", CODEX_HOME / "config.toml")
DSH_HOME = _p("DSH_HOME", OWNER_HOME)                           # в нём папка .dsh
AGENT_DESKTOP_EXE = _p("AGENT_DESKTOP_EXE", OWNER_APPDATA / "npm" / "node_modules" / "agent-desktop"
                       / "bin" / "agent-desktop-win32-x64.exe")
# Браузер для фоновых задач Antigravity: встроенный работает только в чате, открытом в окне.
NODE_JS_EXE = _p("NODE_JS_EXE", r"C:\Program Files\nodejs\node.exe")
PLAYWRIGHT_MCP_JS = _p("PLAYWRIGHT_MCP_JS", OWNER_APPDATA / "npm" / "node_modules" / "@playwright" / "mcp" / "cli.js")
AGENT_DESKTOP_CMD = _p("AGENT_DESKTOP_CMD", OWNER_APPDATA / "npm" / "agent-desktop.cmd")

# Antigravity Jio (второе окно Antigravity под пользователем Jio).
JIO_BIN_DIR = _p("JIO_BIN_DIR", OWNER_LOCALAPPDATA / "Programs" / "antigravity" if ANTIGRAVITY_SHARED
                 else PUBLIC_DIR / "Antigravity_Jio_Bin")
JIO_MARK = str(JIO_BIN_DIR) if ANTIGRAVITY_SHARED else "Antigravity_Jio_Bin"   # по нему узнают процессы этого окна
JIO_LANG_SERVER_EXE = JIO_BIN_DIR / "resources" / "bin" / "language_server.exe"
JIO_APP_DATA_DIR = _p("JIO_APP_DATA_DIR", JIO_HOME / ".gemini" / "antigravity")
JIO_CONVERSATIONS_DB = JIO_APP_DATA_DIR / "conversation_summaries.db"
JIO_START_SCRIPT = _p("JIO_START_SCRIPT", PUBLIC_DIR / "start_jio_agy.ps1")
JIO_RUN_BAT = _p("JIO_RUN_BAT", PUBLIC_DIR / "run_jio_agy.bat")
JIO_LEGACY_AUDIT_STATE = (JIO_APP_DATA_DIR / "sidecar_data" / "daily-bridge-audit" / "data"
                          / "last_audit_state.json")

# Правила агентов вне репозитория.
OWNER_GEMINI_MD = _p("OWNER_GEMINI_MD", OWNER_HOME / ".gemini" / "GEMINI.md")
JIO_GEMINI_MD = _p("JIO_GEMINI_MD", JIO_HOME / ".gemini" / "GEMINI.md")   # окно Jio копирует его из файла владельца
AGENTS_MD = _p("AGENTS_MD", OWNER_HOME / ".agents" / "AGENTS.md")

# Точки подключения мостов, которые ведёт bridge_setup.py (install / doctor).
CLAUDE_JSON = _p("CLAUDE_JSON", OWNER_HOME / ".claude.json")
ANTIGRAVITY_MCP_CONFIG = _p("ANTIGRAVITY_MCP_CONFIG", OWNER_HOME / ".gemini" / "config" / "mcp_config.json")
HERMES_CONFIG = _p("HERMES_CONFIG", OWNER_LOCALAPPDATA / "hermes" / "config.yaml")
STARTUP_VBS = _p("STARTUP_VBS", STARTUP_DIR / "Agent_Hub_Bridge.vbs")
DESKTOP_HUB_BAT = _p("DESKTOP_HUB_BAT", DESKTOP / "Хаб_агентов.bat")
DESKTOP_SHOW_BAT = _p("DESKTOP_SHOW_BAT", DESKTOP / "Окна_агентов.bat")
# Пустое значение BRIDGE_BACKUP_TASK_NAME отключает работу с Планировщиком (тесты).
BACKUP_TASK_NAME = os.environ.get("BRIDGE_BACKUP_TASK_NAME", "Agent AI Backup")
# Точки, которые install и doctor пропускают (программы нет на этом ПК или человек отказался); см. bridge_onboard.py.
INSTALL_SKIP = tuple(setting("INSTALL_SKIP", []) or ())
# Путь к Python для запуска службы из .vbs и bridge.ps1 (пишет install).
PYTHON_PATH_FILE = _p("PYTHON_PATH_FILE", HUB_DIR / "state" / "python_path.txt")
SETUP_BACKUP_DIR = _p("SETUP_BACKUP_DIR", HUB_DIR / "state" / "setup_backups")

# Правила «кто кому пишет»: личные (rules.local.json, в git не попадают), если они есть, иначе общие.
RULES_PATH = HUB_DIR / ("rules.local.json" if (HUB_DIR / "rules.local.json").is_file() else "rules.json")

# Обмен файлами с веб-агентами (Google Диск и его локальное зеркало).
GDRIVE_BRIDGE_DIR = _p("GDRIVE_BRIDGE_DIR", r"G:\Мой диск\Antigravity_Bridge")
PUBLIC_BRIDGE_DIR = _p("PUBLIC_BRIDGE_DIR", PUBLIC_DIR / "Antigravity_Bridge")
GDRIVE_OUTBOX_DIR = GDRIVE_BRIDGE_DIR / "outbox"
PUBLIC_OUTBOX_DIR = PUBLIC_BRIDGE_DIR / "outbox"
SCREENSHOT_DIR = PUBLIC_BRIDGE_DIR / "screenshots"

# Прокси для окон Antigravity.
MAIN_PROXY_SCRIPT = PUBLIC_DIR / "main_agy_proxy.js"
JIO_PROXY_SCRIPT = PUBLIC_DIR / "jio_doh_proxy.py"

# Chrome для веб-агентов: Argon/Neon (Gemini, CDP 9222) и Flow Studio (CDP 9223).
CHROME_EXE = _p("CHROME_EXE", _first_file(r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                                          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                                          OWNER_LOCALAPPDATA / "Google" / "Chrome" / "Application" / "chrome.exe"))
FLOW_DATA_DIR = _p("FLOW_DATA_DIR", r"C:\FlowStudioData")
GEMINI_CDP_URL = os.environ.get("BRIDGE_GEMINI_CDP_URL", "http://127.0.0.1:9222")

# Личное для этого ПК: только из bridge_local.json или переменных, в коде значений нет.
WINDOWS_ACCOUNTS = list(setting("WINDOWS_ACCOUNTS", []) or [])   # учётные записи Windows, которым нужны общие папки и скрытый стол
TELEGRAM_OWNER_CHAT_ID = int(setting("TELEGRAM_OWNER_CHAT_ID", 0) or 0)
VPN_REQUIRED = flag("VPN_REQUIRED")   # проверять VPN перед задачами службы
# Брать вход Claude Code из запущенного приложения Claude, если у отдельного запуска claude своего входа нет.
CLAUDE_TOKEN_FROM_DESKTOP = flag("CLAUDE_TOKEN_FROM_DESKTOP")
VPN_EXPECTED_IPS = list(setting("VPN_EXPECTED_IPS", []) or [])
ANTIGRAVITY_PROJECT_ID = str(setting("ANTIGRAVITY_PROJECT_ID", ""))
ANTIGRAVITY_AUDIT_PROJECT_ID = str(setting("ANTIGRAVITY_AUDIT_PROJECT_ID", ""))

# Адреса.
PC_BRIDGE_PORT = int(setting("PC_BRIDGE_PORT", 8767))
PC_BRIDGE_URL = f"http://127.0.0.1:{PC_BRIDGE_PORT}"


def add_bridge_paths(*dirs: Path) -> None:
    """Добавляет папки мостов в sys.path (по умолчанию — все три), без повторов."""
    import sys

    for d in dirs or (HUB_DIR, CLAUDE_BRIDGE_DIR, GEMINI_BRIDGE_DIR, BRIDGE_ROOT):
        s = str(d)
        if s not in sys.path:
            sys.path.insert(0, s)
