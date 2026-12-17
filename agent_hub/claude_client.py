"""
claude_client.py — Модуль интеграции Claude Code в agent_hub на ПК владельца.
Позволяет вызывать локальный Claude Code с доступом к репозиторию project.
"""

import glob
import os
import sys
import json
import time
import shutil
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Any

CLAUDE_USER_DIR = Path(os.path.expanduser("~")) / ".claude"
TOKEN_CACHE_FILE = CLAUDE_USER_DIR / "oauth_token_cache.json"
import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
DEFAULT_CWD = str(cfg.PROJECT_REPO)


def get_claude_exe() -> Optional[str]:
    """Находит актуальный исполняемый файл claude.exe (без жёсткой привязки к версии)."""
    env_exe = os.environ.get("CLAUDE_CODE_EXE")
    if env_exe and os.path.isfile(env_exe):
        return env_exe

    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            name = (proc.info.get("name") or "").lower()
            exe = proc.info.get("exe") or ""
            if name == "claude.exe" and "claude-code" in exe.lower() and os.path.isfile(exe):
                return exe
    except Exception:
        pass

    own = Path.home() / ".local" / "bin" / "claude.exe"  # отдельная установка Claude Code
    if own.is_file():
        return str(own)

    search_roots = []
    for root in (os.environ.get("LOCALAPPDATA", ""), str(cfg.OWNER_LOCALAPPDATA)):
        if root and root not in search_roots:
            search_roots.append(root)
    for local_app in search_roots:
        candidates = glob.glob(os.path.join(local_app, "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"))
        if candidates:
            candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            return candidates[0]

    return shutil.which("claude")


CLAUDE_EXE = get_claude_exe() or ""


def get_claude_token() -> Optional[dict]:
    """
    Получает актуальные учетные данные Claude Code.
    1. Ищет активный процесс claude.exe (Claude Desktop) и считывает CLAUDE_CODE_OAUTH_TOKEN.
    2. Сохраняет в локальный кэш ~/.claude/oauth_token_cache.json.
    3. Если процесс не найден, читает из кэша.
    """
    try:
        import psutil
        for proc in psutil.process_iter(['pid', 'name']):
            if 'claude' in (proc.info['name'] or '').lower():
                try:
                    env = proc.environ()
                    token = env.get("CLAUDE_CODE_OAUTH_TOKEN")
                    if token:
                        data = {
                            "token": token,
                            "account_uuid": env.get("CLAUDE_CODE_ACCOUNT_UUID"),
                            "org_uuid": env.get("CLAUDE_CODE_ORGANIZATION_UUID"),
                            "user_email": env.get("CLAUDE_CODE_USER_EMAIL"),
                            "tier": env.get("CLAUDE_CODE_RATE_LIMIT_TIER", "default_claude_ai"),
                            "subscription": env.get("CLAUDE_CODE_SUBSCRIPTION_TYPE", "pro"),
                            "base_url": env.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
                            "updated_at": time.time()
                        }
                        try:
                            CLAUDE_USER_DIR.mkdir(parents=True, exist_ok=True)
                            with open(TOKEN_CACHE_FILE, "w", encoding="utf-8") as f:
                                json.dump(data, f, ensure_ascii=False, indent=2)
                        except Exception:
                            pass
                        return data
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    continue
    except Exception:
        pass

    if TOKEN_CACHE_FILE.exists():
        try:
            with open(TOKEN_CACHE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    return None


def get_claude_env() -> dict:
    """Окружение для запуска claude. Обычно у него свой вход (claude → /login); вход из приложения Claude
    берётся, только если человек разрешил это сам: CLAUDE_TOKEN_FROM_DESKTOP в bridge_local.json."""
    env = os.environ.copy()
    token_data = get_claude_token() if getattr(cfg, "CLAUDE_TOKEN_FROM_DESKTOP", True) else None
    if token_data and token_data.get("token"):
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token_data["token"]
        if token_data.get("account_uuid"):
            env["CLAUDE_CODE_ACCOUNT_UUID"] = token_data["account_uuid"]
        if token_data.get("org_uuid"):
            env["CLAUDE_CODE_ORGANIZATION_UUID"] = token_data["org_uuid"]
        if token_data.get("user_email"):
            env["CLAUDE_CODE_USER_EMAIL"] = token_data["user_email"]
        if token_data.get("tier"):
            env["CLAUDE_CODE_RATE_LIMIT_TIER"] = token_data["tier"]
        if token_data.get("subscription"):
            env["CLAUDE_CODE_SUBSCRIPTION_TYPE"] = token_data["subscription"]
        if token_data.get("base_url"):
            env["ANTHROPIC_BASE_URL"] = token_data["base_url"]

    # Удаляем сокеты и флаги pipe-интерфейса Claude Desktop, чтобы claude.exe работал как независимый CLI
    for k in ["CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_ENTRYPOINT"]:
        env.pop(k, None)

    return env


def is_available() -> bool:
    """Проверяет доступность бинарника и токена Claude Code."""
    exe = get_claude_exe()
    if not exe or not os.path.exists(exe):
        return False
    if not getattr(cfg, "CLAUDE_TOKEN_FROM_DESKTOP", True):
        return True
    token_data = get_claude_token()
    return bool(token_data and token_data.get("token"))


def list_chats(limit: int = 30) -> List[Dict[str, Any]]:
    """Возвращает список диалогов/сессий Claude Code."""
    projects_dir = CLAUDE_USER_DIR / "projects"
    chats = []
    if not projects_dir.exists():
        return chats

    # Сканируем папки проектов
    for pdir in projects_dir.iterdir():
        if not pdir.is_dir():
            continue
        # Имя проекта из названия папки (например C--Users-Owner-Desktop-project -> project)
        raw_name = pdir.name
        proj_name = raw_name.split("-")[-1] if "-" in raw_name else raw_name
        if not proj_name:
            proj_name = "project"

        for sdir in pdir.iterdir():
            if not sdir.is_dir() or sdir.name == "memory":
                continue
            session_id = sdir.name
            title_file = sdir / "custom-title.json"
            title = session_id[:8]
            mtime = sdir.stat().st_mtime
            if title_file.exists():
                try:
                    with open(title_file, encoding="utf-8") as f:
                        tdata = json.load(f)
                        if tdata.get("customTitle"):
                            title = tdata["customTitle"]
                except Exception:
                    pass

            chats.append({
                "id": session_id,
                "title": title,
                "project": proj_name,
                "cwd": DEFAULT_CWD,
                "agent": "claude",
                "updated_at": mtime,
                "time_iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))
            })

    # Сортируем по времени (сначала свежие)
    chats.sort(key=lambda x: x["updated_at"], reverse=True)
    return chats[:limit]


def ask_claude(
    prompt: str,
    timeout: int = 600,
    session_id: Optional[str] = None,
    cwd: Optional[str] = None,
    new_chat: bool = True,
    effort: Optional[str] = None,
    model: Optional[str] = None,
    ultracode: bool = False,
    extra_env: Optional[dict] = None
) -> str:
    """
    Выполняет запрос к локальному Claude Code в неинтерактивном режиме (-p).
    """
    exe = get_claude_exe()
    if not exe or not os.path.exists(exe):
        raise RuntimeError("Claude Code не найден: установите его или укажите путь в переменной CLAUDE_CODE_EXE")

    env = get_claude_env()
    if extra_env:
        # служебные переменные моста (HUB_DEPTH, HUB_CHAIN, HUB_SENDER) — защита от рекурсии
        env.update({str(k): str(v) for k, v in extra_env.items() if str(k).startswith("HUB_")})
    work_dir = cwd or DEFAULT_CWD
    if not os.path.exists(work_dir):
        work_dir = os.path.dirname(os.path.abspath(__file__))

    # claude.cmd (установка через npm) идёт через cmd.exe, который портит кавычки и переносы: задача — через stdin.
    via_stdin = exe.lower().endswith((".cmd", ".bat"))
    cmd = [exe, "-p"] if via_stdin else [exe, "-p", prompt]
    if effort:
        eff_str = str(effort).strip().lower()
        effort_map = {
            "turbo": "low", "low": "low", "низкий": "low",
            "normal": "medium", "medium": "medium", "средний": "medium",
            "high": "high", "высокий": "high", "сверхвысокий": "high", "very-high": "high",
            "max": "max", "максимальный": "max"
        }
        val = effort_map.get(eff_str, "medium")
        cmd.append(f"--effort={val}")
    if model and model not in ("default", "inherit"):
        cmd.append(f"--model={model}")
    if ultracode:
        cmd.extend(["--append-system-prompt", "Ultracode mode enabled: provide ultra-precise, rigorous and efficient engineering solutions."])
    if session_id and not new_chat and session_id not in ("new", "last"):
        cmd.extend(["--resume", session_id])

    try:
        res = subprocess.run(
            cmd,
            env=env,
            cwd=work_dir,
            **({"input": prompt} if via_stdin else {"stdin": subprocess.DEVNULL}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Claude Code не ответил за {timeout} секунд")

    out = (res.stdout or "").strip()
    if res.returncode != 0:
        err = (res.stderr or "").strip()
        raise RuntimeError(f"Ошибка Claude Code (код {res.returncode}): {err or out}")

    if not out:
        raise RuntimeError("Claude Code вернул пустой ответ")

    return out


if __name__ == "__main__":
    print("Проверка Claude Code:")
    print("Available:", is_available())
    token = get_claude_token()
    print("User email:", token.get("user_email") if token else "None")
    chats = list_chats(5)
    print("Chats count:", len(chats))
    for c in chats:
        print(f" - [{c['id'][:8]}] {c['title']} ({c['time_iso']})")
