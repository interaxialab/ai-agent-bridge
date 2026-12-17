"""Пути ядра моста (папки журнала, сообщений, замков, рабочих папок) и программ агентов.

Меняются переменными BRIDGE_* через bridge_config; тесты подменяют их здесь."""

from __future__ import annotations

import os
import sys

HUB_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # agent_hub
BRIDGE_DIR = os.path.dirname(HUB_DIR)  # корень мостов
if BRIDGE_DIR not in sys.path:
    sys.path.insert(0, BRIDGE_DIR)
import bridge_config as cfg  # noqa: E402
LOG_DIR = os.path.join(HUB_DIR, "log")
MSG_DIR = os.path.join(HUB_DIR, "messages")
LOCK_DIR = os.path.join(HUB_DIR, "locks")
WORK_DIR = os.path.join(HUB_DIR, "work")
RULES_PATH = os.path.join(HUB_DIR, "rules.json")
if HUB_DIR not in sys.path:
    sys.path.insert(0, HUB_DIR)

LOCAL = os.environ.get("LOCALAPPDATA", "")
ROAMING = os.environ.get("APPDATA", "")
_OWNER_HOME = str(cfg.OWNER_HOME)
_OWNER_LOCAL = str(cfg.OWNER_LOCALAPPDATA)


def _pick_local_base(rel_probe: str) -> str:
    """Возвращает LOCALAPPDATA текущего пользователя или C:\\Users\\Owner\\AppData\\Local (для Jio)."""
    for base in (LOCAL, _OWNER_LOCAL):
        if base and os.path.exists(os.path.join(base, rel_probe)):
            return base
    return LOCAL or _OWNER_LOCAL


_DSH_LOCAL = _pick_local_base(os.path.join("Programs", "DeepSeek Harness", "DeepSeek Harness.exe"))
_HERMES_LOCAL = _pick_local_base(os.path.join("hermes", "bin", "hermes.exe"))

DSH_EXE = os.path.join(_DSH_LOCAL, "Programs", "DeepSeek Harness", "DeepSeek Harness.exe")
DSH_CLI_JS = os.path.join(_DSH_LOCAL, "Programs", "DeepSeek Harness", "resources", "app.asar",
                          "dsh", "node_modules", "@deepseek-ai", "dsh-desktop-host", "lib", "cli.js")
DSH_PATCH = os.path.join(HUB_DIR, "deepseek", "bridge.patch.yml")
HERMES_EXE = os.path.join(_HERMES_LOCAL, "hermes", "bin", "hermes.exe")
NODE_EXE = r"C:\Program Files\nodejs\node.exe"
JIO_ROLES_PATH = os.path.join(HUB_DIR, "jio_roles.json")


ARGON_CHROME_PROFILE = r"C:\ArgonGeminiData"
FLOW_CHROME_PROFILE = r"C:\FlowStudioData"


COOLDOWN_PATH = os.path.join(HUB_DIR, "state", "cooldown.json")


ACTIVE_DIR = os.path.join(HUB_DIR, "active")
