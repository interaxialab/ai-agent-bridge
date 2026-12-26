import glob
import json
import msvcrt
import os
import re
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.request
from typing import Optional, Dict, Tuple

import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
import hidden_desktop  # noqa: E402
_bsys.path.insert(0, str(cfg.CLAUDE_BRIDGE_DIR))
import jio_models  # noqa: E402
JIO_BIN_DIR = str(cfg.JIO_BIN_DIR)
JIO_APP_DATA_DIR = str(cfg.JIO_APP_DATA_DIR)
JIO_START_SCRIPT = str(cfg.JIO_START_SCRIPT)
JIO_RUN_BAT = str(cfg.JIO_RUN_BAT)
LANG_SERVER_EXE = os.path.join(JIO_BIN_DIR, r"resources\bin\language_server.exe")
_JIO_START_THREAD_LOCK = threading.Lock()
JIO_HUB_FILES_TO_CHECK = 5
HYDROGEN_XHIGH_MODEL = "gemini-4-hydrogen-xhigh"
ALLOWED_HYDROGEN_XHIGH_MODELS = (
    "gemini-4-hydrogen-xhigh",
    "gemini-4-hydrogen-tiered-xhigh",
)
# Модели — rules.json → jio_models: основная (Helium XHigh), запасная (её нет в каталоге) и те, что агент
# выбирает сам с причиной. Других моделей мост не запускает и ответы от них не принимает.
_JIO_SETTINGS = jio_models.settings()
JIO_MODEL = _JIO_SETTINGS["default"]
JIO_MODEL_ORDER = (JIO_MODEL, _JIO_SETTINGS["fallback"])
JIO_CHOICES = jio_models.all_ids()
STALL_CHECK_S = 120  # столько тишины в журнале — повод спросить, не кончился ли лимит
# Ошибки запуска, после которых имеет смысл другая модель из JIO_MODEL_ORDER (квота, модель недоступна).
# Ошибки самого language_server (не поднялся, нет прав) на другую модель не переключают.
_MODEL_LAUNCH_ERROR_RE = re.compile(
    r"quota|exhaust|resource[ _]?exhausted|rate[ _-]?limit|\b429\b|model[^\n]{0,40}(unavailable|unsupported|not (found|available|supported)|unknown|invalid)"
    r"|(unavailable|unknown|invalid|unsupported)[^\n]{0,40}model",
    re.IGNORECASE,
)
_INHERITED_CONTEXT_KEYS = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
    "ANTIGRAVITY_SOURCE_METADATA",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_APP_DATA_DIR",
)


def _port_open(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False


def _read_hub_json_for_pid(pid: int) -> Tuple[Optional[int], Optional[str]]:
    daemon_dir = os.path.join(JIO_APP_DATA_DIR, "daemon")
    for path in sorted(glob.glob(os.path.join(daemon_dir, "hub_*.json")), key=os.path.getmtime, reverse=True):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if int(data.get("pid", -1)) == int(pid):
                return data.get("httpPort"), data.get("csrfToken")
        except Exception:
            continue
    return None, None


def _is_jio_ls_process(proc) -> bool:
    try:
        username = (proc.info.get("username") or "").lower()
        if username == "jio" or username.endswith("\\jio"):
            return True
    except Exception:
        pass
    try:
        exe = (proc.exe() or "").lower()
        if JIO_BIN_DIR.lower() in exe:
            return True
    except Exception:
        pass
    try:
        cmd = " ".join(proc.cmdline() or []).lower()
        if JIO_BIN_DIR.lower() in cmd:
            return True
    except Exception:
        pass
    return False


def find_jio_ls() -> Tuple[Optional[int], Optional[str]]:
    """Находит порт и CSRF-токен ТОЛЬКО процесса language_server.exe под аккаунтом Jio (никогда личный Antigravity)."""
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name", "username"]):
            name = (proc.info.get("name") or "").lower()
            if "language_server" not in name:
                continue
            if not _is_jio_ls_process(proc):
                continue

            port, token = _read_hub_json_for_pid(proc.pid)
            if port and token:
                return int(port), token

            detected_port = None
            csrf_token = None
            try:
                ports = [
                    c.laddr.port
                    for c in proc.net_connections(kind="tcp")
                    if c.status == "LISTEN" and c.laddr.port > 10000
                ]
                if ports:
                    ports.sort(reverse=True)
                    detected_port = ports[0]
                cmdline = proc.cmdline()
                for idx, arg in enumerate(cmdline):
                    if "--csrf_token" in arg:
                        csrf_token = arg.split("=", 1)[1] if "=" in arg else cmdline[idx + 1]
            except Exception:
                pass
            if detected_port and csrf_token:
                return int(detected_port), csrf_token
    except Exception:
        pass

    daemon_dir = os.path.join(JIO_APP_DATA_DIR, "daemon")
    # Старые hub_*.json копятся (их было 78): проверка порта каждого — 0,3 с, и статус
    # моста отвечал 24 с. Живой сервер пишет свежий файл, поэтому хватает нескольких новых.
    hub_files = sorted(glob.glob(os.path.join(daemon_dir, "hub_*.json")), key=os.path.getmtime, reverse=True)
    for path in hub_files[:JIO_HUB_FILES_TO_CHECK]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            hp = int(data.get("httpPort") or 0)
            tok = data.get("csrfToken")
            if hp and tok and _port_open(hp):
                return hp, tok
        except Exception:
            continue
    return None, None


def is_jio_running() -> bool:
    port, token = find_jio_ls()
    return bool(port and token and _port_open(port))


def _ls_env_ready(env: Dict[str, str]) -> bool:
    addr = env.get("ANTIGRAVITY_LS_ADDRESS") or ""
    tok = env.get("ANTIGRAVITY_CSRF_TOKEN") or ""
    try:
        ls_port = int(addr.rsplit(":", 1)[-1] or 0)
    except ValueError:
        ls_port = 0
    return bool(ls_port and tok and _port_open(ls_port))


def _resolve_jio_launch_cmd() -> Tuple[list, str]:
    win_user = (os.environ.get("USERNAME") or "").strip().lower()
    if win_user == "jio" and os.path.isfile(JIO_RUN_BAT):
        return ["cmd.exe", "/c", JIO_RUN_BAT], os.path.dirname(JIO_RUN_BAT)
    if os.path.isfile(JIO_START_SCRIPT):
        return [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            JIO_START_SCRIPT,
        ], os.path.dirname(JIO_START_SCRIPT)
    own = os.path.join(JIO_BIN_DIR, "Antigravity.exe")
    if getattr(cfg, "ANTIGRAVITY_SHARED", False) and os.path.isfile(own):
        return [own], JIO_BIN_DIR
    raise RuntimeError(
        "Antigravity Jio не запущен, а скрипт автозапуска не найден: "
        f"{JIO_START_SCRIPT}"
    )


def ensure_jio_running(timeout: int = 90) -> Dict[str, str]:
    """
    Гарантирует, что language_server Antigravity Jio запущен и отвечает на локальном порту.
    Если окно Jio закрыто — автоматически поднимает его через start_jio_agy.ps1 и ждёт готовности.
    """
    env = get_ls_environment()
    if _ls_env_ready(env):
        return env

    lock_path = os.path.join(tempfile.gettempdir(), "antigravity_jio_start.lock")
    with _JIO_START_THREAD_LOCK:
        lock_fh = None
        locked = False
        try:
            lock_fh = open(lock_path, "a+")
            lock_fh.seek(0)
            msvcrt.locking(lock_fh.fileno(), msvcrt.LK_LOCK, 1)
            locked = True
        except OSError:
            pass
        try:
            env = get_ls_environment()
            if _ls_env_ready(env):
                return env

            launch_cmd, launch_cwd = _resolve_jio_launch_cmd()
            if hidden_desktop.enabled() and not getattr(cfg, "ANTIGRAVITY_SHARED", False):  # своё окно человека прятать нельзя
                hidden_desktop.ensure()  # держим стол: без единой программы Windows его удаляет, и runas не успевает
                # Окно Jio наследует стол того, кто его запустил (ps1 → runas → bat → Antigravity.exe).
                launch_cmd = [str(cfg.PYTHON_EXE), str(cfg.BRIDGE_ROOT / "hidden_desktop.py"), "run", *launch_cmd]
            proc = subprocess.Popen(
                launch_cmd,
                cwd=launch_cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

            deadline = time.time() + max(5, int(timeout))
            proc_checked = False
            while True:
                if not proc_checked:
                    rc = proc.poll()
                    if rc is not None:
                        proc_checked = True
                        if rc != 0:
                            err = (proc.stderr.read() if proc.stderr else "") or ""
                            if proc.stderr:
                                proc.stderr.close()
                            raise RuntimeError(
                                f"Скрипт автозапуска Antigravity Jio завершился с кодом {rc}: {err.strip()}"
                            )
                        if proc.stderr:
                            proc.stderr.close()
                env = get_ls_environment()
                if _ls_env_ready(env):
                    return env
                if time.time() >= deadline:
                    break
                time.sleep(1.5)

            raise RuntimeError(
                f"Antigravity Jio не ответил за {timeout} с после автозапуска. "
                "Проверьте ярлык «Antigravity Jio» на рабочем столе."
            )
        finally:
            if lock_fh is not None:
                if locked:
                    try:
                        lock_fh.seek(0)
                        msvcrt.locking(lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                try:
                    lock_fh.close()
                except OSError:
                    pass


def get_active_conversation_id() -> str:
    """
    Возвращает актуальный ID активного диалога Antigravity Jio из локальной базы данных Jio.
    """
    db_path = os.path.join(JIO_APP_DATA_DIR, "conversation_summaries.db")
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            cur = conn.cursor()
            cur.execute(
                "SELECT conversation_id FROM conversation_summaries "
                "WHERE (parent_conversation_id IS NULL OR parent_conversation_id = '') "
                "ORDER BY last_modified_time DESC LIMIT 1"
            )
            row = cur.fetchone()
            conn.close()
            if row and row[0]:
                return row[0]
        except Exception:
            pass
    return ""


def get_ls_environment() -> Dict[str, str]:
    """
    Восстанавливает окружение Antigravity Jio для внешних процессов (Claude Code, agent_hub).
    Всегда подключается строго к language_server аккаунта Jio и к C:\\Users\\Jio\\.gemini\\antigravity.
    """
    env = os.environ.copy()

    if env.get("ANTIGRAVITY_JIO_EXPLICIT") == "1" and env.get("ANTIGRAVITY_LS_ADDRESS") and env.get("ANTIGRAVITY_CSRF_TOKEN"):
        return env

    for key in _INHERITED_CONTEXT_KEYS:
        env.pop(key, None)

    detected_port, csrf_token = find_jio_ls()
    if not detected_port or not csrf_token:
        # Запасной просмотр последнего daemon/hub_*.json Jio даже если сейчас офлайн
        daemon_dir = os.path.join(JIO_APP_DATA_DIR, "daemon")
        for path in sorted(glob.glob(os.path.join(daemon_dir, "hub_*.json")), key=os.path.getmtime, reverse=True):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("httpPort") and data.get("csrfToken"):
                    detected_port, csrf_token = int(data["httpPort"]), data["csrfToken"]
                    break
            except Exception:
                continue

    env["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{detected_port or 0}"
    env["ANTIGRAVITY_CSRF_TOKEN"] = csrf_token or ""

    project_id = cfg.ANTIGRAVITY_PROJECT_ID
    db_path = os.path.join(JIO_APP_DATA_DIR, "conversation_summaries.db")
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            cur = conn.cursor()
            cur.execute(
                "SELECT project_id FROM conversation_summaries "
                "WHERE length(project_id) > 5 ORDER BY last_modified_time DESC LIMIT 1"
            )
            row = cur.fetchone()
            if row and row[0]:
                project_id = row[0]
            conn.close()
        except Exception:
            pass

    env["ANTIGRAVITY_PROJECT_ID"] = project_id
    env["ANTIGRAVITY_APP_DATA_DIR"] = JIO_APP_DATA_DIR.replace("\\", "/")
    env["ANTIGRAVITY_OAUTH_CLIENT_KEY"] = "antigravity_enterprise"

    return env

def _extract_error(res: subprocess.CompletedProcess) -> str:
    """Извлекает читаемую ошибку из stderr или json-вывода stdout."""
    err = res.stderr.strip() if res.stderr else ""
    if not err and res.stdout:
        try:
            data = json.loads(res.stdout)
            err = data.get("error", res.stdout.strip())
        except Exception:
            err = res.stdout.strip()
    return err or "Неизвестная ошибка выполнения agentapi"

def _collect_session_artifacts(conv_id: str, start_time: float) -> str:
    """Собирает список артефактов и файлов, созданных субагентом Jio во время сессии."""
    brain_dir = os.path.join(JIO_APP_DATA_DIR, "brain", conv_id)
    if not os.path.isdir(brain_dir):
        return ""

    found = []
    try:
        for fname in os.listdir(brain_dir):
            if fname.startswith("."):
                continue
            fpath = os.path.join(brain_dir, fname)
            if os.path.isfile(fpath):
                mtime = os.path.getmtime(fpath)
                if mtime >= start_time - 10:
                    size = os.path.getsize(fpath)
                    norm_path = fpath.replace("\\", "/")
                    found.append(f"- [{fname}](file:///{norm_path}) ({size} байт)")
    except Exception:
        pass

    if found:
        return "**Созданные файлы и артефакты сессии Antigravity:**\n" + "\n".join(found)
    return ""

class _ModelPolicyError(RuntimeError):
    """Нет разрешённой модели, на которой можно выполнить задачу, или ответила другая модель."""


def observed_names(model: str) -> Tuple[str, ...]:
    """Как модель может подписать ответ: gemini-helium-xhigh или gemini-helium-tiered-xhigh."""
    base, _, level = model.rpartition("-")
    return (model, f"{base}-tiered-{level}", *jio_models.signed_by(model))


def jio_model_order(model: Optional[str] = None) -> Tuple[str, ...]:
    """Порядок моделей для субагента Jio. Явно запрошенная разрешённая модель идёт первой,
    любая другая (flash, pro, …) игнорируется: даунгрейд через мост невозможен."""
    if model in JIO_CHOICES:
        return (model,) + tuple(m for m in JIO_MODEL_ORDER if m != model)
    return JIO_MODEL_ORDER


def resolve_subagent_model(model: Optional[str] = None) -> str:
    """Основная модель субагента Jio (без проверки каталога)."""
    return jio_model_order(model)[0]


def _read_model_catalog(env: Dict[str, str]) -> Optional[dict]:
    addr = env.get("ANTIGRAVITY_LS_ADDRESS") or ""
    tok = env.get("ANTIGRAVITY_CSRF_TOKEN") or ""
    if not addr or not tok:
        return None
    req = urllib.request.Request(
        f"http://{addr}/exa.language_server_pb.LanguageServerService/GetAvailableModels",
        data=b"{}",
        headers={"Content-Type": "application/json", "x-codeium-csrf-token": tok},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    models = (data.get("response") or {}).get("models")
    return models if isinstance(models, dict) and models else None


def _model_problem(models: dict, model: str) -> Optional[str]:
    """Почему модель нельзя взять (None — можно)."""
    info = models.get(model)
    if not isinstance(info, dict):
        return f"модели {model} нет в каталоге Antigravity Jio"
    quota = info.get("quotaInfo")
    if isinstance(quota, dict) and quota:
        try:
            # Нулевой остаток приходит без числа: только resetTime.
            if float(quota.get("remainingFraction") or 0) <= 0:
                return f"квота {model} исчерпана (quota; сброс: {quota.get('resetTime') or 'неизвестно'})"
        except (TypeError, ValueError):
            pass
    return None


def jio_launch_order(env: Dict[str, str], model: Optional[str] = None) -> Tuple[str, ...]:
    """Модели для запуска по порядку: только те, что каталог не отсеял (квота, нет модели).
    Каталог не прочитан — весь jio_model_order. Не осталось ни одной — отказ без Flash."""
    order = jio_model_order(model)
    models = _read_model_catalog(env)
    if models is None:
        return order
    ok, reasons = [], []
    for m in order:
        why = _model_problem(models, m)
        if why is None:
            ok.append(m)
        else:
            reasons.append(why)
    if not ok:
        raise _ModelPolicyError(
            "Нет доступной модели для Antigravity Jio: " + "; ".join(reasons)
            + " (на модели не из списка мост не переключается)."
        )
    return tuple(ok)


def pick_jio_model(env: Dict[str, str], model: Optional[str] = None) -> str:
    """Первая доступная модель из jio_model_order. Каталог не прочитан — основная модель."""
    return jio_launch_order(env, model)[0]


def _ensure_hydrogen_xhigh_available(env: Dict[str, str]) -> None:
    """Совместимость: проверяет, что Hydrogen XHigh есть в каталоге и с квотой."""
    models = _read_model_catalog(env)
    if models is None:
        return
    why = _model_problem(models, HYDROGEN_XHIGH_MODEL)
    if why:
        raise _ModelPolicyError(why + " (переключение на Flash или другие модели запрещено).")


def is_model_launch_error(text: str) -> bool:
    """Ошибка agentapi связана с моделью или её квотой (а не с самим language_server)."""
    t = text or ""
    if re.search(r"permission[ _]?denied", t, re.IGNORECASE):
        return False
    return bool(_MODEL_LAUNCH_ERROR_RE.search(t))


def transcript_path_for(conv_id: str) -> str:
    """Журнал диалога. В transcript.jsonl длинные ответы обрезаны («<truncated N bytes>»),
    в transcript_full.jsonl — те же строки целиком; берём полный, если он уже есть."""
    logs = os.path.join(JIO_APP_DATA_DIR, "brain", conv_id, ".system_generated", "logs")
    full = os.path.join(logs, "transcript_full.jsonl")
    return full if os.path.exists(full) else os.path.join(logs, "transcript.jsonl")


def read_transcript_entries(path: str) -> list:
    """Записи журнала по порядку до первой нечитаемой строки: последняя строка может быть
    ещё недописана — её разберём на следующем тике, а не пропустим."""
    entries = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    break
    except OSError:
        return []
    return entries


def check_planner_model(entry: dict, allowed: Tuple[str, ...], selected: str) -> None:
    """Ответ модели обязан быть подписан разрешённой моделью; пустое поле model — тоже отказ."""
    if entry.get("source") == "MODEL" and entry.get("type") == "PLANNER_RESPONSE":
        observed = (entry.get("model") or "").strip()
        if observed not in allowed:
            raise _ModelPolicyError(
                f"Antigravity Jio ответил моделью {observed or '(не указана)'!r} вместо обязательной "
                f"{selected}; ответ отклонён."
            )


def _start_conversation(env: Dict[str, str], prompt: str, order: Tuple[str, ...], app_dir: str) -> Tuple[str, str]:
    """Создаёт диалог на первой модели из order; при ошибке модели или квоты — на следующей.
    Возвращает (conversation_id, модель)."""
    last_err = ""
    for i, selected_model in enumerate(order):
        cmd = [
            LANG_SERVER_EXE,
            "agentapi",
            "new-conversation",
            f"--model={selected_model}",
            f"--title=Claude Request ({selected_model})",
            prompt
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=app_dir, env=env)
        if res.returncode != 0:
            last_err = _extract_error(res)
            if i + 1 < len(order) and is_model_launch_error(last_err):
                continue
            raise RuntimeError(
                f"Ошибка запуска agentapi new-conversation с моделью {selected_model}: {last_err}"
            )
        try:
            data = json.loads(res.stdout)
            return data["response"]["newConversation"]["conversationId"], selected_model
        except Exception as e:
            raise RuntimeError(f"Не удалось распарсить ответ agentapi: {res.stdout}. Ошибка: {e}")
    raise RuntimeError(f"Ошибка запуска agentapi new-conversation: {last_err}")


def _partial(text: str) -> str:
    return f"\n\nПоследнее сообщение:\n{text.strip()[:3000]}" if text else ""


def _hub_mcp_state(env: Dict[str, str]) -> Optional[str]:
    """Состояние MCP-сервера agent_hub у Jio: PENDING, READY, ERROR; '' — ещё не в списке; None — узнать нельзя."""
    req = urllib.request.Request(
        f"http://{env.get('ANTIGRAVITY_LS_ADDRESS')}/{jio_models.SERVICE}/GetMcpServerStates", data=b"{}",
        headers={"Content-Type": "application/json", "x-codeium-csrf-token": env.get("ANTIGRAVITY_CSRF_TOKEN") or ""})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            states = json.loads(resp.read().decode("utf-8", "replace")).get("states") or []
    except Exception:  # noqa: BLE001  старая версия Antigravity или нет связи
        return None
    for s in states:
        if ((s.get("spec") or {}).get("serverName") or s.get("serverName")) == "agent_hub":
            return str(s.get("status") or "").replace("MCP_SERVER_STATUS_", "")
    return ""


def wait_hub_tools(env: Dict[str, str], limit_s: float = 20) -> bool:
    """Сразу после запуска окна Jio инструментов моста ещё нет, и субагент не смог бы никому написать. Ждём их."""
    end = time.time() + limit_s
    while True:
        state = _hub_mcp_state(env)
        if state not in ("", "PENDING"):
            return state == "READY"
        if time.time() >= end:
            return False
        time.sleep(0.7)


def run_subagent_ex(prompt: str, model: str = JIO_MODEL, timeout: int = 600,
                    idle_timeout: Optional[int] = None, project_id: Optional[str] = None) -> Tuple[str, str]:
    """
    Порождает изолированного субагента Antigravity Jio и ждёт его финального ответа.
    Модель — основная из jio_models (Helium XHigh) или выбранная из списка; если её нет в каталоге или
    agentapi отказал — следующая из jio_model_order. Лимит кончился — отказ сразу, без ожидания.
    Возвращает (ответ, модель, на которой реально работал субагент).
    """
    if idle_timeout is None:
        idle_timeout = timeout

    if not os.path.isfile(LANG_SERVER_EXE):
        raise FileNotFoundError(f"language_server.exe не найден по пути: {LANG_SERVER_EXE}")

    app_dir = os.path.dirname(LANG_SERVER_EXE)
    env = ensure_jio_running()
    if project_id:
        env["ANTIGRAVITY_PROJECT_ID"] = project_id  # новый чат — в выбранном проекте

    quota = jio_models.read_quota(env)
    if quota:  # сводка точнее каталога: видны оба окна лимита и время сброса
        jio_models.check_budget(model if model in JIO_CHOICES else None, quota)
    order = jio_launch_order(env, model)
    wait_hub_tools(env)
    conv_id, selected_model = _start_conversation(env, prompt, order, app_dir)
    allowed_observed = observed_names(selected_model)

    start_time = time.time()
    last_activity_time = time.time()
    last_known_count = 0
    checked = 0
    last_content = ""
    stable_completion_count = 0
    next_stall_check = last_activity_time + STALL_CHECK_S
    REQUIRED_STABLE = 3  # 3 цикла проверки (6 секунд) без новых инструментов для подтверждения завершения

    while time.time() - start_time < timeout:
        entries = read_transcript_entries(transcript_path_for(conv_id))
        if len(entries) > last_known_count:
            # журнал обновился — субагент жив и работает
            last_known_count = len(entries)
            last_activity_time = time.time()
            next_stall_check = last_activity_time + STALL_CHECK_S
            stable_completion_count = 0
        for entry in entries[checked:]:
            check_planner_model(entry, allowed_observed, selected_model)
        checked = max(checked, len(entries))

        if entries:
            last_obj = entries[-1]
            # Проверяем, является ли ПОСЛЕДНЯЯ запись финальным ответом модели
            if last_obj.get("source") == "MODEL" and last_obj.get("type") == "PLANNER_RESPONSE":
                content = last_obj.get("content", "")
                tool_calls = last_obj.get("tool_calls", [])
                if content and not tool_calls:
                    stable_completion_count += 1
                    last_content = content
                    if stable_completion_count >= REQUIRED_STABLE:
                        artifacts_info = _collect_session_artifacts(conv_id, start_time)
                        if artifacts_info:
                            return f"{content.strip()}\n\n{artifacts_info}", selected_model
                        return content.strip(), selected_model
                elif content:
                    last_content = content
            else:
                stable_completion_count = 0

        # Лимит кончился посреди задачи: субагент молча стоит, ждать до конца срока незачем
        if time.time() >= next_stall_check:
            next_stall_check = time.time() + STALL_CHECK_S
            why = jio_models.exhausted_text(jio_models.read_quota(env))
            if why:
                raise jio_models.ModelChoiceError(
                    f"{why} Задача остановилась на середине; начатое — в чате Jio {conv_id}." + _partial(last_content))

        # Если субагент замолчал дольше idle_timeout (по умолчанию равен общему timeout)
        if time.time() - last_activity_time > idle_timeout:
            break

        time.sleep(2.0)

    # При выходе по таймауту собираем всё, что успел сделать субагент
    artifacts_info = _collect_session_artifacts(conv_id, start_time)
    if last_content:
        res = f"[мост: время вышло, ответ может быть неполным; чат Jio {conv_id}]\n\n{last_content.strip()}"
        if artifacts_info:
            res += f"\n\n{artifacts_info}"
        return res, selected_model

    if artifacts_info:
        return f"Время ожидания ответа субагента истекло, но созданы следующие файлы:\n{artifacts_info}", selected_model

    raise RuntimeError(f"Antigravity Jio не ответил за {timeout} с (модель {selected_model}); чат Jio {conv_id}.")


def run_subagent(prompt: str, model: str = JIO_MODEL, timeout: int = 600,
                 idle_timeout: Optional[int] = None, project_id: Optional[str] = None) -> str:
    """Как run_subagent_ex, но возвращает только текст ответа."""
    return run_subagent_ex(prompt, model, timeout, idle_timeout, project_id)[0]


def send_chat_message(content: str, title: str = "Claude Code", recipient_id: Optional[str] = None) -> str:
    """
    Отправляет сообщение в диалог Antigravity Jio (никогда не пишет в личный Antigravity владельца).
    """
    if not os.path.isfile(LANG_SERVER_EXE):
        raise FileNotFoundError(f"language_server.exe не найден по пути: {LANG_SERVER_EXE}")

    target_id = recipient_id or get_active_conversation_id()
    if not target_id:
        raise RuntimeError(
            "В Antigravity Jio пока нет активного диалога — используйте запуск новой задачи (run_subagent)."
        )
    app_dir = os.path.dirname(LANG_SERVER_EXE)
    env = ensure_jio_running()

    cmd = [
        LANG_SERVER_EXE,
        "agentapi",
        "send-message",
        f"--title={title}",
        target_id,
        content
    ]

    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=app_dir, env=env)
    if res.returncode != 0:
        err_msg = _extract_error(res)
        raise RuntimeError(f"Ошибка отправки сообщения: {err_msg}")

    return f"Сообщение успешно доставлено в диалог Antigravity (ID: {target_id})."
