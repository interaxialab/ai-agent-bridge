"""
pc_bridge_service.py — Фоновая служба моста agent_hub на ПК владельца.
1. Обслуживает локальные запросы статуса, проверки японского VPN и запуска агентов.
2. Наружу ничего не пробрасывает.
3. Если включено VPN_REQUIRED (bridge_local.json), проверяет VPN перед выполнением задач.
"""

import ctypes
import http.server
import json
import logging
import logging.handlers
import os
import shutil
import socket
import socketserver
import sys
import threading
import time
import urllib.parse
from pathlib import Path

# Импорт внутренних модулей agent_hub
CURRENT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CURRENT_DIR))
sys.path.insert(0, str(CURRENT_DIR.parent))
import bridge_config as cfg  # noqa: E402
import bridge_runtime as rt  # noqa: E402

LOG_DIR = CURRENT_DIR / "log"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "pc_bridge.log"

# Защита от сбоя при запуске через pythonw.exe / wscript (когда sys.stdout и sys.stderr = None)
try:
    if sys.stdout is None or not hasattr(sys.stdout, "write"):
        sys.stdout = open(str(LOG_FILE), "a", encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    if sys.stderr is None or not hasattr(sys.stderr, "write"):
        sys.stderr = open(str(LOG_FILE), "a", encoding="utf-8", errors="replace")
except Exception:
    pass

import vpn_guard
import agent_launcher

try:
    import hub
except ImportError:
    hub = None

import uuid

ACTIVE_TASKS = {}

from local_secrets import get_secret  # noqa: E402

try:
    BOT_TOKEN = get_secret("telegram", "pc_bridge_bot", env="PC_BRIDGE_TG_TOKEN")
except RuntimeError:  # бот не настроен: служба работает без уведомлений
    BOT_TOKEN = ""
OWNER_CHAT_ID = cfg.TELEGRAM_OWNER_CHAT_ID

def send_telegram_result(target: str, prompt: str, ans: str = "", error: str = None,
                         duration: float = 0.0, model: str = None, effort: str = None, project: str = None):
    if not BOT_TOKEN or not OWNER_CHAT_ID:
        return
    import urllib.request
    agent_titles = {
        "claude": "Claude Code",
        "antigravity": "Google Antigravity",
        "antigravity_jio": "Google Antigravity (Jio)",
        "antigravity-jio": "Google Antigravity (Jio)",
        "argon": "Gemini 4 Argon",
        "neon": "Gemini 4 Neon",
        "flow": "Google Flow",
        "codex": "GPT Codex",
        "codex_jio": "GPT Codex (Jio)",
        "deepseek": "DeepSeek Harness",
        "hermes": "Hermes Agent",
    }
    agent_name = agent_titles.get(target.lower(), target)
    model_label = f" • {model}" if model else ""
    effort_label = f" | Режим: {effort}" if effort else ""
    proj_label = f" | Проект: {project}" if project else ""

    prompt_clean = prompt.strip()
    prompt_display = prompt_clean[:500] + "..." if len(prompt_clean) > 500 else prompt_clean

    if error:
        full_text = (
            f"⚠️ [{agent_name}{model_label}] Ошибка выполнения\n"
            f"⏱ Время: {duration:.1f} с{proj_label}\n\n"
            f"📋 Задача:\n{prompt_display}\n\n"
            f"❌ Причина сбоя:\n{error}"
        )
    else:
        header = (
            f"🤖 [{agent_name}{model_label}]\n"
            f"⏱ Время: {duration:.1f} с{effort_label}{proj_label}\n\n"
            f"📋 Задача:\n{prompt_display}\n\n"
            f"💬 Ответ агента:\n\n"
        )
        full_text = header + (ans.strip() if ans else "Ответ получен.")

    max_len = 4000
    if len(full_text) <= max_len:
        messages = [full_text]
    else:
        messages = []
        remaining = full_text
        while remaining:
            if len(remaining) <= max_len:
                messages.append(remaining)
                break
            split_idx = remaining.rfind("\n", 0, max_len)
            if split_idx < 1000:
                split_idx = max_len
            messages.append(remaining[:split_idx])
            remaining = remaining[split_idx:].lstrip()
        total = len(messages)
        messages = [f"[{i+1}/{total}]\n{m}" for i, m in enumerate(messages)]

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    for msg in messages:
        try:
            payload = json.dumps({"chat_id": OWNER_CHAT_ID, "text": msg}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as _:
                pass
        except Exception as e:
            logger.error("Ошибка отправки Telegram сообщения: %s", e)

def send_telegram_text(text: str) -> bool:
    """Короткое служебное сообщение владельцу (уведомления о сбоях мостов)."""
    if not BOT_TOKEN or not OWNER_CHAT_ID or os.environ.get("HUB_ALERTS", "1") == "0":
        return False
    import urllib.request
    try:
        payload = json.dumps({"chat_id": OWNER_CHAT_ID, "text": text[:4000]}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", data=payload,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as _:
            return True
    except Exception as e:  # noqa: BLE001
        logger.error("Не удалось отправить уведомление в Telegram: %s", e)
        return False

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s [%(name)s]: %(message)s",
    handlers=[
        logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
        )
    ]
)
logger = logging.getLogger("pc_bridge")

LOCAL_PORT = cfg.PC_BRIDGE_PORT


def _own_start_time() -> float:
    try:
        import psutil
        return psutil.Process().create_time()
    except Exception:  # noqa: BLE001
        return time.time()


STARTED_AT = _own_start_time()


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    # На Windows SO_REUSEADDR позволяет второму сокету занять тот же 127.0.0.1:8767
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


LOCAL_HOSTS = ("127.0.0.1", "localhost")


def local_request(headers) -> bool:
    """Запрос программы этого ПК, а не веб-страницы: сайт в браузере тоже может послать POST на 127.0.0.1,
    но браузер добавляет к нему Origin (или Sec-Fetch-Site), а при подмене адреса — чужой Host."""
    def host(value: str) -> str:
        return (urllib.parse.urlsplit("//" + value.split("://", 1)[-1]).hostname or "").lower()

    origin, site = headers.get("Origin"), (headers.get("Sec-Fetch-Site") or "none").lower()
    if origin is not None and host(origin) not in LOCAL_HOSTS:
        return False
    return site in ("none", "same-origin") and host(headers.get("Host") or "127.0.0.1") in LOCAL_HOSTS


class BridgeRequestHandler(http.server.BaseHTTPRequestHandler):
    def _send_json(self, status_code: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not local_request(getattr(self, "headers", None) or {}):
            return self._send_json(403, {"ok": False, "error": "Запросы с веб-страниц не принимаются"})
        url = urllib.parse.urlparse(self.path)
        path = url.path

        if path in ("/api/ping", "/ping"):
            return self._send_json(200, {
                "ok": True,
                "device": "ПК владельца",
                "time": time.time()
            })

        elif path == "/api/vpn":
            vpn_info = vpn_guard.check_japan_vpn()
            return self._send_json(200, vpn_info)

        elif path == "/api/agents":
            agents = agent_launcher.get_agents_status()
            return self._send_json(200, agents)

        elif path == "/api/status":
            vpn_info = vpn_guard.check_japan_vpn()
            agents = agent_launcher.get_agents_status()
            return self._send_json(200, {
                "ok": True,
                "device": "ПК владельца",
                "online": True,
                "vpn": vpn_info,
                "agents": agents,
                "service": rt.describe_process(STARTED_AT, "pc_bridge_service"),
                "time": time.time()
            })

        elif path == "/api/task_status":
            query = urllib.parse.parse_qs(url.query)
            task_id = (query.get("id") or [""])[0].strip()
            task = ACTIVE_TASKS.get(task_id)
            if not task:
                return self._send_json(404, {"ok": False, "error": "Задача не найдена"})
            return self._send_json(200, {
                "ok": True,
                "task_id": task_id,
                **task
            })

        elif path == "/api/chats":
            query = urllib.parse.parse_qs(url.query)
            agent = (query.get("agent") or [""])[0].strip().lower()
            if hub:
                agent = hub._canon(agent)
            try:
                import sessions_hub
                chats = sessions_hub.list_chats(agent, limit=60)
                projects = sessions_hub.list_projects(chats)
                last = sessions_hub.last_hub_chat(agent)
                return self._send_json(200, {
                    "ok": True,
                    "agent": agent,
                    "chats": chats,
                    "projects": projects,
                    "last": last
                })
            except Exception as e:
                logger.error("Ошибка получения чатов для %s: %s", agent, e)
                return self._send_json(500, {"ok": False, "error": str(e), "chats": [], "projects": []})

        elif path == "/api/desktop/status":
            try:
                import desktop_bridge
                res = desktop_bridge.desktop.status()
                return self._send_json(200, res)
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/desktop/apps":
            try:
                import desktop_bridge
                res = desktop_bridge.desktop.list_apps()
                return self._send_json(200, res)
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/desktop/windows":
            query = urllib.parse.parse_qs(url.query)
            app = (query.get("app") or [""])[0].strip() or None
            try:
                import desktop_bridge
                res = desktop_bridge.desktop.list_windows(app=app)
                return self._send_json(200, res)
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if not local_request(getattr(self, "headers", None) or {}):
            return self._send_json(403, {"ok": False, "error": "Запросы с веб-страниц не принимаются"})
        url = urllib.parse.urlparse(self.path)
        path = url.path
        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
        
        try:
            body = json.loads(raw_body)
        except Exception:
            body = {}

        if path == "/api/launch":
            agent_name = body.get("agent", "")
            profile_dir = body.get("profile_dir") or None
            res = agent_launcher.start_agent(agent_name, profile_dir=profile_dir)
            return self._send_json(200 if res.get("ok") else 400, res)

        elif path == "/api/hermes":
            if not hub:
                return self._send_json(500, {"ok": False, "error": "Модуль hub.py недоступен на ПК."})
            prompt = (body.get("prompt") or "").strip()
            if not prompt:
                return self._send_json(400, {"ok": False, "error": "Параметр prompt обязателен"})
            try:
                ans = hub._ask_hermes_local(
                    prompt=prompt,
                    depth=int(body.get("depth") or 1),
                    timeout=int(body.get("timeout") or 900),
                    cwd=body.get("cwd"),
                    session=body.get("session"),
                    model_cfg=body.get("model_cfg"),
                    hub_chain=body.get("hub_chain"),
                    hub_task=body.get("hub_task"),
                    hub_parent=body.get("hub_parent"),
                )
                return self._send_json(200, {"ok": True, "answer": ans})
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/desktop/snapshot":
            try:
                import desktop_bridge
                app = body.get("app")
                window_id = body.get("window_id")
                compact = body.get("compact", True)
                interactive_only = body.get("interactive_only", True)
                max_depth = int(body.get("max_depth", 8))
                include_screenshot = bool(body.get("include_screenshot", False))
                res = desktop_bridge.desktop.snapshot(
                    app=app, window_id=window_id, interactive_only=interactive_only, compact=compact,
                    max_depth=max_depth, include_screenshot=include_screenshot,
                )
                return self._send_json(200, res)
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/desktop/find":
            try:
                import desktop_bridge
                role = body.get("role")
                name = body.get("name")
                app = body.get("app")
                window_id = body.get("window_id")
                res = desktop_bridge.desktop.find(role=role, name=name, app=app, window_id=window_id)
                return self._send_json(200, res)
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/desktop/action":
            try:
                import desktop_bridge
                action = body.get("action", "")
                params = body.get("params") or {}
                for k in (
                    "ref", "text", "value", "keys", "app", "app_path_or_name", "window_id",
                    "title", "prop", "headed", "max_width", "output_dir",
                    "steps", "stop_on_error", "snapshot_after", "x", "y",
                    "to_x", "to_y", "amount", "button", "double",
                ):
                    if k in body and k not in params:
                        params[k] = body[k]
                if not action:
                    return self._send_json(400, {"ok": False, "error": "Параметр action обязателен"})
                res = desktop_bridge.execute_desktop_action(action, **params)
                return self._send_json(200 if res.get("ok", True) else 400, res)
            except Exception as e:
                return self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/task":
            # 1. ОБЯЗАТЕЛЬНАЯ ПРОВЕРКА ЯПОНСКОГО VPN ПЕРЕД ЗАДАЧЕЙ
            vpn_info = vpn_guard.check_japan_vpn(force=True)
            if not vpn_info.get("is_japan"):
                return self._send_json(403, {
                    "ok": False,
                    "error": "Запуск задачи заблокирован: японский VPN не активен!",
                    "vpn": vpn_info
                })

            target = (body.get("agent") or "").strip().lower()
            prompt = (body.get("prompt") or "").strip()
            raw_sender = (body.get("sender") or "").strip().lower()
            if "notify_telegram" in body:
                notify_telegram = bool(body.get("notify_telegram"))
            else:
                notify_telegram = raw_sender in ("", "telegram_miniapp", "miniapp", "telegram", "webapp", "bot")
            sender = raw_sender or "owner"
            if sender in ("", "telegram_miniapp", "miniapp", "telegram"):
                sender = "owner"
            
            if not target or not prompt:
                return self._send_json(400, {"ok": False, "error": "Требуется указать agent и prompt."})

            if not hub:
                return self._send_json(500, {"ok": False, "error": "Модуль hub.py недоступен на ПК."})

            chat_id = body.get("chat_id") or body.get("session") or body.get("conversation_id")
            project_id = body.get("project_id")
            project_path = body.get("project_path") or body.get("cwd")

            ask_kw = {"sender": sender}
            if target in ("antigravity", "antigravity_jio", "antigravity-jio"):
                if chat_id and chat_id not in ("new", "last"):
                    ask_kw["conversation_id"] = chat_id
                if project_id:
                    ask_kw["project_id"] = project_id
            elif target in ("argon", "neon"):
                if chat_id == "current":
                    ask_kw["new_chat"] = False
                else:
                    ask_kw["new_chat"] = True
            elif target in ("claude", "codex", "codex_jio", "deepseek", "hermes"):
                if chat_id and chat_id not in ("new", "last"):
                    ask_kw["session"] = chat_id
                if project_path:
                    ask_kw["cwd"] = project_path

            # Отправка агентом из песочницы (hub_cli): цепочка, шаг и срок приходят вместе с задачей.
            chain = [hub._canon(str(a)) for a in body.get("chain") or []][:10]
            if chain:
                ask_kw["depth"] = max(int(body.get("depth") or 1), hub._active_depth(hub._canon(sender)) + 1)
                ask_kw["timeout"] = max(30, min(int(body.get("timeout") or 900), 3600))
                if body.get("role"):
                    ask_kw["role"] = body["role"]

            model = body.get("model")
            effort = body.get("effort") or body.get("reasoning")
            if hub._canon(target) == "antigravity" and not chain and \
                    (ask_kw.get("conversation_id") or model not in hub.load_rules().get("jio_models", {}).get("families", {})):
                model = effort = None  # приложения шлют свои названия моделей и уровни — берём основную
            if body.get("model_reason"):
                ask_kw["model_reason"] = str(body["model_reason"])
            if model:
                ask_kw["model"] = model
            if effort:
                ask_kw["effort"] = effort
            if body.get("save_as"):
                # От агента из песочницы — только имя файла, без пути.
                ask_kw["save_as"] = os.path.basename(str(body["save_as"])) if chain else body["save_as"]
            if body.get("aspect_ratio"):
                ask_kw["aspect_ratio"] = body["aspect_ratio"]
            if body.get("ultracode"):
                ask_kw["ultracode"] = True

            is_async = body.get("async", True)
            task_id = f"task_{uuid.uuid4().hex[:10]}"
            t = start_service_task(task_id, {
                "agent": target, "prompt": prompt, "ask_kw": ask_kw, "chat_id": chat_id,
                "project_path": project_path, "notify_telegram": notify_telegram,
                "model": model, "effort": effort, "chain": chain,
            })

            if is_async:
                return self._send_json(200, {
                    "ok": True,
                    "task_id": task_id,
                    "status": "running",
                    "agent": target,
                    "vpn": vpn_info
                })
            else:
                t.join(timeout=300)
                res = ACTIVE_TASKS[task_id]
                if res["status"] == "done":
                    return self._send_json(200, {
                        "ok": True,
                        "agent": target,
                        "answer": res["answer"],
                        "vpn": vpn_info
                    })
                elif res["status"] == "error":
                    return self._send_json(500, {
                        "ok": False,
                        "error": res["error"]
                    })
                else:
                    return self._send_json(504, {
                        "ok": False,
                        "error": "Время ожидания ответа агента истекло (тайм-аут 300с)"
                    })

        self._send_json(404, {"error": "Not found"})

    def log_message(self, format, *args):
        # Подавляем лишний шум стандартного HTTP-сервера
        pass


def run_http_server(server=None):
    try:
        if server is None:
            server = ThreadingServer(("127.0.0.1", LOCAL_PORT), BridgeRequestHandler)
            logger.info("Локальный HTTP API сервер запущен на 127.0.0.1:%d", LOCAL_PORT)
        server.serve_forever()
    except Exception as e:
        logger.error("Сбой запуска HTTP сервера: %s", e)


_SINGLE_INSTANCE_MUTEX = None
_SINGLE_INSTANCE_LOCK_FH = None
SERVICE_LOCK_PATH = CURRENT_DIR / "state" / "pc_bridge_service.lock"


def _release_single_instance_lock() -> None:
    global _SINGLE_INSTANCE_LOCK_FH
    fh = _SINGLE_INSTANCE_LOCK_FH
    _SINGLE_INSTANCE_LOCK_FH = None
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try:
        fh.close()
    except Exception:
        pass


def _acquire_single_instance() -> bool:
    """Гарантирует, что запущен только один экземпляр pc_bridge_service.py (межсессионно)."""
    global _SINGLE_INSTANCE_MUTEX, _SINGLE_INSTANCE_LOCK_FH
    if os.name == "nt":
        try:
            import msvcrt
            SERVICE_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
            fh = open(SERVICE_LOCK_PATH, "a+")
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                fh.close()
                return False
            _SINGLE_INSTANCE_LOCK_FH = fh
        except PermissionError:
            pass
        except Exception:
            pass
    try:
        k32 = ctypes.windll.kernel32
        k32.SetLastError(0)
        h = k32.CreateMutexW(None, False, f"Local\\AgentPcBridgeService_{LOCAL_PORT}")
        err = k32.GetLastError()
        _SINGLE_INSTANCE_MUTEX = h
        if err == 183:  # ERROR_ALREADY_EXISTS
            _release_single_instance_lock()
            return False
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.4)
            if s.connect_ex(("127.0.0.1", LOCAL_PORT)) == 0:
                _release_single_instance_lock()
                return False
    except Exception:
        pass
    return True


GDRIVE_BRIDGE_DIR = cfg.GDRIVE_BRIDGE_DIR
PUBLIC_BRIDGE_DIR = cfg.PUBLIC_BRIDGE_DIR
BRIDGE_SUBDIRS = ("inbox", "outbox", "processing")
_SKIP_EXTS = {".gdoc", ".gsheet", ".gslides", ".tmp", ".part"}
_SKIP_NAMES = {"desktop.ini", "thumbs.db"}
_MAX_SYNC_BYTES = 100 * 1024 * 1024


def _should_skip_sync_file(path: Path) -> bool:
    name_low = path.name.lower()
    if name_low in _SKIP_NAMES or name_low.endswith(".tmp_sync"):
        return True
    if path.suffix.lower() in _SKIP_EXTS:
        return True
    return False


def _sync_two_way_dir(src_root: Path, dst_root: Path, recursive: bool = True) -> None:
    """Копирует новые и более свежие файлы из src_root в dst_root без сбоев на занятых файлах."""
    if not src_root.is_dir():
        return
    try:
        dst_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return

    if recursive:
        walker = os.walk(src_root)
    else:
        try:
            entries = [e for e in os.scandir(src_root) if e.is_file()]
            walker = [(str(src_root), [], [e.name for e in entries])]
        except OSError:
            return

    for dirpath, _dirnames, filenames in walker:
        rel_dir = Path(dirpath).relative_to(src_root)
        for fname in filenames:
            src_file = Path(dirpath) / fname
            if _should_skip_sync_file(src_file):
                continue
            try:
                src_stat = src_file.stat()
                if src_stat.st_size > _MAX_SYNC_BYTES:
                    continue
                dst_file = dst_root / rel_dir / fname
                need_copy = False
                if not dst_file.exists():
                    need_copy = True
                else:
                    dst_stat = dst_file.stat()
                    if src_stat.st_mtime - dst_stat.st_mtime > 1.5 and (
                        src_stat.st_size != dst_stat.st_size or src_stat.st_mtime != dst_stat.st_mtime
                    ):
                        need_copy = True
                if not need_copy:
                    continue
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                tmp_file = dst_file.with_name(f".{dst_file.name}.{uuid.uuid4().hex[:6]}.tmp_sync")
                try:
                    shutil.copy2(src_file, tmp_file)
                    os.replace(tmp_file, dst_file)
                finally:
                    if tmp_file.exists():
                        try:
                            tmp_file.unlink()
                        except OSError:
                            pass
            except OSError as e:
                logger.debug("Пропуск синхронизации %s -> %s: %s", src_file, dst_root, e)


def _ensure_public_bridge_acls() -> None:
    """Гарантирует права чтения/записи для владелец и Jio на общую папку Antigravity_Bridge."""
    try:
        import subprocess
        subprocess.run(
            [
                "icacls",
                str(PUBLIC_BRIDGE_DIR),
                "/grant",
                *[f"{user}:(OI)(CI)F" for user in dict.fromkeys([cfg.JIO_HOME.name, *cfg.WINDOWS_ACCOUNTS])],
                "/T",
                "/C",
                "/Q",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=20,
        )
    except Exception:
        pass


def _gdrive_dir_available() -> bool:
    try:
        return GDRIVE_BRIDGE_DIR.is_dir()
    except OSError:
        return False


def sync_bridge_folder_once() -> bool:
    """Выполняет один проход двусторонней синхронизации G:\\ <-> Public; False, если G:\\ недоступен."""
    if not _gdrive_dir_available():
        return False
    for sub in BRIDGE_SUBDIRS:
        _sync_two_way_dir(GDRIVE_BRIDGE_DIR / sub, PUBLIC_BRIDGE_DIR / sub, recursive=True)
        _sync_two_way_dir(PUBLIC_BRIDGE_DIR / sub, GDRIVE_BRIDGE_DIR / sub, recursive=True)
    _sync_two_way_dir(GDRIVE_BRIDGE_DIR, PUBLIC_BRIDGE_DIR, recursive=False)
    _sync_two_way_dir(PUBLIC_BRIDGE_DIR, GDRIVE_BRIDGE_DIR, recursive=False)
    return True


def run_bridge_folder_sync() -> None:
    """Фоновая двусторонняя синхронизация G:\\Мой диск\\Antigravity_Bridge и C:\\Users\\Public\\Antigravity_Bridge."""
    try:
        PUBLIC_BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
        for sub in BRIDGE_SUBDIRS:
            (PUBLIC_BRIDGE_DIR / sub).mkdir(parents=True, exist_ok=True)
        _ensure_public_bridge_acls()
    except OSError as e:
        logger.error("Не удалось подготовить %s: %s", PUBLIC_BRIDGE_DIR, e)

    logger.info("Запущена двусторонняя синхронизация %s <-> %s", GDRIVE_BRIDGE_DIR, PUBLIC_BRIDGE_DIR)
    logged_unavailable = False
    while True:
        try:
            synced = sync_bridge_folder_once()
            if synced:
                logged_unavailable = False
                time.sleep(2)
                continue
            if not logged_unavailable:
                logger.info("Диск %s недоступен текущему пользователю — используется %s", GDRIVE_BRIDGE_DIR, PUBLIC_BRIDGE_DIR)
                logged_unavailable = True
        except Exception as e:
            logger.warning("Сбой цикла синхронизации Antigravity_Bridge: %s", e)
        time.sleep(30)


MAIN_PROXY_SCRIPT = cfg.MAIN_PROXY_SCRIPT
JIO_PROXY_SCRIPT = cfg.JIO_PROXY_SCRIPT
NODE_EXE_PATH = cfg.NODE_JS_EXE


def _port_listening(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.4)
            return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False


def _launch_detached_proxy(cmd: list[str]) -> None:
    import subprocess
    flags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    subprocess.Popen(
        cmd,
        cwd=str(cfg.PUBLIC_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def run_proxy_watchdog() -> None:
    """Контролирует работу локальных прокси основного Antigravity (53300) и Jio (53200)."""
    logger.info("Запущен watchdog прокси-портов 53300 и 53200")
    while True:
        try:
            if not _port_listening(53300) and MAIN_PROXY_SCRIPT.is_file():
                node_exe = str(NODE_EXE_PATH) if NODE_EXE_PATH.is_file() else shutil.which("node")
                if node_exe:
                    logger.warning("Порт 53300 не отвечает — перезапускаю %s", MAIN_PROXY_SCRIPT)
                    _launch_detached_proxy([node_exe, str(MAIN_PROXY_SCRIPT)])
                    time.sleep(1.5)
            if not _port_listening(53200) and JIO_PROXY_SCRIPT.is_file():
                py_exe = sys.executable or str(cfg.PYTHON_EXE)
                if py_exe and os.path.isfile(py_exe):
                    logger.warning("Порт 53200 не отвечает — перезапускаю %s", JIO_PROXY_SCRIPT)
                    _launch_detached_proxy([py_exe, str(JIO_PROXY_SCRIPT)])
                    time.sleep(1.5)
        except Exception as e:
            logger.warning("Сбой proxy watchdog: %s", e)
        time.sleep(10)


def run_jio_idle_watchdog() -> None:
    """Раз в 10 минут закрывает Antigravity Jio, если он простаивает (см. jio_idle.py)."""
    try:
        import jio_idle
    except Exception as e:  # noqa: BLE001
        logger.warning("jio_idle недоступен, сторож простоя Jio не запущен: %s", e)
        return
    logger.info("Запущен сторож простоя Antigravity Jio (порог %g ч)", jio_idle.IDLE_HOURS)
    while True:
        time.sleep(600)
        try:
            jio_idle.check_once(logger)
        except Exception as e:  # noqa: BLE001
            logger.warning("Сбой сторожа простоя Jio: %s", e)


# ---------------------------------------------------------------- пульс и причина остановки

_CTRL_HANDLER = None
_STOP_REASON_WRITTEN = False
_CTRL_EVENTS = {0: "Ctrl+C", 1: "Ctrl+Break", 2: "закрыто окно консоли", 5: "выход из сеанса Windows",
                6: "завершение работы Windows"}


def _heartbeat(stopped=None) -> None:
    data = {"pid": os.getpid(), "started_at": STARTED_AT, "last_beat": time.time(), "commit": _COMMIT,
            "stopped": stopped}
    try:
        rt.write_heartbeat(data)
    except Exception as e:  # noqa: BLE001
        logger.warning("Не удалось записать пульс службы: %s", e)


def _mark_stopped(reason: str) -> None:
    global _STOP_REASON_WRITTEN
    if _STOP_REASON_WRITTEN:
        return
    _STOP_REASON_WRITTEN = True
    logger.warning("Служба останавливается: %s", reason)
    _heartbeat(stopped=reason)


def run_heartbeat() -> None:
    while not _STOP_REASON_WRITTEN:
        _heartbeat()
        time.sleep(rt.HEARTBEAT_EVERY)


_TASKS_LOCK = threading.Lock()


def _persist_task(task_id: str) -> None:
    import service_tasks
    with _TASKS_LOCK:
        rec = dict(ACTIVE_TASKS[task_id])
    try:
        service_tasks.save(task_id, rec)
    except OSError as e:
        logger.error("Не удалось записать задачу %s на диск: %s", task_id, e)


def start_service_task(task_id: str, req: dict, attempts: int = 1) -> threading.Thread:
    """Запускает задачу службы в потоке; запрос и состояние лежат на диске (service_tasks) на случай перезапуска."""
    with _TASKS_LOCK:
        ACTIVE_TASKS[task_id] = {
            **req, "status": "running", "started_at": time.time(), "answer": None, "error": None,
            "attempts": attempts, "service_pid": os.getpid(), "service_started": STARTED_AT,
        }
    _persist_task(task_id)

    def run_task():
        import service_tasks
        target, ask_kw = req["agent"], dict(req.get("ask_kw") or {})
        prompt = req["prompt"]
        chat_id, project_path = req.get("chat_id"), req.get("project_path")
        model, effort = req.get("model"), req.get("effort")
        t_start = time.time()
        try:
            logger.info("Старт фоновой задачи %s для агента %s (попытка %s)", task_id, target, attempts)
            if req.get("chain"):
                hub._HUB_CHAIN_CTX.set(list(req["chain"]))  # поток свой: запрет рекурсии действует и через службу
            ans = hub.ask_sync(target, (service_tasks.RESUME_NOTE if attempts > 1 else "") + prompt, **ask_kw)
            try:
                import sessions_hub
                canon_target = hub._canon(target)
                if (
                    chat_id
                    and chat_id not in ("new", "last", "current")
                    and canon_target in (*sessions_hub.SUPPORTED, "claude")
                ):
                    sessions_hub.remember(canon_target, chat_id, prompt, project_path)
            except Exception:
                pass
            duration = time.time() - t_start
            with _TASKS_LOCK:
                ACTIVE_TASKS[task_id].update(status="done", answer=ans, finished_at=time.time())
            _persist_task(task_id)
            logger.info("Задача %s успешно завершена за %0.1f с", task_id, duration)
            if req.get("notify_telegram"):
                send_telegram_result(target, prompt, ans=ans, duration=duration, model=model, effort=effort,
                                     project=project_path or "project")
        except Exception as ex:
            duration = time.time() - t_start
            logger.error("Ошибка выполнения фоновой задачи %s агентом %s: %s", task_id, target, ex)
            with _TASKS_LOCK:
                ACTIVE_TASKS[task_id].update(status="error", error=str(ex), finished_at=time.time())
            _persist_task(task_id)
            if req.get("notify_telegram"):
                send_telegram_result(target, prompt, error=str(ex), duration=duration, model=model, effort=effort,
                                     project=project_path or "project")

    t = threading.Thread(target=run_task, name=f"task-{task_id}", daemon=True)
    t.start()
    return t


def resume_service_tasks() -> None:
    """При старте: задачи, оборванные прошлой службой, — запустить заново или отметить ошибкой."""
    import service_tasks
    records = service_tasks.load_all()
    plan = service_tasks.plan_restart(records, rt.pid_alive)
    for tid in plan["drop"]:
        service_tasks.remove(tid)
    for tid, rec in records.items():
        if tid in plan["drop"]:
            continue
        with _TASKS_LOCK:
            ACTIVE_TASKS.setdefault(tid, rec)
    for tid in plan["fail"]:
        with _TASKS_LOCK:
            ACTIVE_TASKS[tid].update(status="error", finished_at=time.time(),
                                     error="Служба моста перезапускалась посреди задачи, повтор тоже оборвался.")
        _persist_task(tid)
        rec = records[tid]
        logger.warning("Задача %s оборвана перезапусками службы — отмечена ошибкой", tid)
        if rec.get("notify_telegram"):
            send_telegram_result(rec.get("agent", "?"), rec.get("prompt", ""), error=ACTIVE_TASKS[tid]["error"])
    for tid in plan["resume"]:
        rec = records[tid]
        req = {k: rec.get(k) for k in ("agent", "prompt", "ask_kw", "chat_id", "project_path", "notify_telegram",
                                       "model", "effort")}
        logger.warning("Задача %s оборвана перезапуском службы — запускаю заново", tid)
        start_service_task(tid, req, attempts=int(rec.get("attempts") or 1) + 1)


ALERT_STATE_PATH = CURRENT_DIR / "state" / "alerts_state.json"


def _alerts_tick(state: dict) -> dict:
    """Читает новые строки журнала с прошлого места и отправляет уведомления (alerts.collect)."""
    import alerts

    path = LOG_DIR / (time.strftime("%Y-%m-%d") + ".jsonl")
    if state.get("file") != path.name:
        # Новый день или первый запуск: с начала нового файла, при первом запуске — с конца текущего.
        state["offset"] = 0 if state.get("file") else (path.stat().st_size if path.is_file() else 0)
        state["file"] = path.name
    if not path.is_file():
        return state
    with open(path, "rb") as f:
        f.seek(state.get("offset", 0))
        data = f.read()
    cut = data.rfind(b"\n") + 1  # только целые строки
    state["offset"] = state.get("offset", 0) + cut
    events = []
    for line in data[:cut].decode("utf-8", "replace").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    for text in alerts.collect(events, state):
        logger.warning("Уведомление: %s", text.replace("\n", " | "))
        send_telegram_text(text)
    return state


def run_alert_watcher() -> None:
    try:
        state = json.loads(ALERT_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    while not _STOP_REASON_WRITTEN:
        try:
            state = _alerts_tick(state)
            ALERT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            ALERT_STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            logger.error("Уведомления о сбоях: %s", e)
        time.sleep(30)


def run_orphan_cleanup() -> None:
    """Каждые 10 мин: отметки задач умерших процессов и записи о владельцах снятых замков (hub.cleanup_orphans),
    забытые программы на скрытом столе. Служба держит этот стол открытым: пустой Windows удаляет."""
    try:
        import hidden_desktop
        hidden_desktop.ensure()
    except Exception as e:  # noqa: BLE001
        logger.error("Скрытый стол агентов не создан: %s", e)
    while not _STOP_REASON_WRITTEN:
        try:
            out = hub.cleanup_orphans() if hub else {}
            if out.get("active") or out.get("owners"):
                logger.info("Убраны осиротевшие отметки: задачи %s, замки %s", out["active"], out["owners"])
        except Exception as e:  # noqa: BLE001
            logger.error("Очистка осиротевших замков: %s", e)
        try:
            import hidden_desktop
            forgotten = hidden_desktop.close_forgotten()
            if forgotten:
                logger.info("Закрыты забытые программы агентов на скрытом столе: %s", len(forgotten))
        except Exception as e:  # noqa: BLE001
            logger.error("Уборка скрытого стола: %s", e)
        time.sleep(600)


def run_journal_retention() -> None:
    """Раз в сутки: журнал и переписка старше 30 дней — в архив (journal_retention)."""
    import journal_retention

    while not _STOP_REASON_WRITTEN:
        try:
            stats = journal_retention.prune()
            if stats["archived"] or stats["dropped_archives"] or stats["errors"]:
                logger.info("Срок хранения журнала: %s", journal_retention.summary(stats))
        except Exception as e:  # noqa: BLE001
            logger.error("Срок хранения журнала: %s", e)
        time.sleep(86400)


def _install_stop_hooks() -> None:
    """Пишет причину остановки: обычный выход, сигнал консоли, падение потока."""
    global _CTRL_HANDLER
    import atexit

    atexit.register(lambda: _mark_stopped("процесс Python завершился штатно"))

    def _thread_hook(args):
        logger.error("Поток %s упал: %s: %s", getattr(args.thread, "name", "?"),
                     getattr(args.exc_type, "__name__", args.exc_type), args.exc_value)
    threading.excepthook = _thread_hook

    if os.name == "nt":
        try:
            proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

            def _on_ctrl(event):
                _mark_stopped(_CTRL_EVENTS.get(event, f"сигнал консоли {event}"))
                return 0  # дальше — обычная обработка Windows
            _CTRL_HANDLER = proto(_on_ctrl)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_CTRL_HANDLER, 1)
        except Exception:  # noqa: BLE001
            pass


_COMMIT = "?"


def main():
    global _COMMIT
    if not _acquire_single_instance():
        logger.info("Второй экземпляр pc_bridge_service.py завершён (служба уже активна).")
        return

    verdict = rt.previous_run_verdict(rt.read_heartbeat())
    if verdict:
        logger.warning("Служба: %s", verdict)
        if "без записи" in verdict:
            threading.Thread(target=send_telegram_text, args=("Мост agent_hub — служба перезапущена: " + verdict,),
                             daemon=True).start()
    _COMMIT = rt.git_commit()
    _install_stop_hooks()
    threading.Thread(target=run_heartbeat, name="heartbeat", daemon=True).start()
    threading.Thread(target=run_alert_watcher, name="alerts", daemon=True).start()
    try:
        resume_service_tasks()
    except Exception as e:  # noqa: BLE001
        logger.error("Возобновление задач после перезапуска: %s", e)
    threading.Thread(target=run_journal_retention, name="retention", daemon=True).start()
    threading.Thread(target=run_orphan_cleanup, name="orphans", daemon=True).start()

    os.environ["HUB_PC_BRIDGE_SERVER"] = "1"
    logger.info("--- Запуск службы моста agent_hub на ПК владельца ---")
    
    # 1. Запуск локального HTTP сервера в отдельном потоке (бинд синхронно до старта цикла, чтобы не держать мьютекс без порта)
    server = ThreadingServer(("127.0.0.1", LOCAL_PORT), BridgeRequestHandler)
    logger.info("Локальный HTTP API сервер запущен на 127.0.0.1:%d", LOCAL_PORT)
    http_thread = threading.Thread(target=run_http_server, args=(server,), daemon=True)
    http_thread.start()

    # 1.1. Запуск фоновой синхронизации общей папки Antigravity_Bridge (Google Диск <-> Public)
    sync_thread = threading.Thread(target=run_bridge_folder_sync, daemon=True)
    sync_thread.start()

    # 1.2. Запуск watchdog прокси-портов 53300 и 53200
    watchdog_thread = threading.Thread(target=run_proxy_watchdog, daemon=True)
    watchdog_thread.start()

    # 1.3. Закрытие простаивающего Antigravity Jio (поднимается сам при новой задаче)
    threading.Thread(target=run_jio_idle_watchdog, daemon=True).start()

    # 2. Первичная проверка VPN
    vpn_info = vpn_guard.check_japan_vpn(force=True)
    logger.info("Статус VPN: %s (IP: %s, Страна: %s)", vpn_info.get("message", "Статус неизвестен"), vpn_info.get("ip"), vpn_info.get("country"))

    # 3. Основной поток держит службу живой: все задачи — в фоновых потоках
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        with open(LOG_DIR / "crash.log", "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
        logger.critical("Критический сбой main: %s", traceback.format_exc())
        _mark_stopped(f"критический сбой: {type(e).__name__}: {e}")
