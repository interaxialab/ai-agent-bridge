"""
daily_bridge_launcher.py — Единая точка запуска ежедневной авто-ревизии мостов
при первом старте Antigravity в новом календарном дне (Etc/GMT-10, UTC+10).

Гарантирует:
- не более 1 запуска в календарный день (файловый замок + JSON-маркер состояния);
- отметку дня ТОЛЬКО после успешного создания диалога через agentapi new-conversation;
- 0 вызовов LLM при повторных стартах Antigravity в тот же день.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
import logging
import logging.handlers
import msvcrt
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Optional, Tuple

try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("Etc/GMT-10")
except Exception:
    LOCAL_TZ = timezone(timedelta(hours=10))

import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
HUB_DIR = cfg.HUB_DIR
MEDIA_DIR = cfg.BRIDGE_ROOT  # рабочий проект ревизии — сами мосты
CLAUDE_BRIDGE_DIR = cfg.CLAUDE_BRIDGE_DIR
PROMPT_FILE = HUB_DIR / "bridge_audit_prompt.md"
LOG_DIR = HUB_DIR / "log"
# Общая отметка «сегодня уже запускали» для всех путей запуска (сайдкар Jio и задача Планировщика).
STATE_DIR = HUB_DIR / "state" / "daily_audit"
# Старое место отметки — данные сайдкара Jio; читается, пока общей отметки ещё нет.
LEGACY_JIO_STATE = cfg.JIO_LEGACY_AUDIT_STATE
PROJECT_MEDIA_PROJECT_ID = cfg.ANTIGRAVITY_AUDIT_PROJECT_ID
LANG_SERVER_EXE = str(cfg.JIO_LANG_SERVER_EXE)


def _setup_logger() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("daily_bridge_launcher")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.handlers.RotatingFileHandler(
        LOG_DIR / "daily_bridge_launcher.log",
        maxBytes=512 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    return log


def _data_dir() -> Path:
    env_dir = (os.environ.get("DAILY_AUDIT_STATE_DIR") or "").strip()
    base = Path(env_dir) if env_dir else STATE_DIR
    base.mkdir(parents=True, exist_ok=True)
    return base


def _today_local() -> Tuple[str, str]:
    now = datetime.now(LOCAL_TZ)
    return now.strftime("%Y-%m-%d"), now.isoformat(timespec="seconds")


def _read_state(state_path: Path) -> dict:
    if not state_path.is_file():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state_atomic(state_path: Path, payload: dict) -> None:
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, state_path)


def _resolve_agentapi_cmd_and_env(start_jio: bool = True) -> Tuple[list[str], dict]:
    """Возвращает базовую команду agentapi (exe напрямую без .BAT) и окружение с проектом мостов (ai-agent-bridge)."""
    # Окружение language_server берём из своего процесса только внутри сайдкара Jio. Иначе (задача Планировщика
    # под владельцем) там может оказаться адрес ОСНОВНОГО Antigravity — идём строго через antigravity_client (Jio).
    has_env = _is_jio_user() and bool(os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"))
    if has_env:
        env = os.environ.copy()
        ls_exe = LANG_SERVER_EXE
    else:
        if str(CLAUDE_BRIDGE_DIR) not in sys.path:
            sys.path.insert(0, str(CLAUDE_BRIDGE_DIR))
        import antigravity_client

        env = antigravity_client.get_ls_environment()
        if start_jio and not antigravity_client._ls_env_ready(env):
            # Jio мог закрыть сторож простоя (jio_idle.py) — поднимаем по требованию.
            try:
                env = antigravity_client.ensure_jio_running(timeout=120)
            except Exception as exc:  # noqa: BLE001 — дальше _launch_conversation сообщит понятную ошибку
                logging.getLogger("daily_bridge_launcher").warning("Не удалось поднять Antigravity Jio: %s", exc)
        ls_exe = antigravity_client.LANG_SERVER_EXE

    # Убираем метаданные родительского диалога (если скрипт вызван из другой сессии/проекта),
    # чтобы agentapi не отклонил запрос по несовпадению source project_id и target project_id.
    for inherited_key in (
        "ANTIGRAVITY_AGENT",
        "ANTIGRAVITY_CONVERSATION_ID",
        "ANTIGRAVITY_TRAJECTORY_ID",
        "ANTIGRAVITY_SOURCE_METADATA",
    ):
        env.pop(inherited_key, None)

    env["ANTIGRAVITY_PROJECT_ID"] = PROJECT_MEDIA_PROJECT_ID
    env.setdefault(
        "ANTIGRAVITY_APP_DATA_DIR",
        cfg.JIO_APP_DATA_DIR.as_posix(),
    )
    if os.path.isfile(ls_exe):
        return [ls_exe, "agentapi"], env

    which_api = shutil.which("agentapi")
    if which_api:
        return [which_api], env
    raise FileNotFoundError(f"Не найдены ни {ls_exe}, ни agentapi в PATH")


def _build_prompt(today_str: str, now_iso: str) -> str:
    base = PROMPT_FILE.read_text(encoding="utf-8").strip()
    return (
        f"Дата запуска (Etc/GMT-10): {today_str} ({now_iso}).\n"
        f"Рабочий проект: {MEDIA_DIR}\n\n"
        f"{base}\n\n"
        f"Сохрани отчёт в: {LOG_DIR / f'daily_audit_{today_str}.md'}"
    )


def _extract_conversation_id(stdout: str) -> Optional[str]:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except Exception:
        return None
    if isinstance(data, dict):
        conv = (data.get("response") or {}).get("newConversation") or {}
        cid = conv.get("conversationId") or data.get("conversationId")
        if cid:
            return str(cid)
    return None


def _is_model_launch_error(text: str) -> bool:
    """Ошибка модели или квоты (как в antigravity_client.is_model_launch_error)."""
    try:
        import sys
        if str(CLAUDE_BRIDGE_DIR) not in sys.path:
            sys.path.insert(0, str(CLAUDE_BRIDGE_DIR))
        import antigravity_client
        return bool(antigravity_client.is_model_launch_error(text))
    except Exception:
        import re
        return "PermissionDenied" not in (text or "") and bool(
            re.search(r"quota|exhaust|rate[ _-]?limit|\b429\b|model", text or "", re.IGNORECASE))


def _launch_models(env: dict, log: logging.Logger) -> Tuple[str, ...]:
    """Порядок моделей с учётом каталога Jio: модель с нулевой квотой не запускаем
    (agentapi создаёт диалог раньше первого обращения к модели и ошибку квоты не вернёт)."""
    try:
        if str(CLAUDE_BRIDGE_DIR) not in sys.path:
            sys.path.insert(0, str(CLAUDE_BRIDGE_DIR))
        import antigravity_client
        order = antigravity_client.jio_launch_order
    except (ImportError, AttributeError):
        return ("gemini-helium-xhigh", "gemini-4-hydrogen-xhigh")
    try:
        return tuple(order(env))
    except RuntimeError as exc:  # каталог отсеял все модели — ревизию не запускаем
        log.warning("Каталог Jio: %s", exc)
        raise


def _launch_conversation(
    base_cmd: list[str],
    env: dict,
    today_str: str,
    prompt: str,
    log: logging.Logger,
    retries: int = 6,
    retry_delay: float = 5.0,
) -> Tuple[str, str]:
    title = f"Ежедневная ревизия мостов ({today_str})"
    models_to_try = _launch_models(env, log)
    last_err = "unknown error"

    for attempt in range(1, retries + 1):
        for model in models_to_try:
            cmd = list(base_cmd) + ["new-conversation"]
            if model:
                cmd.append(f"--model={model}")
            cmd.extend([f"--title={title}", prompt])

            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=str(MEDIA_DIR),
                timeout=60,
            )
            if res.returncode == 0:
                cid = _extract_conversation_id(res.stdout) or "created"
                return cid, (model or "default")
            last_err = (res.stderr or res.stdout or f"exit={res.returncode}").strip()
            log.warning(
                "Попытка %d/%d (model=%s) не удалась: %s",
                attempt,
                retries,
                model or "default",
                last_err[:300],
            )
            if "PermissionDenied" in last_err:
                raise RuntimeError(last_err)
            if not _is_model_launch_error(last_err):
                # language_server ещё не готов или сбой связи: повторяем с основной модели (Neon),
                # а не уходим сразу на запасную
                break
        if attempt < retries:
            time.sleep(retry_delay)

    raise RuntimeError(f"Не удалось запустить agentapi new-conversation после {retries} попыток: {last_err}")


def _is_jio_user() -> bool:
    """Возвращает True только в окружении рабочего Antigravity для Jio."""
    win_user = (os.environ.get("USERNAME") or "").strip().lower()
    if win_user:
        return win_user == "jio"
    user_profile = (os.environ.get("USERPROFILE") or "").replace("\\", "/").rstrip("/").lower()
    return user_profile.endswith("/jio")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Ежедневный триггер полной ревизии мостов при старте Antigravity.")
    parser.add_argument("--force", action="store_true", help="Игнорировать маркер сегодняшнего дня и запустить сейчас.")
    parser.add_argument("--dry-run", action="store_true", help="Проверить готовность без создания диалога и записи состояния.")
    parser.add_argument("--scheduled", action="store_true",
                        help="Запуск из задачи Планировщика: ревизия открывается в Antigravity Jio (поднимается при необходимости).")
    args = parser.parse_args(argv)

    log = _setup_logger()
    if not _is_jio_user() and not args.scheduled:
        username = os.environ.get("USERNAME") or ""
        log.info(
            "Пропуск: ежедневная авто-ревизия мостов отключена для основного Antigravity (USERNAME=%s) и работает только в Antigravity для Jio.",
            username,
        )
        if args.dry_run:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "dry_run": True,
                        "skipped": True,
                        "reason": "main_antigravity_disabled",
                        "username": username,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0

    data_dir = _data_dir()
    lock_path = data_dir / "launcher.lock"
    state_path = data_dir / "last_audit_state.json"
    today_str, now_iso = _today_local()

    with open(lock_path, "a+") as lock_fh:
        try:
            lock_fh.seek(0)
            msvcrt.locking(lock_fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            # Обычно: задача Планировщика подняла окно Jio, и его сайдкар стартовал, пока она ещё запускает ревизию.
            log.info("Пропуск: ревизию уже запускает другой процесс (замок %s занят).", lock_path)
            return 0
        try:
            state = _read_state(state_path)
            if not state and not os.environ.get("DAILY_AUDIT_STATE_DIR") and LEGACY_JIO_STATE.is_file():
                state = _read_state(LEGACY_JIO_STATE)
            already_done = state.get("last_date") == today_str
            if already_done and not args.force and not args.dry_run:
                log.info("Пропуск: ежедневная ревизия за %s уже запускалась (conv=%s).", today_str, state.get("conversation_id"))
                return 0

            base_cmd, env = _resolve_agentapi_cmd_and_env(start_jio=not args.dry_run)
            prompt = _build_prompt(today_str, now_iso)

            if args.dry_run:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "dry_run": True,
                            "today_local": today_str,
                            "already_ran_today": already_done,
                            "last_state": state,
                            "data_dir": str(data_dir),
                            "agentapi_cmd": base_cmd,
                            "ls_address": env.get("ANTIGRAVITY_LS_ADDRESS"),
                            "project_id": env.get("ANTIGRAVITY_PROJECT_ID"),
                            "prompt_chars": len(prompt),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0

            cid, used_model = _launch_conversation(base_cmd, env, today_str, prompt, log)
            new_state = {
                "last_date": today_str,
                "launched_at": now_iso,
                "conversation_id": cid,
                "model": used_model,
                "project_id": env.get("ANTIGRAVITY_PROJECT_ID"),
                "trigger": "scheduler" if args.scheduled else "jio_sidecar",
            }
            _write_state_atomic(state_path, new_state)
            log.info("Запущена полная ревизия мостов за %s: conv=%s, model=%s", today_str, cid, used_model)
            return 0
        finally:
            try:
                lock_fh.seek(0)
                msvcrt.locking(lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
