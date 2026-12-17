import asyncio
import os
import sys
import time
from typing import Optional
from mcp.server.fastmcp import FastMCP

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
from gemini_bridge import GeminiDesktopBridge

mcp = FastMCP("GeminiDesktopBridge")
bridge = GeminiDesktopBridge()

OUTBOX_DIR = str(cfg.GDRIVE_OUTBOX_DIR)
PUBLIC_OUTBOX_DIR = str(cfg.PUBLIC_OUTBOX_DIR)


def _scan_outbox_files(start_time: float) -> list[str]:
    prefer_public = (os.environ.get("USERNAME") or "").strip().lower() == "jio" or not os.path.isdir(OUTBOX_DIR)
    ordered = [PUBLIC_OUTBOX_DIR, OUTBOX_DIR] if prefer_public else [OUTBOX_DIR, PUBLIC_OUTBOX_DIR]
    seen: dict[str, str] = {}
    for d in ordered:
        if not os.path.isdir(d):
            continue
        try:
            for fname in os.listdir(d):
                if fname.startswith(".") and fname.endswith(".tmp_sync"):
                    continue
                if fname in seen:
                    continue
                fpath = os.path.join(d, fname)
                if os.path.isfile(fpath) and os.path.getmtime(fpath) >= start_time - 10:
                    try:
                        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                            content = f.read(5000)
                        seen[fname] = f"\n\n[Обнаружен файл из Google Диска]: {fpath}\nСодержимое:\n{content}"
                    except Exception:
                        seen[fname] = f"\n\n[Обнаружен файл из Google Диска]: {fpath}"
        except Exception:
            pass
    return list(seen.values())

@mcp.tool()
async def ask_gemini_task(
    prompt: str,
    account_index: Optional[int] = None,
    use_google_drive: bool = False,
    new_chat: bool = True
) -> str:
    """
    Sends a task to the local Gemini Windows desktop application running on this PC.
    The bridge automatically selects 'Задача' (Task Mode) and '4 Argon' model.
    Gemini 4 Argon will execute the task as an autonomous agent, using web browsing,
    Google Drive, and multi-step reasoning. Any permission popups are auto-approved.

    Args:
        prompt: The task instruction for the Gemini 4 Argon agent.
        account_index: Optional profile index (0 for first account, 1 for second, etc.).
        use_google_drive: If True, instructs Gemini to check @Google Drive in Antigravity_Bridge.
        new_chat: If True (default), starts a fresh chat session. If False, continues the ongoing conversation.
    """
    start_time = time.time()

    full_prompt = prompt
    if use_google_drive:
        full_prompt = (
            f"Используй @Google Drive для работы с папкой Antigravity_Bridge.\n\n"
            f"Задание:\n{prompt}\n\n"
            f"Если формируешь патч или исходные файлы, сохрани их в папку Antigravity_Bridge/outbox/ "
            f"и продублируй полный текст решения в ответе."
        )

    response = await bridge.execute_task(
        prompt=full_prompt,
        account_index=account_index,
        new_task_session=new_chat
    )

    # Check if any new files were synced to Antigravity_Bridge\outbox (G:\ or C:\Users\Public\)
    synced_files_info = _scan_outbox_files(start_time)

    if synced_files_info:
        response += "".join(synced_files_info)

    return response

if __name__ == "__main__":
    mcp.run()
