"""
MCP-сервер моста agent_hub для агентов (Antigravity, Codex, DeepSeek, Hermes).

Отправитель задаётся переменной HUB_SENDER в настройках MCP у каждого агента
(или наследуется, если агента запустил сам мост). Инструмента «написать Claude Code» нет.
"""
import asyncio
import os
import sys
import time
import uuid
from typing import Any, Dict, List, Literal, Optional

from mcp.server.fastmcp import FastMCP

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hub  # noqa: E402

_raw_sender = hub._canon(os.environ.get("HUB_SENDER") or "")
_win_user = (os.environ.get("USERNAME") or "").strip().lower()
# Общий mcp_config.json запускает hub_mcp с HUB_SENDER=antigravity в обоих окнах IDE.
# Под Windows-пользователем Jio это рабочий Antigravity Jio ("antigravity"),
# а под личным аккаунтом владельца — защищённый основной Antigravity ("antigravity_main").
if _raw_sender == "antigravity" and _win_user != "jio":
    SENDER = "antigravity_main"
else:
    SENDER = _raw_sender

mcp = FastMCP("agent_hub")

import bridge_control  # noqa: E402  (корень мостов в sys.path добавляет hub)
_STARTED_AT = bridge_control.own_start_time()


@mcp.tool()
async def bridge_status(full: bool = False) -> str:
    """Состояние мостов. Без параметров — свежий ли код у этого MCP-сервера (если нет — попросите перезапуск
    мостов: bridge.ps1 restart). full=True — вся таблица: служба, MCP-серверы, Jio, Hermes, Chrome, подключения."""
    return await asyncio.to_thread(bridge_control.mcp_status_text, _STARTED_AT, "agent_hub", full)

# Адресаты и их описание — из реестра agents/ (новый агент не требует правки этого файла).
Target = Literal[tuple(hub.inbound_targets())]  # type: ignore[valid-type]

# Встроенный MCP-клиент Antigravity IDE жёстко рвёт одиночный вызов через 180 с (context deadline exceeded).
# Поэтому любой вызов ждём безопасными шагами до 120 с, не отменяя фоновую задачу hub.ask().
MCP_WAIT_CHUNK_SECONDS = 120
_TASKS: dict[str, dict] = {}


def _prune_finished_tasks(max_age: float = 7200.0) -> None:
    now = time.time()
    stale = [
        tid for tid, entry in _TASKS.items()
        if entry["task"].done() and now - entry.get("finished_at", entry["started"]) > max_age
    ]
    for tid in stale:
        _TASKS.pop(tid, None)


def _format_task_result(entry: dict) -> str:
    task = entry["task"]
    try:
        res = task.result()
        return str(res)
    except hub.HubError as e:
        return f"Отказ моста: {e}"
    except Exception as e:  # noqa: BLE001
        return f"Ошибка: {type(e).__name__}: {e}"


def _format_pending_notice(task_id: str, entry: dict) -> str:
    elapsed = int(time.time() - entry["started"])
    return (
        "[ЗАДАЧА ВЫПОЛНЯЕТСЯ В ФОНЕ — ЭТО НЕ ОШИБКА]\n"
        f"task_id: {task_id} | агент: {entry['to']} | прошло: {elapsed} с (общий лимит: {entry['timeout']} с).\n"
        "Агент ещё работает. НЕ прерывай задачу и НЕ переделывай её сам — "
        f'вызови `wait_agent_task(task_id="{task_id}")`, чтобы дождаться результата '
        "(вызывай повторно каждые ~2 минуты, пока не придёт финальный ответ)."
    )


async def _await_task_slice(task_id: str, wait_seconds: float) -> str:
    entry = _TASKS.get(task_id)
    if not entry:
        return f"Задача {task_id} не найдена (возможно, MCP-сервер был перезапущен)."
    task = entry["task"]
    if task.done():
        entry.setdefault("finished_at", time.time())
        return _format_task_result(entry)

    slice_s = max(0.01, min(float(wait_seconds or MCP_WAIT_CHUNK_SECONDS), float(MCP_WAIT_CHUNK_SECONDS)))
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=slice_s)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if task.done():
            entry.setdefault("finished_at", time.time())
            return _format_task_result(entry)
        return _format_pending_notice(task_id, entry)

    entry.setdefault("finished_at", time.time())
    return _format_task_result(entry)


@mcp.tool()
def list_agents() -> str:
    """Кому этот агент может отправить задачу через мост и чем каждый силён."""
    if not SENDER or SENDER not in hub.AGENTS:
        return "Мост не настроен: не задан HUB_SENDER."
    rows = [f"- {n}: {hub.AGENTS[n]}" for n in hub.allowed_targets(SENDER)]
    return (
        f"Вы — {SENDER}. Можно писать:\n"
        + "\n".join(rows)
        + "\nClaude Code и основному Antigravity (antigravity_main) писать нельзя; рабочий Antigravity под Jio — это antigravity (или antigravity_jio)."
        + "\nУ antigravity есть роли (параметр role в ask_agent): " + ", ".join(sorted(hub.load_jio_roles()))
        + "\nЕсли ask_agent вернёт task_id (долгая задача > 2 мин), вызывайте wait_agent_task(task_id) до получения ответа."
    )


_ASK_AGENT_DOC = (
    "Отправить задачу другому агенту и дождаться ответа (долгие задачи продолжаются в фоне без обрыва по 180с таймауту MCP).\n\n"
    "to — адресат:\n" + hub.agents_help() + "\n"
    "prompt: самодостаточная задача: что сделать, где файлы, в каком виде вернуть результат.\n"
    "cwd: папка, в которой агент будет работать (по умолчанию его папка в agent_hub/work).\n"
    "session: продолжить сессию codex, deepseek или hermes (номер сессии codex — в конце его ответа).\n"
    "save_as: имя файла для результата Аргона или видео Flow.\n"
    "role: только для antigravity — роль Jio: reviewer (ревью PR, вердикт), security (аудит безопасности по исходникам), architect (план и промты исполнителям), methodist (проверка физики и математики), researcher (ресерч с источниками), qa (тест интерфейса), video_review (ревью роликов), orchestrator (раздать подзадачам агентам и собрать итог).\n"
    + hub.jio_model_help() + "\n" + hub.codex_model_help() + "\n"
    + hub.agent_guide(compact=True) + " " + hub.SAVE_LIMITS + "\n"
    "Если задача занимает дольше 2 минут, инструмент вернёт task_id — вызывай wait_agent_task(task_id), пока агент не закончит."
)


@mcp.tool(description=_ASK_AGENT_DOC)
async def ask_agent(to: Target, prompt: str, cwd: Optional[str] = None, save_as: Optional[str] = None, session: Optional[str] = None,
                    aspect_ratio: Literal["9:16", "16:9", "1:1"] = "9:16", timeout: int = 900,
                    role: Optional[str] = None, model: Optional[str] = None,
                    effort: Optional[Literal["low", "medium", "high", "xhigh"]] = None,
                    model_reason: Optional[str] = None) -> str:
    """Описание инструмента — _ASK_AGENT_DOC (из реестра агентов)."""
    if not SENDER:
        return "Мост не настроен: не задан HUB_SENDER."
    refusal = hub.param_refusal(to, model, effort)
    if refusal:
        return f"Отказ моста: {refusal}"
    _prune_finished_tasks()
    task_id = uuid.uuid4().hex[:8]
    coro = hub.ask(
        to,
        prompt,
        sender=SENDER,
        cwd=cwd,
        session=session,
        save_as=save_as,
        aspect_ratio=aspect_ratio,
        timeout=timeout,
        role=role,
        model=model,
        effort=effort,
        model_reason=model_reason,
    )
    task = asyncio.create_task(coro)
    _TASKS[task_id] = {
        "task": task,
        "to": to,
        "started": time.time(),
        "timeout": int(timeout or 900),
    }
    return await _await_task_slice(task_id, min(int(timeout or 900), MCP_WAIT_CHUNK_SECONDS))


@mcp.tool()
async def jio_quota() -> str:
    """Лимиты Antigravity Jio и обоих Codex (5 часов и неделя), когда они сбросятся и какие модели можно выбрать. Лимиты не тратит."""
    return await asyncio.to_thread(hub.jio_quota)


@mcp.tool()
async def task_chain(ref: str) -> str:
    """Вся цепочка задачи моста: кто кому писал (с вложенными пересылками), роль, модель, статус, время
    и файл ответа. ref — номер задачи или любого её сообщения (как в hub_log)."""
    return await asyncio.to_thread(hub.format_task_chain, ref)


@mcp.tool()
async def wait_agent_task(task_id: str, wait_seconds: int = 120) -> str:
    """
    Продолжить ожидание фоновой задачи ask_agent по её task_id (безопасный интервал до 120 с на вызов).
    Если агент ещё работает, вернёт текущий прогресс по времени — просто вызови wait_agent_task снова.
    """
    return await _await_task_slice(task_id.strip(), wait_seconds)



@mcp.tool()
def desktop_status() -> str:
    """Проверить статус доступности автоматизации десктопа Windows (agent-desktop) на ПК владельца."""
    try:
        import json
        import desktop_bridge
        res = desktop_bridge.desktop.status()
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
def desktop_list_windows(app: Optional[str] = None) -> str:
    """Список запущенных окон на ПК владельца (опционально фильтр по приложению, напр. 'chrome.exe', 'telegram.exe')."""
    try:
        import json
        import desktop_bridge
        res = desktop_bridge.desktop.list_windows(app=app)
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
def desktop_snapshot(
    app: Optional[str] = None,
    window_id: Optional[str] = None,
    compact: bool = True,
    include_screenshot: bool = False,
) -> str:
    """
    Захват дерева доступности элементов UI (Accessibility Tree) окна.
    По умолчанию работает без скриншотов; при include_screenshot=True дополнительно делает
    фоновый снимок окна (PrintWindow) и возвращает путь к PNG в screenshot_path.
    """
    try:
        import json
        import desktop_bridge
        res = desktop_bridge.desktop.snapshot(
            app=app,
            window_id=window_id,
            compact=compact,
            include_screenshot=include_screenshot,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
def desktop_action(action: str, ref: Optional[str] = None, text: Optional[str] = None,
                   value: Optional[str] = None, keys: Optional[str] = None, app: Optional[str] = None,
                   window_id: Optional[str] = None, visible: bool = False,
                   x: Optional[int] = None, y: Optional[int] = None,
                   to_x: Optional[int] = None, to_y: Optional[int] = None, amount: Optional[int] = None,
                   button: str = "left", double: bool = False) -> str:
    """
    Выполнить действие с элементом интерфейса или окном на ПК владельца (без перемещения мыши):
    action: click, select, click_point, scroll, drag, find_text, type_text, set_value, clear, press, launch, close_app,
        focus_window
    ref: уникальный ID элемента из snapshot (напр. '@s8f3k2p9:e5')
    text: текст для ввода (для type_text) или надпись, которую найти (для find_text; без него — весь текст окна)
    value: значение для установки (для set_value) или пункт списка (для select)
    x, y: точка для click_point в пикселях последнего снимка окна (desktop_snapshot с include_screenshot); нужен window_id.
        Только когда у элемента нет ref: click по ref надёжнее. button='right' — правый клик (в ответе пункты меню с ref),
        double=True — двойной
    find_text: читает надписи с картинки окна (window_id) и даёт их x, y для click_point — если программа не показывает элементы
    scroll: колёсико в окне window_id, amount делений (больше нуля — вниз), x, y — где; drag: из x, y в to_x, to_y
    keys: клавиши для press (напр. 'enter', 'ctrl+s', 'escape')
    app: имя программы для launch/close_app/focus_window (напр. 'notepad.exe', 'Gemini.exe')
    window_id: ID окна из desktop_list_windows (напр. 'w-133452') для focus_window и close_app (закрыть одно окно);
        launch возвращает id открытого окна в windows
    Программы агентов (launch) открываются на скрытом рабочем столе и владельцу не мешают; visible=True — на его экране,
    только если он сам об этом попросил. press шлёт клавиши окну app / window_id, а без них — последнему использованному.
    """
    try:
        import json
        import desktop_bridge
        params = {}
        if ref:
            params["ref"] = ref
        if text is not None:
            params["text"] = text
        if value is not None:
            params["value"] = value
        if keys:
            params["keys"] = keys
        if app:
            if action.lower().replace("-", "_") == "launch":
                params["app_path_or_name"] = app
            else:
                params["app"] = app
        if window_id:
            params["window_id"] = window_id
        if visible:
            params["visible"] = True
        if x is not None:
            params["x"] = x
        if y is not None:
            params["y"] = y
        params.update({k: v for k, v in (("to_x", to_x), ("to_y", to_y), ("amount", amount)) if v is not None})
        if button != "left":
            params["button"] = button
        if double:
            params["double"] = True
        res = desktop_bridge.execute_desktop_action(action, **params)
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
def desktop_batch(
    steps: List[Dict[str, Any]],
    stop_on_error: bool = True,
    snapshot_after: bool = False,
    app: Optional[str] = None,
    window_id: Optional[str] = None,
) -> str:
    """
    Выполнить серию действий десктопа (run_steps) за один вызов без лишних раундов:
    каждый элемент steps — словарь с полем 'action' (click, select, click_point, scroll, drag, find_text, set_value, type_text, clear,
    press, launch, close_app, focus_window, wait, snapshot, screenshot) и нужными аргументами
    (ref, value, text, keys, window_id, x, y, to_x, to_y, amount, button, double, ms, delay_ms и т.д.). До 25 шагов и не дольше 60 с на весь пакет;
    вложенный run_steps и другие действия вне этого списка отклоняются.
    """
    try:
        import json
        import desktop_bridge
        res = desktop_bridge.desktop.run_steps(
            steps=steps,
            stop_on_error=stop_on_error,
            snapshot_after=snapshot_after,
            app=app,
            window_id=window_id,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


if __name__ == "__main__":
    mcp.run()
