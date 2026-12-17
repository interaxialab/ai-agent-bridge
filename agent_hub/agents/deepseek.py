"""DeepSeek Harness (dsh headless). Задачи по очереди, модель — из rules.json → models."""

from __future__ import annotations

import os
import re
import uuid
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
from hubcore import base as _base  # noqa: E402
from hubcore import chain as _chain  # noqa: E402
from hubcore import procs as _procs  # noqa: E402
from . import Agent, Call  # noqa: E402


def _ask_deepseek(prompt: str, depth: int, timeout: int, cwd: Optional[str], session: Optional[str],
                  model_cfg: Optional[dict] = None) -> str:
    """Ключ Google — из хранилища api_keys.json (purpose «deepseek»), иначе из профиля desktop DeepSeek Harness."""
    import keyring_hub
    if keyring_hub.candidates("deepseek", "google"):
        return keyring_hub.call_with_key(
            "deepseek", lambda k: _ask_deepseek_with(prompt, depth, timeout, cwd, session, model_cfg, k))
    return _ask_deepseek_with(prompt, depth, timeout, cwd, session, model_cfg, None)


def _ask_deepseek_with(prompt: str, depth: int, timeout: int, cwd: Optional[str], session: Optional[str],
                       model_cfg: Optional[dict], api_key: Optional[str]) -> str:
    env = _chain._child_env("deepseek", depth, cwd)
    if api_key:
        env["GOOGLE_API_KEY"] = api_key
    env["ELECTRON_RUN_AS_NODE"] = "1"
    if not env.get("GOOGLE_API_KEY"):
        # десктоп хранит ключ своей модели в профиле desktop; передаём его только дочернему процессу
        for home_dir in (os.path.expanduser("~"), _paths._OWNER_HOME):
            try:
                cordis_path = os.path.join(home_dir, ".dsh", "profiles", "desktop", "cordis.patch.yml")
                if not os.path.isfile(cordis_path):
                    continue
                with open(cordis_path, encoding="utf-8") as f:
                    m = re.search(r"google:\s*\n\s*apiKey:\s*['\"]?([^'\"\s]+)", f.read())
                if m:
                    env["GOOGLE_API_KEY"] = m.group(1)
                    break
            except OSError:
                continue
    patch, tmp_patch = _paths.DSH_PATCH, None
    if model_cfg and model_cfg.get("model"):
        with open(_paths.DSH_PATCH, encoding="utf-8") as f:
            body = f.read()
        body = re.sub(r"(\n\s*model:\s*)\S+", lambda m: m.group(1) + model_cfg["model"], body)
        if model_cfg.get("provider"):
            body = re.sub(r"(\n\s*provider:\s*)\S+", lambda m: m.group(1) + model_cfg["provider"], body)
        tmp_patch = os.path.join(_paths.HUB_DIR, "deepseek", f"_tmp_{uuid.uuid4().hex[:8]}.patch.yml")
        with open(tmp_patch, "w", encoding="utf-8") as f:
            f.write(body)
        patch = tmp_patch
    cmd = [_paths.DSH_EXE, "--expose-internals", _paths.DSH_CLI_JS, "--profile", "headless", "--patch", patch]
    cmd += ["--session-id", session] if session else []
    cmd += ["-"]
    try:
        res = _procs._run(cmd, env=env, cwd=_procs._workdir("deepseek", cwd), timeout=timeout, stdin_text=prompt)
    finally:
        if tmp_patch:
            try:
                os.remove(tmp_patch)
            except OSError:
                pass
    out = (res.stdout or "").strip()
    if res.returncode != 0 or not out:
        raise _base.HubError("DeepSeek Harness не ответил. " + _procs._tail_error(res.stderr + "\n" + res.stdout))
    return out


def _call(c: Call, model_cfg=None) -> str:
    return _ask_deepseek(c.prompt, c.depth, c.timeout, c.cwd, c.session, model_cfg)


AGENT = Agent(name="deepseek", kind="local", call=_call, no_delegate_outside=True, order=20,
              title="DeepSeek Harness", app_kind="агент", color="#3b82f6",
              description="DeepSeek Harness (агент с инструментами, модель из настроек десктопа): анализ, расчёты, офисные файлы.")
