"""Codex (OpenAI): codex exec без окна, под подпиской ChatGPT владельца. Задачи идут напрямую, без общей очереди.

Команды Codex выполняет в своей песочнице: пишет только в рабочую папку, интернета у них нет. Остальным агентам
он пишет через MCP-сервер agent_hub. Личные настройки приложения (плагины, управление экраном) сюда не попадают,
поэтому фоновая задача не трогает рабочий стол владельца.
"""

from __future__ import annotations

import json
import os
import re
import tempfile

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402
from hubcore import base as _base  # noqa: E402
from hubcore import chain as _chain  # noqa: E402
from hubcore import fallback as _fallback  # noqa: E402
from hubcore import procs as _procs  # noqa: E402
from hubcore import routing as _routing  # noqa: E402
import codex_models  # noqa: E402
from . import Agent, Call  # noqa: E402
from . import _media  # noqa: E402

SESSION_RX = re.compile(r"[0-9a-fA-F-]{20,64}")
CHAIN_VARS = ("HUB_DEPTH", "HUB_CHAIN", "HUB_TASK", "HUB_PARENT", "HUB_NO_DELEGATE")
FOOTER = "[{}, сессия {}]"


def hub_server(sender: str = "codex") -> dict:
    """MCP моста для Codex: и для задач моста, и для приложения Codex (~/.codex/config.toml пишет bridge_setup.py)."""
    return {
        "command": str(cfg.PYTHON_EXE),
        "args": [str(cfg.HUB_DIR / "hub_mcp.py")],
        "env": {"HUB_SENDER": sender, "PYTHONIOENCODING": "utf-8"},
        "env_vars": list(CHAIN_VARS),             # цепочка и номер задачи: без них мост не заметит рекурсию
        "default_tools_approval_mode": "approve",
        "startup_timeout_sec": 60,
        "tool_timeout_sec": 300,                  # ask_agent отвечает не позже чем через 2 минуты
    }


def toml_value(v) -> str:
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k} = {toml_value(x)}" for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)      # строка JSON — допустимая строка TOML


def command(c: Call, model_cfg: dict | None, out_file: str, name: str = "codex") -> list:
    if c.session and not SESSION_RX.fullmatch(c.session):
        raise _base.HubError("session: номер сессии Codex стоит в конце его ответа, вида 01a2b056-9a6d-7d60-….")
    settings = {"approval_policy": "never", "sandbox_mode": "workspace-write", "windows.sandbox": "unelevated",
                **{f"mcp_servers.agent_hub.{k}": v for k, v in hub_server(name).items()}}
    cmd = [str(cfg.CODEX_EXE), "exec", *(["resume"] if c.session else []), "--json", "--skip-git-repo-check",
           "--ignore-user-config", "-o", out_file]
    for k, v in settings.items():
        cmd += ["-c", f"{k}={toml_value(v)}"]
    model = c.model or (model_cfg or {}).get("model")
    if model:
        cmd += ["-m", model]
    if c.effort:
        cmd += ["--effort", c.effort]
    return cmd + ([c.session] if c.session else []) + ["-"]


def events(stdout: str) -> tuple:
    """(номер сессии, текст ошибки) из потока событий codex exec --json."""
    session, error = "", ""
    for line in stdout.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("type") == "thread.started":
            session = e.get("thread_id") or ""
        elif e.get("type") in ("error", "turn.failed"):
            err = e.get("error")
            error = e.get("message") or (err.get("message") if isinstance(err, dict) else err) or error
    return session, str(error)


def signed_in(home) -> bool:
    return (home / "auth.json").is_file()


def not_ready(name: str) -> str | None:
    return codex_models.not_ready(name) if _media.own_pc_user() else None  # из-под Jio решает служба моста


def served_label(name: str, c: Call) -> str:
    return f"{name}/{c.meta['model']}" if c.meta.get("model") else name


def _ask(name: str, home, c: Call, model_cfg=None) -> str:
    if not _media.own_pc_user():                  # вход в ChatGPT есть только у владельца
        return _media._via_service(name, c, _chain._current_chain(c.sender))
    if not cfg.CODEX_EXE.is_file():
        raise _base.HubError(f"Codex не найден: {cfg.CODEX_EXE}. Установка: npm install -g @openai/codex")
    if not signed_in(home):
        raise _base.HubError(f"{name}: нет входа в ChatGPT ({home}). Войти может только владелец: codex_jio.ps1 -Login в папке моста.")
    rules = _routing.load_rules()
    try:
        if not c.model:                           # без явной модели Codex взял бы самую дорогую
            c.model, c.effort = codex_models.check_choice(None, None, c.effort, need_reason=False, rules=rules)
        wanted = c.model
        c.model, c.effort = codex_models.fit(name, c.model, c.effort, rules)  # без подписки есть не все модели
        codex_models.check_budget(name, c.model, rules)
    except codex_models.ModelChoiceError as e:
        raise _base.HubError(str(e))
    env = _chain._child_env(name, c.depth, c.cwd)
    env["CODEX_HOME"] = str(home)
    r, answer, session, error = _run_once(name, c, model_cfg, env)
    if codex_models.NO_MODEL_RX.search(error):    # подписка кончилась, а список моделей ещё старый
        codex_models.available(name, force=True)
        model, effort = codex_models.fit(name, c.model, c.effort, rules, missing=(c.model,))
        if model != c.model:
            c.model, c.effort = model, effort
            r, answer, session, error = _run_once(name, c, model_cfg, env)
    c.meta["model"] = c.model
    if r.returncode or not answer:
        why = error or _procs._tail_error(r.stderr or "")
        if _fallback.is_quota_error(why):
            why += codex_models.retry_hint(name)
        raise _base.HubError(f"{name} не ответил. {why}")
    if c.model != wanted:
        answer += f"\n\n[ответила {c.model}: {wanted} нет на этом аккаунте]"
    return answer + (f"\n\n{FOOTER.format(name, session)}" if session else "")


def _run_once(name: str, c: Call, model_cfg, env: dict) -> tuple:
    """(процесс, ответ, номер сессии, текст ошибки)."""
    with tempfile.TemporaryDirectory() as tmp:
        out_file = os.path.join(tmp, "answer.txt")
        r = _procs._run(command(c, model_cfg, out_file, name), env=env, cwd=_procs._workdir(name, c.cwd),
                        timeout=c.timeout, stdin_text=c.prompt)
        try:
            with open(out_file, encoding="utf-8") as f:
                answer = f.read().strip()
        except OSError:
            answer = ""
    return (r, answer, *events(r.stdout or ""))


AGENT = Agent(name="codex", kind="direct", call=lambda c, m=None: _ask("codex", cfg.CODEX_HOME, c, m), order=15, aliases=("gpt", "gpt_codex", "openai_codex", "codex_main"),
              not_ready=lambda: not_ready("codex"), label=lambda c: served_label("codex", c),
              title="GPT Codex", app_kind="агент", color="#10a37f",
              description="GPT Codex (OpenAI): код, отладка, ревью, второе независимое мнение. Пишет только в cwd, интернета у его команд нет. "
                          "session — номер из конца прошлого ответа, чтобы продолжить.")
