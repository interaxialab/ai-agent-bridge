"""Google Flow (Veo) в браузере: видео .mp4 по описанию. Только исполняет задачи."""

from __future__ import annotations

import sys
from typing import Optional

from hubcore import paths as _paths  # noqa: F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402
from . import Agent, Call  # noqa: E402


async def _ask_flow(prompt: str, timeout: int, save_as: Optional[str], aspect_ratio: str,
                    reference_image_path: Optional[str]) -> str:
    sys.path.insert(0, str(cfg.GEMINI_BRIDGE_DIR))
    from flow_bridge import GoogleFlowBridge  # замок «flow» берёт сам generate_video
    return await GoogleFlowBridge().generate_video(prompt=prompt, reference_image_path=reference_image_path,
                                                   aspect_ratio=aspect_ratio, save_as=save_as,
                                                   timeout_seconds=timeout)


async def _call(c: Call) -> str:
    return await _ask_flow(c.prompt, c.timeout, c.save_as, c.aspect_ratio, c.reference_image_path)


AGENT = Agent(name="flow", kind="web", call=_call, order=50,
              title="Flow", app_kind="исполнитель · видео", color="#06b6d4",
              description="Google Flow (Veo): генерация видео .mp4 по режиссёрскому описанию.")
