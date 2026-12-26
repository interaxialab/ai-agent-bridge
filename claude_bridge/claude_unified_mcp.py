import os
import sys
import asyncio
from typing import Any, Dict, List, Optional, Literal
from mcp.server.fastmcp import FastMCP
import requests

# Ensure local imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
cfg.add_bridge_paths()
import antigravity_client
import gemini_client
import jio_models
from flow_bridge import GoogleFlowBridge
import hub as agent_hub

flow_bridge = GoogleFlowBridge()

mcp = FastMCP("ClaudeTeamBridge")

import bridge_control  # noqa: E402
_STARTED_AT = bridge_control.own_start_time()


def _denied(target: str) -> str:
    """Текст отказа, если правила моста не разрешают Claude Code этого агента ("" — можно)."""
    try:
        agent_hub.check_route("claude", target, 1)
        return ""
    except agent_hub.HubError as e:
        return f"Отказ моста: {e}"


@mcp.tool()
async def bridge_status(full: bool = False) -> str:
    """Состояние мостов. Без параметров — свежий ли код у этого MCP-сервера (если нет — нужен перезапуск
    мостов и переподключение). full=True — вся таблица: служба, MCP-серверы, Jio, Hermes, Chrome, подключения."""
    return await asyncio.to_thread(bridge_control.mcp_status_text, _STARTED_AT, "team_bridge", full)

VOICE_MAP = {
    "george": "JBFqnCBsd6RMkjVDRZzb",   # Академичный мужской (профессор, математик)
    "jessica": "cgSgspJ2msm6clMCkdW9",  # Энергичный женский (трейлер, промо)
    "lily": "pFZP5JQG7iQjIQuC4Bku",     # Мягкий бархатный женский (глубокий, спокойный)
    "alice": "Xb7hH8MSUJpSbSDYk0k2",    # Ясный технологичный женский (ИИ, диктор)
    "charlie": "IKne3meq5aSn9XLyUdCD"   # Молодой живой мужской (студент)
}

@mcp.tool()
async def ask_antigravity(
    prompt: str,
    model: Optional[str] = None,
    effort: Optional[Literal["low", "medium", "high", "xhigh"]] = None,
    model_reason: Optional[str] = None,
    mode: Literal["subagent", "chat"] = "subagent",
    conversation_id: Optional[str] = None,
    timeout: int = 600
) -> str:
    """
    Вызов рабочего Antigravity Jio (фоновый субагент или отправка в существующий чат Jio).
    Личный Antigravity владельца (antigravity_main) защищён от входящих вызовов так же, как Claude Code.
    Субагенты работают на основной модели (Gemini Helium XHigh); другая — только когда её не хватает, с причиной.
    
    РЕЖИМЫ:
    - mode='subagent' (по умолчанию): запускает изолированного рабочего субагента в отдельной фоновой сессии Jio.
      Используй для тяжелого ресерча, перебора десятков файлов и банка задач, чтобы не спамить в главный диалог.
      Мост ждет завершения всех шагов субагента (до 600-900 сек), не обрывая ожидание, и возвращает полный финальный
      текст, таблицы и ссылки на созданные артефакты.
    - mode='chat': отправляет сообщение в активный диалог Antigravity Jio БЕЗ создания нового чата.
    - conversation_id: если передан конкретный ID чата Jio, сообщение уйдет именно в эту существующую беседу.
    
    Args:
        prompt: Текст задачи или сообщения.
        model: не указывайте для обычных задач; список и правила — в описании ask_agent, лимиты — jio_quota.
        effort: уровень рассуждений low/medium/high/xhigh — по сложности задачи.
        model_reason: почему не хватает основной модели (обязателен вместе с model).
        mode: 'subagent' (новый изолированный субагент) или 'chat' (в текущий открытый чат).
        conversation_id: Опциональный ID существующего диалога.
        timeout: Таймаут в секундах (по умолчанию 600).
    """
    if _denied("antigravity"):
        return _denied("antigravity")
    if mode == "chat" or conversation_id:
        target = conversation_id if (conversation_id and conversation_id not in ("active", "current")) else None
        return antigravity_client.send_chat_message(content=prompt, title="Claude Code", recipient_id=target)
    else:
        try:
            chosen = jio_models.check_choice(model, model_reason, effort)
            return await asyncio.to_thread(
                antigravity_client.run_subagent, prompt, chosen or antigravity_client.JIO_MODEL, timeout)
        except jio_models.ModelChoiceError as e:
            return f"Отказ моста: {e}"

@mcp.tool()
async def ask_gemini_argon(
    prompt: str,
    account_index: Optional[int] = None,
    use_google_drive: bool = True,
    save_as: Optional[str] = None,
    save_dir: Optional[str] = None,
    new_chat: bool = True,
    timeout: int = 600
) -> str:
    """
    Вызов Gemini 4 Argon (в режиме «Задача») в локальном приложении Gemini на Windows.
    Автоматически подтверждает любые диалоги доступа (удаленный браузер, запуск кода, Google Диск),
    даже если Gemini запрашивает подтверждение несколько раз за одну задачу.
    
    ПОЛНЫЙ СПЕКТР ВОЗМОЖНОСТЕЙ ARGON:
    1. Интерактивные веб-анимации и ролики: создание автономных HTML5/Canvas/WebGL/SVG сцен с плавной
       анимацией по таймлайну (физические симуляции, сечения тел, визуализация экспериментов).
    2. Генерация и анализ изображений: построение графиков, схем, чертежей (SVG/PNG) и визуальный анализ.
    3. Высшая математика, физика, стереометрия, банк ФИПИ: глубокий фактчекинг, доказательства, вывод формул.
    4. Прямая работа с Google Диском: создание, чтение и сохранение файлов через расширение @Google Drive.
    
    ФИКСИРОВАННАЯ ПАПКА ОБМЕНА РЕЗУЛЬТАТАМИ:
    - Облачная папка Argon: `Antigravity_Bridge/outbox/` (через @Google Drive, включено по умолчанию).
    - Локальный путь на ПК: `G:\\Мой диск\\Antigravity_Bridge\\outbox\\` (синхронизируется автоматически).
    - Мост гарантирует сохранение всех файлов: он считывает файлы, синхронизированные Диском, и автоматически
      извлекает любые блоки файлов из текста (HTML, SVG, Markdown, JSON), сохраняя их в `outbox` и `save_dir`.
    - Для точного сохранения передавай `save_as='имя_файла.расширение'` (например, `save_as='сводка.md'`).
    
    Args:
        prompt: Подробная задача для агента Gemini 4 Argon.
        account_index: Индекс Google-аккаунта (None — активный аккаунт с подпиской из rules.json).
        use_google_drive: Использовать ли Google Диск (по умолчанию True, папка Antigravity_Bridge/outbox).
        save_as: Опциональное целевое имя файла (например, 'сводка.md' или 'animation.html').
        save_dir: Опциональная локальная папка проекта для зеркалирования файлов.
        new_chat: True — начать чистый сеанс (по умолчанию). False — продолжить текущий диалог в окне Gemini.
        timeout: Таймаут ожидания в секундах (по умолчанию 600).
    """
    if _denied("argon"):
        return _denied("argon")
    return await gemini_client.ask_argon(
        prompt=prompt,
        account_index=account_index,
        use_google_drive=use_google_drive,
        save_as=save_as,
        save_dir=save_dir,
        new_chat=new_chat,
        timeout_seconds=timeout
    )

@mcp.tool()
async def generate_flow_video(
    prompt: str,
    reference_image_path: Optional[str] = None,
    aspect_ratio: Literal["9:16", "16:9", "1:1"] = "9:16",
    save_as: Optional[str] = None,
    timeout: int = 600
) -> str:
    """
    Генерация кинематографичного видео через Google Flow (модель Veo 3.1).
    Подключается к Google Chrome через порт отладки (9223 или 9222), вбивает промпт,
    ждет рендеринга и сохраняет готовый .mp4 файл в agent_media/videos/.
    
    Args:
        prompt: Режиссерское описание сцены (камера, физика, освещение).
        reference_image_path: Опциональный путь к локальному изображению для Frames-to-Video.
        aspect_ratio: '9:16' (вертикальное), '16:9' (горизонтальное), '1:1' (квадрат).
        save_as: Опциональное имя выходного файла (например, 'scene1.mp4').
        timeout: Таймаут рендеринга в секундах (по умолчанию 600).
    """
    return await flow_bridge.generate_video(
        prompt=prompt,
        reference_image_path=reference_image_path,
        aspect_ratio=aspect_ratio,
        save_as=save_as,
        timeout_seconds=timeout
    )

@mcp.tool()
async def make_vids_video(plan: Dict[str, Any], save_as: str) -> str:
    """
    Собрать ролик в редакторе Google Vids и скачать MP4 (1080p). Проект остаётся на Google Диске: его можно открыть и доправить руками.

    План проверяется до открытия браузера. ИИ-клипы (gen) тратят секунды из 500 в месяц, не больше трёх новых за запуск;
    при сбое не запускать заново вслепую: ссылка на проект есть в сообщении, его выгружает export_vids_video.

    Args:
        plan: {"title": имя, "aspect": "9:16" | "16:9", "scenes": [{"media": путь к клипу или картинке, "title": надпись,
              "title_y": 0.2, "audio": путь к звуку, "seconds": длина}, {"gen": {"prompt": что в кадре, "seconds": 3–15}}]}
        save_as: полный путь к .mp4.
    """
    import vids_bridge
    return await vids_bridge.tool(vids_bridge.make(plan, vids_bridge.mp4_path(save_as)))

@mcp.tool()
async def export_vids_video(project_url: str, save_as: str) -> str:
    """
    Выгрузить готовый проект Google Vids в MP4 (например, после ручной правки). Ничего не меняет и лимиты не тратит.

    Args:
        project_url: ссылка https://docs.google.com/videos/d/…
        save_as: полный путь к .mp4.
    """
    import vids_bridge
    return await vids_bridge.tool(vids_bridge.export_project(project_url, vids_bridge.mp4_path(save_as)))

@mcp.tool()
async def delegate_task(
    target: Literal["auto", "antigravity", "gemini_argon", "gemini_animation", "gemini_research", "gemini_ege", "google_flow"],
    prompt: str,
    model: Optional[str] = None,
    effort: Optional[Literal["low", "medium", "high", "xhigh"]] = None,
    model_reason: Optional[str] = None,
    save_as: Optional[str] = None,
    save_dir: Optional[str] = None,
    reference_image_path: Optional[str] = None,
    aspect_ratio: Literal["9:16", "16:9", "1:1"] = "9:16",
    account_index: Optional[int] = None,
    new_chat: bool = True,
    timeout: int = 600
) -> str:
    """
    Универсальный диспетчер задач для Claude Code по Матрице возможностей агентов.
    
    ЦЕЛИ ДЕЛЕГИРОВАНИЯ (target):
    - 'auto': умный авто-роутинг на основе ключевых слов запроса.
    - 'google_flow': генерация кинематографичного видео (Google Flow / Veo 3.1) с сохранением .mp4.
    - 'gemini_animation': генерация интерактивных симуляций и веб-анимаций (HTML5 Canvas, SVG, WebGL).
    - 'gemini_research': автономный веб-ресерч через удаленный браузер и открытый банк ФИПИ.
    - 'gemini_ege': строгий физико-математический расчет, вывод формул и проверка критериев К1-К4 ФИПИ.
    - 'gemini_argon': общие сложные задачи для флагманского агента Gemini 4 Argon.
    - 'antigravity': локальный поиск по файлам репозитория, монотонный ресерч, правила AGENTS.md.
    """
    selected_target = target

    if selected_target == "auto":
        flow_keywords = ["видео", "video", "flow", "veo", "кинематограф", "b-roll", "сгенерируй ролик", "клип"]
        argon_keywords = [
            "архитектур", "спроектируй с нуля", "математик", "физик", "стереометр",
            "алгоритм", "симуляци", "сложн", "новый модуль", "генераци", "formula",
            "3d", "canvas engine", "n-body", "orbit", "сечени", "анимаци", "веб-анимаци",
            "html5", "svg", "фипи", "егэ", "огэ", "чертеж", "график", "обосновани", "к1"
        ]
        prompt_lower = prompt.lower()
        if any(kw in prompt_lower for kw in flow_keywords):
            selected_target = "google_flow"
        elif any(kw in prompt_lower for kw in argon_keywords):
            selected_target = "gemini_argon"
        else:
            selected_target = "antigravity"

    if selected_target == "google_flow":
        return await generate_flow_video(
            prompt=prompt,
            reference_image_path=reference_image_path,
            aspect_ratio=aspect_ratio,
            save_as=save_as,
            timeout=timeout
        )

    if selected_target in ("gemini_argon", "gemini_animation", "gemini_research", "gemini_ege"):
        augmented_prompt = prompt
        if selected_target == "gemini_animation":
            augmented_prompt = (
                "Задача на генерацию интерактивной веб-анимации / симуляции:\n"
                "Создай автономный single-file HTML5 файл с плавной анимацией Canvas/SVG, таймлайном "
                "и интерактивными элементами управления.\n\n" + prompt
            )
        elif selected_target == "gemini_ege":
            augmented_prompt = (
                "Задача на строгий экспертный анализ по стандартам ФИПИ (ЕГЭ/ОГЭ):\n"
                "Проведи верификацию законов, формул из кодификатора, векторных уравнений и критериев К1-К4.\n\n" + prompt
            )
        elif selected_target == "gemini_research":
            augmented_prompt = (
                "Задача на глубокий веб-ресерч через Remote Browser:\n"
                "Проанализируй веб-источники, открытый банк заданий и интерфейсы, сформируй точный структурированный отчет.\n\n" + prompt
            )

        return await ask_gemini_argon(
            prompt=augmented_prompt,
            account_index=account_index,
            use_google_drive=True,
            save_as=save_as,
            save_dir=save_dir,
            new_chat=new_chat,
            timeout=timeout
        )
    else:
        return await ask_antigravity(
            prompt=prompt, model=model, effort=effort, model_reason=model_reason, mode="subagent", timeout=timeout
        )

_ASK_AGENT_DOC = (
    "Общий мост agent_hub: задача любому агенту на ПК с ожиданием ответа (журнал, очереди, правила).\n"
    "to — адресат:\n" + agent_hub.agents_help() + "\n"
    "role: только для antigravity — роль Jio: reviewer (ревью PR, вердикт), security (аудит безопасности по исходникам), architect (план и промты исполнителям), methodist (проверка физики и математики), researcher (ресерч с источниками), qa (тест интерфейса), video_review (ревью роликов), orchestrator (раздать подзадачам агентам и собрать итог).\n"
    + agent_hub.jio_model_help() + "\n" + agent_hub.codex_model_help() + "\n"
    + agent_hub.agent_guide(compact=True) + " " + agent_hub.SAVE_LIMITS + "\n"
    "cwd — рабочая папка агента (по умолчанию agent_hub/work/<агент>); session — продолжить сессию DeepSeek/Hermes/Codex. codex_main — основной Codex в обход очереди: только если владелец сам попросил.\n"
    "Ответы пишутся в agent_hub/messages, журнал — agent_hub/log; вся цепочка задачи — task_chain."
)


@mcp.tool(description=_ASK_AGENT_DOC)
async def ask_agent(
    to: Literal[tuple(agent_hub.inbound_targets())],  # type: ignore[valid-type]
    prompt: str,
    cwd: Optional[str] = None,
    session: Optional[str] = None,
    save_as: Optional[str] = None,
    timeout: int = 900,
    role: Optional[str] = None,
    model: Optional[str] = None,
    effort: Optional[Literal["low", "medium", "high", "xhigh"]] = None,
    model_reason: Optional[str] = None
) -> str:
    """Описание инструмента — _ASK_AGENT_DOC (из реестра агентов)."""
    refusal = agent_hub.param_refusal(to, model, effort)
    if refusal:
        return f"Отказ моста: {refusal}"
    try:
        return await agent_hub.ask(to, prompt, sender="claude", depth=1, cwd=cwd, session=session,
                                   save_as=save_as, timeout=timeout, role=role,
                                   model=model, effort=effort, model_reason=model_reason)
    except agent_hub.HubError as e:
        return f"Отказ моста: {e}"
    except Exception as e:
        return f"Ошибка моста ({to}): {type(e).__name__}: {e}"

@mcp.tool()
async def ask_deepseek(prompt: str, cwd: Optional[str] = None, session: Optional[str] = None, timeout: int = 900) -> str:
    """DeepSeek Harness (dsh headless, модель из настроек десктопа). Ответ — итоговый текст."""
    return await ask_agent("deepseek", prompt, cwd=cwd, session=session, timeout=timeout)

@mcp.tool()
async def ask_hermes(prompt: str, cwd: Optional[str] = None, session: Optional[str] = None, timeout: int = 900) -> str:
    """Hermes Agent (hermes -z). Ответ — итоговый текст."""
    return await ask_agent("hermes", prompt, cwd=cwd, session=session, timeout=timeout)

@mcp.tool()
async def jio_quota() -> str:
    """Лимиты Antigravity Jio и обоих Codex (5 часов и неделя), когда они сбросятся и какие модели можно выбрать. Лимиты не тратит."""
    return await asyncio.to_thread(agent_hub.jio_quota)

@mcp.tool()
async def task_chain(ref: str) -> str:
    """Вся цепочка задачи моста: кто кому писал (с вложенными пересылками), роль, модель, статус, время
    и файл ответа. ref — номер задачи или любого её сообщения (как в hub_log)."""
    return await asyncio.to_thread(agent_hub.format_task_chain, ref)


@mcp.tool()
async def hub_log(limit: int = 20) -> str:
    """Последние сообщения моста agent_hub за сегодня (кто кому писал, статус, файл ответа)."""
    rows = [agent_hub.format_log_event(e) for e in agent_hub.recent(limit)]
    return "\n".join(rows) or "Сегодня сообщений не было."

@mcp.tool()
async def get_media_key(key_name: str = "ELEVENLABS_API_KEY") -> str:
    """
    Возвращает значение API ключа из .env медиа-проекта (bridge_config.MEDIA_ENV)
    """
    env_path = str(cfg.MEDIA_ENV)
    if not os.path.isfile(env_path):
        return f"Файл конфигурации {env_path} не найден."
    with open(env_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line_s = line.strip()
            if line_s.startswith(f"{key_name}="):
                val = line_s.split("=", 1)[1].strip().strip('"').strip("'")
                return val
    return f"Ключ {key_name} не найден в {env_path}."

@mcp.tool()
async def generate_speech(
    text: str,
    voice: Literal["george", "jessica", "lily", "alice", "charlie"] = "george",
    output_path: str = str(cfg.MEDIA_ROOT / "voice.mp3")
) -> str:
    """
    Генерирует озвучку через ElevenLabs с проверенными ID встроенных голосов.
    """
    api_key = await get_media_key("ELEVENLABS_API_KEY")
    voice_id = VOICE_MAP.get(voice.lower(), VOICE_MAP["george"])
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    headers = {
        "xi-api-key": api_key,
        "Content-Type": "application/json"
    }
    payload = {
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {
            "stability": 0.5,
            "similarity_boost": 0.8
        }
    }

    loop = asyncio.get_running_loop()
    def _do_post():
        resp = requests.post(url, headers=headers, json=payload, timeout=30)
        if resp.status_code == 200:
            os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
            with open(output_path, "wb") as f:
                f.write(resp.content)
            return f"Озвучка успешно создана: {output_path} ({len(resp.content)} байт)"
        else:
            return f"Ошибка ElevenLabs {resp.status_code}: {resp.text}"

    return await loop.run_in_executor(None, _do_post)


@mcp.tool()
async def desktop_status() -> str:
    """Проверить статус доступности автоматизации десктопа Windows (agent-desktop) на ПК владельца."""
    try:
        import json
        import desktop_bridge
        res = await asyncio.to_thread(desktop_bridge.desktop.status)
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
async def desktop_list_windows(app: Optional[str] = None) -> str:
    """Список запущенных окон на ПК владельца (опционально фильтр по приложению, напр. 'chrome.exe', 'telegram.exe')."""
    try:
        import json
        import desktop_bridge
        res = await asyncio.to_thread(desktop_bridge.desktop.list_windows, app=app)
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
async def desktop_snapshot(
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
        # Блокирующий вызов — в отдельном потоке, чтобы не стопорить остальные инструменты сервера
        res = await asyncio.to_thread(
            desktop_bridge.desktop.snapshot,
            app=app,
            window_id=window_id,
            compact=compact,
            include_screenshot=include_screenshot,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
async def desktop_action(action: str, ref: Optional[str] = None, text: Optional[str] = None,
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
        res = await asyncio.to_thread(desktop_bridge.execute_desktop_action, action, **params)
        return json.dumps(res, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"Ошибка: {e}"


@mcp.tool()
async def desktop_batch(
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
        res = await asyncio.to_thread(
            desktop_bridge.desktop.run_steps,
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
