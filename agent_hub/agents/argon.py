"""Gemini в браузере, режим «Задача» (Argon). Только исполняет задачи."""

from __future__ import annotations

import sys
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402
from hubcore import chrome as _chrome  # noqa: E402
from hubcore import routing as _routing  # noqa: E402
from . import Agent, Call  # noqa: E402


async def _ask_argon(prompt: str, timeout: int, save_as: Optional[str], save_dir: Optional[str], new_chat: bool = True) -> str:
    sys.path.insert(0, str(cfg.CLAUDE_BRIDGE_DIR))
    import gemini_client  # замок «gemini_app» и запуск Chrome берёт сам GeminiDesktopBridge.execute_task
    acc_cfg = (_routing.load_rules().get("accounts", {}) or {})
    acc = _chrome._active_account_index(acc_cfg, "argon_list", "argon")
    return await gemini_client.ask_argon(prompt=prompt, account_index=acc, use_google_drive=True,
                                         save_as=save_as, save_dir=save_dir, new_chat=new_chat,
                                         timeout_seconds=timeout)


async def _call(c: Call) -> str:
    return await _ask_argon(c.prompt, c.timeout, c.save_as, c.save_dir, new_chat=c.new_chat)


AGENT = Agent(name="argon", kind="web", call=_call, order=40,
              title="Argon", app_kind="исполнитель · Gemini", color="#ec4899",
              description="Gemini 4 Neon / Argon в режиме «Задача»: сложная математика/физика, HTML/SVG-анимации, веб-ресерч, Google Диск.")
