import os
import re
import sys
import time
import shutil
from typing import Optional

# Ensure gemini_bridge module can be imported
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
cfg.add_bridge_paths(cfg.GEMINI_BRIDGE_DIR)
from gemini_bridge import GeminiDesktopBridge

bridge = GeminiDesktopBridge()
OUTBOX_DIR = str(cfg.GDRIVE_OUTBOX_DIR)
PUBLIC_OUTBOX_DIR = str(cfg.PUBLIC_OUTBOX_DIR)


def _is_jio_user() -> bool:
    return (os.environ.get("USERNAME") or "").strip().lower() == "jio"


def _outbox_dirs(writable_ensure: bool = False) -> list[str]:
    if writable_ensure:
        try:
            os.makedirs(PUBLIC_OUTBOX_DIR, exist_ok=True)
        except OSError:
            pass
    dirs = []
    for d in (OUTBOX_DIR, PUBLIC_OUTBOX_DIR):
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


def _scan_synced_drive_files(start_time: float, save_dir: Optional[str] = None) -> str:
    r"""
    Проверяет появление новых или обновленных файлов в папке G:\Мой диск\Antigravity_Bridge\outbox
    и зеркале C:\Users\Public\Antigravity_Bridge\outbox, сохраненных Gemini через @Google Drive.
    """
    if os.path.isdir(OUTBOX_DIR):
        try:
            os.makedirs(PUBLIC_OUTBOX_DIR, exist_ok=True)
            for fname in os.listdir(OUTBOX_DIR):
                fpath = os.path.join(OUTBOX_DIR, fname)
                if os.path.isfile(fpath) and os.path.getmtime(fpath) >= start_time - 15:
                    dest_pub = os.path.join(PUBLIC_OUTBOX_DIR, fname)
                    try:
                        if not os.path.exists(dest_pub) or os.path.getmtime(fpath) > os.path.getmtime(dest_pub):
                            shutil.copy2(fpath, dest_pub)
                    except OSError:
                        pass
        except OSError:
            pass

    scan_dirs = _outbox_dirs()
    if not scan_dirs:
        return ""

    prefer_public = _is_jio_user() or not os.path.isdir(OUTBOX_DIR)
    seen: dict[str, tuple[str, int]] = {}
    ordered_dirs = [PUBLIC_OUTBOX_DIR, OUTBOX_DIR] if prefer_public else [OUTBOX_DIR, PUBLIC_OUTBOX_DIR]

    for d in ordered_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for fname in os.listdir(d):
                if fname.startswith(".") and fname.endswith(".tmp_sync"):
                    continue
                fpath = os.path.join(d, fname)
                if os.path.isfile(fpath):
                    mtime = os.path.getmtime(fpath)
                    if mtime >= start_time - 15 and fname not in seen:
                        size = os.path.getsize(fpath)
                        seen[fname] = (fpath, size)
                        if save_dir and os.path.isdir(save_dir):
                            try:
                                shutil.copy2(fpath, os.path.join(save_dir, fname))
                            except Exception:
                                pass
        except Exception:
            pass

    synced = []
    for fname, (fpath, size) in seen.items():
        norm_p = fpath.replace("\\", "/")
        synced.append(f"- Сохранено через @Google Drive: [{fname}](file:///{norm_p}) ({size} байт)")

    if synced:
        return "\n\n**[Файлы, зафиксированные в Google Диске (Antigravity_Bridge/outbox)]:**\n" + "\n".join(synced)
    return ""


def _auto_save_files(text: str, save_as: Optional[str] = None, save_dir: Optional[str] = None, prompt: str = "") -> str:
    r"""
    Автоматически извлекает и сохраняет файлы из ответа Gemini:
    - в G:\Мой диск\Antigravity_Bridge\outbox\ и C:\Users\Public\Antigravity_Bridge\outbox\
    - и в локальную папку save_dir (если указана).
    Гарантирует доступность файлов на диске даже при задержках синка Google Drive и под аккаунтом Jio.
    """
    saved_reports = []
    target_files = set()

    if save_as:
        target_files.add(os.path.basename(save_as))

    # Извлечение упоминаний файлов из промпта (например: "сохрани в сводка.md")
    if prompt:
        prompt_fnames = re.findall(r"(?:в|файл|сохрани|имя)\s+[`'\"]?([a-zA-Zа-яА-Я0-9_\-]+\.(?:md|txt|json|html|svg|py|csv))[`'\"]?", prompt, re.IGNORECASE)
        for pf in prompt_fnames:
            target_files.add(os.path.basename(pf))

    outbox_dirs = _outbox_dirs(writable_ensure=True)

    def _target_dirs() -> list[str]:
        dirs = list(outbox_dirs)
        if save_dir and os.path.isdir(save_dir) and save_dir not in dirs:
            dirs.append(save_dir)
        return dirs

    # 1. Поиск именованных блоков кода: ```markdown:сводка.md или ```html:animation.html или ```svg:diagram.svg
    file_blocks = re.findall(r"```(?:[a-zA-Z0-9_\-]+:)?([a-zA-Zа-яА-Я0-9_\-\.\/]+\.[a-zA-Z0-9]+)\n(.*?)```", text, re.DOTALL)
    extracted_names = set()
    for fname, content in file_blocks:
        fname = os.path.basename(fname.strip())
        extracted_names.add(fname)
        for d in _target_dirs():
            out_file = os.path.join(d, fname)
            try:
                with open(out_file, "w", encoding="utf-8") as f:
                    f.write(content.strip())
                norm_p = out_file.replace("\\", "/")
                saved_reports.append(f"- Извлечен и сохранен `{fname}`: [{norm_p}](file:///{norm_p})")
            except Exception:
                pass

    # 2. Если целевые файлы упомянуты, но отдельный блок кода не выделен — сохраняем весь ответ
    remaining_targets = target_files - extracted_names
    for tf in remaining_targets:
        for d in _target_dirs():
            out_file = os.path.join(d, tf)
            try:
                with open(out_file, "w", encoding="utf-8") as f:
                    f.write(text.strip())
                norm_p = out_file.replace("\\", "/")
                saved_reports.append(f"- Сохранен полный ответ как `{tf}`: [{norm_p}](file:///{norm_p})")
            except Exception as e:
                saved_reports.append(f"- Ошибка сохранения `{tf}`: {e}")

    # 3. Резервная копия на Google Диск / общее зеркало при включенном use_google_drive
    if not saved_reports and outbox_dirs:
        backup_name = f"argon_output_{time.strftime('%Y%m%d_%H%M%S')}.md"
        for d in outbox_dirs:
            backup_path = os.path.join(d, backup_name)
            try:
                with open(backup_path, "w", encoding="utf-8") as f:
                    f.write(text.strip())
                norm_p = backup_path.replace("\\", "/")
                saved_reports.append(f"- Резервная копия сохранена: [{backup_name}](file:///{norm_p})")
            except Exception:
                pass

    if saved_reports:
        return "\n\n**[Автоматическое сохранение моста на диск]:**\n" + "\n".join(dict.fromkeys(saved_reports))
    return ""

async def ask_argon(
    prompt: str,
    account_index: Optional[int] = None,
    use_google_drive: bool = True,
    save_as: Optional[str] = None,
    save_dir: Optional[str] = None,
    new_chat: bool = True,
    timeout_seconds: int = 600
) -> str:
    """
    Submits a task to Gemini 4 Argon in autonomous Task Mode via the desktop app.
    Auto-approves Google Drive/Workspace dialogs, returns the full solution,
    and automatically saves files to Google Drive outbox and local directories.

    Args:
        use_google_drive: True by default. Automatically instructs Argon to store files in Antigravity_Bridge/outbox/.
        save_as: Optional filename to save response to (e.g. 'сводка.md').
        save_dir: Optional local project directory to mirror the saved files.
    """
    start_time = time.time()
    full_prompt = prompt
    if use_google_drive:
        full_prompt = (
            f"Инструкция по сохранению: Используй @Google Drive для работы с папкой Antigravity_Bridge. "
            f"Все итоговые файлы (HTML/SVG анимации, схемы, таблицы, сводки, markdown-документы) "
            f"обязательно сохраняй в папку `Antigravity_Bridge/outbox/`. "
            f"Также продублируй полный текст и исходный код в ответе.\n\n"
            f"Задание:\n{prompt}"
        )

    response_text = await bridge.execute_task(
        prompt=full_prompt,
        account_index=account_index,
        new_task_session=new_chat,
        timeout_seconds=timeout_seconds
    )

    # 1. Проверяем файлы, которые сам Gemini положил в облако и клиент Диска синхронизировал локально
    synced_report = _scan_synced_drive_files(start_time, save_dir=save_dir)
    if synced_report:
        response_text += synced_report

    # 2. Автоматически извлекаем и сохраняем блоки файлов из ответа Gemini (для гарантии от задержек синка)
    save_report = _auto_save_files(response_text, save_as=save_as, save_dir=save_dir, prompt=prompt)
    if save_report:
        response_text += save_report

    return response_text
