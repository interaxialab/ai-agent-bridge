"""
bridge_audit_tests.py — Постоянный комплексный набор тестов и проверок здоровья всех мостов Agent.

Проверяет без побочных эффектов (без отправки тестовых промптов в Argon/Flow/Telegram):
1. Синтаксис (py_compile) всех модулей agent_hub, gemini_bridge и claude_bridge.
2. Конфигурацию rules.json и маршрутизацию hub.check_route.
3. Динамический поиск claude.exe и окружения language_server.exe (antigravity_client).
4. Совместимость сигнатур desktop_bridge / hub_mcp / claude_unified_mcp (focus_window и др.).
5. DOM-логику GeminiDesktopBridge и GoogleFlowBridge в headless Chromium (Playwright),
   а также актуальность ярлыка Desktop/Gemini.lnk и анти-троттлинг флагов живых окон.
6. Пути локальных MCP-серверов в ~/.gemini/config/mcp_config.json и ~/.claude.json.
7. Живое состояние pc_bridge_service (127.0.0.1:8767/api/status, единственный процесс) и замков agent_hub.
"""

import asyncio
import inspect
import json
import types
import logging
import msvcrt
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge_config as cfg  # noqa: E402

if "--fast" in sys.argv or sys.argv[0] == "-c":  # проверки кода рассчитаны на rules.json из git, а не на личные правила этого ПК
    cfg.RULES_PATH = cfg.HUB_DIR / "rules.json"
    cfg.INSTALL_SKIP = ()

MEDIA_ROOT = cfg.MEDIA_ROOT  # ролики (вне мостов)
BRIDGE_ROOT = cfg.BRIDGE_ROOT
HUB_DIR = cfg.HUB_DIR
GEMINI_DIR = cfg.GEMINI_BRIDGE_DIR
CLAUDE_DIR = cfg.CLAUDE_BRIDGE_DIR

for _p in (str(HUB_DIR), str(GEMINI_DIR), str(CLAUDE_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

ANTI_THROTTLE_FLAGS = (
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-features=CalculateNativeWinOcclusion",
)

PY_MODULES = {
    HUB_DIR: [
        "hub.py",
        "hub_cli.py",
        "hub_mcp.py",
        "hub_app.py",
        "pc_bridge_service.py",
        "agent_launcher.py",
        "claude_client.py",
        "desktop_bridge.py",
        "vpn_guard.py",
        "keyring_hub.py",
        "improver.py",
        "sessions_hub.py",
        "daily_bridge_launcher.py",
        "bridge_audit_tests.py",
    ],
    GEMINI_DIR: [
        "gemini_bridge.py",
        "flow_bridge.py",
        "gemini_desktop_mcp.py",
        "ask_cli.py",
    ],
    CLAUDE_DIR: [
        "antigravity_client.py",
        "claude_unified_mcp.py",
        "gemini_client.py",
        "ask_cli.py",
    ],
}


def check_py_compile() -> list[str]:
    errors = []
    count = 0
    for base_dir, names in PY_MODULES.items():
        for name in names:
            path = base_dir / name
            if not path.is_file():
                errors.append(f"Отсутствует файл модуля: {path}")
                continue
            try:
                py_compile.compile(str(path), doraise=True)
                count += 1
            except py_compile.PyCompileError as exc:
                errors.append(f"Ошибка синтаксиса {path}: {exc}")
    if not errors:
        print(f"[PASS] py_compile: {count} файлов скомпилированы без ошибок")
    return errors


def check_hub_rules_and_routing() -> list[str]:
    errors = []
    import hub

    rules = hub.load_rules()
    for required_key in ("allow", "models", "fallback", "max_depth", "per_sender_per_hour"):
        if required_key not in rules:
            errors.append(f"В rules.json отсутствует ключ '{required_key}'")

    allowed_pairs = [
        ("antigravity", "argon"),
        ("antigravity", "flow"),
        ("antigravity", "deepseek"),
        ("antigravity", "hermes"),
        ("deepseek", "antigravity"),
        ("hermes", "antigravity_jio"),
        ("antigravity_main", "antigravity"),
        ("antigravity_main", "antigravity_jio"),
        ("antigravity_main", "deepseek"),
        ("antigravity_main", "hermes"),
        ("antigravity_main", "argon"),
        ("antigravity_main", "flow"),
    ]
    for sender, target in allowed_pairs:
        try:
            hub.check_route(sender, target, 1, rules=rules)
        except Exception as exc:
            errors.append(f"Маршрут {sender} -> {target} должен быть разрешён, но упал: {exc}")

    blocked_pairs = [
        ("antigravity", "claude", 1),
        ("antigravity_main", "claude", 1),
        ("deepseek", "claude", 1),
        ("deepseek", "antigravity_main", 1),
        ("hermes", "antigravity_main", 1),
        ("antigravity", "antigravity_main", 1),
        ("claude", "antigravity_main", 1),
        ("antigravity_main", "antigravity_main", 1),
        ("argon", "hermes", 1),
        ("flow", "antigravity", 1),
        ("antigravity", "antigravity", 1),
        ("antigravity", "antigravity_jio", 1),
        ("antigravity", "hermes", int(rules.get("max_depth", 3)) + 1),
    ]
    for sender, target, depth in blocked_pairs:
        try:
            hub.check_route(sender, target, depth, rules=rules)
            errors.append(f"Маршрут {sender} -> {target} (depth={depth}) должен был блокироваться!")
        except hub.HubError:
            pass

    # Регрессионная проверка: сигнатура hub.ask и корректная передача new_chat в _ask_argon без NameError
    from unittest.mock import patch, AsyncMock
    sig = inspect.signature(hub.ask)
    if "new_chat" not in sig.parameters:
        errors.append("В hub.ask отсутствует параметр 'new_chat'")
    try:
        # Журнал, сообщения и активные задачи — во временной папке: иначе каждый прогон
        # пишет «ping» в настоящий log/*.jsonl и съедает лимит per_sender_per_hour у owner.
        with tempfile.TemporaryDirectory() as _hub_tmp, \
             patch("agents.argon._ask_argon", new_callable=AsyncMock) as mock_argon, \
             patch.object(hub.owner("LOG_DIR"), "LOG_DIR", os.path.join(_hub_tmp, "log")), \
             patch.object(hub.owner("MSG_DIR"), "MSG_DIR", os.path.join(_hub_tmp, "messages")), \
             patch.object(hub.owner("ACTIVE_DIR"), "ACTIVE_DIR", os.path.join(_hub_tmp, "active")):
            mock_argon.return_value = "ok"
            res = asyncio.run(hub.ask("argon", "ping", sender="owner", new_chat=True))
            if res != "ok" or mock_argon.call_args.kwargs.get("new_chat") is not True:
                errors.append(f"hub.ask('argon') вернул неожиданный ответ: {res!r}")
            res_cont = asyncio.run(hub.ask("argon", "ping", sender="owner", new_chat=False))
            if res_cont != "ok" or mock_argon.call_args.kwargs.get("new_chat") is not False:
                errors.append(f"hub.ask('argon', new_chat=False) вернул: {res_cont!r}")
    except Exception as exc:
        errors.append(f"Регрессия hub.ask('argon'): {exc}")

    # Регрессия: _ask_argon не запускает/не перезапускает Chrome Argon до захвата замка gemini_app,
    # а agent_chain распознаёт всех отправителей из HUMAN_SENDERS (включая telegram_miniapp).
    try:
        import gemini_client
        with patch.object(hub.owner("ensure_gemini_running"), "ensure_gemini_running", side_effect=AssertionError("ensure_gemini_running нельзя звать вне замка")) as _, \
             patch.object(gemini_client, "ask_argon", new_callable=AsyncMock, return_value="ARGON_LOCK_SAFE"):
            safe_out = asyncio.run(hub._ask_argon("ping", 60, None, None, new_chat=True))
            if safe_out != "ARGON_LOCK_SAFE":
                errors.append(f"hub._ask_argon вернул неожиданный ответ: {safe_out!r}")
        tg_chain = hub.agent_chain("telegram_miniapp", "deepseek", rules=rules)
        if len(tg_chain) < 2 or "hermes" not in tg_chain:
            errors.append(f"hub.agent_chain('telegram_miniapp', 'deepseek') не учёл HUMAN_SENDERS: {tg_chain!r}")
    except Exception as exc:
        errors.append(f"Регрессия _ask_argon / agent_chain: {exc}")

    # Регрессия: кросс-пользовательские пути DSH_EXE/HERMES_EXE и проброс **kw (ultracode) в _ask_claude
    if not os.path.isfile(hub.DSH_EXE) and os.path.isdir(os.path.dirname(hub.DSH_EXE)):
        errors.append(f"hub.DSH_EXE не найден на диске: {hub.DSH_EXE!r}")
    if not os.path.isfile(hub.HERMES_EXE) and os.path.isdir(os.path.dirname(hub.HERMES_EXE)):
        errors.append(f"hub.HERMES_EXE не найден на диске: {hub.HERMES_EXE!r}")
    try:
        with tempfile.TemporaryDirectory() as _cl_tmp, \
             patch("agents.claude._ask_claude", return_value="CLAUDE_OK") as mock_claude, \
             patch.object(hub.owner("LOG_DIR"), "LOG_DIR", os.path.join(_cl_tmp, "log")), \
             patch.object(hub.owner("MSG_DIR"), "MSG_DIR", os.path.join(_cl_tmp, "messages")), \
             patch.object(hub.owner("ACTIVE_DIR"), "ACTIVE_DIR", os.path.join(_cl_tmp, "active")):
            out_cl = asyncio.run(hub.ask("claude", "ping", sender="owner", ultracode=True))
            if out_cl != "CLAUDE_OK" or mock_claude.call_args.kwargs.get("ultracode") is not True:
                errors.append(f"hub.ask('claude', ultracode=True) потерял ultracode: {mock_claude.call_args}")
    except Exception as exc:
        errors.append(f"Регрессия hub.ask('claude', ultracode=True): {exc}")

    if not errors:
        print("[PASS] hub & rules.json: таблица прав, маршрутизация и диспетчеризация Argon корректны")
    return errors


def check_clients_and_mcp_signatures() -> list[str]:
    errors = []
    import antigravity_client
    import claude_client
    import claude_unified_mcp
    import desktop_bridge
    import hub_mcp

    if claude_client.get_claude_exe() and not claude_client.is_available():
        errors.append("claude_client.is_available() вернул False")
    claude_exe = claude_client.get_claude_exe()
    if claude_exe and not os.path.isfile(claude_exe):
        errors.append(f"claude_client.get_claude_exe() не найден на диске: {claude_exe!r}")

    no_antigravity = not os.path.isfile(antigravity_client.LANG_SERVER_EXE) and not cfg.JIO_BIN_DIR.is_dir()
    if not no_antigravity and not os.path.isfile(antigravity_client.LANG_SERVER_EXE):
        errors.append(f"LANG_SERVER_EXE не найден: {antigravity_client.LANG_SERVER_EXE}")
    if not cfg.ANTIGRAVITY_SHARED and "Antigravity_Jio_Bin" not in antigravity_client.LANG_SERVER_EXE:
        errors.append(f"LANG_SERVER_EXE должен указывать на Antigravity_Jio_Bin: {antigravity_client.LANG_SERVER_EXE}")
    ls_env = antigravity_client.get_ls_environment()
    for env_key in (
        "ANTIGRAVITY_LS_ADDRESS",
        "ANTIGRAVITY_CSRF_TOKEN",
        "ANTIGRAVITY_PROJECT_ID",
        "ANTIGRAVITY_APP_DATA_DIR",
    ):
        if not ls_env.get(env_key) and not no_antigravity:
            errors.append(f"antigravity_client.get_ls_environment() не заполнил {env_key}")
    if cfg.JIO_APP_DATA_DIR.as_posix() != ls_env.get("ANTIGRAVITY_APP_DATA_DIR"):
        errors.append(f"ANTIGRAVITY_APP_DATA_DIR должен указывать на Jio, получено: {ls_env.get('ANTIGRAVITY_APP_DATA_DIR')!r}")

    # Регрессионная проверка: родительское окружение личного Antigravity (Owner) не должно перехватывать Jio
    old_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    old_tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
    try:
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:65432"
        os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "owner-leaked-token"
        isolated_env = antigravity_client.get_ls_environment()
        if isolated_env.get("ANTIGRAVITY_LS_ADDRESS") == "127.0.0.1:65432" or isolated_env.get("ANTIGRAVITY_CSRF_TOKEN") == "owner-leaked-token":
            errors.append("get_ls_environment() унаследовал адрес/токен личного Antigravity вместо Jio!")
    finally:
        if old_addr is None:
            os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        else:
            os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_addr
        if old_tok is None:
            os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
        else:
            os.environ["ANTIGRAVITY_CSRF_TOKEN"] = old_tok

    desktop_bin = desktop_bridge.get_agent_desktop_bin()
    if not (os.path.isfile(desktop_bin) or shutil.which(desktop_bin)):
        errors.append(f"agent-desktop бинарник не найден: {desktop_bin!r}")

    for fn in (desktop_bridge.DesktopBridge.focus_window, hub_mcp.desktop_action, claude_unified_mcp.desktop_action):
        params = inspect.signature(fn).parameters
        for needed in ("window_id", "app"):
            if needed not in params:
                errors.append(f"У {fn.__qualname__} отсутствует параметр '{needed}'")

    # Регрессия: desktop_action (focus_window / close_app / launch) не падает с TypeError на app/app_path_or_name
    try:
        from unittest.mock import patch
        with patch.object(desktop_bridge.desktop, "focus_window", return_value={"ok": True}) as m_foc, \
             patch.object(desktop_bridge.desktop, "close_app", return_value={"ok": True}) as m_cls, \
             patch.object(desktop_bridge.desktop, "launch", return_value={"ok": True}) as m_lnch:
            r1 = json.loads(hub_mcp.desktop_action("focus_window", app="Gemini.exe"))
            r2 = json.loads(asyncio.run(claude_unified_mcp.desktop_action("close_app", app="chrome.exe")))
            r3 = json.loads(hub_mcp.desktop_action("launch", app="notepad.exe"))
            r4 = desktop_bridge.execute_desktop_action("focus_window", app="Gemini.exe", app_path_or_name="Gemini.exe")
            if not (r1.get("ok") and r2.get("ok") and r3.get("ok") and r4.get("ok")):
                errors.append(f"desktop_action вернул ошибку: {(r1, r2, r3, r4)!r}")
            if m_foc.call_count != 2 or m_cls.call_count != 1 or m_lnch.call_count != 1:
                errors.append("desktop_action не вызвал нужные методы DesktopBridge")
    except Exception as exc:
        errors.append(f"Регрессия desktop_action: {exc}")

    # Регрессия: desktop_snapshot(include_screenshot=True) и desktop_batch (run_steps) в hub_mcp и claude_unified_mcp
    try:
        from unittest.mock import patch
        for fn in (desktop_bridge.DesktopBridge.snapshot, hub_mcp.desktop_snapshot, claude_unified_mcp.desktop_snapshot):
            if "include_screenshot" not in inspect.signature(fn).parameters:
                errors.append(f"У {fn.__qualname__} отсутствует параметр 'include_screenshot'")
        for fn in (desktop_bridge.DesktopBridge.run_steps, hub_mcp.desktop_batch, claude_unified_mcp.desktop_batch):
            if "steps" not in inspect.signature(fn).parameters:
                errors.append(f"У {fn.__qualname__} отсутствует параметр 'steps'")

        with patch.object(desktop_bridge.desktop, "run_command", return_value={"ok": True, "data": {"window": {"id": "w-123"}}}), \
             patch.object(desktop_bridge.desktop, "capture_window_screenshot", return_value={"ok": True, "screenshot_path": "C:/tmp/fake.png"}) as m_shot:
            snap_no_img = json.loads(hub_mcp.desktop_snapshot(app="notepad.exe"))
            if "screenshot" in snap_no_img or m_shot.call_count != 0:
                errors.append(f"desktop_snapshot по умолчанию не должен снимать скриншот: {snap_no_img!r}")
            snap_with_img = json.loads(asyncio.run(claude_unified_mcp.desktop_snapshot(app="notepad.exe", include_screenshot=True)))
            if snap_with_img.get("screenshot_path") != "C:/tmp/fake.png" or m_shot.call_count != 1:
                errors.append(f"desktop_snapshot(include_screenshot=True) не приложил скриншот: {snap_with_img!r}")

        with patch.object(desktop_bridge.desktop, "click", return_value={"ok": True}) as m_clk, \
             patch.object(desktop_bridge.desktop, "set_value", side_effect=[{"ok": False, "error": "boom"}, {"ok": True}]) as m_set:
            batch_err = json.loads(hub_mcp.desktop_batch([
                {"action": "click", "ref": "@e1"},
                {"action": "set_value", "ref": "@e2", "value": "x"},
                {"action": "click", "ref": "@e3"},
            ]))
            if batch_err.get("ok") or batch_err.get("completed") != 1 or m_clk.call_count != 1 or m_set.call_count != 1:
                errors.append(f"desktop_batch stop_on_error сработал некорректно: {batch_err!r}")

            batch_ok = json.loads(asyncio.run(claude_unified_mcp.desktop_batch([
                {"action": "wait", "ms": 1},
                {"action": "set_value", "ref": "@e2", "value": "y"},
            ])))
            if not batch_ok.get("ok") or batch_ok.get("completed") != 2:
                errors.append(f"desktop_batch успешная серия вернула ошибку: {batch_ok!r}")
    except Exception as exc:
        errors.append(f"Регрессия desktop_snapshot/desktop_batch: {exc}")

    # Регрессия: защиты run_steps и снимка окна (ревью 2026-12-05)
    try:
        from unittest.mock import patch
        import ctypes
        import win32gui

        bridge = desktop_bridge.desktop
        # 1. Вложенный run_steps не выполняется: иначе вложенность обходит MAX_BATCH_STEPS
        with patch.object(bridge, "click", return_value={"ok": True}) as m_inner:
            nested = bridge.run_steps([{"action": "run_steps", "steps": [{"action": "click", "ref": "@e1"}]}])
            if nested.get("ok") or "недоступно" not in str(nested.get("error")) or m_inner.call_count != 0:
                errors.append(f"run_steps: вложенный run_steps не отклонён: {nested!r}")
        # 2. Служебные методы (_...) не вызываются через пакет
        priv = bridge.run_steps([{"action": "_resolve_target_hwnd", "window_id": "w-5"}])
        if priv.get("ok") or "недоступно" not in str(priv.get("error")):
            errors.append(f"run_steps: служебный метод не отклонён: {priv!r}")
        # 3. stop_on_error=False: отклонённый шаг не останавливает остальные
        with patch.object(bridge, "click", return_value={"ok": True}) as m_go:
            cont = bridge.run_steps([{"action": "run_steps", "steps": []}, {"action": "click", "ref": "@e1"}], stop_on_error=False)
            if cont.get("ok") or cont.get("completed") != 2 or m_go.call_count != 1:
                errors.append(f"run_steps(stop_on_error=False) не продолжил после отклонённого шага: {cont!r}")
        # 4. Результат-не-словарь не роняет пакет
        with patch.object(bridge, "list_apps", return_value=["a", "b"]):
            nd = bridge.run_steps([{"action": "list_apps"}])
            if not nd.get("ok") or nd["results"][0].get("data") != ["a", "b"]:
                errors.append(f"run_steps: результат-не-словарь обработан неверно: {nd!r}")
        # 5. Общий предел времени: ожидания урезаются, пакет останавливается
        with patch.object(desktop_bridge, "MAX_BATCH_TOTAL_MS", 120):
            t0 = time.monotonic()
            budget = bridge.run_steps([{"action": "wait", "ms": 100}] * 5)
            spent = time.monotonic() - t0
            if budget.get("ok") or "предел" not in str(budget.get("error")) or spent > 1.0:
                errors.append(f"run_steps: общий предел времени не соблюдён ({spent:.2f} с): {budget!r}")

        out_dir = tempfile.mkdtemp(prefix="audit_shot_")
        # 6. Свёрнутое окно — ошибка, а не полоска 160x28 с ok=True
        with patch("win32gui.IsWindow", return_value=True), patch("win32gui.IsIconic", return_value=True), \
             patch("win32gui.GetWindowText", return_value="test"):
            mn = bridge.capture_window_screenshot(window_id="w-777", output_dir=out_dir)
            if mn.get("ok") or not mn.get("minimized"):
                errors.append(f"capture_window_screenshot: свёрнутое окно вернуло успех: {mn!r}")
        # 7. PrintWindow не сработал — ошибка, файл не сохраняется
        desk = str(win32gui.GetDesktopWindow())
        with patch.object(ctypes.windll.user32, "PrintWindow", return_value=0):
            pw = bridge.capture_window_screenshot(window_id=desk, output_dir=out_dir)
            if pw.get("ok") or pw.get("pw_ok") is not False or any(Path(out_dir).glob("snap_*.png")):
                errors.append(f"capture_window_screenshot: сбой PrintWindow вернул успех: {pw!r}")
        shutil.rmtree(out_dir, ignore_errors=True)

        # 8. snapshot_uiautomation_fallback поддерживает window_id вида 'w-...' и поиск по имени процесса
        fake_auto = types.ModuleType("uiautomation")
        class _DummyUIAInit:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        fake_ctrl = types.SimpleNamespace(ControlTypeName="Window", Name="TestWin", AutomationId="id1", GetChildren=lambda: [])
        fake_auto.UIAutomationInitializerInThread = _DummyUIAInit
        fake_auto.ControlFromHandle = lambda hwnd: fake_ctrl if hwnd == 12345 else None
        with patch.dict(sys.modules, {"uiautomation": fake_auto}), \
             patch.object(bridge, "_resolve_target_hwnd", return_value=12345) as m_res:
            uia_tree = bridge.snapshot_uiautomation_fallback(window_id="w-12345", max_depth=1)
            if not uia_tree or uia_tree.get("name") != "TestWin" or m_res.call_count != 1:
                errors.append(f"snapshot_uiautomation_fallback не использовал _resolve_target_hwnd для 'w-12345': {uia_tree!r}")

        # 9. desktop_action('set_value', value='') не теряет пустую строку, а pc_bridge_service пробрасывает neon/include_screenshot
        with patch.object(desktop_bridge.desktop, "set_value", return_value={"ok": True}) as m_empty:
            r_emp = json.loads(hub_mcp.desktop_action("set_value", ref="@e1", value=""))
            if not r_emp.get("ok") or m_empty.call_args.kwargs.get("value") != "" and m_empty.call_args.args != ("@e1", ""):
                errors.append(f"hub_mcp.desktop_action отбросил пустой value='': {m_empty.call_args!r}")

        import agent_launcher
        hermes_note = (agent_launcher.get_agents_status().get("hermes") or {}).get("note") or ""
        if "сервер" not in hermes_note.lower():
            errors.append(f"agent_launcher.get_agents_status()['hermes'] содержит устаревший сервер: {hermes_note!r}")

        import io
        import pc_bridge_service
        import vpn_guard
        def _run_pc_post(path_str: str, body_dict: dict) -> dict:
            raw = json.dumps(body_dict).encode("utf-8")
            h = pc_bridge_service.BridgeRequestHandler.__new__(pc_bridge_service.BridgeRequestHandler)
            h.path = path_str
            h.headers = {"Content-Length": str(len(raw))}
            h.rfile = io.BytesIO(raw)
            h.wfile = io.BytesIO()
            h._send_json = lambda code, data: h.wfile.write(json.dumps({"_code": code, **data}).encode("utf-8"))
            h.do_POST()
            return json.loads(h.wfile.getvalue().decode("utf-8"))

        import sessions_hub
        with tempfile.TemporaryDirectory() as _pc_tmp, \
             patch.object(sessions_hub, "REG_PATH", os.path.join(_pc_tmp, "chats.json")), \
             patch.object(vpn_guard, "check_japan_vpn", return_value={"is_japan": True}), \
             patch.object(pc_bridge_service, "logger"), \
             patch.object(pc_bridge_service.hub, "ask_sync", return_value="NEON_OK") as m_neon:
            neon_res = _run_pc_post("/api/task", {"agent": "neon", "prompt": "ping", "chat_id": "current", "async": False, "notify_telegram": False})
            if not neon_res.get("ok") or m_neon.call_args.kwargs.get("new_chat") is not False:
                errors.append(f"pc_bridge_service /api/task(neon, current) потерял new_chat=False: {neon_res!r}, {m_neon.call_args}")
            if os.path.exists(sessions_hub.REG_PATH) and sessions_hub._reg():
                errors.append(f"pc_bridge_service записал фиктивный chat_id='current' в chats.json: {sessions_hub._reg()!r}")

            ag_res = _run_pc_post("/api/task", {"agent": "antigravity_jio", "prompt": "hi", "chat_id": "conv-123", "async": False, "notify_telegram": False})
            reg_after = sessions_hub._reg()
            if not ag_res.get("ok") or not reg_after.get("antigravity") or reg_after["antigravity"][0].get("id") != "conv-123":
                errors.append(f"pc_bridge_service не запомнил чат по каноническому имени antigravity: {reg_after!r}")

            flow_res = _run_pc_post("/api/task", {"agent": "flow", "prompt": "scene", "save_as": "s.mp4", "aspect_ratio": "16:9", "async": False, "notify_telegram": False})
            if not flow_res.get("ok") or m_neon.call_args.kwargs.get("save_as") != "s.mp4" or m_neon.call_args.kwargs.get("aspect_ratio") != "16:9":
                errors.append(f"pc_bridge_service /api/task(flow) не пробросил save_as/aspect_ratio: {m_neon.call_args}")

        # Агент в песочнице (DeepSeek): hub_cli send идёт через службу с цепочкой, шагом и отправителем.
        import contextlib
        import urllib.parse as _up
        import hub_cli
        seen: dict = {}

        def _fake_ask(target, prompt, **kw):
            seen.update(kw, target=target, chain=pc_bridge_service.hub._HUB_CHAIN_CTX.get())
            return "ЧЕРЕЗ_СЛУЖБУ"

        def _fake_service(path, body=None):
            if body is not None:
                return _run_pc_post(path, body)
            tid = _up.parse_qs(_up.urlparse(path).query)["id"][0]
            return {"ok": True, "task_id": tid, **pc_bridge_service.ACTIVE_TASKS[tid]}

        def _cli(*argv):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, "argv", ["hub_cli.py", *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return hub_cli.main(), out.getvalue(), err.getvalue()

        with patch.object(vpn_guard, "check_japan_vpn", return_value={"is_japan": True}), \
             patch.object(pc_bridge_service, "logger"), \
             patch.object(pc_bridge_service, "_persist_task"), \
             patch.object(pc_bridge_service.hub, "ask_sync", side_effect=_fake_ask), \
             patch.object(hub_cli, "_sandboxed", return_value=True), \
             patch.object(hub_cli, "_service", side_effect=_fake_service), \
             patch.dict(os.environ, {"HUB_SENDER": "deepseek", "HUB_DEPTH": "2", "HUB_CHAIN": "owner>hermes>deepseek"}):
            res = _cli("send", "--to", "argon", "--prompt", "x", "--save-as", "..\\..\\evil.md")
            if res[0] != 0 or "ЧЕРЕЗ_СЛУЖБУ" not in res[1]:
                errors.append(f"hub_cli из песочницы не отправил задачу через службу: {res!r}")
            if (seen.get("sender"), seen.get("depth"), seen.get("save_as")) != ("deepseek", 3, "evil.md") \
                    or "hermes" not in (seen.get("chain") or []):
                errors.append(f"hub_cli из песочницы потерял отправителя, шаг, цепочку или имя файла: {seen!r}")
            seen.clear()
            res = _cli("send", "--to", "hermes", "--prompt", "x")
            if res[0] != 3 or seen:
                errors.append(f"hub_cli из песочницы пропустил рекурсию hermes → deepseek → hermes: {res!r}")

        with patch.object(desktop_bridge.desktop, "snapshot", return_value={"ok": True, "screenshot_path": "x.png"}) as m_snap:
            snap_res = _run_pc_post("/api/desktop/snapshot", {"app": "notepad.exe", "include_screenshot": True})
            if not snap_res.get("ok") or m_snap.call_args.kwargs.get("include_screenshot") is not True:
                errors.append(f"pc_bridge_service /api/desktop/snapshot потерял include_screenshot=True: {m_snap.call_args}")

        # 10. hub_log / hub_cli log не падают с KeyError на событиях served / fallback / improve
        import hub as hub_mod_log
        sample_events = [
            {"event": "send", "id": "m1", "from": "claude", "to": "antigravity", "depth": 1, "prompt": "check"},
            {"event": "served", "id": "m1", "agent": "antigravity", "label": "antigravity/gemini-4-hydrogen-xhigh"},
            {"event": "fallback", "id": "m2", "from": "claude", "to": "deepseek", "failed": "deepseek/m", "reason": "429"},
            {"event": "improve", "by": "hub/gemini-3.5-flash-lite", "seconds": 1.2, "route": ["argon"]},
            {"event": "result", "id": "m1", "status": "ok", "seconds": 12.3, "file": "m1.md"},
        ]
        with patch.object(hub_mod_log, "recent", return_value=sample_events):
            log_txt = asyncio.run(claude_unified_mcp.hub_log(20))
            if "served →" not in log_txt or "fallback deepseek/m" not in log_txt or "improve" not in log_txt or "m1.md" not in log_txt:
                errors.append(f"claude_unified_mcp.hub_log неверно отформатировал события: {log_txt!r}")

        # 11. agent_launcher.start_agent('flow') убивает залипший процесс даже при закрытом 9223 и не возвращает ok=True при сбое
        with patch.object(agent_launcher, "is_port_open", return_value=False), \
             patch.object(agent_launcher, "_kill_flow_chrome") as m_kill_flow, \
             patch.object(hub_mod_log, "_find_chrome", return_value=r"C:\Fake\chrome.exe"), \
             patch("hidden_desktop.launch_background"), \
             patch.object(agent_launcher.time, "sleep"):
            fl_fail = agent_launcher.start_agent("flow", profile_dir="Profile 7")
            if m_kill_flow.call_count != 1 or fl_fail.get("ok") is not False:
                errors.append(f"start_agent('flow') при закрытом порте 9223: kill={m_kill_flow.call_count}, res={fl_fail!r}")

        # 12. pc_bridge_service GET /api/chats?agent=antigravity_jio канонизирует имя агента в antigravity
        h_get = pc_bridge_service.BridgeRequestHandler.__new__(pc_bridge_service.BridgeRequestHandler)
        h_get.path = "/api/chats?agent=antigravity_jio"
        h_get.wfile = io.BytesIO()
        h_get._send_json = lambda code, data: h_get.wfile.write(json.dumps({"_code": code, **data}).encode("utf-8"))
        with patch.object(sessions_hub, "list_chats", return_value=[{"id": "c1", "project": "", "project_name": "X", "ts": 1}]) as m_lc, \
             patch.object(sessions_hub, "list_projects", return_value=[]), \
             patch.object(sessions_hub, "last_hub_chat", return_value={"id": "c1"}) as m_last:
            h_get.do_GET()
            chats_res = json.loads(h_get.wfile.getvalue().decode("utf-8"))
            if not chats_res.get("ok") or chats_res.get("agent") != "antigravity" or m_lc.call_args.args[0] != "antigravity" or m_last.call_args.args[0] != "antigravity":
                errors.append(f"pc_bridge_service /api/chats не канонизировал antigravity_jio: {chats_res!r}")

        # 13. run_pc_bridge.vbs поддерживает запуск под Jio (pure-ASCII, fallback Python) и скрытое окно (ShowWindow = 0)
        vbs_path = HUB_DIR / "run_pc_bridge.vbs"
        vbs_text = vbs_path.read_text(encoding="utf-8", errors="replace")
        if not vbs_text.isascii() or "ShowWindow = 0" not in vbs_text or "ScriptFullName" not in vbs_text:
            errors.append("run_pc_bridge.vbs должен быть в чистом ASCII (без UTF-8 кириллицы для wscript), со ScriptFullName и ShowWindow = 0")

        # 14. Отсутствие рекурсивного самовызова 8767/api/launch и /api/hermes, если pc_bridge_service работает под Jio
        import urllib.request as _ureq_self
        with patch.dict(os.environ, {"USERNAME": "Jio"}, clear=False), \
             patch.object(agent_launcher, "is_port_open", return_value=False), \
             patch.object(hub_mod_log, "gemini_port_open", side_effect=[False, False, True]), \
             patch.object(hub_mod_log, "_find_chrome", return_value=r"C:\Fake\chrome.exe"), \
             patch.object(hub_mod_log, "_kill_argon_chrome_without_port"), \
             patch("hidden_desktop.launch_background"), \
             patch.object(hub_mod_log.time, "sleep"), \
             patch.object(_ureq_self, "urlopen", side_effect=AssertionError("start_agent('argon') не должен звать /api/launch сам себе")):
            arg_res = agent_launcher.start_agent("argon", profile_dir="Profile 7")
            if not arg_res.get("ok"):
                errors.append(f"start_agent('argon') с via_service=False под Jio упал: {arg_res!r}")

        with patch.dict(os.environ, {"USERNAME": "Jio", "HUB_PC_BRIDGE_SERVER": "1"}, clear=False), \
             patch.object(hub_mod_log, "_ask_hermes_local", return_value="DIRECT_HERMES_OK") as m_hl, \
             patch.object(_ureq_self, "urlopen", side_effect=AssertionError("_ask_hermes внутри pc_bridge_service не должен звать /api/hermes")):
            h_direct = hub_mod_log._ask_hermes("ping", 1, 30, None, None)
            if h_direct != "DIRECT_HERMES_OK" or m_hl.call_count != 1:
                errors.append(f"_ask_hermes при HUB_PC_BRIDGE_SERVER=1 сработал неверно: {h_direct!r}")

        # 14b. Отсутствие самовызова :8767/api/launch в flow_bridge при HUB_PC_BRIDGE_SERVER=1 и межсессионный замок службы
        import flow_bridge as _fb_srv_mod

        class _FakeFlowSock:
            def settimeout(self, _t):
                pass
            def connect_ex(self, _addr):
                return 0
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with patch.dict(os.environ, {"USERNAME": "Jio", "HUB_PC_BRIDGE_SERVER": "1"}, clear=False), \
             patch("socket.socket", return_value=_FakeFlowSock()), \
             patch.object(_fb_srv_mod, "_active_flow_profile_dir", return_value="Profile 7"), \
             patch.object(_ureq_self, "urlopen", side_effect=AssertionError("ensure_flow_studio_running внутри pc_bridge_service не должен звать /api/launch")):
            _fb_srv_mod.GoogleFlowBridge().ensure_flow_studio_running(profile_dir="Profile 7", wait_seconds=1)

        if os.name == "nt" and pc_bridge_service.ThreadingServer.allow_reuse_address:
            errors.append("pc_bridge_service.ThreadingServer.allow_reuse_address должен быть False на Windows")

        with tempfile.TemporaryDirectory() as _svc_tmp:
            svc_lock = Path(_svc_tmp) / "pc_bridge_service.lock"
            with patch.object(pc_bridge_service, "SERVICE_LOCK_PATH", svc_lock):
                with open(svc_lock, "a+") as held_fh:
                    held_fh.seek(0)
                    msvcrt.locking(held_fh.fileno(), msvcrt.LK_NBLCK, 1)
                    try:
                        if pc_bridge_service._acquire_single_instance() is not False:
                            errors.append("_acquire_single_instance должен возвращать False при занятом SERVICE_LOCK_PATH")
                    finally:
                        held_fh.seek(0)
                        msvcrt.locking(held_fh.fileno(), msvcrt.LK_UNLCK, 1)
                        pc_bridge_service._release_single_instance_lock()

        # 15. sync_bridge_folder_once не падает с PermissionError, если G:\ недоступен (например, под Jio)
        class _DeniedPath:
            def is_dir(self):
                raise PermissionError(5, "Access is denied", "G:\\Мой диск\\Antigravity_Bridge")  # path-ok

        with patch.object(pc_bridge_service, "GDRIVE_BRIDGE_DIR", _DeniedPath()):
            if pc_bridge_service.sync_bridge_folder_once() is not False:
                errors.append("sync_bridge_folder_once должен возвращать False при PermissionError на G:\\")
    except Exception as exc:
        errors.append(f"Регрессия защит run_steps/снимка: {exc}")

    # Регрессия: vpn_guard._parse_geo_response для резервных сервисов ipinfo.io / ipwho.is
    try:
        import vpn_guard
        p_info = vpn_guard._parse_geo_response({"ip": "203.0.113.19", "country": "JP", "city": "Tokyo"})
        p_who = vpn_guard._parse_geo_response({"ip": "203.0.113.19", "country": "Japan", "country_code": "JP", "city": "Tokyo"})
        if not (p_info and p_info.get("is_japan") and p_who and p_who.get("is_japan")):
            errors.append(f"vpn_guard._parse_geo_response не распознал резервный ответ JP: {(p_info, p_who)!r}")
    except Exception as exc:
        errors.append(f"Регрессия vpn_guard._parse_geo_response: {exc}")

    # Регрессия: gemini_desktop_mcp._scan_outbox_files видит C:\Users\Public\Antigravity_Bridge\outbox при отсутствии G:\
    try:
        import gemini_desktop_mcp
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as _ob_tmp:
            pub_ob = Path(_ob_tmp) / "public_outbox"
            pub_ob.mkdir(parents=True, exist_ok=True)
            f_out = pub_ob / "result.md"
            f_out.write_text("ARGON_OUTBOX_OK", encoding="utf-8")
            with patch.object(gemini_desktop_mcp, "OUTBOX_DIR", os.path.join(_ob_tmp, "missing_gdrive")), \
                 patch.object(gemini_desktop_mcp, "PUBLIC_OUTBOX_DIR", str(pub_ob)):
                found_ob = gemini_desktop_mcp._scan_outbox_files(time.time() - 60)
                if not found_ob or "ARGON_OUTBOX_OK" not in found_ob[0]:
                    errors.append(f"gemini_desktop_mcp._scan_outbox_files не нашёл файл в PUBLIC_OUTBOX_DIR: {found_ob!r}")
    except Exception as exc:
        errors.append(f"Регрессия gemini_desktop_mcp._scan_outbox_files: {exc}")

    # Проверка безопасного ожидания долгих задач в hub_mcp (без обрыва по 180с таймауту IDE)
    try:
        import re as _re
        from unittest.mock import patch

        async def _run_chunked_wait_test():
            async def fake_slow_ask(*args, **kwargs):
                await asyncio.sleep(0.12)
                return "ГОТОВО_ИЗ_ФОНА"

            with patch.object(hub_mcp, "SENDER", "antigravity_main"), \
                 patch.object(hub_mcp, "MCP_WAIT_CHUNK_SECONDS", 0.04), \
                 patch.object(hub_mcp.hub, "ask", side_effect=fake_slow_ask):
                first = await hub_mcp.ask_agent("antigravity", "ping")
                if "task_id:" not in first:
                    return f"Ожидался task_id при долгой задаче, получено: {first!r}"
                m = _re.search(r"task_id:\s*([a-f0-9]+)", first)
                if not m:
                    return f"Не удалось распарсить task_id из: {first!r}"
                tid = m.group(1)
                final = await hub_mcp.wait_agent_task(tid, wait_seconds=5)
                if final != "ГОТОВО_ИЗ_ФОНА":
                    # Второй чанк (на случай медленного шедулера Windows)
                    final = await hub_mcp.wait_agent_task(tid, wait_seconds=5)
                if final != "ГОТОВО_ИЗ_ФОНА":
                    return f"wait_agent_task вернул неожиданный результат: {final!r}"
            return ""

        chunk_err = asyncio.run(_run_chunked_wait_test())
        if chunk_err:
            errors.append(chunk_err)
    except Exception as exc:
        errors.append(f"Ошибка проверки wait_agent_task в hub_mcp: {exc}")

    if not errors:
        print(f"[PASS] clients & MCP wrappers: claude.exe={claude_exe}, agent-desktop={desktop_bin}")
    return errors


async def _run_playwright_dom_tests() -> list[str]:
    errors = []
    from playwright.async_api import async_playwright
    import flow_bridge
    import gemini_bridge

    async def noop(_page):
        return None

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        try:
            # 1. GeminiDesktopBridge DOM + подтверждение действий + выбор режима (без захвата фокуса)
            activate_calls = 0

            async def track_activate(_page):
                nonlocal activate_calls
                activate_calls += 1

            br = gemini_bridge.GeminiDesktopBridge()
            br._activate_window = track_activate
            pg = await browser.new_page()
            await pg.set_content(
                """
                <button>Задача</button>
                <button>Блокноты</button>
                <button>Отмена</button>
                <button>Чат</button>
                <button aria-label="Выбор режима, сейчас используется Gemini Argon">
                  <span>Gemini Argon</span>
                </button>
                <div role="dialog">
                  <button><span class="google-symbols">check</span><span>Разрешить один раз</span></button>
                </div>
                <message-content>
                  <button>Начать выполнение</button>
                </message-content>
                <script>
                  window.clicked = [];
                  document.querySelectorAll('button').forEach(btn => {
                    btn.addEventListener('click', () => {
                      window.clicked.push(btn.innerText.replace(/\\s+/g, ' ').trim());
                    });
                  });
                </script>
                """
            )
            mb = await br._model_button(pg)
            if mb is None or "Argon" not in await mb.inner_text():
                errors.append(f"GeminiDesktopBridge._model_button не распознал кнопку Argon: {mb}")
            res = await br.auto_dismiss_dialogs(pg)
            clicked = await pg.evaluate("window.clicked")
            await pg.close()
            if res is not True:
                errors.append(f"GeminiDesktopBridge.auto_dismiss_dialogs вернул {res!r}, ожидалось True")
            if activate_calls != 0:
                errors.append(f"Gemini DOM: auto_dismiss_dialogs не должен вызывать _activate_window на первом проходе ({activate_calls})")
            if len(clicked) != 2:
                errors.append(f"Gemini DOM: ожидалось 2 клика, получено {clicked}")
            if not any("Разрешить один раз" in c for c in clicked):
                errors.append(f"Gemini DOM: не нажата кнопка 'Разрешить один раз': {clicked}")
            if not any("Начать выполнение" in c for c in clicked):
                errors.append(f"Gemini DOM: не нажата кнопка 'Начать выполнение': {clicked}")
            if any(bad in c for c in clicked for bad in ("Задача", "Блокноты", "Отмена", "Чат")):
                errors.append(f"Gemini DOM: ошибочный клик по кнопке интерфейса: {clicked}")

            # 1b. Shadow DOM + iframe + расширенные подтверждения в фоне
            br_shadow = gemini_bridge.GeminiDesktopBridge()
            shadow_activate_calls = 0

            async def track_shadow_activate(_page):
                nonlocal shadow_activate_calls
                shadow_activate_calls += 1

            br_shadow._activate_window = track_shadow_activate
            pg2 = await browser.new_page()
            await pg2.set_content(
                """
                <nav><button>Разрешить</button></nav>
                <input-area-v2><button>Flash</button><button>Остановить</button></input-area-v2>
                <div id="host"></div>
                <message-content>
                  <button id="inline-btn">Да, продолжить</button>
                  <button id="drive-btn">Разрешить доступ к Google Диску</button>
                </message-content>
                <iframe id="perm-frame" srcdoc="<div role='dialog'><button id='if-ok' onclick='parent.window.frameClicks.push(this.innerText)'>Подтвердить и продолжить</button><button onclick='parent.window.frameClicks.push(this.innerText)'>Отмена</button></div>"></iframe>
                <script>
                  window.shadowClicks = [];
                  window.frameClicks = [];
                  const host = document.getElementById('host');
                  const sr = host.attachShadow({mode: 'open'});
                  sr.innerHTML = `<div role="dialog"><button id="sr-btn">Продолжить выполнение</button></div>`;
                  sr.getElementById('sr-btn').addEventListener('click', e => {
                    window.shadowClicks.push(e.currentTarget.innerText.trim());
                  });
                  document.querySelectorAll('#inline-btn, #drive-btn, nav button, input-area-v2 button').forEach(btn => {
                    btn.addEventListener('click', () => {
                      window.shadowClicks.push(btn.innerText.trim());
                    });
                  });
                </script>
                """
            )
            res2 = await br_shadow.auto_dismiss_dialogs(pg2)
            shadow_clicks = await pg2.evaluate("window.shadowClicks")
            frame_clicks = await pg2.evaluate("window.frameClicks")

            # 1b-2. Резервный foreground-клик после >=2 попыток срабатывает в реальном цикле (не теряется на паузе _recent_clicks 1.5с) и работает в iframe
            br_fg = gemini_bridge.GeminiDesktopBridge()
            fg_activate_calls = 0

            async def track_fg_activate(_page):
                nonlocal fg_activate_calls
                fg_activate_calls += 1

            br_fg._activate_window = track_fg_activate
            await pg2.set_content(
                "<button><span>Fast</span></button>"
                "<iframe id='fg-frame' srcdoc=\"<div role='dialog'><button id='if-fg' onclick='if(event.isTrusted)parent.window.fgFrameClicks.push(this.innerText)'>Подтвердить и продолжить</button></div>\"></iframe>"
                "<script>window.fgFrameClicks = [];</script>"
            )
            mb_fast = await br_fg._model_button(pg2)
            if mb_fast is None or "Fast" not in await mb_fast.inner_text():
                errors.append(f"GeminiDesktopBridge._model_button не распознал английскую кнопку 'Fast': {mb_fast}")
            # Шаг 1 (t=0): фоновый JS-клик (игнорируется onclick с event.isTrusted)
            step1 = await br_fg.auto_dismiss_dialogs(pg2)
            # Шаг 2 (t=1.5с): кнопка ещё в _recent_clicks (<3с) — _stuck_dialog_sigs не должен сбрасываться
            step2 = await br_fg.auto_dismiss_dialogs(pg2)
            # Шаг 3 (t>3с): _recent_clicks истёк — счётчик достигает 2 и вызывает _activate_window + trusted click
            for k in list(br_fg._recent_clicks):
                br_fg._recent_clicks[k] -= 5.0
            await br_fg.auto_dismiss_dialogs(pg2)
            fg_frame_clicks = await pg2.evaluate("window.fgFrameClicks")
            # Шаг 4: после закрытия диалога и истечения _recent_clicks счётчик _stuck_dialog_sigs очищается
            await pg2.set_content("<button><span>Fast</span></button>")
            for k in list(br_fg._recent_clicks):
                br_fg._recent_clicks[k] -= 5.0
            await br_fg.auto_dismiss_dialogs(pg2)
            await pg2.close()
            if res2 is not True or shadow_activate_calls != 0:
                errors.append(f"Gemini Shadow/iframe DOM: res2={res2!r}, shadow_activate_calls={shadow_activate_calls}")
            if step1 is not True or step2 is not False:
                errors.append(f"Последовательный цикл auto_dismiss_dialogs вернул неожиданные флаги: step1={step1!r}, step2={step2!r}")
            if fg_activate_calls != 1:
                errors.append(f"Shadow/iframe DOM: ожидался 1 вызов _activate_window после паузы _recent_clicks, было {fg_activate_calls}")
            if br_fg._stuck_dialog_sigs:
                errors.append(f"_stuck_dialog_sigs не очистился после закрытия диалога: {br_fg._stuck_dialog_sigs!r}")
            if "Подтвердить и продолжить" not in fg_frame_clicks:
                errors.append(f"iframe DOM foreground fallback не нажал кнопку в iframe: {fg_frame_clicks}")
            for expected in ("Продолжить выполнение", "Да, продолжить", "Разрешить доступ к Google Диску"):
                if expected not in shadow_clicks:
                    errors.append(f"Shadow/inline DOM: не нажата кнопка {expected!r}: {shadow_clicks}")
            if "Подтвердить и продолжить" not in frame_clicks:
                errors.append(f"iframe DOM: не нажата кнопка 'Подтвердить и продолжить': {frame_clicks}")
            for forbidden in ("Разрешить", "Flash", "Остановить", "Отмена"):
                if forbidden in shadow_clicks or forbidden in frame_clicks:
                    errors.append(f"Shadow/iframe DOM: ошибочный клик по запрещённой кнопке {forbidden!r}")

            # 1c. Детектор сброса Argon -> Flash и баннеров перегрузки
            pg3 = await browser.new_page()
            await pg3.set_content(
                """
                <button data-test-id="bard-mode-menu-button" aria-label="Выбор режима, сейчас используется Flash">
                  <span>Flash</span>
                </button>
                """
            )
            reason_flash = await br._detect_argon_downgrade(pg3, saw_argon_chip=True, response_text="")
            if not reason_flash or "Flash" not in reason_flash:
                errors.append(f"_detect_argon_downgrade не поймал переключение чипа на Flash: {reason_flash!r}")

            await pg3.set_content(
                """
                <button data-test-id="bard-mode-menu-button" aria-label="Выбор режима, сейчас используется Argon">
                  <span>Argon</span>
                </button>
                <div role="alert">Серверы сейчас перегружены. Повторите попытку позже.</div>
                """
            )
            reason_banner = await br._detect_argon_downgrade(pg3, saw_argon_chip=True, response_text="")
            if not reason_banner or "Уведомление Gemini" not in reason_banner:
                errors.append(f"_detect_argon_downgrade не поймал баннер перегрузки: {reason_banner!r}")

            await pg3.set_content(
                """
                <button data-test-id="bard-mode-menu-button" aria-label="Выбор режима, сейчас используется Argon">
                  <span>Argon</span>
                </button>
                """
            )
            reason_ok = await br._detect_argon_downgrade(pg3, saw_argon_chip=True, response_text="Задача выполнена успешно.")
            await pg3.close()
            if reason_ok is not None:
                errors.append(f"_detect_argon_downgrade дал ложное срабатывание при Argon: {reason_ok!r}")

            # 1d. Переключатель режима «Задача» / «Task» (RU и EN интерфейс при --lang=en-US)
            pg4 = await browser.new_page()
            await pg4.set_content(
                """
                <gem-segmented-button>
                  <button aria-pressed="false" onclick="this.setAttribute('aria-pressed','true'); this.closest('gem-segmented-button').classList.add('gem-segmented-button-selected');">Task</button>
                </gem-segmented-button>
                """
            )
            task_en_ok = await br._ensure_task_mode(pg4, wait_timeout_ms=2000)
            await pg4.close()
            if not task_en_ok:
                errors.append("GeminiDesktopBridge._ensure_task_mode не переключил английскую кнопку 'Task'")

            # 2. GoogleFlowBridge DOM диалогов
            fbr = flow_bridge.GoogleFlowBridge()
            fpg = await browser.new_page()
            await fpg.set_content(
                """
                <div role="dialog">
                  <button disabled>Accept</button>
                  <button id="ok-btn">Accept</button>
                </div>
                <script>
                  window.flowClicked = 0;
                  document.getElementById('ok-btn').addEventListener('click', () => {
                    window.flowClicked += 1;
                  });
                </script>
                """
            )
            f_res = await fbr.auto_dismiss_dialogs(fpg)
            f_clicked = await fpg.evaluate("window.flowClicked")
            if f_res is not True or f_clicked != 1:
                errors.append(f"GoogleFlowBridge.auto_dismiss_dialogs: res={f_res}, clicks={f_clicked}")

            # 2b. Проверка детектора исчерпания кредитов Flow (пассивный Upgrade to Pro не блокирует бесплатный аккаунт)
            await fpg.set_content("<header><button>Upgrade to Pro</button></header><main>New project</main>")
            try:
                await fbr._check_flow_unavailable(fpg, "free@example.com")
            except flow_bridge.FlowAccountUnavailableError as exc:
                errors.append(f"_check_flow_unavailable ложно сработал на пассивной кнопке Upgrade to Pro: {exc}")

            await fpg.set_content("<div role='dialog'><p>Out of credits. Upgrade to Pro to continue.</p></div>")
            try:
                await fbr._check_flow_unavailable(fpg, "free@example.com")
                errors.append("_check_flow_unavailable не поймал диалог об исчерпании кредитов")
            except flow_bridge.FlowAccountUnavailableError:
                pass
            await fpg.close()
        finally:
            await browser.close()

    if not errors:
        print("[PASS] Playwright DOM (GeminiDesktopBridge + GoogleFlowBridge): все проверки пройдены")
    return errors


def check_dom_bridges() -> list[str]:
    return asyncio.run(_run_playwright_dom_tests())


def check_argon_failover_and_questions() -> list[str]:
    errors = []
    import gemini_bridge

    # 1. Детектор текстовых вопросов от Аргона в чате
    if not gemini_bridge._looks_like_clarifying_question(
        "Хотите, чтобы я продолжил выполнение и сохранил файлы в Antigravity_Bridge/outbox?",
        task_status="running",
    ):
        errors.append("_looks_like_clarifying_question не распознал уточняющий вопрос при running")
    if not gemini_bridge._looks_like_clarifying_question(
        "Нужно ваше подтверждение: выполнить перезапись файла?",
        task_status=None,
    ):
        errors.append("_looks_like_clarifying_question не распознал запрос подтверждения в обычном чате")
    if gemini_bridge._looks_like_clarifying_question(
        "Готово! Все файлы созданы. Чем ещё могу помочь?",
        task_status="done",
    ):
        errors.append("_looks_like_clarifying_question ложно сработал на завершающую вежливую фразу")
    if gemini_bridge._looks_like_clarifying_question(
        "Отчёт готов, детали ниже. Продолжить? " + ("а" * 950),
        task_status="done",
    ):
        errors.append("_looks_like_clarifying_question ложно сработал на длинный готовый ответ")

    # 2. Переключение аккаунтов при сбросе Argon -> Flash + запись cooldown во временный файл
    orig_cooldown = gemini_bridge.ARGON_COOLDOWN_PATH
    orig_async_pw = gemini_bridge.async_playwright
    orig_rules = gemini_bridge.RULES_PATH
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            gemini_bridge.ARGON_COOLDOWN_PATH = tmp / "argon_cooldown.json"
            rules_tmp = tmp / "rules.json"
            rules_tmp.write_text(
                json.dumps({"accounts": {"argon": 1, "argon_list": [{"index": 0}, {"index": 1}, {"index": 2}]}}),
                encoding="utf-8",
            )
            gemini_bridge.RULES_PATH = rules_tmp

            class _FakePWCtx:
                async def __aenter__(self):
                    class _FakeChromium:
                        async def connect_over_cdp(self, _url):
                            return object()
                    class _FakePW:
                        chromium = _FakeChromium()
                    return _FakePW()
                async def __aexit__(self, *args):
                    return False

            gemini_bridge.async_playwright = lambda: _FakePWCtx()

            br = gemini_bridge.GeminiDesktopBridge()
            br.get_gemini_page = lambda _browser: asyncio.sleep(0, result=object())
            attempts: list[tuple[int, bool]] = []

            async def fake_single(page, prompt, account_index, new_task_session, timeout_seconds):
                attempts.append((account_index, new_task_session))
                if account_index == 1:
                    raise gemini_bridge.ArgonDowngradedError("Модель переключилась на Flash")
                return f"ARGON_OK_ON_{account_index}"

            br._execute_single_account = fake_single
            out = asyncio.run(br.execute_task_unlocked("Тест", account_index=1, new_task_session=False, timeout_seconds=120))
            if out != "ARGON_OK_ON_0":
                errors.append(f"Failover Argon вернул неожиданный результат: {out!r}")
            if attempts != [(1, False), (0, True)]:
                errors.append(f"Failover Argon порядок попыток/new_chat неверный: {attempts!r}")
            cd = gemini_bridge._read_argon_cooldowns()
            if "1" not in cd or "0" in cd:
                errors.append(f"Failover Argon некорректно обновил cooldown: {cd!r}")

            # 3. Автозапуск Chrome-профиля Argon при закрытом порте 9222
            cdp_calls = 0
            ensure_calls = 0

            class _RetryPWCtx:
                async def __aenter__(self):
                    class _RetryChromium:
                        async def connect_over_cdp(self, _url):
                            nonlocal cdp_calls
                            cdp_calls += 1
                            if cdp_calls == 1:
                                raise ConnectionRefusedError("9222 closed")
                            return object()
                    class _RetryPW:
                        chromium = _RetryChromium()
                    return _RetryPW()
                async def __aexit__(self, *args):
                    return False

            gemini_bridge.async_playwright = lambda: _RetryPWCtx()
            br2 = gemini_bridge.GeminiDesktopBridge()
            br2.get_gemini_page = lambda _browser: asyncio.sleep(0, result=object())

            ensure_profiles = []

            async def fake_ensure(profile_dir=None):
                nonlocal ensure_calls
                ensure_calls += 1
                ensure_profiles.append(profile_dir)
                return True

            async def fake_ok(**kwargs):
                return "AUTO_LAUNCH_OK"

            br2._ensure_cdp_running = fake_ensure
            br2._execute_single_account = fake_ok
            out2 = asyncio.run(br2.execute_task_unlocked("Тест автозапуска", account_index=0, timeout_seconds=60))
            if out2 != "AUTO_LAUNCH_OK" or cdp_calls != 2 or ensure_calls != 1 or ensure_profiles != [None]:
                errors.append(
                    f"Автозапуск Chrome Argon в execute_task_unlocked сработал некорректно: out={out2!r}, cdp_calls={cdp_calls}, ensure_calls={ensure_calls}, profiles={ensure_profiles!r}"
                )

            # 3a. Холодный старт с profile_dir: _switch_chrome_profile не переподключается повторно на attempt_idx=0
            rules_prof = tmp / "rules_prof.json"
            rules_prof.write_text(
                json.dumps({"accounts": {"argon": 0, "argon_list": [{"index": 0, "profile_dir": "Default"}]}}),
                encoding="utf-8",
            )
            gemini_bridge.RULES_PATH = rules_prof
            cdp_calls = 0
            switch_calls = 0

            async def track_switch(*_a, **_k):
                nonlocal switch_calls
                switch_calls += 1
                raise AssertionError("_switch_chrome_profile не должен вызываться сразу после запуска first_prof_dir")

            br2._switch_chrome_profile = track_switch
            ensure_profiles.clear()
            out2p = asyncio.run(br2.execute_task_unlocked("Тест профиля при холодном старте", account_index=0, timeout_seconds=60))
            if out2p != "AUTO_LAUNCH_OK" or switch_calls != 0 or ensure_profiles != ["Default"]:
                errors.append(
                    f"Холодный старт Chrome Argon с profile_dir сработал неверно: out={out2p!r}, switch={switch_calls}, profiles={ensure_profiles!r}"
                )
            gemini_bridge.RULES_PATH = rules_tmp

            # 3b. При наличии одновременно Chrome Argon и отдельного Gemini.exe _find_gemini_hwnds выбирает Chrome Argon
            import ctypes as _ct
            from types import SimpleNamespace as _SNS_hw
            from unittest.mock import patch as _patch_hw
            fake_gem_proc = _SNS_hw(info={"pid": 1111, "name": "Gemini.exe", "cmdline": ["Gemini.exe"]})
            fake_chr_proc = _SNS_hw(info={"pid": 2222, "name": "chrome.exe", "cmdline": ["chrome.exe", "--user-data-dir=C:\\ArgonGeminiData"]})
            def _fake_enum(cb, _lparam):
                cb(101, 0)
                cb(202, 0)
            def _fake_get_pid(_hwnd, ptr):
                _ct.cast(ptr, _ct.POINTER(_ct.c_ulong))[0] = 1111 if _hwnd == 101 else 2222
                return 1
            def _fake_get_text(_hwnd, buf, _n):
                buf.value = "Gemini"
                return 6
            u32_mod = gemini_bridge.ctypes.windll.user32
            with _patch_hw("psutil.process_iter", return_value=[fake_gem_proc, fake_chr_proc]), \
                 _patch_hw.object(u32_mod, "OpenDesktopW", return_value=0), \
                 _patch_hw.object(u32_mod, "IsWindowVisible", return_value=1), \
                 _patch_hw.object(u32_mod, "IsIconic", return_value=0), \
                 _patch_hw.object(u32_mod, "GetWindowThreadProcessId", side_effect=_fake_get_pid), \
                 _patch_hw.object(u32_mod, "GetWindowTextW", side_effect=_fake_get_text), \
                 _patch_hw.object(u32_mod, "EnumWindows", side_effect=_fake_enum):
                hwnds = gemini_bridge._find_gemini_hwnds()
                if hwnds != [(202, False)]:
                    errors.append(f"_find_gemini_hwnds должен предпочитать Chrome Argon (202) вместо Gemini.exe (101): {hwnds!r}")

            # 4. Проверка hub.ensure_gemini_running (запуск Chrome с C:\ArgonGeminiData и портом 9222)
            import hub as hub_mod
            orig_port_open = hub_mod.gemini_port_open
            orig_find_chrome = hub_mod._find_chrome
            orig_kill_chrome = hub_mod._kill_argon_chrome_without_port
            import hidden_desktop as hd_mod
            orig_launch = hd_mod.launch_background
            orig_sleep = hub_mod.time.sleep
            orig_username = os.environ.get("USERNAME")
            popen_calls = []
            port_state = [False, True]
            try:
                os.environ["USERNAME"] = "Owner"
                hub_mod.gemini_port_open = lambda: port_state.pop(0) if len(port_state) > 1 else port_state[0]
                hub_mod._find_chrome = lambda: r"C:\Program Files\Google\Chrome\Application\chrome.exe"
                hub_mod._kill_argon_chrome_without_port = lambda: None
                hub_mod.time.sleep = lambda _s: None
                hd_mod.launch_background = lambda cmd: popen_calls.append(list(cmd))
                ok_launch = hub_mod.ensure_gemini_running(wait_seconds=5)
                if not ok_launch or not popen_calls:
                    errors.append(f"hub.ensure_gemini_running не запустил Chrome: ok={ok_launch}, calls={popen_calls!r}")
                else:
                    cmd_args = popen_calls[0]
                    if "--remote-debugging-port=9222" not in cmd_args or f"--user-data-dir={hub_mod.ARGON_CHROME_PROFILE}" not in cmd_args:
                        errors.append(f"В аргументах hub.ensure_gemini_running нет порта 9222 или профиля Argon: {cmd_args!r}")
            finally:
                if orig_username is None:
                    os.environ.pop("USERNAME", None)
                else:
                    os.environ["USERNAME"] = orig_username
                hub_mod.gemini_port_open = orig_port_open
                hub_mod._find_chrome = orig_find_chrome
                hub_mod._kill_argon_chrome_without_port = orig_kill_chrome
                hd_mod.launch_background = orig_launch
                hub_mod.time.sleep = orig_sleep

            # 4b. Проверка _active_argon_profile_dir -> "Default" без --profile-directory= и переключения профилей под Jio
            from types import SimpleNamespace as _SNS
            from unittest.mock import patch as _patch
            import urllib.request as _ureq
            import flow_bridge as _fb_mod
            fake_chrome_proc = _SNS(info={
                "pid": 99999,
                "name": "chrome.exe",
                "cmdline": [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"--user-data-dir=C:\ArgonGeminiData"],
            })
            with _patch("psutil.process_iter", return_value=[fake_chrome_proc]):
                if hub_mod._active_argon_profile_dir() != "Default":
                    errors.append(f"_active_argon_profile_dir должен возвращать 'Default' без --profile-directory=, получено: {hub_mod._active_argon_profile_dir()!r}")

            # Регрессия: дочерний процесс --type=crashpad-handler перед главным процессом не сбивает профиль на Default
            fake_crashpad = _SNS(info={
                "pid": 100,
                "name": "chrome.exe",
                "cmdline": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    "--type=crashpad-handler",
                    r'--user-data-dir="C:\ArgonGeminiData"',
                ],
            })
            fake_main_p4 = _SNS(info={
                "pid": 200,
                "name": "chrome.exe",
                "cmdline": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r'--user-data-dir="C:\ArgonGeminiData"',
                    "--profile-directory=Profile 4",
                ],
            })
            fake_flow_crashpad = _SNS(info={
                "pid": 101,
                "name": "chrome.exe",
                "cmdline": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    "--type=crashpad-handler",
                    r"--user-data-dir=C:\FlowStudioData",
                ],
            })
            fake_flow_main = _SNS(info={
                "pid": 201,
                "name": "chrome.exe",
                "cmdline": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"--user-data-dir=C:\FlowStudioData",
                    "--profile-directory=Profile 6",
                ],
            })
            with _patch("psutil.process_iter", return_value=[fake_crashpad, fake_main_p4, fake_flow_crashpad, fake_flow_main]):
                got_argon_p = hub_mod._active_argon_profile_dir()
                got_flow_p = _fb_mod._active_flow_profile_dir()
                if got_argon_p != "Profile 4":
                    errors.append(f"_active_argon_profile_dir спутал --type=crashpad-handler с главным процессом: {got_argon_p!r}")
                if got_flow_p != "Profile 6":
                    errors.append(f"_active_flow_profile_dir спутал --type=crashpad-handler с главным процессом: {got_flow_p!r}")

            launch_bodies = []

            class _FakeLaunchResp:
                def __init__(self, body_dict):
                    self._b = json.dumps(body_dict).encode("utf-8")
                def read(self):
                    return self._b
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            def _fake_urlopen(req, timeout=10):
                launch_bodies.append(json.loads(req.data.decode("utf-8")))
                return _FakeLaunchResp({"ok": True, "profile_dir": launch_bodies[-1].get("profile_dir")})

            prof_seq = iter(["Default", "Profile 4", "Profile 4"])
            with _patch.dict(os.environ, {"USERNAME": "Jio"}, clear=False), \
                 _patch.object(hub_mod.owner("gemini_port_open"), "gemini_port_open", return_value=True), \
                 _patch.object(hub_mod.owner("_active_argon_profile_dir"), "_active_argon_profile_dir", side_effect=lambda: next(prof_seq, "Profile 4")), \
                 _patch.object(hub_mod.time, "sleep", return_value=None), \
                 _patch.object(_ureq, "urlopen", side_effect=_fake_urlopen):
                ok_jio_switch = hub_mod.ensure_gemini_running(wait_seconds=3, profile_dir="Profile 4")
                if not ok_jio_switch or not launch_bodies or launch_bodies[0].get("profile_dir") != "Profile 4":
                    errors.append(f"ensure_gemini_running под Jio не передал profile_dir='Profile 4' в /api/launch: {launch_bodies!r}")

            # Регрессия: под Jio при недоступном cmdline (_active_argon_profile_dir -> None) подтверждённый ответ /api/launch не ждёт таймаут
            sleep_calls = 0
            def _count_sleep(_s):
                nonlocal sleep_calls
                sleep_calls += 1

            with _patch.dict(os.environ, {"USERNAME": "Jio"}, clear=False), \
                 _patch.object(hub_mod.owner("gemini_port_open"), "gemini_port_open", return_value=True), \
                 _patch.object(hub_mod.owner("_active_argon_profile_dir"), "_active_argon_profile_dir", return_value=None), \
                 _patch.object(hub_mod.time, "sleep", side_effect=_count_sleep), \
                 _patch.object(_ureq, "urlopen", side_effect=_fake_urlopen):
                ok_fast = hub_mod.ensure_gemini_running(wait_seconds=10, profile_dir="Profile 4")
                if not ok_fast or sleep_calls > 0:
                    errors.append(f"ensure_gemini_running под Jio застрял в ожидании при ответе /api/launch: ok={ok_fast}, sleeps={sleep_calls}")

            flow_bodies = []
            def _fake_flow_urlopen(req, timeout=10):
                flow_bodies.append(json.loads(req.data.decode("utf-8")))
                return _FakeLaunchResp({"ok": True, "profile_dir": flow_bodies[-1].get("profile_dir")})

            class _FakeSock:
                def settimeout(self, _t):
                    pass
                def connect_ex(self, _addr):
                    return 0
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            flow_seq = iter(["Default", "Profile 4", "Profile 4"])
            with _patch.dict(os.environ, {"USERNAME": "Jio"}, clear=False), \
                 _patch("socket.socket", return_value=_FakeSock()), \
                 _patch.object(_fb_mod, "_active_flow_profile_dir", side_effect=lambda: next(flow_seq, "Profile 4")), \
                 _patch.object(_fb_mod.time, "sleep", return_value=None), \
                 _patch.object(_ureq, "urlopen", side_effect=_fake_flow_urlopen):
                _fb_mod.GoogleFlowBridge().ensure_flow_studio_running(profile_dir="Profile 4", wait_seconds=3)
                if not flow_bodies or flow_bodies[0].get("agent") != "flow" or flow_bodies[0].get("profile_dir") != "Profile 4":
                    errors.append(f"ensure_flow_studio_running под Jio не делегировал переключение профиля в /api/launch: {flow_bodies!r}")

            flow_sleep_calls = 0
            def _count_flow_sleep(_s):
                nonlocal flow_sleep_calls
                flow_sleep_calls += 1

            with _patch.dict(os.environ, {"USERNAME": "Jio"}, clear=False), \
                 _patch("socket.socket", return_value=_FakeSock()), \
                 _patch.object(_fb_mod, "_active_flow_profile_dir", return_value=None), \
                 _patch.object(_fb_mod.time, "sleep", side_effect=_count_flow_sleep), \
                 _patch.object(_ureq, "urlopen", side_effect=_fake_flow_urlopen):
                _fb_mod.GoogleFlowBridge().ensure_flow_studio_running(profile_dir="Profile 4", wait_seconds=10)
                if flow_sleep_calls > 0:
                    errors.append(f"ensure_flow_studio_running под Jio застрял в ожидании при ответе /api/launch: sleeps={flow_sleep_calls}")
    finally:
        gemini_bridge.ARGON_COOLDOWN_PATH = orig_cooldown
        gemini_bridge.async_playwright = orig_async_pw
        gemini_bridge.RULES_PATH = orig_rules

    # 5. Очередь аккаунтов: сначала с активной подпиской, затем без подписки (бесплатные лимиты), disabled исключаются
    import flow_bridge
    import hub as hub_mod
    import hub_app as hub_app_mod
    orig_fb_rules = flow_bridge.RULES_PATH
    orig_fb_dir = flow_bridge.FLOW_DATA_DIR
    orig_gb_rules = gemini_bridge.RULES_PATH
    orig_gb_cd = gemini_bridge.ARGON_COOLDOWN_PATH
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            gemini_bridge.ARGON_COOLDOWN_PATH = tmp / "cd.json"
            rules_sub = tmp / "rules.json"
            rules_sub.write_text(
                json.dumps({
                    "accounts": {
                        "argon": 1,
                        "disabled_emails": ["user1@example.com"],
                        "no_subscription_emails": ["user2@example.com"],
                        "argon_list": [
                            {"index": 0, "email": "user3@example.com", "profile_dir": "Default", "has_subscription": True},
                            {"index": 1, "email": "user4@example.com", "profile_dir": "Profile 1", "has_subscription": False},
                            {"index": 4, "email": "user2@example.com", "profile_dir": "Profile 5"},
                            {"index": 6, "email": "user5@example.com", "profile_dir": "Profile 7", "has_subscription": True},
                            {"index": 8, "email": "user1@example.com", "profile_dir": "Profile 9", "has_subscription": False, "disabled": True},
                        ],
                        "flow": 0,
                        "flow_list": [
                            {"index": 0, "email": "user1@example.com", "profile_dir": "Profile 9", "has_subscription": False, "disabled": True},
                        ],
                    }
                }),
                encoding="utf-8",
            )
            gemini_bridge.RULES_PATH = rules_sub
            order = gemini_bridge._load_argon_account_order(1)
            if order != [0, 6, 1, 4]:
                errors.append(f"_load_argon_account_order должен ставить подписку первой, затем бесплатные (исключая disabled): {order!r}")

            rules_none = tmp / "rules_none.json"
            rules_none.write_text(
                json.dumps({"accounts": {"argon": 0, "argon_list": [{"index": 0, "has_subscription": False, "disabled": True}]}}),
                encoding="utf-8",
            )
            gemini_bridge.RULES_PATH = rules_none
            if gemini_bridge._load_argon_account_order(0) != []:
                errors.append("_load_argon_account_order должен возвращать [] если все аккаунты disabled")
            try:
                asyncio.run(gemini_bridge.GeminiDesktopBridge().execute_task_unlocked("ping", account_index=0))
                errors.append("execute_task_unlocked не остановился при отключении всех аккаунтов")
            except RuntimeError as exc:
                if "отключен" not in str(exc).lower():
                    errors.append(f"Неожиданная ошибка при отключении всех аккаунтов Argon: {exc}")

            flow_dir = tmp / "FlowStudioData"
            flow_dir.mkdir(parents=True, exist_ok=True)
            (flow_dir / "Local State").write_text(
                json.dumps({"profile": {"info_cache": {"Profile 9": {"user_name": "user1@example.com", "name": "RF"}}}}),
                encoding="utf-8",
            )
            flow_bridge.RULES_PATH = rules_sub
            flow_bridge.FLOW_DATA_DIR = str(flow_dir)
            plan_blocked = flow_bridge._resolve_flow_account_plan()
            if plan_blocked.get("ok") is not False:
                errors.append(f"_resolve_flow_account_plan должен блокировать, если все профили disabled: {plan_blocked!r}")
            try:
                asyncio.run(flow_bridge.GoogleFlowBridge().generate_video_unlocked("test"))
                errors.append("GoogleFlowBridge.generate_video_unlocked не остановился при отключении всех профилей")
            except RuntimeError as exc:
                if "отключ" not in str(exc).lower():
                    errors.append(f"Неожиданная ошибка Flow при отключении всех профилей: {exc}")

            # Проверка порядка Flow (подписка -> бесплатные лимиты -> остывшие) и игнорирования disabled
            rules_flow_multi = tmp / "rules_flow_multi.json"
            rules_flow_multi.write_text(
                json.dumps({
                    "accounts": {
                        "disabled_emails": ["user1@example.com"],
                        "no_subscription_emails": ["user6@example.com"],
                        "flow": 1,
                        "flow_list": [
                            {"index": 0, "email": "user3@example.com", "profile_dir": "Default", "has_subscription": True},
                            {"index": 1, "email": "user7@example.com", "profile_dir": "Profile 4", "has_subscription": True},
                            {"index": 2, "email": "user6@example.com", "profile_dir": "Profile 2", "has_subscription": False},
                            {"index": 3, "email": "user1@example.com", "profile_dir": "Profile 9", "has_subscription": False, "disabled": True},
                        ],
                    }
                }),
                encoding="utf-8",
            )
            flow_bridge.RULES_PATH = rules_flow_multi
            orig_flow_cd = flow_bridge.FLOW_COOLDOWN_PATH
            flow_bridge.FLOW_COOLDOWN_PATH = tmp / "flow_cd.json"
            try:
                plan_multi = flow_bridge._resolve_flow_account_plan()
                cand_dirs = [c.get("profile_dir") for c in (plan_multi.get("candidates") or [])]
                if not plan_multi.get("ok") or cand_dirs != ["Profile 4", "Default", "Profile 2"]:
                    errors.append(f"_resolve_flow_account_plan multi-order неверен: {plan_multi!r}")
                flow_bridge._mark_flow_cooldown("Profile 4", "test credits")
                plan_cd = flow_bridge._resolve_flow_account_plan()
                cand_cd = [c.get("profile_dir") for c in (plan_cd.get("candidates") or [])]
                if cand_cd != ["Default", "Profile 2", "Profile 4"]:
                    errors.append(f"_resolve_flow_account_plan cooldown порядок неверен: {cand_cd!r}")
            finally:
                flow_bridge.FLOW_COOLDOWN_PATH = orig_flow_cd

            # Проверка hub._active_account_index (подписка -> бесплатный fallback)
            acc_only_free = {
                "argon": 0,
                "argon_list": [
                    {"index": 0, "email": "rf@example.com", "disabled": True, "has_subscription": False},
                    {"index": 1, "email": "free@example.com", "has_subscription": False},
                ],
            }
            if hub_mod._active_account_index(acc_only_free, "argon_list", "argon") != 1:
                errors.append(f"_active_account_index должен выбирать бесплатный не-disabled аккаунт при отсутствии подписки: {hub_mod._active_account_index(acc_only_free, 'argon_list', 'argon')!r}")

            # Проверка переключения флага через hub_app.set_settings и сохранения флага + disabled при перескане Local State
            from unittest.mock import patch
            with patch.object(hub_mod.owner("RULES_PATH"), "RULES_PATH", str(rules_sub)), \
                 patch.object(hub_mod.owner("LOCK_DIR"), "LOCK_DIR", str(tmp / "locks")):
                hub_app_mod.set_settings({"toggle_subscription": {"agent": "argon", "index": 1, "has_subscription": True}})
                updated = json.loads(rules_sub.read_text(encoding="utf-8"))
                e1 = next(x for x in updated["accounts"]["argon_list"] if x["index"] == 1)
                if e1.get("has_subscription") is not True:
                    errors.append(f"set_settings toggle_subscription не включил подписку: {e1!r}")
                ls_argon = tmp / "ArgonGeminiData"
                ls_argon.mkdir(parents=True, exist_ok=True)
                (ls_argon / "Local State").write_text(
                    json.dumps({"profile": {"info_cache": {
                        "Default": {"user_name": "user3@example.com"},
                        "Profile 5": {"user_name": "user2@example.com"},
                        "Profile 9": {"user_name": "user1@example.com"},
                    }}}),
                    encoding="utf-8",
                )
                scanned = hub_mod._detect_chrome_profiles_in(
                    str(ls_argon),
                    existing_list=updated["accounts"]["argon_list"],
                    no_sub_emails=hub_mod._no_subscription_emails(updated["accounts"]),
                    disabled_emails=hub_mod._disabled_emails(updated["accounts"]),
                )
                p5 = next(x for x in scanned if x["email"] == "user2@example.com")
                p9 = next(x for x in scanned if x["email"] == "user1@example.com")
                if p5.get("has_subscription") is not False:
                    errors.append(f"_detect_chrome_profiles_in потерял флаг отсутствия подписки: {p5!r}")
                if p9.get("disabled") is not True:
                    errors.append(f"_detect_chrome_profiles_in потерял флаг disabled: {p9!r}")
    finally:
        flow_bridge.RULES_PATH = orig_fb_rules
        flow_bridge.FLOW_DATA_DIR = orig_fb_dir
        gemini_bridge.RULES_PATH = orig_gb_rules
        gemini_bridge.ARGON_COOLDOWN_PATH = orig_gb_cd

    if not errors:
        print("[PASS] Argon failover + clarifying question detector: все проверки пройдены")
    return errors


class _FakeCdp:
    def __init__(self, target_id):
        self._target_id = target_id

    async def send(self, method, params=None):
        if method == "Target.getTargetInfo":
            return {"targetInfo": {"targetId": self._target_id}}
        return {}

    async def detach(self):
        return None


class _FakeTabContext:
    def __init__(self):
        self.pages = []

    async def new_cdp_session(self, page):
        return _FakeCdp(page.target_id)


class _FakeTab:
    """Вкладка для тестов трекинга: url, sessionStorage, черновик в поле ввода, CDP target."""

    def __init__(self, ctx, url, target_id, storage=None, draft=False):
        self.context = ctx
        self.url = url
        self.target_id = target_id
        self.storage = dict(storage or {})
        self.draft = draft
        ctx.pages.append(self)

    async def evaluate(self, js, arg=None):
        if "setItem" in js:
            key, value = arg
            self.storage[key] = value
            return self.storage.get(key) == value
        if "getItem" in js:
            return self.storage.get(arg)
        if "textbox" in js:
            return self.draft
        return None


class _FakeAccountPage:
    """Страница для switch_account: goto может «не сработать» (Google оставил другой /u/<n>)."""

    def __init__(self, url, redirect=None, page_email=""):
        self.url = url
        self._redirect = redirect  # функция requested_url -> фактический url
        self._email = page_email
        self.gotos = []

        class _Ctx:
            async def cookies(self_inner):
                return []
        self.context = _Ctx()

    async def goto(self, url, **kw):
        self.gotos.append(url)
        self.url = self._redirect(url) if self._redirect else url

    async def evaluate(self, js, arg=None):
        if "ServiceLogin" in js:
            return False
        if "Google Account" in js:
            return self._email
        return None

    async def wait_for_selector(self, *a, **kw):
        return None


def check_bridge_tab_models_cooldown_recursion() -> list[str]:
    """Трекинг вкладки моста, модели Gemini 4 Web, argon_cooldown.json и защита hub от рекурсии (на моках)."""
    errors: list[str] = []
    import gemini_bridge as gb
    import hub as hub_mod
    from unittest.mock import patch, AsyncMock

    orig_sleep = asyncio.sleep

    async def _fast_sleep(*_a, **_k):
        await orig_sleep(0)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        rules_tmp = tmp / "rules.json"
        rules_tmp.write_text(json.dumps({"accounts": {"argon": 0, "argon_list": [
            {"index": 0, "email": "acc0@example.com"},
            {"index": 1, "email": "acc1@example.com"},
            {"index": 3, "email": "acc3@example.com"},
        ]}}), encoding="utf-8")
        with patch.object(gb, "ARGON_COOLDOWN_PATH", tmp / "argon_cooldown.json"), \
             patch.object(gb, "BRIDGE_TAB_STATE_PATH", tmp / "gemini_bridge_tab.json"), \
             patch.object(gb, "RULES_PATH", rules_tmp):

            # ---- 1. Разбор адресов Gemini: /app, /app/<id>, /u/<n>/app...
            url_cases = {
                "https://gemini.google.com/app": (0, False, None),
                "https://gemini.google.com/app/abc123": (0, False, "abc123"),
                "https://gemini.google.com/u/3/app": (3, True, None),
                "https://gemini.google.com/u/3/app/": (3, True, None),
                "https://gemini.google.com/u/3/app/xyz_9?hl=ru#f": (3, True, "xyz_9"),
            }
            for url, (idx, explicit, chat) in url_cases.items():
                got = gb._parse_gemini_app_url(url)
                if not got or (got["url_index"], got["explicit_index"], got["chat_id"]) != (idx, explicit, chat):
                    errors.append(f"_parse_gemini_app_url({url!r}) = {got!r}")
            for bad in ("https://accounts.google.com/ServiceLogin", "https://gemini.google.com/gem/abc",
                        "https://evil.example.com/u/1/app", "https://gemini.google.com.evil.com/app",
                        "https://www.google.com/sorry/index"):
                if gb._parse_gemini_app_url(bad) is not None:
                    errors.append(f"_parse_gemini_app_url принял чужой адрес {bad!r}")

            # ---- 2. Поиск вкладки по метке sessionStorage, без перехвата вкладок пользователя
            async def _tab_scenarios():
                key = gb.BRIDGE_TAB_MARKER_KEY
                # 2a. Метка находит вкладку моста после редиректа /app -> /u/2/app/<id>, вкладка пользователя первой
                ctx = _FakeTabContext()
                user_tab = _FakeTab(ctx, "https://gemini.google.com/u/0/app/user_chat", "T-user")
                bridge_tab = _FakeTab(ctx, "https://gemini.google.com/u/2/app/bridge_chat", "T-bridge",
                                      storage={key: "ixb-0001"})
                br = gb.GeminiDesktopBridge()
                got = await br.get_gemini_page(SimpleBrowser([ctx]))
                if got is not bridge_tab:
                    errors.append("get_gemini_page выбрал не помеченную вкладку моста (перехват вкладки пользователя)")
                bridge_tab.url = "https://gemini.google.com/app"
                if await br.get_gemini_page(SimpleBrowser([ctx])) is not bridge_tab:
                    errors.append("get_gemini_page потерял вкладку моста после перехода /u/2/app/<id> -> /app")
                if user_tab.storage:
                    errors.append("get_gemini_page пометил вкладку пользователя")

                # 2b. Без метки: открытый чат и вкладка с набранным текстом не перехватываются
                ctx2 = _FakeTabContext()
                chat_tab = _FakeTab(ctx2, "https://gemini.google.com/app/user_conv", "T-c")
                draft_tab = _FakeTab(ctx2, "https://gemini.google.com/u/1/app", "T-d", draft=True)
                br2 = gb.GeminiDesktopBridge()
                if await br2.get_gemini_page(SimpleBrowser([ctx2])) is not None:
                    errors.append("get_gemini_page перехватил вкладку пользователя (чат или черновик) без метки")
                if chat_tab.storage or draft_tab.storage:
                    errors.append("get_gemini_page пометил вкладку пользователя без метки")
                # 2c. Чистая стартовая вкладка /u/1/app подхватывается и помечается, CDP target кэшируется
                fresh = _FakeTab(ctx2, "https://gemini.google.com/u/1/app", "T-fresh")
                if await br2.get_gemini_page(SimpleBrowser([ctx2])) is not fresh:
                    errors.append("get_gemini_page не подхватил чистую стартовую вкладку Gemini")
                marker = fresh.storage.get(key) or ""
                if not marker.startswith(gb.BRIDGE_TAB_MARKER_PREFIX):
                    errors.append(f"Вкладка моста не помечена в sessionStorage: {fresh.storage!r}")
                state = gb._read_bridge_tab_state()
                if state.get("tab_id") != marker or state.get("target_id") != "T-fresh":
                    errors.append(f"Кэш вкладки моста (tab_id/target_id) не записан: {state!r}")

                # 2d. Дубликат вкладки копирует sessionStorage: решает кэшированный CDP target
                ctx3 = _FakeTabContext()
                dup_a = _FakeTab(ctx3, "https://gemini.google.com/app", "T-dupA", storage={key: marker})
                dup_b = _FakeTab(ctx3, "https://gemini.google.com/u/1/app/c1", "T-fresh", storage={key: marker})
                br3 = gb.GeminiDesktopBridge()
                if await br3.get_gemini_page(SimpleBrowser([ctx3])) is not dup_b:
                    errors.append("При дубликате вкладки get_gemini_page не выбрал вкладку по CDP target из кэша")
                _ = dup_a

            asyncio.run(_tab_scenarios())

            # ---- 3. Фоновый профиль Chrome без окон: автоматизация не запускается
            with patch.object(gb, "_enum_bridge_windows", return_value=(True, [], [])):
                if gb._argon_profile_window_state() != "hidden":
                    errors.append("_argon_profile_window_state не распознал профиль без окон")
            with patch.object(gb, "_enum_bridge_windows", return_value=(False, [], [])):
                if gb._argon_profile_window_state() != "unknown":
                    errors.append("_argon_profile_window_state: без видимых процессов должно быть 'unknown'")
            with patch.object(gb, "_enum_bridge_windows", return_value=(True, [(5, True)], [])):
                if gb._argon_profile_window_state() != "visible":
                    errors.append("_argon_profile_window_state: свёрнутое окно должно считаться видимым")
            br_hidden = gb.GeminiDesktopBridge()
            switch_mock = AsyncMock()
            br_hidden.switch_account = switch_mock
            with patch.object(gb, "_restore_if_minimized_sync", return_value=False), \
                 patch.object(gb, "_argon_profile_window_state", return_value="hidden"):
                try:
                    asyncio.run(br_hidden._execute_single_account(object(), "ping", 0, True, 60))
                    errors.append("_execute_single_account запустился в фоновом профиле Chrome без окон")
                except gb.GeminiBridgeWindowError:
                    pass
                except Exception as exc:
                    errors.append(f"Фоновый профиль: неожиданная ошибка {type(exc).__name__}: {exc}")
            if switch_mock.await_count:
                errors.append("В фоновом профиле без окон мост успел переключать аккаунт")

            # ---- 4. Модели Gemini 4 Web: бейджи тарифа не модель, Extra High, совместимость argon/neon
            label_cases = {
                "4 Neon Google AI Ultra": ("neon", None),
                "Flash Google AI Pro": ("flash", None),
                "Google AI Pro": (None, None),
                "Google AI Ultra": (None, None),
                "Pro": (None, None),
                "Ultra": (None, None),
                "Gemini 2.5 Pro": ("pro", None),
                "Carbon · Extra High": ("carbon", "xhigh"),
                "Hydrogen": ("hydrogen", None),
                "Neon High": ("neon", "high"),
                "Выбор режима, сейчас используется Gemini Argon": ("argon", None),
            }
            for label, (model, effort) in label_cases.items():
                got = gb._parse_model_label(label)
                if (got["model"], got["effort"]) != (model, effort):
                    errors.append(f"_parse_model_label({label!r}) = {got['model']!r}/{got['effort']!r}, ждали {model!r}/{effort!r}")
            for name in ("argon", "neon", None, ["argon"]):
                pref = gb._normalize_model_preference(name)
                if name in ("argon", "neon", None) and pref != ("neon", "carbon", "argon"):
                    errors.append(f"_normalize_model_preference({name!r}) сломал совместимость: {pref!r}")
            if gb._normalize_model_preference("gemini-4-hydrogen-xhigh") != ("hydrogen",):
                errors.append("_normalize_model_preference не понял gemini-4-hydrogen-xhigh")
            if gb._model_label_downgrade_reason("Google AI Pro", None, True) is not None:
                errors.append("Бейдж тарифа «Google AI Pro» на кнопке принят за смену модели")
            if not gb._model_label_downgrade_reason("Hydrogen", None, True):
                errors.append("Сброс на Hydrogen не распознан по кнопке модели")
            if gb._model_label_downgrade_reason("Carbon Extra High", None, True) is not None:
                errors.append("Carbon ложно распознан как сброс модели")

            opts = [
                {"i": 0, "text": "Hydrogen Fast answers", "aria": "", "disabled": False},
                {"i": 1, "text": "Neon Deeper analysis Upgrade to Google AI Ultra", "aria": "", "disabled": False},
                {"i": 2, "text": "Google AI Pro", "aria": "", "disabled": False},
                {"i": 3, "text": "Carbon", "aria": "", "disabled": False},
            ]
            choice, unavailable = gb._choose_model_option(opts, None)
            if not choice or choice["i"] != 3 or unavailable != ["neon"]:
                errors.append(f"_choose_model_option: ждали Carbon и недоступный Neon, получено {choice!r}, {unavailable!r}")
            choice2, _ = gb._choose_model_option(
                [{"i": 0, "text": "Pro", "aria": ""}, {"i": 1, "text": "Ultra", "aria": ""},
                 {"i": 2, "text": "Hydrogen", "aria": ""}], None)
            if choice2 is not None:
                errors.append(f"_choose_model_option выбрал бейдж тарифа или слабую модель: {choice2!r}")
            eff = gb._choose_effort_option([{"i": 0, "text": "Neon High"}, {"i": 1, "text": "Extra High"}], "xhigh")
            if not eff or eff["i"] != 1:
                errors.append(f"_choose_effort_option не нашёл Extra High: {eff!r}")

            # ensure_argon: перечитывание после клика, недоступность модели, без слепой отправки
            class _KB:
                async def press(self, _k):
                    return None

            class _PickerPage:
                keyboard = _KB()

            def _make_picker_bridge(active_seq, options):
                br = gb.GeminiDesktopBridge()
                seq = list(active_seq)
                clicked = []

                async def model_button(_page):
                    class _Btn:
                        async def click(self_inner):
                            return None
                    return _Btn()

                async def read_active(_page):
                    m = seq.pop(0) if len(seq) > 1 else seq[0]
                    return {"model": m, "effort": None, "label": m or "Google AI Pro"}

                async def read_options(_page):
                    return list(options)

                async def click_option(_page, opt):
                    clicked.append(opt["i"])
                    return True

                br._model_button = model_button
                br._read_active_model = read_active
                br._read_picker_options = read_options
                br._click_picker_option = click_option
                br._ensure_effort = AsyncMock(return_value=True)
                br._task_mode_active = AsyncMock(return_value=False)
                return br, clicked

            with patch.object(gb.asyncio, "sleep", _fast_sleep):
                br_ok, clicked_ok = _make_picker_bridge([None, "carbon"], opts)
                try:
                    if asyncio.run(br_ok.ensure_argon(_PickerPage())) is not True or br_ok._confirmed_model != "carbon":
                        errors.append("ensure_argon не подтвердил Carbon после перечитывания кнопки")
                    if clicked_ok != [3]:
                        errors.append(f"ensure_argon кликнул не тот пункт пикера: {clicked_ok!r}")
                except Exception as exc:
                    errors.append(f"ensure_argon (Carbon) упал: {exc}")
                br_stuck, _ = _make_picker_bridge(["hydrogen"], opts)
                try:
                    asyncio.run(br_stuck.ensure_argon(_PickerPage(), attempts=2))
                    errors.append("ensure_argon вернул успех, хотя после клика модель осталась Hydrogen")
                except gb.ArgonModelUnavailableError:
                    errors.append("ensure_argon: неудержанный клик ошибочно назван недоступностью модели")
                except gb.ArgonDowngradedError:
                    pass
                no_strong = [{"i": 0, "text": "Hydrogen", "aria": ""},
                             {"i": 1, "text": "Neon", "aria": "", "disabled": True},
                             {"i": 2, "text": "Google AI Ultra", "aria": ""}]
                br_na, clicked_na = _make_picker_bridge(["hydrogen"], no_strong)
                try:
                    asyncio.run(br_na.ensure_argon(_PickerPage()))
                    errors.append("ensure_argon не остановился, когда сильной модели на аккаунте нет")
                except gb.ArgonModelUnavailableError:
                    pass
                if clicked_na:
                    errors.append(f"ensure_argon выбрал слабую модель вслепую: {clicked_na!r}")

            # Недоступная модель -> cooldown 60 мин и следующий аккаунт по _load_argon_account_order
            class _PWCtx:
                async def __aenter__(self):
                    class _Ch:
                        async def connect_over_cdp(self, _u):
                            return object()
                    class _P:
                        chromium = _Ch()
                    return _P()

                async def __aexit__(self, *a):
                    return False

            tried = []

            async def _single(page, prompt, account_index, new_task_session, timeout_seconds):
                tried.append(account_index)
                if account_index == 0:
                    raise gb.ArgonModelUnavailableError("нет Neon/Carbon/Argon")
                return "OK"

            br_fo = gb.GeminiDesktopBridge()
            br_fo.get_gemini_page = lambda _b: asyncio.sleep(0, result=object())
            br_fo._execute_single_account = _single
            with patch.object(gb, "async_playwright", lambda: _PWCtx()):
                out = asyncio.run(br_fo.execute_task_unlocked("ping", account_index=0, timeout_seconds=120, model="neon"))
            cds = gb._read_argon_cooldowns()
            if out != "OK" or tried != [0, 1]:
                errors.append(f"Недоступная модель: ожидался переход 0 -> 1, получено {tried!r}, {out!r}")
            elif "0" not in cds or float(cds["0"]["until"]) - time.time() < 30 * 60:
                errors.append(f"Недоступная модель: аккаунт 0 не остыл на 60 мин: {cds!r}")
            if br_fo._model_preference != ("neon", "carbon", "argon"):
                errors.append(f"model='neon' (имя агента) должен давать прежнюю очередь: {br_fo._model_preference!r}")

            # _DOWNGRADE_BANNER_RE: даунгрейд и лимиты ловятся, обычный текст — нет
            for t in ("Модель переключилась на Flash", "Сейчас используется Gemini 2.5 Flash", "Switched to Hydrogen",
                      "Серверы сейчас перегружены", "Вы достигли дневного лимита", "Лимит запросов исчерпан",
                      "You've reached your daily limit", "We're experiencing high traffic",
                      "Gemini is temporarily unavailable", "A different model was used for this response"):
                if not gb._DOWNGRADE_BANNER_RE.search(t):
                    errors.append(f"_DOWNGRADE_BANNER_RE пропустил даунгрейд/лимит: {t!r}")
            for t in ("Задача выполнена: используется формула v = s/t, расчёт быстрый",
                      "Сейчас используется Gemini 4 Neon | Ответ готов быстро",
                      "Products in high demand are listed below", "Для записи используется флешка",
                      "Переключите на вкладку Flash-карта", "Готово! Сохранил файл flash_notes.md",
                      "Скорость достигает предельного значения"):
                if gb._DOWNGRADE_BANNER_RE.search(t):
                    errors.append(f"_DOWNGRADE_BANNER_RE ложно сработал: {t!r}")

            # ---- 5. argon_cooldown.json: контекст вкладки и cooldown других аккаунтов
            gb.ARGON_COOLDOWN_PATH.unlink(missing_ok=True)
            gb._mark_argon_cooldown(1, "flash")
            gb._mark_argon_cooldown(2, "limit")
            raw = json.loads(gb.ARGON_COOLDOWN_PATH.read_text(encoding="utf-8"))
            raw["7"] = {"until": time.time() - 5, "reason": "old"}
            gb.ARGON_COOLDOWN_PATH.write_text(json.dumps(raw), encoding="utf-8")
            ch1, _ = gb._record_argon_tab_context({"account_index": 0, "profile_dir": None, "url_index": 0})
            gb._update_argon_tab_context(model="neon", effort="xhigh")
            ch2, _ = gb._record_argon_tab_context({"account_index": 0, "profile_dir": None, "url_index": 0})
            ctx_same = gb._read_argon_tab_context() or {}
            ch3, prev3 = gb._record_argon_tab_context({"account_index": 3, "profile_dir": None, "url_index": 3})
            ctx_new = gb._read_argon_tab_context() or {}
            cds = gb._read_argon_cooldowns()
            if not ch1 or ch2 or not ch3:
                errors.append(f"_record_argon_tab_context: смена контекста распознана неверно ({ch1}, {ch2}, {ch3})")
            if ctx_same.get("model") != "neon":
                errors.append("Повторное подтверждение того же аккаунта стёрло подтверждённую модель")
            if ctx_new.get("account_index") != 3 or "model" in ctx_new or (prev3 or {}).get("model") != "neon":
                errors.append(f"При смене аккаунта не сброшено состояние прежнего контекста: {ctx_new!r}")
            if set(cds) != {"1", "2"}:
                errors.append(f"Смена контекста затёрла/не почистила cooldown аккаунтов: {sorted(cds)!r}")
            if "_context" in cds:
                errors.append("_read_argon_cooldowns вернул служебный _context как аккаунт")
            gb._clear_argon_cooldown(1)
            after = gb._read_argon_state()
            if "1" in after or "2" not in after or gb.ARGON_CONTEXT_KEY not in after:
                errors.append(f"_clear_argon_cooldown затронул чужие записи: {sorted(after)!r}")
            if sorted(gb._load_argon_account_order(None)) != [0, 1, 3]:
                errors.append(f"_context в файле сломал очередь аккаунтов: {gb._load_argon_account_order(None)!r}")

            # Смена аккаунта подтверждается фактическим URL и почтой на странице, а не вызовом page.goto
            async def _switch_scenarios():
                with patch.object(gb.asyncio, "sleep", _fast_sleep):
                    # Google оставил /u/0 вместо /u/3 — аккаунт не подтверждён
                    gb._record_argon_tab_context({"account_index": 0, "profile_dir": None, "url_index": 0})
                    br = gb.GeminiDesktopBridge()
                    pg = _FakeAccountPage("https://gemini.google.com/u/0/app",
                                          redirect=lambda u: "https://gemini.google.com/u/0/app")
                    try:
                        await br.switch_account(pg, 3)
                        errors.append("switch_account поверил вызову page.goto без фактического перехода на /u/3")
                    except gb.ArgonAccountUnavailableError:
                        pass
                    if not pg.gotos:
                        errors.append("switch_account не пытался перейти на /u/3/app")
                    if (gb._read_argon_tab_context() or {}).get("account_index") != 0:
                        errors.append("Неподтверждённый аккаунт /u/3 записан в контекст вкладки")
                    # Переход удался, но на странице другая почта
                    pg2 = _FakeAccountPage("https://gemini.google.com/u/0/app",
                                           page_email="Google Account: Someone (other@example.com)")
                    try:
                        await br.switch_account(pg2, 3)
                        errors.append("switch_account не заметил чужую почту на странице")
                    except gb.ArgonAccountUnavailableError:
                        pass
                    # Подтверждённая смена 0 -> 1: состояние прежнего контекста сброшено
                    gb._record_argon_tab_context({"account_index": 0, "profile_dir": None, "url_index": 0})
                    gb._update_argon_tab_context(model="neon")
                    br._tab_ctx = {"account_index": 0, "profile_dir": None}
                    br._recent_clicks["Разрешить"] = time.time()
                    br._confirmed_model = "neon"
                    pg3 = _FakeAccountPage("https://gemini.google.com/u/0/app/old_chat",
                                           page_email="Google Account: X (acc1@example.com)")
                    ctx = await br.switch_account(pg3, 1)
                    if (ctx or {}).get("account_index") != 1 or pg3.url != "https://gemini.google.com/u/1/app":
                        errors.append(f"switch_account не подтвердил /u/1: {ctx!r}, {pg3.url!r}")
                    if br._recent_clicks or br._confirmed_model is not None:
                        errors.append("После подтверждённой смены аккаунта осталось состояние прежней вкладки")
                    file_ctx = gb._read_argon_tab_context() or {}
                    if file_ctx.get("account_index") != 1 or "model" in file_ctx:
                        errors.append(f"_context в argon_cooldown.json не сброшен при смене аккаунта: {file_ctx!r}")
                    if "2" not in gb._read_argon_cooldowns():
                        errors.append("Смена аккаунта затёрла активный cooldown другого аккаунта")

            asyncio.run(_switch_scenarios())

    # ---- 6. hub: защита от рекурсии через чужие AGENTS.md
    project_cwd = str(cfg.PROJECT_REPO)
    env_ext = hub_mod._child_env("deepseek", 2, project_cwd)
    if env_ext.get("HUB_NO_DELEGATE") != "1":
        errors.append("_child_env: deepseek с cwd чужого проекта не получил HUB_NO_DELEGATE=1")
    if "deepseek" not in hub_mod._env_chain(env_ext):
        errors.append(f"_child_env не добавил агента в HUB_CHAIN: {env_ext.get('HUB_CHAIN')!r}")
    for own_cwd in (None, os.path.join(hub_mod.WORK_DIR, "deepseek")):
        if hub_mod._child_env("deepseek", 2, own_cwd).get("HUB_NO_DELEGATE"):
            errors.append(f"_child_env запретил пересылку в собственной папке моста: {own_cwd!r}")
    if hub_mod._child_env("hermes", 1, None).get("HUB_SENDER") != "hermes":
        errors.append("_child_env потерял HUB_SENDER")
    if not hub_mod._delegation_block_reason("deepseek", "hermes", env={"HUB_NO_DELEGATE": "1"}):
        errors.append("_delegation_block_reason пропустил HUB_NO_DELEGATE")
    if not hub_mod._delegation_block_reason("hermes", "deepseek", env={"HUB_CHAIN": "claude>deepseek>hermes"}):
        errors.append("_delegation_block_reason пропустил цикл deepseek -> hermes -> deepseek")
    if hub_mod._delegation_block_reason("deepseek", "hermes", env={"HUB_CHAIN": "claude>deepseek"}):
        errors.append("_delegation_block_reason запретил обычную пересылку deepseek -> hermes")

    with tempfile.TemporaryDirectory() as htmp:
        dirs = {
            "LOG_DIR": os.path.join(htmp, "log"),
            "MSG_DIR": os.path.join(htmp, "messages"),
            "ACTIVE_DIR": os.path.join(htmp, "active"),
            "LOCK_DIR": os.path.join(htmp, "locks"),
            "COOLDOWN_PATH": os.path.join(htmp, "cooldown.json"),
        }
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("HUB_")}
        with patch.multiple(hub_mod.owner("LOG_DIR"), **dirs), patch.dict(os.environ, clean_env, clear=True):
            seen = {}

            def fake_deepseek(prompt, depth, timeout, cwd, session, model_cfg=None):
                seen["prompt"] = prompt
                seen["depth"] = depth
                seen["env"] = hub_mod._child_env("deepseek", depth, cwd)
                seen["active_no_delegate"] = hub_mod._active_no_delegate("deepseek")
                # «Чужой AGENTS.md велел переслать задачу дальше»: вызов из-под задачи отклоняется
                try:
                    hub_mod.ask_sync("hermes", "перешли", sender="deepseek")
                    seen["nested"] = "allowed"
                except hub_mod.HubError:
                    seen["nested"] = "blocked"
                return "DS_OK"

            hermes_mock = patch.object(hub_mod.owner("_ask_hermes"), "_ask_hermes", return_value="HERMES_OK")
            with patch.object(hub_mod.owner("_ask_deepseek"), "_ask_deepseek", side_effect=fake_deepseek), hermes_mock as hm:
                out = asyncio.run(hub_mod.ask("deepseek", "Посчитай 2+2", sender="claude", cwd=project_cwd))
                if out != "DS_OK":
                    errors.append(f"hub.ask(deepseek, cwd проекта) вернул {out!r}")
                if "чужой проект" not in seen.get("prompt", ""):
                    errors.append("Шапка задачи для чужого cwd не предупреждает про AGENTS.md проекта")
                if seen.get("env", {}).get("HUB_NO_DELEGATE") != "1" or not seen.get("active_no_delegate"):
                    errors.append(f"Во время задачи в чужом cwd пересылка не запрещена: {seen.get('active_no_delegate')!r}")
                if seen.get("nested") != "blocked" or hm.called:
                    errors.append(f"Рекурсивный ask_agent из задачи в чужом проекте не заблокирован: {seen.get('nested')!r}")
                if hub_mod._active_no_delegate("deepseek"):
                    errors.append("Запрет пересылки остался после завершения задачи")
                if hub_mod._HUB_CHAIN_CTX.get() is not None:
                    errors.append("Цепочка HUB_CHAIN протекла за пределы hub.ask")
                # в собственной папке моста пересылка по-прежнему разрешена
                seen.clear()
                asyncio.run(hub_mod.ask("deepseek", "Посчитай", sender="claude"))
                if seen.get("nested") != "allowed":
                    errors.append(f"Пересылка из собственной папки моста сломалась: {seen.get('nested')!r}")

            # Процесс запущен мостом (HUB_DEPTH=3): явный depth=1 из MCP Claude цепочку не обнуляет
            with patch.dict(os.environ, {"HUB_DEPTH": "3", "HUB_CHAIN": "owner>claude"}), \
                 patch.object(hub_mod.owner("_ask_deepseek"), "_ask_deepseek", return_value="DS_OK"):
                try:
                    asyncio.run(hub_mod.ask("deepseek", "ping", sender="claude", depth=1))
                    errors.append("hub.ask(depth=1) из процесса с HUB_DEPTH=3 обошёл max_depth")
                except hub_mod.HubError:
                    pass
            with patch.dict(os.environ, {"HUB_CHAIN": "owner>claude"}), \
                 patch.object(hub_mod.owner("_ask_claude"), "_ask_claude", return_value="CL"):
                try:
                    asyncio.run(hub_mod.ask("claude", "ping", sender="owner", depth=1))
                    errors.append("hub.ask вернул задачу Claude, который уже в цепочке (рекурсия)")
                except hub_mod.HubError:
                    pass

        # Дочерний Claude Code получает HUB_DEPTH/HUB_CHAIN (его MCP не обнулит цепочку), авторизация не трогается
        import claude_client
        with patch.object(claude_client, "ask_claude", return_value="CL_OK") as cl_mock:
            hub_mod._ask_claude("ping", 2, 30, project_cwd, None, ultracode=True)
            kw = cl_mock.call_args.kwargs
            extra = kw.get("extra_env") or {}
            if extra.get("HUB_DEPTH") != "2" or "claude" not in extra.get("HUB_CHAIN", "") or kw.get("ultracode") is not True:
                errors.append(f"_ask_claude не передал глубину/цепочку дочернему Claude: {kw!r}")
            if any(not k.startswith("HUB_") for k in extra):
                errors.append(f"_ask_claude передал лишние переменные окружения: {sorted(extra)!r}")

        # Под Jio делегирование Hermes через /api/hermes сохраняет HUB_CHAIN (antigravity -> hermes -> antigravity блокируется)
        import io
        import pc_bridge_service
        import urllib.request as _ureq_h
        hermes_reqs = []
        hermes_runs = []

        class _FakeHermesHttpResp:
            def __init__(self, body_dict):
                self._b = json.dumps(body_dict).encode("utf-8")
            def read(self):
                return self._b
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def _fake_hermes_run(cmd, *, env, cwd, timeout, stdin_text=None):
            hermes_runs.append(dict(env))
            return types.SimpleNamespace(returncode=0, stdout="HERMES_BRIDGE_OK", stderr="")

        def _fake_hermes_urlopen(req, timeout=30):
            payload = json.loads(req.data.decode("utf-8"))
            hermes_reqs.append(payload)
            h = pc_bridge_service.BridgeRequestHandler.__new__(pc_bridge_service.BridgeRequestHandler)
            h.path = "/api/hermes"
            raw = req.data
            h.headers = {"Content-Length": str(len(raw))}
            h.rfile = io.BytesIO(raw)
            h.wfile = io.BytesIO()
            h._send_json = lambda _code, data: h.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            clean_srv_env = {k: v for k, v in os.environ.items() if not k.startswith("HUB_")}
            with patch.dict(os.environ, clean_srv_env, clear=True), \
                 patch.object(hub_mod.owner("_run"), "_run", side_effect=_fake_hermes_run):
                tok = hub_mod._HUB_CHAIN_CTX.set(None)
                try:
                    h.do_POST()
                finally:
                    hub_mod._HUB_CHAIN_CTX.reset(tok)
            return _FakeHermesHttpResp(json.loads(h.wfile.getvalue().decode("utf-8")))

        with patch.multiple(hub_mod.owner("LOG_DIR"), **dirs), \
             patch.dict(os.environ, {**clean_env, "USERNAME": "Jio"}, clear=True), \
             patch.object(_ureq_h, "urlopen", side_effect=_fake_hermes_urlopen):
            res_h = asyncio.run(hub_mod.ask("hermes", "ping", sender="antigravity"))
            if res_h != "HERMES_BRIDGE_OK":
                errors.append(f"Регрессия /api/hermes hub_chain вернула {res_h!r}")
            elif not hermes_reqs or "antigravity" not in (hermes_reqs[0].get("hub_chain") or ""):
                errors.append(f"_ask_hermes под Jio не передал hub_chain в /api/hermes: {hermes_reqs!r}")
            elif not hermes_runs or hub_mod._env_chain(hermes_runs[0]) != ["antigravity", "hermes"]:
                errors.append(f"/api/hermes потерял цепочку HUB_CHAIN для hermes: {hermes_runs[0].get('HUB_CHAIN') if hermes_runs else None!r}")
            elif not hub_mod._delegation_block_reason("hermes", "antigravity", env=hermes_runs[0]):
                errors.append("Цепочка antigravity -> hermes -> antigravity не заблокирована после /api/hermes")

    if not errors:
        print("[PASS] Вкладка моста, модели Gemini 4 Web, argon_cooldown.json и защита hub от рекурсии: все проверки пройдены")
    return errors


class SimpleBrowser:
    def __init__(self, contexts):
        self.contexts = contexts


def _inspect_shortcut(lnk_path: Path) -> tuple[str, str]:
    ps = (
        f'$sh = New-Object -ComObject WScript.Shell; '
        f'$l = $sh.CreateShortcut("{lnk_path}"); '
        f'Write-Output ($l.TargetPath + "`n" + $l.Arguments)'
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    lines = res.stdout.splitlines()
    target = lines[0].strip() if len(lines) >= 1 else ""
    args = lines[1].strip() if len(lines) >= 2 else ""
    return target, args


def check_gemini_shortcut_and_processes() -> tuple[list[str], list[str]]:
    errors = []
    warnings = []
    lnk = Path(os.path.expandvars(r"%USERPROFILE%\Desktop\Gemini Мост (Chrome).lnk"))

    if not lnk.is_file():
        warnings.append(f"Ярлык {lnk} не найден")
    else:
        target, args = _inspect_shortcut(lnk)
        if not target or not os.path.isfile(target):
            errors.append(f"Ярлык Gemini Мост (Chrome).lnk указывает на несуществующий TargetPath: {target!r}")
        missing_flags = [
            f
            for f in ("--remote-debugging-port=9222", r"--user-data-dir=C:\ArgonGeminiData") + ANTI_THROTTLE_FLAGS
            if f not in args
        ]
        if missing_flags:
            errors.append(f"В ярлыке Gemini Мост (Chrome).lnk отсутствуют флаги: {', '.join(missing_flags)}")

    # Проверка запущенных процессов Chrome-профиля Argon (если открыт прямо сейчас)
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            cmdline = " ".join(proc.info.get("cmdline") or [])
            if name == "chrome.exe" and "argongeminidata" in cmdline.lower() and "--type=" not in cmdline:
                missing_live = [f for f in ("--remote-debugging-port=9222",) + ANTI_THROTTLE_FLAGS if f not in cmdline]
                if missing_live:
                    warnings.append(
                        f"Живой Chrome Argon (PID={proc.info['pid']}) запущен без флагов: {', '.join(missing_live)}"
                    )
    except Exception as exc:
        warnings.append(f"Не удалось проверить cmdline процессов Chrome Argon: {exc}")

    if not errors:
        print("[PASS] Gemini Мост (Chrome).lnk и анти-троттлинг флаги: проверены")
    return errors, warnings


def _validate_mcp_server_entry(source: str, name: str, cfg: dict) -> list[str]:
    errs = []
    cmd = cfg.get("command")
    if not cmd:
        return errs  # URL-сервер (HTTP/SSE)
    resolved = cmd if os.path.isfile(cmd) else shutil.which(cmd)
    if not resolved:
        errs.append(f"MCP '{name}' в {source}: команда не найдена ({cmd!r})")
    for arg in cfg.get("args") or []:
        if isinstance(arg, str) and arg.lower().endswith((".py", ".js", ".mjs", ".cjs", ".ps1")):
            if not os.path.isfile(arg):
                errs.append(f"MCP '{name}' в {source}: скрипт не найден ({arg!r})")
    return errs


def check_mcp_configs() -> list[str]:
    errors = []
    gemini_mcp = Path(os.path.expanduser(r"~\.gemini\config\mcp_config.json"))
    if not gemini_mcp.is_file():
        errors.append(f"Не найден {gemini_mcp}")
    else:
        data = json.loads(gemini_mcp.read_text(encoding="utf-8"))
        for name, cfg in (data.get("mcpServers") or {}).items():
            if isinstance(cfg, dict):
                errors.extend(_validate_mcp_server_entry(gemini_mcp.name, name, cfg))

    claude_cfg = Path(os.path.expanduser(r"~\.claude.json"))
    if claude_cfg.is_file():
        cdata = json.loads(claude_cfg.read_text(encoding="utf-8"))
        for name, cfg in (cdata.get("mcpServers") or {}).items():
            if isinstance(cfg, dict):
                errors.extend(_validate_mcp_server_entry(".claude.json(root)", name, cfg))
        for proj_key, proj_val in (cdata.get("projects") or {}).items():
            if isinstance(proj_val, dict):
                for name, cfg in (proj_val.get("mcpServers") or {}).items():
                    if isinstance(cfg, dict):
                        errors.extend(_validate_mcp_server_entry(f".claude.json[{proj_key}]", name, cfg))

    if not errors:
        print("[PASS] MCP configs (mcp_config.json + .claude.json): все локальные пути существуют")
    return errors


def check_runtime_bridge_service_and_locks() -> tuple[list[str], list[str]]:
    errors = []
    warnings = []
    import psutil

    pc_pids = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        name = (proc.info.get("name") or "").lower()
        args = proc.info.get("cmdline") or []
        if name in ("python.exe", "pythonw.exe", "python") and any(
            os.path.basename(str(a).strip('"').strip("'")).lower() == "pc_bridge_service.py"
            for a in args[1:]
        ):
            pc_pids.append(proc.info["pid"])
    if len(pc_pids) == 0:
        errors.append("pc_bridge_service.py не запущен")
    elif len(pc_pids) > 1:
        errors.append(f"Запущено несколько копий pc_bridge_service.py: PIDs={pc_pids}")

    try:
        with urllib.request.urlopen("http://127.0.0.1:8767/api/status", timeout=5) as resp:
            if resp.status != 200:
                errors.append(f"http://127.0.0.1:8767/api/status вернул HTTP {resp.status}")
            else:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                if not payload.get("ok"):
                    errors.append(f"127.0.0.1:8767/api/status вернул ok=False: {payload}")
    except Exception as exc:
        errors.append(f"Не удалось опросить 127.0.0.1:8767/api/status: {exc}")

    # Проверяем, нет ли зависших активных замков от мёртвых PID
    lock_dir = HUB_DIR / "locks"
    if lock_dir.is_dir():
        for lock_file in lock_dir.glob("*.lock"):
            held = False
            with open(lock_file, "a+") as fh:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    held = True
            if held:
                owner_path = lock_file.with_suffix(".owner")
                info = {}
                if owner_path.is_file():
                    try:
                        info = json.loads(owner_path.read_text(encoding="utf-8"))
                    except Exception:
                        pass
                pid = info.get("pid")
                since = info.get("since")
                age_min = round((time.time() - since) / 60, 1) if isinstance(since, (int, float)) else None
                if isinstance(pid, int) and not psutil.pid_exists(pid):
                    errors.append(f"Замок {lock_file.name} удерживается мёртвым PID={pid}")
                elif age_min is not None and age_min > 45:
                    warnings.append(f"Замок {lock_file.name} удерживается уже {age_min} мин (PID={pid}, who={info.get('who')})")

    if not errors:
        print(f"[PASS] runtime bridge service (:8767) и locks: PID={pc_pids}, HTTP 200 ok")
    return errors, warnings


def check_antigravity_hydrogen_xhigh() -> list[str]:
    errors = []
    from types import SimpleNamespace
    from typing import get_args
    from unittest.mock import patch
    import logging

    import antigravity_client
    import claude_unified_mcp
    import daily_bridge_launcher
    import hub
    import hub_app

    expected_model = "gemini-helium-xhigh"
    fallback_model = "gemini-4-hydrogen-xhigh"
    if antigravity_client.JIO_MODEL != expected_model or antigravity_client.HYDROGEN_XHIGH_MODEL != fallback_model:
        errors.append(f"JIO_MODEL={antigravity_client.JIO_MODEL!r}, ожидалось {expected_model!r}")
    if antigravity_client.JIO_MODEL_ORDER != (expected_model, fallback_model):
        errors.append(f"JIO_MODEL_ORDER={antigravity_client.JIO_MODEL_ORDER!r}")
    for req, want in (("flash", expected_model), ("pro", expected_model), (None, expected_model),
                      (fallback_model, fallback_model), (expected_model, expected_model)):
        if antigravity_client.resolve_subagent_model(req) != want:
            errors.append(f"resolve_subagent_model({req!r}) != {want!r}")
    if hub.ANTIGRAVITY_MODEL != expected_model:
        errors.append(f"hub.ANTIGRAVITY_MODEL={hub.ANTIGRAVITY_MODEL!r}, ожидалось {expected_model!r}")

    rules = hub.load_rules()
    if ((rules.get("models") or {}).get("antigravity") or {}).get("model") != expected_model:
        errors.append(f"rules.json models.antigravity != {expected_model!r}")
    if hub.model_chain("antigravity", rules) != [{"provider": "antigravity", "model": expected_model}]:
        errors.append(f"hub.model_chain('antigravity') вернул {hub.model_chain('antigravity', rules)!r}")
    if hub.model_chain("antigravity", {}) != [{"provider": "antigravity", "model": expected_model}]:
        errors.append("hub.model_chain('antigravity', {}) должен принудительно возвращать Neon High")

    for fn in (claude_unified_mcp.ask_antigravity, claude_unified_mcp.delegate_task):
        p = inspect.signature(fn).parameters["model"]
        if p.default is not None or "model_reason" not in inspect.signature(fn).parameters:
            errors.append(f"{fn.__name__}: без model должна работать основная модель, с model — нужен model_reason")

    with tempfile.TemporaryDirectory() as tmpdir, patch.object(antigravity_client, "LANG_SERVER_EXE", sys.executable):
        tmp = Path(tmpdir)
        conv_ok = "conv-hydrogen-ok"
        t_ok = tmp / "brain" / conv_ok / ".system_generated" / "logs" / "transcript.jsonl"
        t_ok.parent.mkdir(parents=True, exist_ok=True)
        t_ok.write_text(
            json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "model": expected_model,
                "content": "OK_XHIGH",
            }) + "\n",
            encoding="utf-8",
        )

        recorded_cmds = []

        def fake_run_ok(cmd, **kwargs):
            recorded_cmds.append(list(cmd))
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"response": {"newConversation": {"conversationId": conv_ok}}}),
                stderr="",
            )

        with patch.object(antigravity_client, "JIO_APP_DATA_DIR", str(tmp)), \
             patch.object(antigravity_client, "get_ls_environment", return_value={
                 "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076",
                 "ANTIGRAVITY_CSRF_TOKEN": "tok",
             }), \
             patch.object(antigravity_client, "_port_open", return_value=True), \
             patch.object(antigravity_client, "_read_model_catalog", return_value=None), \
             patch.object(antigravity_client.subprocess, "run", side_effect=fake_run_ok), \
             patch.object(antigravity_client.time, "sleep", return_value=None):
            out = antigravity_client.run_subagent("ping", model="flash", timeout=30)
            if out != "OK_XHIGH":
                errors.append(f"run_subagent вернул {out!r}, ожидалось 'OK_XHIGH'")
            if len(recorded_cmds) != 1 or f"--model={expected_model}" not in recorded_cmds[0]:
                errors.append(f"run_subagent должен вызывать ровно --model={expected_model}: {recorded_cmds!r}")

        # Проверка: ошибка запуска НЕ откатывается на flash/no-model/send_chat_message
        fail_cmds = []

        def fake_run_fail(cmd, **kwargs):
            fail_cmds.append(list(cmd))
            return SimpleNamespace(returncode=1, stdout="", stderr="dial tcp 127.0.0.1:65076: connection refused")

        with patch.object(antigravity_client, "get_ls_environment", return_value={
                 "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076",
                 "ANTIGRAVITY_CSRF_TOKEN": "tok",
             }), \
             patch.object(antigravity_client, "_port_open", return_value=True), \
             patch.object(antigravity_client, "_read_model_catalog", return_value=None), \
             patch.object(antigravity_client, "send_chat_message", side_effect=AssertionError("send_chat_message не должен вызываться")) as _, \
             patch.object(antigravity_client.subprocess, "run", side_effect=fake_run_fail):
            try:
                antigravity_client.run_subagent("ping", model="pro", timeout=30)
                errors.append("run_subagent должен падать при сбое language_server без отката на другую модель")
            except RuntimeError:
                pass
            if len(fail_cmds) != 1:
                errors.append(f"run_subagent сделал лишний fallback-вызов: {fail_cmds!r}")

        # Проверка: отклонение подмены модели в transcript.jsonl (например, на Flash)
        conv_flash = "conv-flash-downgrade"
        t_flash = tmp / "brain" / conv_flash / ".system_generated" / "logs" / "transcript.jsonl"
        t_flash.parent.mkdir(parents=True, exist_ok=True)
        t_flash.write_text(
            json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "model": "gemini-3.8-flash-tiered",
                "content": "FLASH_ANSWER",
            }) + "\n",
            encoding="utf-8",
        )

        def fake_run_flash(cmd, **kwargs):
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"response": {"newConversation": {"conversationId": conv_flash}}}),
                stderr="",
            )

        with patch.object(antigravity_client, "JIO_APP_DATA_DIR", str(tmp)), \
             patch.object(antigravity_client, "get_ls_environment", return_value={
                 "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076",
                 "ANTIGRAVITY_CSRF_TOKEN": "tok",
             }), \
             patch.object(antigravity_client, "_port_open", return_value=True), \
             patch.object(antigravity_client, "_read_model_catalog", return_value=None), \
             patch.object(antigravity_client.subprocess, "run", side_effect=fake_run_flash), \
             patch.object(antigravity_client.time, "sleep", return_value=None):
            try:
                antigravity_client.run_subagent("ping", timeout=30)
                errors.append("run_subagent не отклонил ответ модели gemini-3.8-flash-tiered")
            except antigravity_client._ModelPolicyError:
                pass

        # Проверка pre-check GetAvailableModels при исчерпанной квоте / отсутствии Hydrogen XHigh
        class _FakeResp:
            def __init__(self, payload):
                self._b = json.dumps(payload).encode("utf-8")
            def read(self):
                return self._b
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with patch.object(antigravity_client.urllib.request, "urlopen",
                          return_value=_FakeResp({"response": {"models": {"gemini-3.8-flash-tiered": {}}}})):
            try:
                antigravity_client._ensure_hydrogen_xhigh_available(
                    {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076", "ANTIGRAVITY_CSRF_TOKEN": "tok"}
                )
                errors.append("_ensure_hydrogen_xhigh_available пропустил каталог без gemini-4-hydrogen-xhigh")
            except RuntimeError:
                pass

        with patch.object(antigravity_client.urllib.request, "urlopen",
                          return_value=_FakeResp({"response": {"models": {
                              fallback_model: {"quotaInfo": {"remainingFraction": 0}}
                          }}})):
            try:
                antigravity_client._ensure_hydrogen_xhigh_available(
                    {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076", "ANTIGRAVITY_CSRF_TOKEN": "tok"}
                )
                errors.append("_ensure_hydrogen_xhigh_available пропустил нулевую квоту Hydrogen XHigh")
            except antigravity_client._ModelPolicyError as exc:
                if "квота" not in str(exc):
                    errors.append(f"нулевая квота Hydrogen отклонена не по квоте: {exc}")

        # Проверка hub.ask -> antigravity_client.run_subagent с model='flash'
        with patch.object(antigravity_client, "run_subagent_ex", return_value=("HUB_OK", expected_model)) as mock_sub, \
             patch.object(hub.owner("LOG_DIR"), "LOG_DIR", str(tmp / "log")), \
             patch.object(hub.owner("MSG_DIR"), "MSG_DIR", str(tmp / "msg")), \
             patch.object(hub.owner("ACTIVE_DIR"), "ACTIVE_DIR", str(tmp / "active")):
            res = asyncio.run(hub.ask("antigravity", "ping", sender="owner"))
            if res != "HUB_OK" or mock_sub.call_args.args[1] != expected_model:
                errors.append(f"hub.ask передал неверную модель в run_subagent_ex: res={res!r}, args={mock_sub.call_args}")

        # Проверка daily_bridge_launcher._launch_conversation
        launcher_cmds = []

        def fake_launch_run(cmd, **kwargs):
            launcher_cmds.append(list(cmd))
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"response": {"newConversation": {"conversationId": "daily-1"}}}),
                stderr="",
            )

        with patch.object(daily_bridge_launcher.subprocess, "run", side_effect=fake_launch_run):
            cid, used = daily_bridge_launcher._launch_conversation(
                ["language_server.exe", "agentapi"], {}, "2026-11-25", "audit", logging.getLogger("test"), retries=1
            )
            if cid != "daily-1" or used != expected_model or f"--model={expected_model}" not in launcher_cmds[0]:
                errors.append(f"daily_bridge_launcher использовал не {expected_model!r}: used={used!r}, cmds={launcher_cmds!r}")

        # Проверка что daily_bridge_launcher.main пропускает основной Antigravity (Owner) и запускается только под Jio.
        # Журнал теста — тихий, отметка дня — во временной папке (боевой журнал и отметку не трогаем).
        quiet_log = logging.getLogger("daily_bridge_launcher_test")
        quiet_log.addHandler(logging.NullHandler())
        quiet_log.propagate = False
        _launcher_quiet = patch.object(daily_bridge_launcher, "_setup_logger", return_value=quiet_log)
        _launcher_quiet.start()
        main_state_dir = tmp / "main_audit_state"
        with patch.dict(os.environ, {"USERNAME": "Owner", "USERPROFILE": r"C:\Users\Owner",  # path-ok
                                     "DAILY_AUDIT_STATE_DIR": str(main_state_dir)}, clear=False), \
             patch.object(daily_bridge_launcher, "_resolve_agentapi_cmd_and_env") as mock_resolve, \
             patch.object(daily_bridge_launcher, "_launch_conversation") as mock_launch:
            rc_main = daily_bridge_launcher.main([])
            if rc_main != 0 or mock_resolve.called or mock_launch.called:
                errors.append(
                    f"daily_bridge_launcher.main не пропустил основной Antigravity: rc={rc_main}, "
                    f"resolve_called={mock_resolve.called}, launch_called={mock_launch.called}"
                )

        jio_data_dir = tmp / "jio_audit_data"
        with patch.dict(
            os.environ,
            {
                "USERNAME": "Jio",
                "USERPROFILE": r"C:\Users\Jio",  # path-ok
                "DAILY_AUDIT_STATE_DIR": str(jio_data_dir),
            },
            clear=False,
        ), \
             patch.object(
                 daily_bridge_launcher,
                 "_resolve_agentapi_cmd_and_env",
                 return_value=(["language_server.exe", "agentapi"], {"ANTIGRAVITY_PROJECT_ID": "proj-1"}),
             ), \
             patch.object(
                 daily_bridge_launcher,
                 "_launch_conversation",
                 return_value=("daily-jio-1", expected_model),
             ) as mock_jio_launch:
            rc_jio = daily_bridge_launcher.main([])
            if rc_jio != 0 or mock_jio_launch.call_count != 1 or not (jio_data_dir / "last_audit_state.json").is_file():
                errors.append(
                    f"daily_bridge_launcher.main не запустился под Jio: rc={rc_jio}, "
                    f"launch_calls={mock_jio_launch.call_count}"
                )

        # Задача Планировщика (под владельцем, --scheduled) запускает ревизию в Jio; повтор в тот же день — пропуск
        sched_dir = tmp / "sched_audit_data"
        with patch.dict(os.environ, {"USERNAME": "Owner", "USERPROFILE": r"C:\Users\Owner",  # path-ok
                                     "DAILY_AUDIT_STATE_DIR": str(sched_dir)}, clear=False), \
             patch.object(daily_bridge_launcher, "_resolve_agentapi_cmd_and_env",
                          return_value=(["language_server.exe", "agentapi"], {"ANTIGRAVITY_PROJECT_ID": "proj-1"})), \
             patch.object(daily_bridge_launcher, "_launch_conversation",
                          return_value=("daily-sched-1", expected_model)) as mock_sched:
            rc1 = daily_bridge_launcher.main(["--scheduled"])
            rc2 = daily_bridge_launcher.main(["--scheduled"])
            st = json.loads((sched_dir / "last_audit_state.json").read_text(encoding="utf-8")) \
                if (sched_dir / "last_audit_state.json").is_file() else {}
            if rc1 != 0 or rc2 != 0 or mock_sched.call_count != 1 or st.get("trigger") != "scheduler":
                errors.append(f"daily_bridge_launcher --scheduled: rc={rc1}/{rc2}, launch_calls={mock_sched.call_count}, state={st!r}")

        # Задача Планировщика не берёт адрес language_server из окружения (это мог бы быть ОСНОВНОЙ Antigravity)
        fake_client = types.SimpleNamespace(
            get_ls_environment=lambda: {"ANTIGRAVITY_LS_ADDRESS": "jio-ls", "ANTIGRAVITY_CSRF_TOKEN": "jio"},
            _ls_env_ready=lambda env: True,
            ensure_jio_running=lambda timeout=120: {},
            LANG_SERVER_EXE=sys.executable,
        )
        with patch.dict(os.environ, {"USERNAME": "Owner", "ANTIGRAVITY_LS_ADDRESS": "main-ls",
                                     "ANTIGRAVITY_CSRF_TOKEN": "main"}, clear=False), \
             patch.dict(sys.modules, {"antigravity_client": fake_client}):
            _cmd, sched_env = daily_bridge_launcher._resolve_agentapi_cmd_and_env(start_jio=False)
            if sched_env.get("ANTIGRAVITY_LS_ADDRESS") != "jio-ls":
                errors.append(f"задача Планировщика взяла адрес не Jio: {sched_env.get('ANTIGRAVITY_LS_ADDRESS')!r}")

        # Замок занят (окно Jio, поднятое задачей, стартует сайдкар) — второй запуск тихо пропускается
        lock_dir = tmp / "lock_audit_data"
        lock_dir.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {"USERNAME": "Jio", "DAILY_AUDIT_STATE_DIR": str(lock_dir)}, clear=False), \
             patch.object(daily_bridge_launcher, "_launch_conversation") as mock_locked, \
             open(lock_dir / "launcher.lock", "a+") as held:
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                rc_locked = daily_bridge_launcher.main([])
            finally:
                held.seek(0)
                msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
            if rc_locked != 0 or mock_locked.called:
                errors.append(f"daily_bridge_launcher при занятом замке: rc={rc_locked}, launch_called={mock_locked.called}")
        _launcher_quiet.stop()

        # Проверка hub_app.set_models не позволяет сменить модель Antigravity
        rules_tmp = tmp / "rules.json"
        rules_tmp.write_text(json.dumps({"models": {}, "fallback": {"models": {}}}), encoding="utf-8")
        with patch.object(hub.owner("RULES_PATH"), "RULES_PATH", str(rules_tmp)), \
             patch.object(hub.owner("LOCK_DIR"), "LOCK_DIR", str(tmp / "locks")):
            hub_app.set_models("antigravity", [{"provider": "google", "model": "flash"}])
            saved = json.loads(rules_tmp.read_text(encoding="utf-8"))
            if saved["models"]["antigravity"]["model"] != expected_model:
                errors.append(f"hub_app.set_models изменил модель antigravity на {saved['models']['antigravity']!r}")


        # Запасная модель: Neon кончился — Hydrogen XHigh; нет ни одной — отказ без Flash
        def _catalog(neon_left, hydro_left):
            cat = {"gemini-3.8-flash-tiered": {}}
            if neon_left is not None:
                cat[expected_model] = {"quotaInfo": {"remainingFraction": neon_left}}
            if hydro_left is not None:
                cat[fallback_model] = {"quotaInfo": {"remainingFraction": hydro_left}}
            return cat

        env_ok = {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076", "ANTIGRAVITY_CSRF_TOKEN": "tok"}
        cases = [((1, 1), None, expected_model), ((0, 1), None, fallback_model), ((None, 0.5), None, fallback_model),
                 ((1, 1), fallback_model, fallback_model), ((1, 0), fallback_model, expected_model),
                 ((1, 1), "flash", expected_model)]
        for (n, h), req, want in cases:
            with patch.object(antigravity_client, "_read_model_catalog", return_value=_catalog(n, h)):
                got = antigravity_client.pick_jio_model(env_ok, req)
            if got != want:
                errors.append(f"pick_jio_model(neon={n}, hydrogen={h}, req={req!r}) = {got!r}, ожидалось {want!r}")
        for n, h in ((0, 0), (None, None), (0, None)):
            with patch.object(antigravity_client, "_read_model_catalog", return_value=_catalog(n, h)):
                try:
                    antigravity_client.pick_jio_model(env_ok)
                    errors.append(f"pick_jio_model не отказал без доступных моделей (neon={n}, hydrogen={h})")
                except antigravity_client._ModelPolicyError:
                    pass
        with patch.object(antigravity_client, "_read_model_catalog", return_value=None):
            if antigravity_client.pick_jio_model(env_ok) != expected_model:
                errors.append("pick_jio_model без каталога должен брать Neon High")

        # Neon кончился: run_subagent_ex запускает Hydrogen, принимает его ответ и возвращает модель
        conv_fb = "conv-fallback-hydrogen"
        t_fb = tmp / "brain" / conv_fb / ".system_generated" / "logs" / "transcript.jsonl"
        t_fb.parent.mkdir(parents=True, exist_ok=True)
        t_fb.write_text(json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                                    "status": "DONE", "model": "gemini-4-hydrogen-tiered-xhigh",
                                    "content": "OK_FALLBACK"}) + "\n", encoding="utf-8")
        fb_cmds = []

        def fake_run_fb(cmd, **kwargs):
            fb_cmds.append(list(cmd))
            return SimpleNamespace(returncode=0, stderr="",
                                   stdout=json.dumps({"response": {"newConversation": {"conversationId": conv_fb}}}))

        with patch.object(antigravity_client, "JIO_APP_DATA_DIR", str(tmp)), \
             patch.object(antigravity_client, "get_ls_environment", return_value=env_ok), \
             patch.object(antigravity_client, "_port_open", return_value=True), \
             patch.object(antigravity_client, "_read_model_catalog", return_value=_catalog(0, 1)), \
             patch.object(antigravity_client.subprocess, "run", side_effect=fake_run_fb), \
             patch.object(antigravity_client.time, "sleep", return_value=None):
            try:
                out, used = antigravity_client.run_subagent_ex("ping", timeout=30)
            except RuntimeError as exc:
                out, used = f"ошибка: {exc}", None
            if out != "OK_FALLBACK" or f"--model={fallback_model}" not in fb_cmds[0] or used != fallback_model:
                errors.append(f"запасной Hydrogen: out={out!r}, cmds={fb_cmds!r}, used={used!r}")

        # Выбран Neon, а в журнале Hydrogen — подмена модели, ответ отклоняется
        with patch.object(antigravity_client, "JIO_APP_DATA_DIR", str(tmp)), \
             patch.object(antigravity_client, "get_ls_environment", return_value=env_ok), \
             patch.object(antigravity_client, "_port_open", return_value=True), \
             patch.object(antigravity_client, "_read_model_catalog", return_value=_catalog(1, 1)), \
             patch.object(antigravity_client.subprocess, "run", side_effect=fake_run_fb), \
             patch.object(antigravity_client.time, "sleep", return_value=None):
            try:
                antigravity_client.run_subagent("ping", timeout=30)
                errors.append("run_subagent принял ответ Hydrogen, хотя запускал Neon High")
            except antigravity_client._ModelPolicyError:
                pass

        def _write_transcript(conv, entries, name="transcript.jsonl", raw_tail=""):
            path = tmp / "brain" / conv / ".system_generated" / "logs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(e) + "\n" for e in entries) + raw_tail, encoding="utf-8")
            return path

        def _fake_launch(conv, record=None, fail_first=None):
            def run(cmd, **kwargs):
                if record is not None:
                    record.append(list(cmd))
                if fail_first and len(record or [1]) == 1:
                    return SimpleNamespace(returncode=1, stdout="", stderr=fail_first)
                return SimpleNamespace(returncode=0, stderr="",
                                       stdout=json.dumps({"response": {"newConversation": {"conversationId": conv}}}))
            return run

        def _run_ex(conv, catalog=None, record=None, fail_first=None, sleep=None):
            with patch.object(antigravity_client, "JIO_APP_DATA_DIR", str(tmp)), \
                 patch.object(antigravity_client, "get_ls_environment", return_value=env_ok), \
                 patch.object(antigravity_client, "_port_open", return_value=True), \
                 patch.object(antigravity_client, "_read_model_catalog", return_value=catalog), \
                 patch.object(antigravity_client.subprocess, "run", side_effect=_fake_launch(conv, record, fail_first)), \
                 patch.object(antigravity_client.time, "sleep", side_effect=sleep or (lambda *_: None)):
                return antigravity_client.run_subagent_ex("ping", timeout=30)

        neon_final = {"source": "MODEL", "type": "PLANNER_RESPONSE", "model": expected_model, "content": "SHORT <truncated 9000 bytes>"}

        # Длинный ответ: в transcript.jsonl обрезан, мост берёт полный из transcript_full.jsonl
        _write_transcript("conv-long", [neon_final])
        _write_transcript("conv-long", [dict(neon_final, content="FULL " + "x" * 9000)], name="transcript_full.jsonl")
        try:
            out, _ = _run_ex("conv-long")
        except RuntimeError as exc:
            out = f"ошибка: {exc}"
        if not out.startswith("FULL ") or "truncated" in out:
            errors.append(f"run_subagent_ex вернул обрезанный ответ вместо transcript_full.jsonl: {out[:80]!r}")

        # Ответ без поля model — отклоняется
        _write_transcript("conv-nomodel", [{"source": "MODEL", "type": "PLANNER_RESPONSE", "content": "NO_MODEL"}])
        try:
            _run_ex("conv-nomodel")
            errors.append("run_subagent_ex принял ответ без поля model")
        except antigravity_client._ModelPolicyError:
            pass

        # Недописанная строка Flash: на следующем тике она дописана — ответ всё равно отклоняется
        flash_line = json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE",
                                 "model": "gemini-3.8-flash-tiered", "content": "FLASH_LATE"})
        partial_path = _write_transcript("conv-partial", [{"source": "USER", "type": "GENERIC", "content": "ping"}],
                                         raw_tail=flash_line[:40])
        def _complete_line(*_):
            partial_path.write_text(json.dumps({"source": "USER", "type": "GENERIC", "content": "ping"}) + "\n"
                                    + flash_line + "\n", encoding="utf-8")
        try:
            out, _ = _run_ex("conv-partial", sleep=_complete_line)
            errors.append(f"run_subagent_ex принял дописанную позже строку Flash: {out!r}")
        except antigravity_client._ModelPolicyError:
            pass

        # agentapi отказал Neon по квоте — откат на Hydrogen; модели только из JIO_MODEL_ORDER
        _write_transcript("conv-launch-fb", [{"source": "MODEL", "type": "PLANNER_RESPONSE",
                                              "model": fallback_model, "content": "OK_LAUNCH_FB"}])
        rec = []
        try:
            out, used = _run_ex("conv-launch-fb", record=rec, fail_first="RESOURCE_EXHAUSTED: quota exceeded for gemini-helium-xhigh")
        except RuntimeError as exc:
            out, used = f"ошибка: {exc}", None
        models_tried = [next((a for a in c if a.startswith("--model=")), "без --model") for c in rec]
        if out != "OK_LAUNCH_FB" or used != fallback_model or \
                models_tried != [f"--model={expected_model}", f"--model={fallback_model}"]:
            errors.append(f"откат при отказе agentapi: out={out!r}, used={used!r}, модели={models_tried!r}")
        rec = []
        try:
            _run_ex("conv-launch-fb", record=rec, fail_first="PermissionDenied: quota")
            errors.append("run_subagent_ex перешёл на другую модель после PermissionDenied")
        except RuntimeError:
            if len(rec) != 1:
                errors.append(f"после PermissionDenied были лишние запуски: {len(rec)}")

        # Каталог отсеял Neon: запускается только Hydrogen, Neon вторым не пробуется
        for (n, h), want_order in (((0, 1), (fallback_model,)), ((1, 1), (expected_model, fallback_model)),
                                   ((1, 0), (expected_model,))):
            with patch.object(antigravity_client, "_read_model_catalog", return_value=_catalog(n, h)):
                got_order = antigravity_client.jio_launch_order(env_ok)
            if got_order != want_order:
                errors.append(f"jio_launch_order(neon={n}, hydrogen={h}) = {got_order!r}, ожидалось {want_order!r}")
        rec = []
        try:
            _run_ex("conv-launch-fb", catalog=_catalog(0, 1), record=rec, fail_first="RESOURCE_EXHAUSTED quota")
            errors.append("run_subagent_ex не упал, хотя единственная доступная модель отказала")
        except RuntimeError as exc:
            if len(rec) != 1 or fallback_model not in str(exc):
                errors.append(f"после отказа Hydrogen пробовали отсеянный Neon или скрыли причину: {len(rec)} запуска, {exc}")
        for txt, want in (("model gemini-4-neon-high is unsupported", True), ("permission_denied: quota", False),
                          ("PERMISSION_DENIED", False), ("PermissionDenied: model unavailable", False),
                          ("dial tcp: connection refused", False), ("429 Too Many Requests", True)):
            if antigravity_client.is_model_launch_error(txt) != want:
                errors.append(f"is_model_launch_error({txt!r}) != {want}")

        # Запасной агент получает исходную задачу без вводной роли Jio
        fb_seen = []

        def _jio_quota(*a, **kw):
            raise hub.HubError("RESOURCE_EXHAUSTED: quota exceeded (429)")

        def _deepseek_capture(prompt_text, *a, **kw):
            fb_seen.append(prompt_text)
            return "DS_OK"

        fb_rules = dict(hub.load_rules())
        fb_rules["fallback"] = dict(fb_rules.get("fallback") or {}, agents={"antigravity": ["deepseek"]})
        with patch.object(hub.owner("load_rules"), "load_rules", return_value=fb_rules), \
             patch.object(hub.owner("_ask_antigravity"), "_ask_antigravity", side_effect=_jio_quota), \
             patch.object(hub.owner("_ask_deepseek"), "_ask_deepseek", side_effect=_deepseek_capture), \
             patch.object(hub.owner("on_cooldown"), "on_cooldown", return_value=False), \
             patch.object(hub.owner("set_cooldown"), "set_cooldown", return_value=None), \
             patch.object(hub.owner("LOG_DIR"), "LOG_DIR", str(tmp / "log_fb")), \
             patch.object(hub.owner("MSG_DIR"), "MSG_DIR", str(tmp / "msg")), \
             patch.object(hub.owner("ACTIVE_DIR"), "ACTIVE_DIR", str(tmp / "active")), \
             patch.object(hub.time, "sleep", return_value=None):
            try:
                fb_res = asyncio.run(hub.ask("antigravity", "Задача для запасного", sender="owner", role="reviewer"))
            except hub.HubError as exc:
                fb_res = f"ошибка: {exc}"
        if "DS_OK" not in str(fb_res) or not fb_seen or "Задача для запасного" not in fb_seen[0] \
                or "Роль: ревьюер" in fb_seen[0]:
            errors.append(f"запасной агент получил не исходную задачу: res={fb_res!r}, prompt={fb_seen[:1]!r}")

        # Ежедневная ревизия: Neon с нулевой квотой не запускается
        daily_models = []

        def _daily_ok(cmd, **kwargs):
            daily_models.append(next(a for a in cmd if a.startswith("--model=")).split("=", 1)[1])
            return SimpleNamespace(returncode=0, stderr="",
                                   stdout=json.dumps({"response": {"newConversation": {"conversationId": "d2"}}}))

        _q = logging.getLogger("jio_daily_quiet_test2")
        _q.addHandler(logging.NullHandler())
        _q.propagate = False
        with patch.object(antigravity_client, "_read_model_catalog", return_value=_catalog(0, 1)), \
             patch.object(daily_bridge_launcher.subprocess, "run", side_effect=_daily_ok):
            _, used_d = daily_bridge_launcher._launch_conversation(
                ["language_server.exe", "agentapi"], env_ok, "2026-12-13", "audit", _q, retries=1)
        if daily_models != [fallback_model] or used_d != fallback_model:
            errors.append(f"ежедневная ревизия запустила {daily_models!r} при нулевой квоте Neon")

        # Два вызова подряд с разным каталогом: каждый возвращает свою модель (никакой общей переменной)
        results = {}
        def _worker(name, conv, catalog):
            results[name] = _run_ex(conv, catalog=catalog)
        _write_transcript("conv-par-neon", [dict(neon_final, content="NEON")])
        _write_transcript("conv-par-hydro", [{"source": "MODEL", "type": "PLANNER_RESPONSE", "model": fallback_model, "content": "HYDRO"}])
        try:
            _worker("neon", "conv-par-neon", _catalog(1, 1))
            _worker("hydro", "conv-par-hydro", _catalog(0, 1))
        except RuntimeError as exc:
            errors.append(f"параллельные вызовы упали: {exc}")
        if results.get("neon") != ("NEON", expected_model) or results.get("hydro") != ("HYDRO", fallback_model):
            errors.append(f"run_subagent_ex вернул чужую модель: {results!r}")
        if hasattr(antigravity_client, "last_model_used"):
            errors.append("antigravity_client.last_model_used снова появился — модель вызова должна возвращаться из run_subagent_ex")

        # Журнал хаба: в served — модель именно этого вызова
        log_dir = tmp / "log_served"
        with patch.object(antigravity_client, "run_subagent_ex", return_value=("SERVED_OK", fallback_model)), \
             patch.object(hub.owner("LOG_DIR"), "LOG_DIR", str(log_dir)), \
             patch.object(hub.owner("MSG_DIR"), "MSG_DIR", str(tmp / "msg")), \
             patch.object(hub.owner("ACTIVE_DIR"), "ACTIVE_DIR", str(tmp / "active")):
            asyncio.run(hub.ask("antigravity", "ping", sender="owner"))
        served = [json.loads(l) for f in log_dir.glob("*.jsonl") for l in f.read_text(encoding="utf-8").splitlines()
                  if l.strip() and json.loads(l).get("event") == "served"]
        if not served or served[-1].get("label") != f"antigravity/{fallback_model}":
            errors.append(f"hub записал в served не ту модель: {served[-1:]!r}")

        # Роли Jio: файл ролей, вводная перед задачей, отказ для неизвестной роли и чужого агента
        roles = hub.load_jio_roles()
        want_roles = {"reviewer", "security", "architect", "methodist", "researcher", "qa", "video_review", "orchestrator"}
        if set(roles) != want_roles:
            errors.append(f"jio_roles.json: роли {sorted(roles)}, ожидались {sorted(want_roles)}")
        for k, r in roles.items():
            if not str(r.get("title") or "").strip() or len(str(r.get("preamble") or "")) < 80:
                errors.append(f"jio_roles.json: у роли {k} нет названия или вводной")
        wrapped = hub.apply_jio_role("Проверь PR 999", "Reviewer")
        if not (wrapped.startswith("[" + roles.get("reviewer", {}).get("title", "?") + "]")
                and wrapped.endswith("Задача:\nПроверь PR 999") and "можно сливать" in wrapped):
            errors.append(f"apply_jio_role собрал неверную вводную: {wrapped[:200]!r}")
        if hub.apply_jio_role("x", None) != "x" or hub.apply_jio_role("x", "  ") != "x":
            errors.append("apply_jio_role без роли должен возвращать задачу без изменений")
        try:
            hub.apply_jio_role("x", "hacker")
            errors.append("apply_jio_role пропустил неизвестную роль")
        except hub.HubError:
            pass
        role_log = tmp / "log_role"
        with patch.object(antigravity_client, "run_subagent_ex", return_value=("ROLE_OK", expected_model)) as mock_role, \
             patch.object(hub.owner("LOG_DIR"), "LOG_DIR", str(role_log)), \
             patch.object(hub.owner("MSG_DIR"), "MSG_DIR", str(tmp / "msg")), \
             patch.object(hub.owner("ACTIVE_DIR"), "ACTIVE_DIR", str(tmp / "active")):
            res = asyncio.run(hub.ask("antigravity_jio", "Проверь PR 999", sender="owner", role="security"))
            sent = mock_role.call_args.args[0] if mock_role.call_args else ""
            if res != "ROLE_OK" or roles.get("security", {}).get("title", "?") not in sent or "Проверь PR 999" not in sent:
                errors.append(f"hub.ask(role='security') не передал вводную роли: {sent[:300]!r}")
            try:
                asyncio.run(hub.ask("deepseek", "x", sender="owner", role="reviewer"))
                errors.append("hub.ask пропустил role для агента, у которого нет ролей")
            except hub.HubError as exc:
                if "role" not in str(exc):
                    errors.append(f"отказ role для deepseek без объяснения: {exc}")
            # закрытый адрес с ролью — отказ по маршруту, а не по роли
            try:
                asyncio.run(hub.ask("antigravity_main", "x", sender="hermes", role="reviewer"))
                errors.append("hub.ask пустил задачу в antigravity_main")
            except hub.HubError as exc:
                if "роль" in str(exc).lower():
                    errors.append(f"закрытый адрес отклонён по роли, а не по маршруту: {exc}")
        sends = [json.loads(l) for f in role_log.glob("*.jsonl") for l in f.read_text(encoding="utf-8").splitlines()
                 if l.strip() and json.loads(l).get("event") == "send" and json.loads(l).get("role")]
        if not sends or sends[-1].get("role") != "security" or sends[-1].get("prompt") != "Проверь PR 999":
            errors.append(f"в журнале send нет роли или вместо задачи — вводная: {sends[-1:]!r}")
        if hub.normalize_jio_role("  ") is not None or hub.normalize_jio_role(" QA ") != "qa":
            errors.append("normalize_jio_role неверно чистит роль")
        try:
            hub.normalize_jio_role(123)
            errors.append("normalize_jio_role принял не строку")
        except hub.HubError:
            pass

        # Обёртки ask_agent вызываются по-настоящему и передают role в hub.ask
        import hub_mcp
        seen_roles = []

        async def _fake_hub_ask(*a, **kw):
            seen_roles.append(kw.get("role"))
            return "WRAP_OK"

        async def _call_wrappers():
            with patch.object(hub_mcp, "SENDER", "hermes"), patch.object(hub_mcp.hub, "ask", side_effect=_fake_hub_ask):
                r1 = await hub_mcp.ask_agent("antigravity", "x", role="qa")
            with patch.object(claude_unified_mcp.agent_hub, "ask", side_effect=_fake_hub_ask):
                r2 = await claude_unified_mcp.ask_agent("antigravity", "x", role="architect")
            return r1, r2

        r1, r2 = asyncio.run(_call_wrappers())
        if seen_roles != ["qa", "architect"] or "WRAP_OK" not in str(r1) or r2 != "WRAP_OK":
            errors.append(f"обёртки ask_agent не передали role: seen={seen_roles!r}, r1={r1!r}, r2={r2!r}")

        # daily_bridge_launcher: сбой связи — снова Neon; ошибка квоты — Hydrogen
        _quiet_daily_log = logging.getLogger("jio_daily_quiet_test")
        _quiet_daily_log.addHandler(logging.NullHandler())
        _quiet_daily_log.propagate = False
        for err_text, want in (("dial tcp: connection refused", [expected_model, expected_model]),
                               ("RESOURCE_EXHAUSTED quota", [expected_model, fallback_model])):
            dcmds = []

            def _fake_daily(cmd, **kwargs):
                dcmds.append(next(a for a in cmd if a.startswith("--model=")).split("=", 1)[1])
                if len(dcmds) == 1:
                    return SimpleNamespace(returncode=1, stdout="", stderr=err_text)
                return SimpleNamespace(returncode=0, stderr="",
                                       stdout=json.dumps({"response": {"newConversation": {"conversationId": "d"}}}))

            with patch.object(daily_bridge_launcher.subprocess, "run", side_effect=_fake_daily), \
                 patch.object(daily_bridge_launcher.time, "sleep", return_value=None):
                _, used_daily = daily_bridge_launcher._launch_conversation(
                    ["language_server.exe", "agentapi"], {}, "2026-12-13", "audit", _quiet_daily_log, retries=2)
            if dcmds != want or used_daily != want[-1]:
                errors.append(f"daily_bridge_launcher после «{err_text}» запускал {dcmds!r}, ожидалось {want!r}")

        # Проверка автозапуска Antigravity Jio при закрытом окне
        import agent_launcher
        jio_started_cmds = []
        port_checks = iter([False, False, True])

        class _FakeProc:
            def __init__(self):
                self.returncode = 0
                self.stderr = None

            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            jio_started_cmds.append(list(cmd))
            return _FakeProc()

        with patch.dict(os.environ, {"USERNAME": "Owner"}, clear=False), \
             patch.object(antigravity_client.os.path, "isfile", return_value=True), \
             patch.object(antigravity_client, "get_ls_environment", return_value={
                 "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076",
                 "ANTIGRAVITY_CSRF_TOKEN": "tok",
             }), \
             patch.object(antigravity_client, "_port_open", side_effect=lambda _p: next(port_checks, True)), \
             patch.object(antigravity_client.subprocess, "Popen", side_effect=fake_popen), \
             patch.object(antigravity_client.time, "sleep", return_value=None):
            live_env = antigravity_client.ensure_jio_running(timeout=10)
            if live_env.get("ANTIGRAVITY_LS_ADDRESS") != "127.0.0.1:65076":
                errors.append(f"ensure_jio_running вернул неожиданное окружение: {live_env!r}")
            if len(jio_started_cmds) != 1 or antigravity_client.JIO_START_SCRIPT not in jio_started_cmds[0]:
                errors.append(f"ensure_jio_running должен запускать start_jio_agy.ps1: {jio_started_cmds!r}")

        with patch.object(agent_launcher, "_is_jio_antigravity_running", return_value=False), \
             patch.object(antigravity_client, "ensure_jio_running", return_value={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:65076"}) as mock_jio:
            st = agent_launcher.get_agents_status()
            if not st["antigravity"].get("can_start"):
                errors.append("agent_launcher.get_agents_status()['antigravity']['can_start'] должен быть True")
            launch_res = agent_launcher.start_agent("antigravity")
            if not launch_res.get("ok") or mock_jio.call_count != 1:
                errors.append(f"agent_launcher.start_agent('antigravity') должен вызывать ensure_jio_running: {launch_res!r}")

    if not errors:
        print(f"[PASS] Antigravity Jio Neon High (запасная {fallback_model}): клиенты, правила, роли и защиты проверены")
    return errors


AGENT_DOCS = (
    cfg.OWNER_GEMINI_MD,
    cfg.JIO_GEMINI_MD,
    cfg.AGENTS_MD,
    HUB_DIR / "RULES.md",
    HUB_DIR / "work" / "deepseek" / "AGENTS.md",
    HUB_DIR / "work" / "hermes" / "AGENTS.md",
)


def check_agent_docs_match_rules() -> tuple[list[str], list[str]]:
    """Таблицы «Кто кому пишет» в GEMINI.md / AGENTS.md / RULES.md совпадают с rules.json по составу агентов.

    Регрессия 2026-12-03: Kimi убрали из хаба, а в документах он оставался, Neon — не был указан.
    Регрессия 2026-12-04: PermissionError при чтении C:\\Users\\Owner\\.agents\\AGENTS.md из-под Jio;
    также добавлена сверка RULES.md и work/*/AGENTS.md.
    """
    import re
    import hub

    errors: list[str] = []
    warnings: list[str] = []
    rules = hub.load_rules()
    in_rules = set(rules.get("allow", {}))
    for targets in rules.get("allow", {}).values():
        in_rules.update(targets)
    known = set(hub.AGENTS) | set(hub.TARGET_ALIASES) | {"team_bridge"}
    checked = 0
    for doc in AGENT_DOCS:
        try:
            if not doc.is_file():
                continue
            text = doc.read_text(encoding="utf-8", errors="replace")
        except PermissionError as exc:
            warnings.append(f"{doc}: пропущено под текущим пользователем (нет доступа: {exc.strerror or exc})")
            continue
        checked += 1
        start = text.find("Кто кому пишет")
        block = text[start:].split("**Кому какую задачу")[0]  # дальше — таблица моделей, там не только имена агентов
        rows = [l for l in block.splitlines() if l.startswith("|")] if start >= 0 else []
        if not rows:
            errors.append(f"{doc}: не найдена таблица «Кто кому пишет»")
            continue
        names = set(re.findall(r"\b[a-z][a-z_]+\b", "\n".join(rows)))
        unknown = sorted(names - known)
        missing = sorted(in_rules - names)
        if unknown:
            errors.append(f"{doc}: в таблице агенты, которых нет в хабе: {unknown}")
        if missing:
            errors.append(f"{doc}: в таблице нет агентов из rules.json: {missing}")
    if checked == 0:
        errors.append("check_agent_docs_match_rules: ни один документ из AGENT_DOCS не прочитан")
    if not errors:
        print(f"[PASS] GEMINI.md / AGENTS.md / RULES.md ({checked} док.): таблицы агентов совпадают с rules.json")
    return errors, warnings


def check_no_hardcoded_paths() -> list[str]:
    """Пути пользователей и Диска задаются только в bridge_config.py (этап 1 ROADMAP).

    Ищет строковые константы кода (не комментарии и не docstring) вида C:\\Users\\... и G:\\Мой диск
    во всех .py репозитория мостов. Данные для тестов помечаются ``# path-ok`` в той же строке.
    """
    import ast
    import re

    rx = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]|G:[\\/]+Мой диск", re.I)
    skip = {"work", "log", "messages", "messages_test_archive", "state", "active", "locks", "__pycache__", ".git"}
    errors: list[str] = []
    checked = 0
    for path in sorted(BRIDGE_ROOT.rglob("*.py")):
        rel = path.relative_to(BRIDGE_ROOT)
        if skip & set(rel.parts) or rel.as_posix() == "bridge_config.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            errors.append(f"{rel}: не разбирается ({exc})")
            continue
        checked += 1
        docstrings = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if (isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and body
                    and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)):
                docstrings.add(id(body[0].value))
        lines = text.splitlines()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
                    and rx.search(node.value)):
                line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
                if "path-ok" not in line:
                    errors.append(f"вписанный путь в {rel}:{node.lineno} — перенесите в bridge_config.py")
    if not errors:
        print(f"[PASS] пути: {checked} файлов .py без вписанных C:\\Users и G:\\ (всё в bridge_config.py)")
    return errors


def check_no_secrets_in_git() -> list[str]:
    """В репозитории мостов (ai-agent-bridge) нет файлов-секретов и вписанных в код ключей/паролей.

    Секреты живут в Desktop\\api_keys.json (local_secrets.get_secret), cookies и токены соцсетей —
    в корне agent_media; в репозиторий мостов они не попадают (.gitignore).
    """
    import re

    errors: list[str] = []
    if not (BRIDGE_ROOT / ".git").exists():
        return [f"{BRIDGE_ROOT} не git-репозиторий"]
    try:
        tracked = subprocess.run(
            ["git", "-C", str(BRIDGE_ROOT), "-c", "core.quotepath=false", "ls-files"],
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
        ).stdout.splitlines()
    except Exception as exc:  # noqa: BLE001
        return [f"git ls-files не выполнился: {exc}"]
    bad_name = re.compile(r"(cookies[^/]*\.(json|txt)|_session\.json|token[^/]*\.(json|pickle)|client_secret|"
                          r"credentials[^/]*\.json|api_keys|(^|/)\.env$|\.bak)", re.I)
    for name in tracked:
        if bad_name.search(name):
            errors.append(f"в git попал файл-секрет: {name}")
    bad_text = re.compile(
        r"(\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"           # токен Telegram-бота
        r"|AIza[0-9A-Za-z_-]{35}"                     # ключ Google
        r"|\bsk-[A-Za-z0-9_-]{24,}"                   # ключи вида sk-...
        r"|\bsk_[0-9a-f]{40,}"                        # ElevenLabs
        r"|password\s*=\s*[\"'][^\"'\s{}$<]{6,}[\"']"  # пароль строкой в коде
        r"|_PASS\s*=\s*[\"'][^\"'\s{}$<]{6,}[\"'])"
    )
    for name in tracked:
        if not name.endswith((".py", ".js", ".mjs", ".md", ".bat", ".vbs", ".ps1", ".sh", ".yml", ".yaml", ".toml", ".json", ".html")):
            continue
        try:
            text = (BRIDGE_ROOT / name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for ln, line in enumerate(text.splitlines(), 1):
            if bad_text.search(line) and "get_secret" not in line:
                errors.append(f"похоже на секрет в коде: {name}:{ln} (значение не выводится)")
    if not errors:
        print(f"[PASS] секреты: в git ({len(tracked)} файлов) нет файлов-секретов и вписанных ключей")
    return errors


def check_free_tier_accounts() -> list[str]:
    """Аккаунты без подписки: Gemini — Hydrogen в режиме «Задача» после платных; Flow — долгое остывание без кредитов."""
    errors: list[str] = []
    import gemini_bridge as gb
    import flow_bridge as fb
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        rules_tmp = tmp / "rules.json"
        rules_tmp.write_text(json.dumps({"accounts": {
            "argon": 6,
            "no_subscription_emails": ["free0@example.com"],
            "argon_list": [
                {"index": 0, "email": "free0@example.com"},
                {"index": 3, "email": "free3@example.com", "has_subscription": False},
                {"index": 5, "email": "paid5@example.com", "has_subscription": True},
                {"index": 6, "email": "paid6@example.com", "has_subscription": True},
                {"index": 8, "email": "off8@example.com", "has_subscription": False, "disabled": True},
            ],
        }}), encoding="utf-8")
        with patch.object(gb, "RULES_PATH", rules_tmp), \
             patch.object(gb, "ARGON_COOLDOWN_PATH", tmp / "argon_cooldown.json"):

            # 1. Классификация и очередь: платные (сначала аккаунт по умолчанию), затем бесплатные, без отключённых
            if gb._argon_free_account_indices() != {0, 3}:
                errors.append(f"_argon_free_account_indices: {gb._argon_free_account_indices()!r}, ожидалось {{0, 3}}")
            order = gb._load_argon_account_order(None)
            if order != [6, 5, 0, 3]:
                errors.append(f"Очередь аккаунтов: {order!r}, ожидалось [6, 5, 0, 3]")

            # 2. Баннеры: на бесплатном (цель — Hydrogen) «переключено на Hydrogen» — не сброс; Flash и лимит — сброс
            hy = gb.GEMINI_WEB_FREE_TIER_PREFERENCE
            for t in ("Switched to Hydrogen", "Сейчас используется Gemini 4 Hydrogen"):
                if gb._banner_downgrade_reason(t, hy):
                    errors.append(f"На Hydrogen-аккаунте ложный сброс по баннеру: {t!r}")
                if not gb._banner_downgrade_reason(t, None):
                    errors.append(f"На платном аккаунте переход на Hydrogen не распознан: {t!r}")
            for t in ("Модель переключилась на Flash", "Вы достигли дневного лимита",
                      "Переключено на Hydrogen | Вы достигли дневного лимита"):
                if not gb._banner_downgrade_reason(t, hy):
                    errors.append(f"На Hydrogen-аккаунте пропущен сброс/лимит: {t!r}")

            # 3. Запуск: платные не ответили → бесплатный получает Hydrogen; лимит бесплатного → остывание 180 мин
            class _PWCtx:
                async def __aenter__(self):
                    class _Ch:
                        async def connect_over_cdp(self, _u):
                            return object()

                    class _P:
                        chromium = _Ch()
                    return _P()

                async def __aexit__(self, *a):
                    return False

            def _bridge(behaviour):
                seen = []
                br = gb.GeminiDesktopBridge()
                br.get_gemini_page = lambda _b: asyncio.sleep(0, result=object())
                br._acquire_bridge_page = lambda *_a, **_k: asyncio.sleep(0, result=object())

                async def _single(page, prompt, account_index, new_task_session, timeout_seconds):
                    seen.append((account_index, br._model_preference, br._free_tier_account))
                    return behaviour(account_index)
                br._execute_single_account = _single
                return br, seen

            def _paid_fail(idx):
                if idx in (5, 6):
                    raise gb.ArgonModelUnavailableError("нет Neon/Carbon/Argon")
                if idx == 0:
                    raise gb.ArgonDowngradedError("Уведомление Gemini: Вы достигли дневного лимита")
                return f"OK{idx}"

            gb.ARGON_COOLDOWN_PATH.unlink(missing_ok=True)
            br, seen = _bridge(_paid_fail)
            with patch.object(gb, "async_playwright", lambda: _PWCtx()):
                out = asyncio.run(br.execute_task_unlocked("ping", timeout_seconds=300, model="neon"))
            want = [(6, gb.GEMINI_WEB_MODEL_PREFERENCE, False), (5, gb.GEMINI_WEB_MODEL_PREFERENCE, False),
                    (0, hy, True), (3, hy, True)]
            if out != "OK3" or seen != want:
                errors.append(f"Переход на бесплатный Hydrogen: {seen!r} → {out!r}")
            if br.last_run_info != {"account_index": 3, "model": "hydrogen", "free_tier": True}:
                errors.append(f"last_run_info не говорит, что ответил бесплатный Hydrogen: {br.last_run_info!r}")
            cds = gb._read_argon_cooldowns()
            left0 = float((cds.get("0") or {}).get("until", 0)) - time.time()
            left5 = float((cds.get("5") or {}).get("until", 0)) - time.time()
            if not (170 * 60 < left0 <= 180 * 60):
                errors.append(f"Лимит бесплатного аккаунта: ожидалось остывание ~180 мин, осталось {left0 / 60:.0f} мин")
            if not (50 * 60 < left5 <= 60 * 60):
                errors.append(f"Платный без модели: ожидалось остывание ~60 мин, осталось {left5 / 60:.0f} мин")

            # allow_free_tier=False: бесплатные не трогаются вовсе
            gb.ARGON_COOLDOWN_PATH.unlink(missing_ok=True)
            br2, seen2 = _bridge(_paid_fail)
            with patch.object(gb, "async_playwright", lambda: _PWCtx()):
                try:
                    asyncio.run(br2.execute_task_unlocked("ping", timeout_seconds=300, allow_free_tier=False))
                    errors.append("allow_free_tier=False: ожидалась ошибка, все платные не ответили")
                except RuntimeError:
                    pass
            if [s[0] for s in seen2] != [6, 5]:
                errors.append(f"allow_free_tier=False всё равно пробовал бесплатные: {seen2!r}")

            # 4. Без режима «Задача» на бесплатном аккаунте запрос не уходит (иначе ответила бы Flash)
            br3 = gb.GeminiDesktopBridge()
            br3._free_tier_account = True
            br3._model_preference = hy
            sent = []

            async def _no_task(*_a, **_k):
                return False

            async def _noop(*_a, **_k):
                return None

            async def _model_ok(*_a, **_k):
                sent.append("ensure_argon")
                return True
            br3._ensure_task_mode = _no_task
            br3.switch_account = _noop
            br3.auto_dismiss_dialogs = _noop
            br3._enable_background_emulation = _noop
            br3.ensure_argon = _model_ok
            with patch.object(gb, "_restore_if_minimized_sync", lambda: None), \
                 patch.object(gb, "_argon_profile_window_state", lambda: "visible"):
                try:
                    asyncio.run(br3._execute_single_account(object(), "ping", 0, False, 60))
                    errors.append("Бесплатный аккаунт без режима «Задача»: запрос ушёл")
                except gb.ArgonModelUnavailableError:
                    pass
                except Exception as exc:
                    errors.append(f"Бесплатный аккаунт без режима «Задача»: не та ошибка {type(exc).__name__}: {exc}")
            if sent:
                errors.append("Бесплатный аккаунт без режима «Задача»: модель выбиралась до проверки режима")

    # 5. Flow: «кончились кредиты» распознаётся для долгого остывания бесплатного аккаунта
    for reason in ("На аккаунте a@b закончились кредиты или недоступен Flow.",
                   "На аккаунте a@b закончились кредиты/лимит Flow (Out of credits)."):
        if not fb._FLOW_CREDITS_RE.search(reason):
            errors.append(f"flow_bridge: причина без кредитов не распознана: {reason!r}")
    if fb.FLOW_FREE_NO_CREDITS_COOLDOWN_MIN < 12 * 60:
        errors.append("flow_bridge: бесплатный аккаунт без кредитов остывает меньше 12 ч")

    if not errors:
        print("[PASS] free_tier: бесплатные аккаунты — Hydrogen в режиме «Задача» после платных, Flow без кредитов остывает сутки")
    return errors


_SETUP_SANDBOX_FILES = ("CLAUDE_JSON", "ANTIGRAVITY_MCP_CONFIG", "HERMES_CONFIG", "CODEX_CONFIG", "CODEX_JIO_HOME", "STARTUP_VBS", "DESKTOP_HUB_BAT", "DESKTOP_SHOW_BAT",
                        "OWNER_GEMINI_MD", "JIO_GEMINI_MD", "AGENTS_MD", "PYTHON_PATH_FILE")


def _setup_sandbox_child() -> None:
    """Запускается в отдельном процессе с BRIDGE_* на временные файлы (см. check_bridge_setup_sandbox)."""
    import bridge_config as c
    import bridge_setup as bs

    assert all(str(getattr(c, n)).startswith(os.environ["SETUP_SANDBOX"]) for n in _SETUP_SANDBOX_FILES), \
        "песочница: bridge_config смотрит не во временную папку"
    old = r"C:\Users\Owner\Desktop\agent_media\agent_hub\hub_mcp.py"  # path-ok
    c.CLAUDE_JSON.write_text(json.dumps({
        "numStartups": 7, "projects": {"x": {"history": [old]}},
        "mcpServers": {"rea": {"command": "node", "args": ["rea.mjs"]},
                       "team_bridge": {"command": "python", "args": [old], "note": "keep"}}}), encoding="utf-8")
    c.ANTIGRAVITY_MCP_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    c.ANTIGRAVITY_MCP_CONFIG.write_text(json.dumps({"mcpServers": {"miro": {"url": "https://mcp.miro.com/"}}}),
                                        encoding="utf-8")
    c.HERMES_CONFIG.write_text("model: x\nmcp_servers:\n  other:\n    command: a\n  agent_hub:\n    args:\n"
                               f"    - {old}\n    command: python\n    enabled: false\nmemory:\n  keep: 1\n",
                               encoding="utf-8")
    c.CODEX_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    c.CODEX_CONFIG.write_text('model = "m"\n\n[mcp_servers.agent_hub]\ncommand = "old"\n\n[mcp_servers.agent_hub.env]\nA = "1"\n\n'
                              "[mcp_servers.agent_hub_2]\ncommand = 'x'\n\n[desktop]\nkeep = true\n", encoding="utf-8")
    c.CODEX_JIO_HOME.mkdir(parents=True)
    c.OWNER_GEMINI_MD.parent.mkdir(parents=True, exist_ok=True)
    c.OWNER_GEMINI_MD.write_text("# Правила\n\n## Кто кому пишет\nтекст\n\n" + bs.LEGACY_HEADING
                                   + "\nстарый раздел\n\n## Хвост\nостаётся\n", encoding="utf-8")
    c.JIO_GEMINI_MD.parent.mkdir(parents=True, exist_ok=True)
    c.JIO_GEMINI_MD.write_text("старая копия", encoding="utf-8")
    c.AGENTS_MD.parent.mkdir(parents=True, exist_ok=True)
    c.AGENTS_MD.write_text(f"мост: {old}\n", encoding="utf-8")
    c.STARTUP_VBS.parent.mkdir(parents=True, exist_ok=True)
    c.STARTUP_VBS.write_text("old", encoding="utf-8")

    from unittest.mock import patch
    c_jio, c_py = c.JIO_HOME, c.PYTHON_EXE
    c.JIO_HOME, c.PYTHON_EXE = Path(os.environ["SETUP_SANDBOX"], "Jio"), Path(sys.executable)
    c.JIO_HOME.mkdir()
    for acl, bad in ((r"x PC\Owner:(I)(F)", True), (r"x PC\Jio:(I)(M)", False), (r"x PC\Jio:(I)(OI)(CI)(RX)", False),
                     (r"x PC\Jio:(DENY)(RX)", True), (r"x PC\Jio2:(F)", True)):
        with patch.object(bs, "_icacls", lambda _p: acl):
            assert bool(bs._jio_access_check()) == bad, f"права Jio: {acl}"
    c.JIO_HOME, c.PYTHON_EXE = c_jio, c_py
    bs._jio_access_check = lambda: []  # дальше проверяются файлы песочницы, а не права на этом ПК

    before = {f.point for f in bs.doctor(verbose=False)}
    want = {"claude_mcp", "antigravity_mcp", "hermes_mcp", "codex_mcp", "gemini_md", "agent_tables", "python_path", "startup_vbs", "desktop_bat",
            "stale_paths"}
    assert want <= before, f"доктор не заметил: {sorted(want - before)}"
    dry = bs.install(dry_run=True, verbose=False)
    assert dry and bs.doctor(verbose=False), "dry-run не должен ничего менять"
    bs.install(verbose=False)
    left = bs.doctor(verbose=False)
    assert [f.point for f in left] == ["stale_paths"], f"после install осталось: {left}"
    assert str(c.AGENTS_MD) in left[0].problem, left  # AGENTS.md install не правит — только сообщает
    assert bs.install(verbose=False) == [], "повторный install что-то изменил"

    cj = json.loads(c.CLAUDE_JSON.read_text(encoding="utf-8"))
    assert cj["numStartups"] == 7 and cj["projects"]["x"]["history"] == [old], "задеты чужие ключи .claude.json"
    assert cj["mcpServers"]["rea"] == {"command": "node", "args": ["rea.mjs"]}, "задет чужой сервер"
    assert cj["mcpServers"]["team_bridge"]["note"] == "keep", "потеряно поле записи team_bridge"
    assert "miro" in json.loads(c.ANTIGRAVITY_MCP_CONFIG.read_text(encoding="utf-8"))["mcpServers"]
    import yaml
    hy = yaml.safe_load(c.HERMES_CONFIG.read_text(encoding="utf-8"))
    assert hy["model"] == "x" and hy["memory"] == {"keep": 1} and hy["mcp_servers"]["other"] == {"command": "a"}
    cx = bs._toml(c.CODEX_CONFIG.read_text(encoding="utf-8"))
    assert cx["model"] == "m" and cx["desktop"] == {"keep": True} and cx["mcp_servers"]["agent_hub_2"] == {"command": "x"}, cx
    assert cx["mcp_servers"]["agent_hub"]["env"]["HUB_SENDER"] == "codex", cx
    second = bs._toml((c.CODEX_JIO_HOME / "config.toml").read_text(encoding="utf-8"))
    assert second["mcp_servers"]["agent_hub"]["env"]["HUB_SENDER"] == "codex_jio", second
    gm = c.OWNER_GEMINI_MD.read_text(encoding="utf-8")
    assert gm.count(bs.BEGIN) == 1 and "старый раздел" not in gm and gm.endswith("## Хвост\nостаётся\n"), gm[-200:]
    assert c.JIO_GEMINI_MD.read_bytes() == c.OWNER_GEMINI_MD.read_bytes()
    assert gm.count("agents-table:begin") == 1 and "| " + ", ".join(f"`{n}`" for n in __import__("agents").discover() if n in __import__("hub").EXECUTE_ONLY) + " | никому" in gm, "таблица не построена"
    assert c.STARTUP_VBS.read_bytes().startswith(b"\xff\xfe"), "vbs должен быть UTF-16 с BOM"
    assert any(b.name.endswith("claude_json_file") for b in c.SETUP_BACKUP_DIR.rglob("*")), \
        "нет копии прежнего .claude.json"

    # Порча после установки снова видна доктору.
    c.HERMES_CONFIG.write_text(c.HERMES_CONFIG.read_text(encoding="utf-8").replace("enabled: true", "enabled: false"),
                               encoding="utf-8")
    assert {f.point for f in bs.doctor(verbose=False)} >= {"hermes_mcp"}, "порча Hermes не замечена"
    print("SETUP_SANDBOX_OK")


def check_bridge_setup_sandbox() -> list[str]:
    """bridge_setup: доктор ловит порчу каждой точки, install чинит, не трогает чужие ключи и идемпотентен."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, SETUP_SANDBOX=tmp, BRIDGE_BACKUP_TASK_NAME="",
                   BRIDGE_SETUP_BACKUP_DIR=os.path.join(tmp, "backups"), PYTHONIOENCODING="utf-8")
        for n in _SETUP_SANDBOX_FILES:
            env[f"BRIDGE_{n}"] = os.path.join(tmp, n.lower(), "file")
            os.makedirs(os.path.join(tmp, n.lower()), exist_ok=True)
        res = subprocess.run([sys.executable, "-c", "import bridge_audit_tests as t; t._setup_sandbox_child()"],
                             cwd=str(HUB_DIR), env=env, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=120)
    if "SETUP_SANDBOX_OK" not in res.stdout:
        return [f"bridge_setup в песочнице: {(res.stderr or res.stdout).strip()[-800:]}"]
    print("[PASS] bridge_setup: доктор ловит порчу всех точек, install чинит и не трогает чужое")
    return []


def check_jio_models_and_quota() -> list[str]:
    """Модель Jio: основная без вопросов, другая — с причиной и при живом лимите; пустой лимит — отказ сразу."""
    from unittest.mock import patch

    import antigravity_client as ac
    import hub
    import jio_models as jm

    errors: list[str] = []
    rules = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))
    s = jm.settings(rules)
    strong, light = "gemini-4-neon-high", "gemini-helium-low"
    why = "Helium дважды ошибся в этой задаче, нужна трудная отладка"
    if s["default"] != "gemini-helium-xhigh" or hub.ANTIGRAVITY_MODEL != s["default"] or ac.JIO_MODEL != s["default"]:
        errors.append(f"основная модель Jio: rules={s['default']}, hub={hub.ANTIGRAVITY_MODEL}, client={ac.JIO_MODEL}")

    def q(g5, gw):  # ответ Antigravity; нулевой остаток он присылает без числа
        def b(i, left):
            return {"bucketId": i, "resetTime": "2030-01-01T10:00:00Z", **({"remainingFraction": left} if left else {})}
        return jm.parse_quota({"response": {"groups": [{"buckets": [b("gemini-weekly", gw), b("gemini-5h", g5)]}]}})

    def refused(fn, *a, **kw) -> str:
        try:
            fn(*a, **kw)
            return ""
        except jm.ModelChoiceError as exc:
            return str(exc)

    if jm.check_choice(None, None, rules=rules) is not None or jm.check_choice(s["default"], None, rules=rules) is not None:
        errors.append("основная модель не должна требовать причины")
    if jm.check_choice(strong, why, rules=rules) != strong or jm.check_choice(strong, None, need_reason=False, rules=rules) != strong:
        errors.append("модель с причиной (или от человека) должна приниматься")
    for m, e, r, want in ((None, "low", None, light), ("helium", "medium", None, "gemini-helium-medium"), ("helium", None, None, None),
                          (None, "xhigh", None, None), ("carbon", None, why, "gemini-4-carbon-high"),
                          ("carbon", "low", why, "gemini-4-carbon-low"), ("neon", "xhigh", why, "gemini-4-neon-xhigh"),
                          ("gemini-4-carbon-medium", None, why, "gemini-4-carbon-medium")):
        if jm.check_choice(m, r, e, rules=rules) != want:
            errors.append(f"выбор {m}/{e} → {jm.check_choice(m, r, e, rules=rules)}, ожидалось {want}")
    for m, e, r in ((strong, None, None), ("carbon", "low", None), ("neon", None, "важно"), ("gemini-3-flash", None, why),
                    ("claude-sonnet-5-5-high", None, why), ("carbon", "xhigh", why), ("helium", "max", None), (strong, "low", why)):
        if not refused(jm.check_choice, m, r, e, rules=rules):
            errors.append(f"выбор должен быть отклонён: {m}/{e}, причина {r!r}")
    if any(i.startswith("claude") for i in ac.JIO_CHOICES) or "gemini-4-carbon-low" not in ac.JIO_CHOICES:
        errors.append(f"разрешённые модели Jio: {ac.JIO_CHOICES}")

    for quota, model, ok in ((q(1, 1), None, True), (q(0, .46), None, False), (q(.5, 0), None, False), (q(.1, .9), None, True),
                             (q(.1, .9), strong, False), (q(.1, .9), light, True), (q(.5, .5), strong, True),
                             (q(0, .46), light, False), (None, strong, True)):
        text = refused(jm.check_budget, model, quota, rules)
        if bool(text) is ok:
            errors.append(f"check_budget({model}, {quota}) → {text or 'разрешено'}")
        if text and hub.failures.classify(text).kind != "quota":
            errors.append(f"отказ по лимиту не распознан как quota: {text}")
    if ac._model_problem({"m": {"quotaInfo": {"resetTime": "2030-01-01T10:00:00Z"}}}, "m") is None:
        errors.append("quotaInfo без remainingFraction — это нулевой остаток")
    rep = jm.report(q(0, .46), True, rules)
    if "5 часов 0%" not in rep or "неделя 46%" not in rep or "carbon (low/medium/high" not in rep:
        errors.append(f"jio_quota: {rep}")
    for text in (jm.report(None, True, rules), jm.report(None, False, rules)):
        if s["default"] not in text:
            errors.append("jio_quota без связи с Jio не должен падать")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dirs = [patch.object(hub.owner(n), n, str(tmp / n)) for n in ("LOG_DIR", "MSG_DIR", "ACTIVE_DIR")]
        for p in dirs:
            p.start()
        try:
            def ask(used, **kw):
                with patch.object(ac, "run_subagent_ex", return_value=("ОТВЕТ", used)) as run:
                    try:
                        return asyncio.run(hub.ask("antigravity", "задача", depth=1, **kw)), run
                    except hub.HubError as exc:
                        return f"отказ: {exc}", run
            out, run = ask(strong, sender="claude", model=strong, model_reason=why)
            if out != "ОТВЕТ" or run.call_args.args[1] != strong:
                errors.append(f"hub.ask не передал выбранную модель: {out}, {run.call_args}")
            out, run = ask(light, sender="claude", effort="low")
            if out != "ОТВЕТ" or run.call_args.args[1] != light:
                errors.append(f"hub.ask не передал уровень рассуждений: {out}, {run.call_args}")
            out, run = ask(s["default"], sender="claude", model=strong, model_reason=why)
            if "недоступна, ответила" not in out:
                errors.append("замена выбранной модели должна быть видна в ответе")
            for sender, want in (("claude", False), ("antigravity_main", False), ("owner", True)):
                out, run = ask(strong, sender=sender, model=strong)
                if run.called is not want:
                    errors.append(f"модель без причины от {sender}: {out}")
            out, run = ask(strong, sender="claude", model=strong, model_reason=why, conversation_id="c1")
            if run.called or "не меняется" not in out:
                errors.append("в существующем чате модель менять нельзя")
            log = "".join(f.read_text(encoding="utf-8") for f in (tmp / "LOG_DIR").glob("*.jsonl"))
            if why not in log:
                errors.append("причина выбора модели не попала в журнал")
        finally:
            for p in dirs:
                p.stop()

        # Запуск при пустом лимите не создаёт чат; лимит кончился посреди задачи — отказ, а не ожидание до конца срока
        env = {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1", "ANTIGRAVITY_CSRF_TOKEN": "t"}
        clock = [1000.0]
        with patch.object(ac, "ensure_jio_running", return_value=env), patch.object(ac, "LANG_SERVER_EXE", sys.executable), \
             patch.object(ac, "_read_model_catalog", return_value=None), patch.object(ac, "JIO_APP_DATA_DIR", td), \
             patch.object(ac, "_start_conversation", return_value=("c9", s["default"])) as start, \
             patch.object(ac, "time", types.SimpleNamespace(time=lambda: clock[0], sleep=lambda d: clock.__setitem__(0, clock[0] + d))):
            with patch.object(jm, "read_quota", return_value=q(0, .4)):
                if not refused(ac.run_subagent_ex, "x") or start.called:
                    errors.append("при пустом лимите чат создавать нельзя")
            with patch.object(jm, "read_quota", side_effect=[q(.2, .4), q(0, .4)]):
                text = refused(ac.run_subagent_ex, "x", timeout=1500)
                if "c9" not in text or clock[0] - 1000 > 200:
                    errors.append(f"лимит кончился в середине: {text!r}, прошло {clock[0] - 1000:.0f} с")
            with patch.object(jm, "read_quota", return_value=q(1, 1)):
                try:
                    ac.run_subagent_ex("x", timeout=300)
                    errors.append("истёкшее ожидание без ответа не должно считаться ответом")
                except RuntimeError as exc:
                    if hub.failures.classify(str(exc)).kind != "timeout":
                        errors.append(f"ожидание без ответа: {exc}")
    if not errors:
        print("[PASS] модели Jio: основная Helium, выбор с причиной, лимиты, отказ без пустого ожидания")
    return errors


def check_onboarding_and_rights() -> list[str]:
    """Установка на чужом ПК: ответы человека → правила, отказы по ним, вторая копия не трогает первую, сайты не пишут службе."""
    from unittest.mock import patch

    import bridge_config as c
    import bridge_control as bc
    import bridge_onboard as ob
    import bridge_setup as bs
    import hub
    import pc_bridge_service as svc

    errors: list[str] = []
    base = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))
    found = {"agents": {a: "x" for a in ob.SENDERS + ob.WORKERS}, "antigravity_second_user": False,
             "python": {"path": "py.exe"}, "desktop_dir": "D"}

    def ok(sender, target, rules, depth=1) -> bool:
        try:
            hub.check_route(sender, target, depth, rules)
            return True
        except hub.HubError:
            return False

    def expect(name, ans, table: dict, local_has=()):
        local, rules = ob.build(ans, found, base)
        for (s, t), want in table.items():
            if ok(s, t, rules) is not want:
                errors.append(f"{name}: {s} → {t}, ожидалось {want}")
        for point in local_has:
            if point not in local["INSTALL_SKIP"]:
                errors.append(f"{name}: установка не пропускает {point}")
        hub.who_writes_whom_table(rules)
        return local, rules

    trio = ["claude", "hermes", "deepseek"]
    with patch.object(hub.owner("_count_recent"), "_count_recent", return_value=0):
        expect("только Claude", {"agents": trio}, {
            ("claude", "hermes"): True, ("owner", "hermes"): True, ("hermes", "deepseek"): False, ("hermes", "claude"): False,
            ("claude", "argon"): False, ("claude", "antigravity"): False}, ("antigravity_mcp", "gemini_md", "claude:gemini_desktop"))
        expect("все", {"agents": trio + ["argon"], "rights": "everyone"}, {
            ("hermes", "deepseek"): True, ("hermes", "argon"): True, ("argon", "hermes"): False, ("hermes", "claude"): False})
        _l, rules = expect("по списку", {"agents": trio, "rights": "custom", "custom_rights": {"claude": ["hermes"], "hermes": []},
                                         "claude_inbound": ["hermes"], "max_depth": 1}, {
            ("claude", "hermes"): True, ("claude", "deepseek"): False, ("hermes", "claude"): True, ("deepseek", "claude"): False})
        if ok("hermes", "claude", rules, depth=2):
            errors.append("max_depth из ответов не действует")
        local, _r = ob.build({"agents": ["claude", "antigravity"], "antigravity_shared": True}, found, base)
        if not local["ANTIGRAVITY_SHARED"]:
            errors.append("единственный Antigravity должен работать в общем режиме")
        _l, r = ob.build({"agents": ["claude", "codex"], "rights": "everyone"}, found, base)
        text = json.dumps(r["agent_guide"], ensure_ascii=False)
        local, r2 = ob.build({"agents": ["claude", "codex", "codex_jio", "vids", "voice"], "voice_engine": "elevenlabs"}, found, base)
        if {"codex_jio", "vids", "voice"} & set(r2["disabled_agents"]) or "music" not in r2["disabled_agents"] or not ok("claude", "vids", r2) \
                or ok("claude", "music", r2) or not local["CODEX_JIO_HOME"].endswith(".codex-2") or local["VOICE_ENGINE"] != "elevenlabs":
            errors.append(f"второй Codex и медиа по выбору: {r2['disabled_agents']} {local}")
        if not {"codex_jio", "vids", "music", "voice"} <= set(r["disabled_agents"]) or not {"hermes"} <= set(r["disabled_agents"]) or "codex" in r["disabled_agents"]:
            errors.append(f"установка с одним Codex: выключены {r['disabled_agents']}")
        if "luna" not in text or any(n in text for n in ("codex_jio", "hermes", "antigravity", "vids", "бесплатный")):
            errors.append(f"таблица задач не под этот ПК: {text}")
        import codex_models
        if "codex_jio" in codex_models.choices_help(r) or "codex_jio" not in codex_models.choices_help(base):
            errors.append("подсказка о моделях не учитывает второй Codex")
        if ok("hermes", "claude", base):
            errors.append("без open_inbound писать Claude Code нельзя")
    for bad in ({"agents": []}, {"agents": ["kimi"]}, {"agents": trio, "max_depth": 0}, {"agents": trio, "rights": "all"},
                {"agents": trio, "rights": "custom", "custom_rights": {"hermes": ["flow"]}},
                {"agents": trio + ["flow"], "rights": "custom", "custom_rights": {"flow": ["hermes"]}},
                {"agents": trio, "claude_inbound": ["argon"]}, {"agents": ["claude", "codex_jio"]},
                {"agents": ["claude", "voice"], "voice_engine": "x"}):
        try:
            ob.build(bad, found, base)
            errors.append(f"ответы должны быть отклонены: {bad}")
        except ob.AnswerError:
            pass
    ids = [q["id"] for q in ob.questions({**found, "agents": {**found["agents"], "antigravity": "x"}})]
    if not {"agents", "rights", "custom_rights", "claude_inbound", "antigravity_shared", "google_account", "codex_second", "voice_engine"} <= set(ids):
        errors.append(f"вопросы установки неполные: {ids}")

    root = str(c.BRIDGE_ROOT)
    for cmd, want in ((f'"C:\\Py 3\\python.exe" "{root}\\agent_hub\\hub_mcp.py"', "hub_mcp.py"), ("python hub_mcp.py", "hub_mcp.py"),
                      (f"C:\\Py\\python.exe {root}\\agent_hub\\hub_mcp.py", "hub_mcp.py"),
                      ('"C:\\Py\\python.exe" "D:\\other copy\\agent_hub\\hub_mcp.py"', None)):
        if bc.script_of(bc.Proc(1, 0, "python.exe", 0, cmd)) != want:
            errors.append(f"script_of: {cmd}")

    with tempfile.TemporaryDirectory() as tmp:
        other = Path(tmp, "other", "agent_hub")
        other.mkdir(parents=True)
        (other / "hub_mcp.py").write_text("", encoding="utf-8")
        conf = Path(tmp, "mcp.json")
        none = Path(tmp, "none")
        with patch.object(c, "ANTIGRAVITY_MCP_CONFIG", conf), patch.object(c, "CLAUDE_JSON", none), \
             patch.object(c, "HERMES_CONFIG", none), patch.object(c, "CODEX_CONFIG", none), \
             patch.object(c, "STARTUP_VBS", none):
            for script, want in ((other / "hub_mcp.py", 1), (other / "gone.py", 0), (HUB_DIR / "hub_mcp.py", 0)):
                conf.write_text(json.dumps({"mcpServers": {"a": {"args": [str(script)]}}}, ensure_ascii=False), encoding="utf-8")
                if len(bs.foreign_copies()) != want:
                    errors.append(f"foreign_copies: {script.name} — {bs.foreign_copies()}")
            conf.write_text("", encoding="utf-8")
            if bs._load_json(conf) != {}:
                errors.append("пустой mcp_config.json должен читаться как {}")

    for headers, want in (({}, True), ({"Host": "127.0.0.1:8767"}, True), ({"Origin": "https://evil.example"}, False),
                          ({"Origin": "null"}, False), ({"Host": "evil.example:8767"}, False),
                          ({"Sec-Fetch-Site": "cross-site", "Host": "127.0.0.1:8767"}, False),
                          ({"Origin": "http://127.0.0.1:8767", "Host": "127.0.0.1:8767"}, True)):
        if svc.local_request(headers) is not want:
            errors.append(f"local_request({headers}) ≠ {want}")
    if not errors:
        print("[PASS] установка на чужом ПК: вопросы, права, защита второй копии, запросы с сайтов")
    return errors


def check_bridge_setup_doctor() -> list[str]:
    """Настоящий ПК: все точки подключения мостов в порядке (иначе — python bridge_setup.py install)."""
    sys.path.insert(0, str(BRIDGE_ROOT))
    import bridge_setup

    found = bridge_setup.doctor(verbose=False)
    if found:
        return [f"доктор: [{f.point}] {f.problem} — запустите bridge.ps1 install" for f in found]
    print("[PASS] доктор: все точки подключения мостов в порядке")
    return []


def check_bridge_runtime_and_control() -> list[str]:
    """Этап 3: «старый код», вывод о пропаже службы, таблица status и решения restart (на подставных процессах)."""
    from unittest.mock import patch

    sys.path.insert(0, str(BRIDGE_ROOT))
    import bridge_control as bc
    import bridge_runtime as rt

    errors: list[str] = []

    # bridge_runtime
    if not rt.is_stale(100.0, 200.0) or rt.is_stale(200.0, 150.0):
        errors.append("is_stale: процесс до правки кода должен быть старым, после — свежим")
    hb = {"pid": 4242, "started_at": 1000.0, "last_beat": 1500.0}
    if rt.previous_run_verdict(None) is not None:
        errors.append("previous_run_verdict: без пульса нечего сообщать")
    v = rt.previous_run_verdict(dict(hb, stopped="остановлена командой bridge stop"), alive=lambda *a: False)
    if not v or "остановлена командой bridge stop" not in v:
        errors.append(f"previous_run_verdict: записанная причина не показана: {v}")
    v = rt.previous_run_verdict(hb, alive=lambda *a: False)
    if not v or "без записи" not in v:
        errors.append(f"previous_run_verdict: пропажа без записи не замечена: {v}")
    if rt.previous_run_verdict(hb, alive=lambda pid, started: started == 1000.0) is not None:
        errors.append("previous_run_verdict: живой процесс не должен считаться пропавшим")
    if rt.pid_alive(os.getpid(), started_at=1.0):
        errors.append("pid_alive: занятый другим процессом номер PID не должен считаться прежней службой")

    # build_report на подставных процессах
    code_t = 1_000_000.0
    P = bc.Proc
    claude = P(10, 1, "claude.exe", 1.0, "claude")
    jio_ls = P(20, 1, "language_server_windows_x64.exe", 1.0, r"C:\Public\Antigravity_Jio_Bin\ls.exe")
    main_ls = P(30, 1, "language_server_windows_x64.exe", 1.0, r"C:\Antigravity\ls.exe")
    svc_old = P(40, 1, "python.exe", code_t - 50, "python pc_bridge_service.py")
    tb_old = P(41, 10, "python.exe", code_t - 50, "python claude_unified_mcp.py")
    gd_new = P(42, 10, "python.exe", code_t + 50, "python gemini_desktop_mcp.py")
    hub_jio_old = P(43, 20, "python.exe", code_t - 50, "python hub_mcp.py")
    hub_main_new = P(44, 30, "python.exe", code_t + 50, "python hub_mcp.py")
    procs = [claude, jio_ls, main_ls, svc_old, tb_old, gd_new, hub_jio_old, hub_main_new]
    with patch.object(rt, "newest_code_file", return_value=(code_t, "x.py")), \
         patch.object(rt, "git_commit", return_value="abc"), \
         patch.object(bc, "service_http", return_value={"ok": True}), \
         patch.object(bc, "_port_open", return_value=False):
        rep = bc.build_report(procs, with_doctor=False, with_jio=False)
        rows = {(r.item, r.detail.split(",")[0]): r.state for r in rep.rows}
        want = {("Служба pc_bridge_service", "PID 40"): "warn",
                ("MCP team_bridge", "Claude Code (claude.exe 10)"): "warn",
                ("MCP gemini_desktop", "Claude Code (claude.exe 10)"): "ok",
                ("MCP agent_hub", "Antigravity Jio"): "warn",
                ("MCP agent_hub", "Antigravity (основной)"): "ok"}
        for k, st in want.items():
            if rows.get(k) != st:
                errors.append(f"status: {k} = {rows.get(k)}, нужно {st}")
        rep2 = bc.build_report(procs + [P(45, 1, "python.exe", code_t + 9, "python pc_bridge_service.py")],
                               with_doctor=False, with_jio=False)
        if not any("копий" in r.detail and r.state == "fail" for r in rep2.rows):
            errors.append("status: две копии службы не отмечены как ошибка")
    with patch.object(rt, "newest_code_file", return_value=(code_t, "x.py")), \
         patch.object(rt, "git_commit", return_value="abc"), \
         patch.object(bc, "service_http", return_value=None), \
         patch.object(bc, "_port_open", return_value=False), \
         patch.object(rt, "read_heartbeat", return_value=dict(hb)), \
         patch.object(rt, "pid_alive", return_value=False):
        rep3 = bc.build_report([claude], with_doctor=False, with_jio=False)
        svc_row = next(r for r in rep3.rows if r.item.startswith("Служба"))
        if svc_row.state != "fail" or "без записи" not in svc_row.detail:
            errors.append(f"status: пропавшая служба без вывода о причине: {svc_row}")

    # restart: что останавливается, а что нет
    import jio_idle
    killed: list[int] = []
    with patch.object(bc, "list_processes", return_value=procs), \
         patch.object(rt, "newest_code_file", return_value=(code_t, "x.py")), \
         patch.object(bc, "_kill", side_effect=killed.append), \
         patch.object(bc, "start_service", return_value=True), \
         patch.object(bc, "stop_service", return_value=1) as stop, \
         patch.object(bc.time, "sleep"), \
         patch.object(jio_idle, "hub_task_running", return_value=True):
        out = bc.restart(dry_run=True, log=lambda *a: None)
        if killed or stop.called:
            errors.append("restart --dry-run что-то остановил")
        if out["service"] != "restart" or out["mcp_stopped"] != [41] or out["jio_restarted"]:
            errors.append(f"restart --dry-run: неверный план {out}")
        out = bc.restart(log=lambda *a: None)
        if killed != [41] or not stop.called or not out["reconnect_claude"]:
            errors.append(f"restart: остановлены {killed}, нужно только старый team_bridge [41] (Jio занят задачей)")
    if not errors:
        print("[PASS] этап 3: старый код, пропажа службы, таблица status, план restart")
    return errors


def check_journal_chain_retention_alerts() -> list[str]:
    """Этап 6: сквозной номер задачи через вложенные пересылки, дерево цепочки, срок хранения, уведомления."""
    import asyncio
    import zipfile
    from unittest.mock import patch

    import alerts
    import hub
    import journal_retention as jr

    errors: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        dirs = {"LOG_DIR": t / "log", "MSG_DIR": t / "messages", "ACTIVE_DIR": t / "active"}
        for d in dirs.values():
            d.mkdir()
        seen_env: dict = {}

        def fake_deepseek(prompt, depth, timeout, cwd, session, model_cfg=None):
            env = hub._child_env("deepseek", depth, cwd)
            seen_env.update(task=env.get("HUB_TASK"), parent=env.get("HUB_PARENT"))
            # DeepSeek во время работы пересылает подзадачу Hermes (в том же процессе — через контекст).
            return "DS:" + hub.ask_sync("hermes", "подзадача", sender="deepseek", timeout=30)

        def fake_hermes(prompt, depth, timeout, cwd, session, model_cfg=None):
            return "HERMES-OK"

        with patch.multiple(hub.owner("LOG_DIR"), **{k: str(v) for k, v in dirs.items()}), \
             patch.object(hub.owner("_ask_deepseek"), "_ask_deepseek", side_effect=fake_deepseek), \
             patch.object(hub.owner("_ask_hermes"), "_ask_hermes", side_effect=fake_hermes), \
             patch.object(hub.owner("on_cooldown"), "on_cooldown", return_value=False), \
             patch.dict(os.environ, {"HUB_TASK": "", "HUB_PARENT": "", "HUB_DEPTH": "", "HUB_CHAIN": ""}):
            out = asyncio.run(hub.ask("deepseek", "главная задача", sender=hub.CLAUDE, timeout=30))
            if "HERMES-OK" not in out:
                errors.append(f"вложенная пересылка не дошла: {out[:200]}")
            sends = [e for e in hub.task_events(seen_env.get("task") or "-") if e.get("event") == "send"]
            root = next((e for e in sends if e.get("to") == "deepseek"), {})
            child = next((e for e in sends if e.get("to") == "hermes"), {})
            if not root or root.get("task") != root.get("id"):
                errors.append(f"корневое сообщение не открыло задачу: {root}")
            if child.get("task") != root.get("id") or child.get("parent") != root.get("id"):
                errors.append(f"подзадача Hermes не привязана к задаче и родителю: {child}")
            if seen_env.get("parent") != root.get("id"):
                errors.append(f"дочернему процессу не передан HUB_PARENT: {seen_env}")
            tree = hub.format_task_chain(child.get("id") or "-")
            lines = tree.splitlines()
            if len(sends) != 2 or "2 сообщ" not in lines[0] or not any(ln.startswith("  - ") and "hermes" in ln for ln in lines):
                errors.append(f"дерево цепочки по номеру подзадачи неверно:\n{tree}")

            # Окружение (процесс, запущенный мостом) и отметка выполняемой задачи (долгоживущий MCP Jio).
            with patch.dict(os.environ, {"HUB_TASK": "T-env", "HUB_PARENT": "P-env"}):
                if hub.resolve_task("deepseek", "m1") != ("T-env", "P-env"):
                    errors.append("resolve_task: не взят HUB_TASK/HUB_PARENT из окружения")
            hub._set_active("antigravity", "m-jio", 2, task="T-jio")
            if hub.resolve_task("antigravity", "m2") != ("T-jio", "m-jio"):
                errors.append("resolve_task: долгоживущий агент не привязан к выполняемой задаче")
            hub._clear_active("antigravity", "m-jio")
            if hub.resolve_task(hub.CLAUDE, "m3") != ("m3", None):
                errors.append("resolve_task: человек/Claude должен начинать новую задачу")

    # Срок хранения
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp)
        (h / "log").mkdir()
        (h / "messages").mkdir()
        now = time.time()
        old_day = time.strftime("%Y-%m-%d", time.localtime(now - 40 * 86400))
        new_day = time.strftime("%Y-%m-%d", time.localtime(now))
        (h / "log" / f"{old_day}.jsonl").write_text('{"a":1}\n', encoding="utf-8")
        (h / "log" / f"daily_audit_{old_day}.md").write_text("старый отчёт", encoding="utf-8")
        (h / "log" / f"{new_day}.jsonl").write_text('{"b":2}\n', encoding="utf-8")
        (h / "log" / "pc_bridge.log").write_text("служба", encoding="utf-8")
        old_msg, new_msg = h / "messages" / "old.md", h / "messages" / "new.md"
        old_msg.write_text("старое", encoding="utf-8")
        new_msg.write_text("новое", encoding="utf-8")
        os.utime(old_msg, (now - 40 * 86400, now - 40 * 86400))
        st = jr.prune(h, now=now)
        left = sorted(x.name for x in (h / "log").iterdir()) + sorted(x.name for x in (h / "messages").iterdir())
        if st["archived"] != 3 or left != sorted([f"{new_day}.jsonl", "pc_bridge.log"]) + ["new.md"]:
            errors.append(f"prune: заархивировано {st['archived']}, осталось {left}")
        zips = {z.name: zipfile.ZipFile(z).namelist() for z in (h / "archive").glob("*.zip")}
        if not any(f"{old_day}.jsonl" in v for v in zips.values()) or not any("old.md" in v for v in zips.values()):
            errors.append(f"prune: в архивах нет старых файлов: {zips}")
        if jr.prune(h, now=now)["archived"] != 0:
            errors.append("prune: повторный запуск снова что-то архивирует")
        for i, month in enumerate(("2025-01", "2025-02")):
            (h / "archive" / f"journal_{month}.zip").write_bytes(os.urandom(700 * 1024))
        st = jr.prune(h, now=now, cap_mb=1)
        if "journal_2025-01.zip" not in st["dropped_archives"] or (h / "archive" / "journal_2025-01.zip").exists():
            errors.append(f"prune: старейший архив сверх предела не удалён: {st['dropped_archives']}")

    # Уведомления
    st: dict = {}
    err = {"event": "result", "status": "error", "from": "deepseek", "to": "hermes", "id": "m1", "task": "T1",
           "answer": "HubError: Hermes не ответил"}
    first = alerts.collect([err], st, now=1000.0)
    again = alerts.collect([err, err], st, now=1000.0 + 60)
    later = alerts.collect([err], st, now=1000.0 + 31 * 60)
    if len(first) != 1 or "T1" not in first[0] or again or len(later) != 1 or "Ещё 2" not in later[0]:
        errors.append(f"alerts: повторы не сгруппированы: {first}, {again}, {later}")
    quiet = [dict(err, **{"from": "telegram"}), dict(err, answer="HubError: Рекурсия: …"),
             {"event": "result", "status": "ok", "to": "x"}]
    if alerts.collect(quiet, {}, now=5000.0):
        errors.append("alerts: сообщено о задаче из Telegram, отказе по правилам или успехе")
    quota = alerts.collect([{"event": "fallback", "id": "m2", "failed": "hermes/gemini-3.5-flash-lite",
                             "reason": "лимит: 429 quota exceeded"}], {}, now=9000.0)
    if len(quota) != 1 or "Исчерпан лимит" not in quota[0]:
        errors.append(f"alerts: лимит модели не сообщён: {quota}")
    if not errors:
        print("[PASS] этап 6: номер задачи через пересылки, дерево цепочки, срок хранения, уведомления")
    return errors


_PLUGIN_ADAPTER = """
from . import Agent, Call


def _call(c: Call, model_cfg=None) -> str:
    return "ECHO:" + c.prompt.rsplit("\\n", 1)[-1]


AGENT = Agent(name="echo_test", kind="local", call=_call, title="Echo", order=60,
              description="Проверочный агент: возвращает задачу обратно.")
"""


def _agent_plugin_child() -> None:
    """Дочерний процесс: копия agents/ + новый файл-адаптер, временные журнал и правила."""
    import asyncio as _aio
    from unittest.mock import patch

    tmp = Path(os.environ["PLUGIN_TMP"])
    sys.path.insert(0, str(tmp))  # копия пакета agents с новым агентом — раньше настоящей
    import hub
    assert hub.REGISTRY["echo_test"].kind == "local", "новый адаптер не найден реестром"
    rules = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))
    rules["allow"]["echo_test"] = []
    rules["allow"]["deepseek"] = sorted(set(rules["allow"]["deepseek"]) | {"echo_test"})
    rpath = tmp / "rules.json"
    rpath.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    out = {}
    with patch.multiple(hub.owner("LOG_DIR"), RULES_PATH=str(rpath), LOG_DIR=str(tmp / "log"), MSG_DIR=str(tmp / "msg"),
                        ACTIVE_DIR=str(tmp / "active"), LOCK_DIR=str(tmp / "locks"),
                        WORK_DIR=str(tmp / "work")):
        out["answer"] = _aio.run(hub.ask("echo_test", "привет", sender=hub.USER, timeout=30))
        out["table"] = hub.who_writes_whom_table()
        out["help"] = hub.agents_help()
        try:
            _aio.run(hub.ask("echo_test", "x", sender="hermes", timeout=30))
            out["hermes_denied"] = False
        except hub.HubError:
            out["hermes_denied"] = True
        import hub_mcp
        out["mcp_targets"] = list(hub_mcp.Target.__args__)
        out["mcp_doc"] = hub_mcp._ASK_AGENT_DOC
        import hub_app
        out["app"] = list(hub_app.AGENT_META)
    print("PLUGIN_RESULT " + json.dumps(out, ensure_ascii=False))


def check_agent_registry_plugin() -> list[str]:
    """Этап 4: новый агент — один файл в agents/ и строка в rules.json, без правки хаба, фасадов и документов."""
    errors: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        shutil.copytree(HUB_DIR / "agents", t / "agents", ignore=shutil.ignore_patterns("__pycache__"))
        (t / "agents" / "echo_test.py").write_text(_PLUGIN_ADAPTER, encoding="utf-8")
        for d in ("log", "msg", "active", "locks", "work"):
            (t / d).mkdir()
        env = dict(os.environ, PLUGIN_TMP=str(t), PYTHONIOENCODING="utf-8", HUB_TASK="", HUB_PARENT="",
                   HUB_DEPTH="", HUB_CHAIN="", HUB_SENDER="deepseek")
        res = subprocess.run([sys.executable, "-c", "import bridge_audit_tests as t; t._agent_plugin_child()"],
                             cwd=str(HUB_DIR), env=env, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=120)
        line = next((ln for ln in res.stdout.splitlines() if ln.startswith("PLUGIN_RESULT ")), "")
        if not line:
            return [f"реестр агентов: дочерний процесс упал: {(res.stderr or res.stdout)[-800:]}"]
        r = json.loads(line[len("PLUGIN_RESULT "):])
    if not r["answer"].startswith("ECHO:"):
        errors.append(f"новый агент не ответил через hub.ask: {r['answer'][:200]}")
    if "`echo_test`" not in r["table"]:
        errors.append("таблица «Кто кому пишет» не знает нового агента")
    if "echo_test" not in r["help"] or "echo_test" not in r["mcp_doc"] or "echo_test" not in r["mcp_targets"]:
        errors.append("описание и список адресатов ask_agent не взяли нового агента из реестра")
    if "echo_test" not in r["app"]:
        errors.append("«Хаб агентов» не показывает нового агента")
    if not r["hermes_denied"]:
        errors.append("rules.json не разрешал hermes → echo_test, а мост пропустил")
    if not errors:
        print("[PASS] реестр агентов: новый агент подключён одним файлом и строкой в rules.json")
    return errors


def check_reliability_failures_restart_orphans() -> list[str]:
    """Этап 7: таблица отказов и повторы с записью причины; задачи службы после перезапуска; осиротевшие замки."""
    import asyncio
    import msvcrt
    from unittest.mock import patch

    import failures
    import hub
    import service_tasks as st

    errors: list[str] = []
    want = {"429 Too Many Requests": "quota", "HTTP 503 unavailable": "transient",
            "Агент не ответил за 900 с.": "timeout", "Hermes не ответил. пусто": "no_answer",
            "SyntaxError в задаче": "other"}
    for text, kind in want.items():
        if failures.classify(text).kind != kind:
            errors.append(f"failures.classify({text!r}) = {failures.classify(text).kind}, нужно {kind}")

    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        dirs = {"LOG_DIR": t / "log", "MSG_DIR": t / "msg", "ACTIVE_DIR": t / "active", "LOCK_DIR": t / "locks"}
        for d in dirs.values():
            d.mkdir()
        calls = {"n": 0}

        def flaky_hermes(prompt, depth, timeout, cwd, session, model_cfg=None):
            calls["n"] += 1
            if calls["n"] < 3:
                raise hub.HubError("Hermes: 503 service unavailable")
            return "HERMES-OK"

        with patch.multiple(hub.owner("LOG_DIR"), **{k: str(v) for k, v in dirs.items()}), \
             patch.object(hub.owner("_ask_hermes"), "_ask_hermes", side_effect=flaky_hermes), \
             patch.object(hub.owner("on_cooldown"), "on_cooldown", return_value=False), \
             patch.object(hub.time, "sleep"), \
             patch.dict(os.environ, {"HUB_TASK": "", "HUB_PARENT": "", "HUB_DEPTH": "", "HUB_CHAIN": ""}):
            try:
                out = asyncio.run(hub.ask("hermes", "задача", sender=hub.CLAUDE, timeout=30))
            except hub.HubError as e:
                out = f"отказ: {e}"
            retries = [e for e in hub.recent(50) if e.get("event") == "retry"]
            if out.strip() != "HERMES-OK" or calls["n"] != 3 or [e.get("attempt") for e in retries] != [1, 2] \
                    or any(e.get("kind") != "transient" for e in retries):
                errors.append(f"повторы при временном сбое: ответ {out[:60]!r}, вызовов {calls['n']}, журнал {retries}")
            if "повтор 2" not in hub.format_task_chain(retries[-1]["id"] if retries else "-"):
                errors.append("цепочка задачи не показывает повторы")

            # Осиротевшие отметки задач и записи владельцев замков
            dead = subprocess.Popen([sys.executable, "-c", "pass"])
            dead.wait()
            (t / "active" / "hermes__dead.json").write_text(json.dumps(
                {"depth": 3, "since": time.time(), "id": "dead", "pid": dead.pid, "pstart": time.time()}), encoding="utf-8")
            hub._set_active("deepseek", "alive", 2, task="T")
            (t / "locks" / "free.lock").write_text("", encoding="utf-8")
            (t / "locks" / "free.owner").write_text("{}", encoding="utf-8")
            held = open(t / "locks" / "busy.lock", "a+")
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
            (t / "locks" / "busy.owner").write_text("{}", encoding="utf-8")
            if hub._active_depth("hermes") != 0:
                errors.append("шаг цепочки взят из отметки умершего процесса")
            res = hub.cleanup_orphans()
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
            held.close()
            left = sorted(x.name for x in (t / "active").iterdir()) + sorted(x.name for x in (t / "locks").iterdir())
            # отметку умершего процесса убирает уже чтение шага цепочки (_active_depth) — до общей очистки
            if res["owners"] != ["free.owner"] or "hermes__dead.json" in left or "deepseek__alive.json" not in left \
                    or "busy.owner" not in left:
                errors.append(f"cleanup_orphans: {res}, осталось {left}")
            with hub.resource_lock("x", wait_seconds=1):
                pass
            if (t / "locks" / "x.owner").exists():
                errors.append("запись о владельце не снята вместе с замком")

    # Задачи службы после перезапуска
    now = 2_000_000.0
    recs = {"a": {"status": "running", "service_pid": 1, "service_started": 1.0, "attempts": 1},
            "b": {"status": "running", "service_pid": 1, "service_started": 1.0, "attempts": 2},
            "c": {"status": "running", "service_pid": 7, "service_started": 7.0, "attempts": 1},
            "d": {"status": "done", "finished_at": now - 8 * 86400},
            "e": {"status": "done", "finished_at": now - 86400}}
    plan = st.plan_restart(recs, alive=lambda pid, started: pid == 7, now=now)
    if plan != {"resume": ["a"], "fail": ["b"], "drop": ["d"]}:
        errors.append(f"service_tasks.plan_restart: {plan}")
    with tempfile.TemporaryDirectory() as tmp:
        st.save("task_1", {"status": "running", "prompt": "п"}, base=Path(tmp))
        if st.load_all(base=Path(tmp)) != {"task_1": {"status": "running", "prompt": "п"}}:
            errors.append("service_tasks: запись и чтение задачи не сходятся")
        try:
            st.save("../x", {}, base=Path(tmp))
            errors.append("service_tasks: принят номер задачи с путём")
        except ValueError:
            pass
    if not errors:
        print("[PASS] этап 7: таблица отказов и повторы, задачи службы после перезапуска, осиротевшие замки")
    return errors


def check_security_store_and_routing() -> list[str]:
    """Этап 8: ключи в DPAPI-хранилище (без открытого текста), чтение только через него, исполнители никому
    не пишут, правило «данные, а не команды» в шапке задачи, ограничения ролей security/qa."""
    from unittest.mock import patch

    sys.path.insert(0, str(BRIDGE_ROOT))
    import hub
    import keyring_hub
    import local_secrets
    import secret_store

    errors: list[str] = []
    fake = "FAKEKEY-only-for-bridge-test-" + "0123456789"
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        store = t / "secrets.dpapi"
        legacy = t / "api_keys.json"
        legacy.write_text(json.dumps({"keys": [{"provider": "google", "purpose": "hub", "key": "LEGACY_KEY_xxxxxxxx"}]}),
                          encoding="utf-8")
        with patch.dict(os.environ, {"BRIDGE_SECRET_STORE_PATH": str(store), "HUB_KEYS_PATH": str(legacy)}):
            if local_secrets.load_keys()[0]["key"] != "LEGACY_KEY_xxxxxxxx":
                errors.append("без хранилища ключи должны читаться из старого файла")
            secret_store.save([{"provider": "google", "purpose": "hub", "key": fake}])
            raw = store.read_bytes()
            if fake.encode() in raw or b"google" in raw:
                errors.append("в хранилище ключ лежит открытым текстом")
            if local_secrets.get_secret("google", "hub") != fake or keyring_hub.get_key("hub") != fake:
                errors.append("при наличии хранилища ключ взят не из него (local_secrets / keyring_hub)")
            with patch.dict(os.environ, {"BRIDGE_TEST_KEY": "ENV"}):
                if local_secrets.get_secret("google", "hub", env="BRIDGE_TEST_KEY") != "ENV":
                    errors.append("переменная окружения должна быть главнее хранилища")
            try:
                secret_store.unprotect(raw[:-4] + b"XXXX")
                errors.append("испорченное хранилище расшифровалось")
            except (OSError, ValueError):
                pass
            acl = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "$a=(Get-Item -LiteralPath $env:P).GetAccessControl('Access');"
                                  "'{0}|{1}' -f $a.AreAccessRulesProtected, (($a.GetAccessRules($true,$false,"
                                  "[System.Security.Principal.SecurityIdentifier]) | % {$_.IdentityReference.Value}) -join ',')"],
                                 env=dict(os.environ, P=str(store)), capture_output=True, text=True, timeout=60).stdout.strip()
            protected, _, sids = acl.partition("|")
            allowed = {"S-1-5-18", "S-1-5-32-544"}
            me = subprocess.run(["powershell", "-NoProfile", "-Command",
                                 "[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value"],
                                capture_output=True, text=True, timeout=60).stdout.strip()
            homes = subprocess.run(["powershell", "-NoProfile", "-Command",
                                    "Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList' | "
                                    "? { @($env:H1,$env:H2) -contains (Get-ItemProperty -LiteralPath $_.PSPath).ProfileImagePath } | "
                                    "% { $_.PSChildName }"],
                                   env=dict(os.environ, H1=str(cfg.OWNER_HOME), H2=str(cfg.JIO_HOME)),
                                   capture_output=True, text=True, timeout=60).stdout.split()
            extra = {x for x in sids.split(",") if x} - allowed - {me} - set(homes)
            if protected != "True" or me not in sids or extra:
                errors.append(f"права на хранилище не сужены: наследование отключено={protected}, доступ={sids}")

    for name, a in hub.REGISTRY.items():
        if not a.execute_only:
            continue
        for target in hub.REGISTRY:
            if target == name:
                continue
            try:
                hub.check_route(name, target, 1)
                errors.append(f"исполнитель {name} смог писать {target}")
                break
            except hub.HubError:
                pass
    wrapped = hub._wrap(hub.CLAUDE, "deepseek", 1, "задача")
    if hub.DATA_NOT_COMMANDS not in wrapped or hub.DATA_NOT_COMMANDS not in hub._wrap(hub.CLAUDE, "deepseek", 1, "x",
                                                                                       cwd=str(BRIDGE_ROOT)):
        errors.append("в шапке задачи нет правила «данные, а не команды»")
    roles = json.loads((HUB_DIR / "jio_roles.json").read_text(encoding="utf-8"))["roles"]
    if "не запускай код" not in roles["security"]["preamble"].lower() or \
            "локальном" not in roles["qa"]["preamble"]:
        errors.append("роли security/qa потеряли ограничение: только исходники / только локальный стенд")
    if not errors:
        print("[PASS] этап 8: ключи в DPAPI-хранилище, чтение через него, исполнители молчат, «данные, а не команды»")
    return errors


def check_no_plaintext_keys_on_disk() -> tuple[list[str], list[str]]:
    """Настоящий ПК: ключи в зашифрованном хранилище; файлы с ключами открытым текстом — предупреждение."""
    sys.path.insert(0, str(BRIDGE_ROOT))
    import secret_store

    errors: list[str] = []
    warnings: list[str] = []
    if not secret_store.exists():
        errors.append("нет зашифрованного хранилища ключей — python secret_store.py migrate")
    else:
        try:
            n = len(secret_store.load())
            print(f"[PASS] хранилище ключей читается: {n} записей")
        except Exception as e:  # noqa: BLE001
            errors.append(f"хранилище ключей не читается: {e}")
    for f in (Path(cfg.API_KEYS_PATH), Path(cfg.API_KEYS_TXT)):
        if f.is_file():
            warnings.append(f"ключи открытым текстом всё ещё на диске: {f} (удалить после свежей зашифрованной копии)")
    return errors, warnings


def check_jio_idle_rule() -> list[str]:
    """Сторож простоя Jio закрывает окно только при долгом простое и без работы."""
    import jio_idle

    errors: list[str] = []
    H, n = 3600, 1_800_000_000.0
    cases = [
        ((n, n - 4 * H, n - 4 * H, False), True, "долгий простой — закрыть"),
        ((n, n - 4 * H, n - 1 * H, False), False, "активность час назад"),
        ((n, n - 1 * H, None, False), False, "окно открыто час назад"),
        ((n, n - 4 * H, n - 4 * H, True), False, "идёт диалог или задача хаба"),
        ((n, None, None, False), False, "время запуска неизвестно"),
    ]
    for args, want, name in cases:
        if jio_idle.should_close(*args, idle_hours=3) is not want:
            errors.append(f"jio_idle.should_close: {name} — ожидалось {want}")
    if jio_idle._parse_ts("2026-12-02 18:17:24.9390929+00:00") is None:
        errors.append("jio_idle._parse_ts не разбирает время из conversation_summaries")
    if not errors:
        print("[PASS] jio_idle: правило закрытия простаивающего Antigravity Jio")
    return errors


# Группы проверок.
#   fast — без сети к агентам и без состояния этого ПК: модули, правила, поддельные процессы и HTTP, песочницы.
#          Идёт перед каждым коммитом (git-хук ставит bridge_setup.py, точка precommit_hook).
#   live — настоящий ПК: процессы и окна, конфиги MCP, документы агентов, доктор, служба и замки.
# Без ключей запускаются все; ежедневная ревизия Jio гоняет полный набор.
def check_google_ui_december_2026() -> list[str]:
    """Вёрстка Google с декабря 2026: ответ Gemini в [data-test-id=model-response] (и прежняя message-content),
    значки Symbols не попадают в ответ; «Новый проект» Flow — на вкладке «Проекты» (и прежняя главная)."""
    import asyncio
    from playwright.async_api import async_playwright

    sys.path.insert(0, str(BRIDGE_ROOT / "gemini_bridge"))
    import flow_bridge
    import gemini_bridge

    errors: list[str] = []
    icon = "<button><span style=\"font-family:'Google Symbols'\">content_copy</span></button>"
    answer = "<p>Ответ 69</p><pre><code>content_copy</code></pre>"
    layouts = {
        "новая": f"<article><section data-test-id='user-query'>Вопрос</section><section data-test-id='model-response'>{answer}{icon}</section></article>",
        "прежняя": f"<div class='model-response-text'><message-content>{answer}</message-content></div>",
    }
    go = "<button onclick=\"history.pushState(0,'','/project/1')\"><i>add</i> Новый проект</button>"
    homes = {
        "новая": f"<button onclick=\"document.getElementById('p').hidden=false\"><i>grid_view</i> Проекты</button><div id='p' hidden>{go}</div>",
        "прежняя": go.replace("<i>add</i> ", ""),
    }

    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
            try:
                page = await browser.new_page()
                gem = gemini_bridge.GeminiDesktopBridge()
                for name, html in layouts.items():
                    await page.set_content(html)
                    if await page.locator(gemini_bridge.RESPONSE_SELECTOR).count() == 0:
                        errors.append(f"Gemini, {name} вёрстка: ответ не найден")
                    text = await gem._extract_last_response_text(page)
                    if "Ответ 69" not in text or text.count("content_copy") != 1:
                        errors.append(f"Gemini, {name} вёрстка: текст ответа испорчен: {text!r}")
                for name, html in homes.items():
                    async def serve(route, _request, body=html):
                        await route.fulfill(body=f"<meta charset=utf-8>{body}", content_type="text/html; charset=utf-8")
                    await page.unroute("**/*")
                    await page.route("**/*", serve)
                    try:
                        await flow_bridge.GoogleFlowBridge()._open_new_project(page)
                    except RuntimeError as exc:
                        errors.append(f"Flow, {name} вёрстка: {exc}")
                    if "/project/" not in page.url:
                        errors.append(f"Flow, {name} вёрстка: проект не открылся")
            finally:
                await browser.close()

    asyncio.run(run())
    return errors


def check_desktop_store_apps() -> list[str]:
    """Store-приложения: launch возвращает окно, не дожидаясь программы-заглушки, и останавливает её;
    close_app закрывает их окна по точному имени, по имени запуска и по window_id, чужие не трогает."""
    import threading
    from unittest.mock import patch

    import desktop_bridge

    errors: list[str] = []
    d = desktop_bridge.DesktopBridge(bin_path="fake")
    opened = threading.Event()
    stopped = threading.Event()
    calc = {"id": "w-20", "app_name": "CalculatorApp.exe", "title": "\u200eКалькулятор", "pid": 2}
    other = {"id": "w-10", "app_name": "CalculatorAppPro.exe", "title": "Калькулятор ЕГЭ", "pid": 1}

    def run(args, timeout=30, stop=None):
        if args[0] == "launch":
            opened.set()
            if stop.wait(10):
                stopped.set()
            return {"ok": False, "error": "Тайм-аут"}
        if args[0] == "close-app":
            return {"ok": False, "error": {"code": "APP_NOT_FOUND"}}
        return {"ok": True, "data": [other] + ([calc] if opened.is_set() else [])}

    def windows(app_filter=None):
        return [{"hwnd": 10, "app": "x", "title": "x"}] + ([{"hwnd": 20, "app": "ApplicationFrameHost.exe", "title": "y"}] if opened.is_set() else [])

    closed: list = []
    with patch.object(d, "run_command", side_effect=run), patch.object(d, "get_visible_windows_win32", side_effect=windows), \
         patch.object(d, "_close_windows", side_effect=lambda h: closed.append(h) or {"ok": True}), \
         patch.object(desktop_bridge, "LAUNCH_GRACE_S", 0.1):
        res = d.launch("calc", visible=True)
        if not res.get("ok") or [w["id"] for w in res.get("windows", [])] != ["w-20"] or res["windows"][0]["app"] != "CalculatorApp.exe":
            errors.append(f"launch Store-приложения не вернул новое окно: {res!r}")
        if not stopped.is_set():
            errors.append("launch не остановил ожидающий agent-desktop: он держит замок следующих команд")
        for kw in ({"app": "calc"}, {"app": "CalculatorApp.exe"}, {"app": "калькулятор"}, {"window_id": "w-20"}):
            closed.clear()
            d.close_app(**kw)
            if closed != [[20]]:
                errors.append(f"close_app({kw}) закрыл {closed}, ожидалось окно 20")
        closed.clear()
        res = d.close_app("calculator")
        if closed or res.get("ok"):
            errors.append(f"close_app закрыл окно по части имени: {closed}")
    return errors


def check_background_browser() -> list[str]:
    """bridge_browser: у каждого чата Antigravity свой браузер (параллельные задачи не видят страниц и cookie друг
    друга), browser_close закрывает только свой, простаивающий закрывается сам."""
    import asyncio
    import http.server
    import threading
    from unittest.mock import patch

    import mcp.types as types
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    import bridge_setup
    import browser_mcp

    errors: list[str] = []
    for flag in ("--headless", "--isolated"):
        if flag not in browser_mcp.playwright_params().args:
            errors.append(f"bridge_browser без {flag}: фоновая задача откроет окно или оставит входы на диске")

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<title>Мост</title>".encode("utf-8"))

        def log_message(self, *a):
            pass

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{web.server_port}"
    show = "() => location.pathname + '|' + document.cookie"

    async def through_server() -> None:
        srv = bridge_setup.browser_server()

        async with stdio_client(StdioServerParameters(command=srv["command"], args=srv["args"], env=srv["env"])) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()

                async def call(chat: str, name: str, args: dict) -> str:
                    meta = types.RequestParams.Meta(**{"antigravity.google/conversation_id": chat})
                    req = types.ClientRequest(types.CallToolRequest(
                        params=types.CallToolRequestParams(name=name, arguments=args, _meta=meta)))
                    res = await s.send_request(req, types.CallToolResult)
                    return "".join(getattr(c, "text", "") for c in res.content)

                async def chat_job(chat: str) -> None:
                    await call(chat, "browser_navigate", {"url": f"{base}/{chat}"})
                    await call(chat, "browser_evaluate", {"function": f"() => {{ document.cookie = 'k={chat}'; }}"})
                    for _ in range(3):
                        text = await call(chat, "browser_evaluate", {"function": show})
                        if f"/{chat}|k={chat}\"" not in text:
                            errors.append(f"чат {chat} видит чужую страницу или cookie: {text[:120]!r}")

                await asyncio.gather(chat_job("a1"), chat_job("b2"))
                await call("a1", "browser_close", {})
                if f"/b2|k=b2" not in await call("b2", "browser_evaluate", {"function": show}):
                    errors.append("browser_close чата a1 закрыл браузер чата b2")

    async def idle() -> None:
        pool = browser_mcp.Pool()
        try:
            await pool.call("c3", "browser_tabs", {"action": "list"})
            s = pool.sessions["c3"]
            await pool.reap_once()
            if not s.alive:
                errors.append("закрыт браузер, которым только что пользовались")
            with patch.object(browser_mcp, "IDLE_CLOSE_S", -1.0):
                await pool.reap_once()
            if s.alive or pool.sessions:
                errors.append("простаивающий браузер не закрыт")
        finally:
            await pool.close_all()

    try:
        asyncio.run(asyncio.wait_for(through_server(), 90))
        asyncio.run(asyncio.wait_for(idle(), 40))
    except Exception as e:  # noqa: BLE001
        errors.append(f"bridge_browser не работает: {type(e).__name__}: {e}")
    finally:
        web.shutdown()
    return errors


def check_desktop_select_and_point() -> list[str]:
    """select и click_point: параметры доходят из MCP, координаты снимка пересчитываются в окно, отказы честные."""
    import asyncio
    from unittest.mock import patch

    import claude_unified_mcp
    import desktop_bridge
    import hidden_desktop as hd
    import hub_mcp

    errors: list[str] = []
    d = desktop_bridge.desktop
    with patch.object(d, "click_point", return_value={"ok": True}) as point, patch.object(d, "select", return_value={"ok": True}) as sel:
        for call in (hub_mcp.desktop_action, lambda *a, **k: asyncio.run(claude_unified_mcp.desktop_action(*a, **k))):
            call("click_point", window_id="w-7", x=0, y=5)
            call("select", ref="@s1:e1", value="Два")
            if point.call_args.kwargs != {"window_id": "w-7", "x": 0, "y": 5} or sel.call_args.kwargs != {"ref": "@s1:e1", "value": "Два"}:
                errors.append(f"MCP передал не то: {point.call_args!r}, {sel.call_args!r}")

    b = desktop_bridge.DesktopBridge()
    if b.click_point("w-7", 1, 1).get("ok"):
        errors.append("click_point без снимка должен отказать")
    b._shots[7] = (1600, 800, 1280)
    rect = [100, 50, 1700, 850]
    with patch.object(hd, "desktop_of", return_value=hd.NAME), patch.object(hd, "run_on", side_effect=lambda *a, **k: tuple(rect)), \
         patch.object(b, "_hidden_hwnd", return_value=7), patch.object(hd, "click_at") as click:
        b.click_point("w-7", 640, 320)
        if click.call_args is None or click.call_args.args != (7, 900, 450, "left", False):
            errors.append(f"click_point: точка {click.call_args!r}, ожидалась (7, 900, 450)")
        if b.click_point("w-7", 1280, 1).get("ok") or b.click_point("w-7", -1, 1).get("ok"):
            errors.append("click_point вне окна должен отказать")
        rect[2] = 1200
        if b.click_point("w-7", 5, 5).get("ok") or click.call_count != 1:
            errors.append("click_point после изменения размера окна должен просить новый снимок")

    b._snap_window["s1"] = 7
    denied = {"ok": False, "error": {"code": "POLICY_DENIED"}}
    for now, want in (("Два", True), ("Один", False)):
        with patch.object(b, "run_command", return_value=denied), patch.object(b, "_type_hidden", return_value={"ok": True}), \
             patch.object(b, "get_property", return_value={"ok": True, "data": {"value": now}}), patch.object(desktop_bridge.time, "sleep"):
            if b.select("@s1:e1", "Два").get("ok") is not want:
                errors.append(f"select: в списке «{now}», ожидался ok={want}")
    return errors


def check_desktop_mouse_and_text() -> list[str]:
    """scroll, drag, правый и двойной клик, find_text: параметры доходят, на экране владельца — отказ, надписи ищутся честно."""
    import asyncio
    from unittest.mock import patch

    import claude_unified_mcp
    import desktop_bridge
    import hidden_desktop as hd
    import hub_mcp
    import window_text as wt

    errors: list[str] = []
    d = desktop_bridge.desktop
    cases = (("click_point", {"window_id": "w-7", "x": 1, "y": 2, "button": "right", "double": True}),
             ("scroll", {"window_id": "w-7", "amount": -3}),
             ("drag", {"window_id": "w-7", "x": 1, "y": 2, "to_x": 0, "to_y": 4}),
             ("find_text", {"window_id": "w-7", "text": "ОК"}))
    for name, args in cases:
        with patch.object(d, name, return_value={"ok": True}) as fake:
            for call in (hub_mcp.desktop_action, lambda *a, **k: asyncio.run(claude_unified_mcp.desktop_action(*a, **k))):
                fake.reset_mock()
                call(name, **args)
                if fake.call_args is None or fake.call_args.kwargs != args:
                    errors.append(f"MCP {name}: передано {fake.call_args!r}")
        if name not in desktop_bridge.BATCH_ACTIONS:
            errors.append(f"{name} нет в desktop_batch")

    b = desktop_bridge.DesktopBridge()
    b._shots[7] = (1600, 800, 1280)
    for hidden in (7, None):
        with patch.object(hd, "desktop_of", return_value=hd.NAME), patch.object(hd, "run_on", side_effect=lambda *a, **k: (100, 50, 1700, 850)), \
             patch.object(b, "_hidden_hwnd", return_value=hidden), patch.object(hd, "click_at") as click, \
             patch.object(hd, "wheel_at") as wheel, patch.object(hd, "drag") as drag, patch.object(desktop_bridge.time, "sleep"), \
             patch.object(b, "run_command", side_effect=AssertionError("действие ушло на экран")):
            done = [b.click_point("w-7", 640, 320, double=True), b.scroll("w-7", 2), b.drag("w-7", 0, 0, 640, 320)]
            if any(r.get("ok") is not bool(hidden) for r in done):
                errors.append(f"скрытое окно: {bool(hidden)}, ответы {done!r}")
            if hidden and (click.call_args.args != (7, 900, 450, "left", True) or wheel.call_args.args != (7, 900, 450, 2)
                           or drag.call_args.args != (7, 100, 50, 900, 450)):
                errors.append(f"точки: {click.call_args!r} {wheel.call_args!r} {drag.call_args!r}")
            if not hidden and (click.called or wheel.called or drag.called):
                errors.append("мышь тронула окно на экране владельца")
            if b.scroll("w-7", 0).get("ok") or b.click_point("w-7", 1, 1, button="middle").get("ok"):
                errors.append("scroll 0 и неизвестная кнопка должны отказать")

    def line(y, *words):
        return [{"t": t, "x": x, "y": y, "w": 8 * len(t), "h": 12} for t, x in words]

    ru = [line(10, ("Отмена", 10), ("F]le", 100)), line(40, ("Урок", 10), ("З", 46)),
          line(55, ("ГЧитЬег", 10)), line(70, ("Сохранить", 10), ("как...", 86))]
    en = [line(10, ("OTMeHa", 10), ("File", 100)), line(55, ("Number", 10))]
    lines = wt.merge(ru, en)
    if [c["text"] for c in wt.chunks(lines)] != ["Отмена", "File", "Урок З", "Number", "Сохранить как..."]:
        errors.append(f"надписи собраны неверно: {wt.chunks(lines)!r}")
    if [f["text"] for f in wt.find(lines, "урок 3")] != ["Урок З"] or wt.find(lines, "Урок 4"):
        errors.append("find: «Урок 3» должен найтись, «Урок 4» — нет")
    near = wt.find(lines, "Сохранять как")
    if not near or not near[0].get("approx"):
        errors.append(f"find: похожая надпись без отметки approx: {near!r}")
    if len(wt.locate([(lines, en), (lines, en)], "Отмена")) != 1:
        errors.append("одна надпись из двух проходов посчитана дважды")
    return errors


MOUSE_FORM = """
Add-Type -AssemblyName System.Windows.Forms
$f = New-Object Windows.Forms.Form; $f.Text = 'BRIDGE MOUSE'; $f.Width = 500; $f.Height = 320
$l = New-Object Windows.Forms.ListBox; 1..60 | ForEach-Object { [void]$l.Items.Add("Number $_") }; $l.SetBounds(10, 10, 200, 120)
$l.Add_DoubleClick({ $f.Text = 'BRIDGE MOUSE double ' + $l.SelectedItem })
$t = New-Object Windows.Forms.TrackBar; $t.Maximum = 100; $t.SetBounds(10, 180, 300, 45)
$t.Add_ValueChanged({ $f.Text = 'BRIDGE MOUSE track ' + $t.Value })
$m = New-Object Windows.Forms.ContextMenuStrip; [void]$m.Items.Add('First'); [void]$m.Items.Add('Second')
$m.Items[1].Add_Click({ $f.Text = 'BRIDGE MOUSE menu' })
$p = New-Object Windows.Forms.Panel; $p.BackColor = 'Red'; $p.SetBounds(250, 10, 200, 120); $p.ContextMenuStrip = $m
$f.Controls.AddRange(@($l, $t, $p)); [Windows.Forms.Application]::Run($f)
"""


def check_hidden_mouse() -> list[str]:
    """Своя форма на скрытом столе: надпись находится на снимке, двойной и правый клик, прокрутка и перетаскивание работают."""
    import base64

    import desktop_bridge
    import hidden_desktop as hd
    import win32event
    import win32gui
    import win32process

    errors: list[str] = []
    d = desktop_bridge.DesktopBridge()
    hold = hd.ensure()  # noqa: F841 — держит стол открытым до конца проверки
    proc, _pid = hd.spawn(["powershell.exe", "-NoProfile", "-STA", "-EncodedCommand",
                           base64.b64encode(MOUSE_FORM.encode("utf-16-le")).decode()], flags=0x08000000)
    try:
        hwnd = None
        for _ in range(80):
            hwnd = next((w["hwnd"] for w in hd.windows() if w["title"].startswith("BRIDGE MOUSE")), None)
            if hwnd:
                break
            time.sleep(0.25)
        if not hwnd:
            return ["тестовая форма не открылась на скрытом столе"]
        wid = f"w-{hwnd}"
        time.sleep(0.5)

        def title_is(end: str) -> bool:
            for _ in range(20):
                now = hd.run_on(hd.NAME, lambda: win32gui.GetWindowText(hwnd))
                if now.startswith("BRIDGE MOUSE " + end):
                    return True
                time.sleep(0.1)
            errors.append(f"ожидалось «{end}», заголовок формы «{now}»")
            return False

        spot = (d.find_text(wid, "Number 4").get("items") or [None])[0]
        if not spot:
            return ["find_text не нашёл надпись «Number 4»"]
        d.click_point(wid, spot["x"], spot["y"], double=True)
        title_is("double Number 4")
        d.scroll(wid, 5, spot["x"], spot["y"])
        if d.find_text(wid, "Number 5").get("ok") or not d.find_text(wid, "Number 17").get("ok"):
            errors.append("scroll не прокрутил список")
        d.drag(wid, 31, 230, 170, 230)
        title_is("track ")
        menu = d.click_point(wid, 350, 90, button="right").get("menu") or []
        if [i["name"] for i in menu] != ["First", "Second"]:
            errors.append(f"правый клик: меню {menu!r}")
        else:
            d.click(menu[1]["ref"])
            title_is("menu")
    finally:
        if win32event.WaitForSingleObject(proc, 0):
            win32process.TerminateProcess(proc, 1)
    return errors


def check_hidden_desktop() -> list[str]:
    """Скрытый стол: программа агента не выходит на экран и не берёт фокус, ввод, снимок и закрытие работают,
    клавиши без известного окна не уходят в программу владельца, Chrome и Jio запускаются там же."""
    import ctypes
    from unittest.mock import patch

    import desktop_bridge
    import hidden_desktop as hd

    errors: list[str] = []
    if hd.parse_keys("ctrl+shift+s") != ([0x11, 0x10], 0x53) or hd.parse_keys("enter") != ([], 0x0D):
        errors.append("parse_keys разбирает сочетания неверно")
    d = desktop_bridge.DesktopBridge()
    with patch.object(d, "run_command", side_effect=AssertionError("клавиша ушла на экран")):
        if d.press("a").get("ok"):
            errors.append("press без известного окна должен отказать")

    calls: list = []
    with patch.object(hd, "spawn", side_effect=lambda cmd, desk, **k: calls.append(desk) or (type("H", (), {"Close": lambda s: None})(), 1)):
        hd.launch_background(["chrome.exe"])
        with patch.dict(os.environ, {"BRIDGE_HIDDEN_DESKTOP": "0"}):
            hd.launch_background(["chrome.exe"])
    if calls != [hd.NAME, hd.DEFAULT]:
        errors.append(f"launch_background: столы {calls}")

    # Панель «Вернуться к себе»: не зависает и закрывается кнопкой (иначе человек застрянет на скрытом столе)
    code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
            "import tkinter as tk, hidden_desktop as hd\n"
            "B = tk.Button\n"
            "def make(*a, **k):\n"
            "    b = B(*a, **k)\n"
            "    if k.get('text', '').startswith('Вернуться'): b.after(2500, b.invoke)\n"
            "    return b\n"
            "tk.Button = make\n"
            "hd.panel()\n")
    try:
        rc, _out, err = hd.run_captured([sys.executable, "-X", "utf8", "-c", code, str(cfg.BRIDGE_ROOT)], 15)
        if rc or err.strip():
            errors.append(f"панель скрытого стола: код {rc}, {err.strip()[-300:]}")
    except subprocess.TimeoutExpired:
        errors.append("панель скрытого стола не закрылась кнопкой возврата")

    fg = ctypes.windll.user32.GetForegroundWindow
    front = fg()
    res = d.launch("charmap")
    if not res.get("ok") or res.get("desktop") != "hidden":
        return errors + [f"charmap не запустился на скрытом столе: {res!r}"]
    wid = res["windows"][0]["id"]
    hwnd = int(wid[2:])
    try:
        if any(w["hwnd"] == hwnd for w in hd.windows(hd.DEFAULT)):
            errors.append("окно агента видно на экране владельца")
        if fg() == hwnd and front != hwnd:
            errors.append("окно агента забрало фокус")
        if not any(w.get("id") == wid and w.get("desktop") == "hidden" for w in d.list_windows()["data"]):
            errors.append("desktop_list_windows не показывает окно скрытого стола")
        snap = d.snapshot(window_id=wid, include_screenshot=True)
        if not (snap.get("screenshot") or {}).get("ok"):
            errors.append(f"нет снимка окна на скрытом столе: {snap.get('screenshot')!r}")
        nodes, todo = [], [(snap.get("data") or {}).get("tree") or {}]
        while todo:
            n = todo.pop()
            nodes.append(n)
            todo += n.get("children") or []
        field = next((n["ref_id"] for n in nodes if n.get("role") == "textfield" and n.get("ref_id")), None)
        if not field:
            return errors + ["в снимке окна нет поля ввода"]
        shot, box = snap.get("screenshot") or {}, (d.get_property(field, "bounds").get("data") or {}).get("value")
        left, top, right, _b = hd.run_on(hd.NAME, lambda: __import__("win32gui").GetWindowRect(hwnd))
        scale = (right - left) / shot["width"]
        d.click_point(wid, int((box["x"] - left + 8) / scale), int((box["y"] - top + 8) / scale))
        time.sleep(0.2)
        if "edit" not in hd.run_on(hd.NAME, lambda: __import__("win32gui").GetClassName(hd._focused(hwnd))).lower():
            errors.append("click_point по полю ввода не поставил в него курсор")
        d.type_text(field, "Мост")
        for keys in ("home", "shift+right", "backspace"):
            d.press(keys)
        value = ""
        for _ in range(20):
            value = ((d.get_property(field, "value").get("data") or {}).get("value")) or ""
            if value == "ост":
                break
            time.sleep(0.2)
        if value != "ост":
            errors.append(f"ввод и клавиши на скрытом столе: поле {value!r}, ожидалось 'ост'")
    finally:
        if not d.close_app(window_id=wid).get("ok"):
            errors.append("окно на скрытом столе не закрылось")
    if d.press("a", window_id=wid).get("ok"):
        errors.append("press в закрытое окно должен отказать")
    return errors


def check_vids_bridge() -> list[str]:
    """Мост Google Vids без браузера: ошибки плана ловятся до трат, надпись не выходит за кадр."""
    import asyncio
    import tempfile
    from unittest.mock import patch
    sys.path.insert(0, str(HUB_DIR.parent / "gemini_bridge"))
    import vids_bridge as vb
    from PIL import Image

    errors: list[str] = []
    if not vb.shutil.which("ffprobe"):  # чистый ПК без ffmpeg: длину картинки подставляем, остальное проверяется так же
        with patch.object(vb.shutil, "which", lambda _n: "ffprobe"), \
             patch.object(vb, "probe", lambda _p: {"duration": 0.04, "size": "90x160", "audio": False}):
            return check_vids_bridge()
    gen = {"gen": {"prompt": "a ball", "seconds": 3}}
    with tempfile.TemporaryDirectory() as tmp:
        pic = Path(tmp) / "p.png"
        Image.new("RGB", (90, 160)).save(pic)
        good = {"scenes": [{"media": str(pic), "seconds": 2}, gen]}
        cases = {
            "нет сцен": {}, "неизвестный формат": {**good, "aspect": "4:3"},
            "нет файла": {"scenes": [{"media": str(pic) + "x"}]},
            "и media, и gen": {"scenes": [{"media": str(pic), **gen}]},
            "пустое описание": {"scenes": [{"gen": {"prompt": " "}}]},
            "клип длиннее 15 с": {"scenes": [{"gen": {"prompt": "a", "seconds": 16}}]},
            "больше трёх ИИ-клипов": {"scenes": [gen] * 4},
            "сцена 0,5 с": {"scenes": [{"media": str(pic), "seconds": 0.5}]},
        }
        if e := vb.check_plan(good):
            errors.append(f"vids: верный план отклонён: {e}")
        with patch.object(vb.shutil, "which", lambda _n: None):
            if not any("ffmpeg" in e for e in vb.check_plan(good)):
                errors.append("vids: без ffmpeg нет понятного отказа")
        errors += [f"vids: план пропущен: {name}" for name, plan in cases.items() if not vb.check_plan(plan)]
        opened = []

        async def no_browser(action):
            opened.append(1)
        real, vb.session = vb.session, no_browser
        try:
            for job in (vb.make({}, pic), vb.export_project("https://example.com/videos/d/abc", pic)):
                if not asyncio.run(vb.tool(job)).startswith("Ошибка Vids"):
                    errors.append("vids: неверный вход должен давать ошибку")
        finally:
            vb.session = real
        if opened:
            errors.append("vids: браузер открыт при неверном входе")
        for text in ("Импульс", "Импульс не исчезает, а передаётся дальше", "Сверхпроводимостьбезпробеловвообще"):
            box = Image.open(vb.title_png(text, (1080, 1920), 0.2, Path(tmp) / "t.png")).getbbox()
            if not box or box[0] < 1 or box[2] > 920:
                errors.append(f"vids: надпись вне безопасной зоны: {text!r} {box}")
    if not errors:
        print("[PASS] Google Vids: ошибки плана ловятся до браузера, надпись в безопасной зоне")
    return errors


def check_bundled_media_tools() -> list[str]:
    """Встроенные музыка и озвучка: аккаунт, задача, точка повтора трека, запрос к сервису. Без сети, трат и звука."""
    import base64
    import subprocess
    from types import SimpleNamespace
    from unittest.mock import patch

    import bridge_config as c
    import numpy as np
    import requests
    from agents import _media
    sys.path.insert(0, str(c.GEMINI_BRIDGE_DIR))
    import flow_bridge as fb
    import flow_music as fm
    import voice_tool as vt

    errors: list[str] = []
    plan = {"ok": True, "email": "a@example.com", "profile_dir": "Default", "disabled_emails": ["off@example.com"]}
    profiles = [{"email": e, "profile_dir": d, "name": ""} for e, d in (("b@example.com", "Profile 1"), ("off@example.com", "Profile 2"))]
    with patch.object(fb, "_resolve_flow_account_plan", return_value=plan), patch.object(fb, "_read_flow_local_profiles", return_value=profiles):
        if fb.account_profile() != ("a@example.com", "Default") or fb.account_profile("B@example.com") != ("b@example.com", "Profile 1"):
            errors.append("account_profile: не тот профиль")
        for mail in ("off@example.com", "none@example.com"):
            try:
                fb.account_profile(mail)
                errors.append(f"account_profile: принят {mail}")
            except RuntimeError:
                pass
    with tempfile.TemporaryDirectory() as tmp:
        own = Path(tmp, "own.py")
        own.write_text("", encoding="utf-8")
        for value, want in ((str(own), own), ([str(Path(tmp, "gone.py")), str(own)], own), ([], c.GEMINI_BRIDGE_DIR / "voice_tool.py")):
            with patch.object(c, "setting", lambda _n, _d="", v=value: v):
                if _media.tool("VOICE_TOOL", "voice_tool.py") != want:
                    errors.append(f"инструмент для {value}")
        with patch.object(fm, "HOME", Path(tmp)):
            job = fm.new_job("rain", "rain", duration=20, style="playful")
            if "rain" not in (text := fm.full_prompt(job)) or "no vocals" not in text or fm.jobs() != [job]:
                errors.append(f"flow_music: задача {job}")
            for bad in (dict(prompt="x", slug="Bad Slug"), dict(prompt="", slug="a", style="none"), dict(prompt="x", slug="a", duration=999)):
                try:
                    fm.new_job(**bad)
                    errors.append(f"flow_music: принята {bad}")
                except SystemExit:
                    pass
        sr = 8000
        t = np.arange(sr * 40) / sr
        beat = np.where(t % 2 < 0.2, 1.0, 0.1) * np.where(t < 30, 1, 0.01) * np.sin(2 * np.pi * 220 * t)
        end, step = fm.loop_points(beat.astype(np.float32), sr, 1.5)
        if not 28 <= end <= 32 or min(step % 2, 2 - step % 2) > 0.05:
            errors.append(f"flow_music: конец музыки {end}, шаг повтора {step} не в ритме")

        sent: list = []
        reply = {"steps": [{"content": [{"type": "audio", "data": base64.b64encode(b"RIFF").decode()}]}]}

        def post(url, **kw):
            sent.append((url, kw))
            return SimpleNamespace(ok=True, status_code=200, text="", content=b"MP3", json=lambda: reply)
        src = Path(tmp, "t.txt")
        src.write_text("Привет", encoding="utf-8")
        with patch.object(requests, "post", post), patch.object(vt, "get_secret", lambda *a, **k: "k"), \
             patch.object(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=k.get("input"))), patch("builtins.print"):
            for preset, want, key in (("gemini", b"RIFF", "x-goog-api-key"), ("elevenlabs", b"MP3", "xi-api-key")):
                out = Path(tmp, preset + ".mp3")
                vt.main(["--file", str(src), "--out", str(out), "--preset", preset])
                if out.read_bytes() != want or key not in sent[-1][1]["headers"] or "Привет" not in json.dumps(sent[-1][1]["json"], ensure_ascii=False):
                    errors.append(f"voice_tool: {preset} {sent[-1:]}")
                try:
                    vt.main(["--file", str(src), "--out", str(out), "--preset", preset])
                    errors.append("voice_tool: готовый файл перезаписан")
                except SystemExit:
                    pass
        if len(sent) != 2:
            errors.append(f"voice_tool: лишние запросы {len(sent)}")
    if not errors:
        print("[PASS] встроенные музыка и озвучка: аккаунт, задача, повтор в ритме, запрос к сервису")
    return errors


def check_media_agents() -> list[str]:
    """Исполнители vids, music, voice: видны всем агентам, неверная задача не доходит до трат, из-под Jio — через службу."""
    import asyncio
    from unittest.mock import patch
    import hub
    from agents import Call, _media, music, vids, voice

    errors: list[str] = []
    names = ("vids", "music", "voice")
    rules = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))
    for sender in ("antigravity_main", "antigravity", "deepseek", "hermes"):
        if miss := [n for n in names if n not in rules["allow"][sender]]:
            errors.append(f"rules.json: {sender} не может писать {miss}")
    errors += [f"ask_agent не знает {n}" for n in names if n not in hub.inbound_targets() or n not in hub.agents_help()]

    def call(agent, prompt, sender="hermes", save_as=None):
        c = Call(prompt=prompt, sender=sender, msg_id="t", depth=1, timeout=30, save_as=save_as)
        return asyncio.run(agent.AGENT.call(c))

    def refused(agent, prompt, **kw):
        try:
            call(agent, prompt, **kw)
        except hub.HubError:
            return True
        return False

    with tempfile.TemporaryDirectory() as tmp, patch.object(_media, "OUT", Path(tmp)):
        runs = []

        def fake_script(args, timeout, cwd=None, **env):
            runs.append([str(a) for a in args])
            made = Path(tmp) / "made.wav"
            made.write_bytes(b"x")
            return f"готово: {made}\n"
        clip = Path(tmp) / "s.env"
        clip.write_text("KEY=1", encoding="utf-8")
        with patch.object(_media, "own_pc_user", lambda: True), patch.object(_media, "script", fake_script):
            bad = [(vids, "сделай ролик"), (vids, '{"scenes": [{}]}'), (vids, "{сломан"), (voice, "а" * 3001), (voice, '{"text": ""}'),
                   (vids, json.dumps({"scenes": [{"media": str(clip)}]})),
                   (vids, json.dumps({"gen_max": 9, "scenes": [{"gen": {"prompt": "a", "seconds": 3}}] * 4}))]
            errors += [f"{a.AGENT.name}: принята неверная задача {p[:50]}" for a, p in bad if not refused(a, p)]
            if runs:
                errors.append("неверная задача дошла до запуска")
            if not call(voice, "Привет", save_as="v.mp3").endswith("v.mp3") or "--preset" in runs[-1]:
                errors.append(f"voice: не тот запуск {runs[-1:]}")
            call(voice, '{"text": "Привет", "preset": "x"}')
            if runs[-1][-2:] != ["--preset", "x"]:
                errors.append(f"voice: preset не передан {runs[-1]}")
            answer = call(music, '{"prompt": "--calm", "duration": 12, "style": "none"}', save_as="m.wav")
            if not (Path(tmp) / "m.wav").exists() or "12" not in runs[-1] or runs[-1][-2:] != ["--", "--calm"]:
                errors.append(f"music: {answer} {runs[-1]}")
            if _media.target("m.wav", ".wav", "x").name != "m_v02.wav":
                errors.append("готовый файл был бы перезаписан")
        sent = []

        def fake_service(path, body=None):
            sent.append((path, body))
            return {"ok": True, "task_id": "task_1"} if body else {"ok": True, "status": "done", "answer": "готово"}
        with patch.object(_media, "own_pc_user", lambda: False), patch.object(_media, "_service", fake_service):
            if call(voice, "Привет", sender="antigravity") != "готово" or sent[0][1]["chain"][-1:] != ["antigravity"]:
                errors.append(f"из-под Jio задача не ушла в службу: {sent}")
    if not errors:
        print("[PASS] медиаисполнители vids, music, voice: права, отказ до трат, имена файлов, путь через службу")
    return errors


def check_codex_agent() -> list[str]:
    """Codex: кто кому пишет, запуск в песочнице без личных настроек, цепочка доходит до MCP, ошибки и сессия разбираются."""
    from unittest.mock import patch
    import bridge_config as c
    import hub
    from agents import Call, _media, codex, codex_jio

    errors: list[str] = []
    rules = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))["allow"]
    errors += [f"rules.json: {s} не может писать codex" for s in ("antigravity_main", "antigravity", "deepseek", "hermes") if "codex" not in rules[s]]
    errors += [f"rules.json: codex не может писать {t}" for t in ("antigravity", "deepseek", "hermes", "argon", "voice") if t not in rules["codex"]]
    if hub._canon("gpt") != "codex" or "codex" not in hub.inbound_targets() or "HUB_CHAIN" not in codex.hub_server()["env_vars"]:
        errors.append("codex: нет псевдонима, адреса или переменных цепочки у MCP")
    seen = {}

    def run(answer, code=0, stdout='{"type":"thread.started","thread_id":"01a2b056-9a6d-7d60-92df-57d1145c3e4e"}\nмусор\n'):
        def fake(cmd, *, env, cwd, timeout, stdin_text=None):
            seen.update(cmd=cmd, env=env, stdin=stdin_text)
            if answer:
                Path(cmd[cmd.index("-o") + 1]).write_text(answer, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, code, stdout, "")
        return fake

    def ask(session=None, agent=codex, homes=2, **kw):
        with tempfile.TemporaryDirectory() as tmp, patch.object(codex._procs, "_run", run(**kw)), \
             patch.object(_media, "own_pc_user", lambda: True), patch.object(c, "CODEX_EXE", Path(sys.executable)), \
             patch.object(c, "CODEX_HOME", Path(tmp, "a")), patch.object(c, "CODEX_JIO_HOME", Path(tmp, "b")):
            for home in ("a", "b")[:homes]:
                Path(tmp, home).mkdir()
                Path(tmp, home, "auth.json").write_text("{}", encoding="utf-8")
            try:
                return agent.AGENT.call(Call(prompt="Привет", sender="hermes", msg_id="t", depth=2, timeout=30, cwd=tmp,
                                             effort="low", session=session), None)
            except hub.HubError as e:
                return f"ОТКАЗ {e}"
    got = ask(answer="Готово")
    cmd = " ".join(seen["cmd"])
    if not got.startswith("Готово") or "01a2b056" not in got or seen["stdin"] != "Привет":
        errors.append(f"codex: ответ {got!r}")
    for part in ("--ignore-user-config", 'sandbox_mode="workspace-write"', 'approval_policy="never"', "--effort low"):
        if part not in cmd:
            errors.append(f"codex: в запуске нет {part}")
    if "danger" in cmd or seen["env"].get("HUB_DEPTH") != "2" or not seen["env"].get("HUB_CHAIN", "").endswith("codex"):
        errors.append("codex: опасный режим или потеряна цепочка")
    ask(answer="Да", session="01a2b056-9a6d-7d60-92df-57d1145c3e4e")
    if seen["cmd"][1:3] != ["exec", "resume"] or seen["cmd"][-2:] != ["01a2b056-9a6d-7d60-92df-57d1145c3e4e", "-"]:
        errors.append(f"codex: продолжение сессии {seen['cmd']}")
    if not ask(answer="Да", session="--yolo").startswith("ОТКАЗ"):
        errors.append("codex: вместо номера сессии принят ключ командной строки")
    if not ask(answer="Да", agent=codex_jio).startswith("Да") or Path(seen["env"]["CODEX_HOME"]).name != "b" \
            or 'HUB_SENDER = "codex_jio"' not in " ".join(seen["cmd"]) or not seen["env"]["HUB_CHAIN"].endswith("codex_jio"):
        errors.append("codex_jio: чужая папка входа или имя отправителя")
    if "нет входа" not in ask(answer="Да", agent=codex_jio, homes=1) or not ask(answer="Да", homes=1).startswith("Да"):
        errors.append("codex_jio без входа должен отказать сам и не мешать первому")
    import contextlib
    import io
    import hub_cli
    for to, want in (("codex", 0), ("codex_jio", 0), ("hermes", 2), ("deepseek", 2)):
        with patch.object(hub, "ask_sync", lambda *a, **k: "ок"), patch.object(sys, "argv",
                ["hub_cli.py", "send", "--from", "hermes", "--to", to, "--effort", "low", "--prompt", "x"]), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if (hub_cli.main() or 0) != want:
                errors.append(f"hub_cli: --effort для {to}")
    sent = {}

    def service(path, body=None):
        sent.update(body or {})
        return {"ok": True, "task_id": "t1", "status": "done", "answer": "ок"}
    with patch.object(_media, "own_pc_user", lambda: False), patch.object(_media, "_service", service):
        codex.AGENT.call(Call(prompt="x", sender="antigravity", msg_id="t", depth=2, timeout=30, cwd="C:/p", effort="low", session="s1"), None)
    if (sent.get("agent"), sent.get("cwd"), sent.get("effort"), sent.get("session")) != ("codex", "C:/p", "low", "s1"):
        errors.append(f"codex из-под Jio: в службу дошло не всё: {sent}")
    limit = ask(answer="", code=1, stdout='{"type":"turn.failed","error":{"message":"You have hit your usage limit"}}')
    if "usage limit" not in limit:
        errors.append(f"codex: причина отказа потеряна: {limit}")
    if not errors:
        print("[PASS] codex и codex_jio: права, песочница без личных настроек, цепочка, сессии, раздельные входы, причина отказа")
    return errors


def check_codex_priority_and_models() -> list[str]:
    """Сначала codex_jio, при пустом лимите — codex; без model — Sol, Astra и xhigh — только с причиной; лимиты из журнала сессии."""
    from unittest.mock import patch
    import bridge_config as c
    import codex_models as cm
    import hub
    from agents import _media, codex

    errors: list[str] = []

    def expect(name, got, want):
        if got != want:
            errors.append(f"{name}: {got!r}, нужно {want!r}")
    rules = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))
    reason = "владелец попросил взять самую сильную модель"
    for args, want in (((None, None, None), ("gpt-6.2-sol", "medium")), (("luna", None, "low"), ("gpt-6-luna", "low")),
                       (("gpt-6.3-astra", reason, None), ("gpt-6.3-astra", "medium")), (("astra", None, None), None),
                       ((None, None, "xhigh"), None), ((None, reason, "xhigh"), ("gpt-6.2-sol", "xhigh")),
                       (("gpt-6-astra", reason, None), None), (("luna", None, "xhigh"), None)):
        try:
            got = cm.check_choice(*args, rules=rules)
        except cm.ModelChoiceError:
            got = None
        expect(f"выбор модели {args}", got, want)
    expect("человек без причины", cm.check_choice("astra", None, None, need_reason=False, rules=rules), ("gpt-6.3-astra", "medium"))

    with tempfile.TemporaryDirectory() as tmp:
        homes = {"codex": Path(tmp, "main"), "codex_jio": Path(tmp, "jio")}
        ids = {"codex": "01a2b05e-5648-7ed3-91f0-7615c8b0dae2", "codex_jio": "01a2c05e-5648-7ed3-91f0-7615c8b0dae3"}

        def state(agent, used, week=0, reset=7200, auth=True):
            d = homes[agent] / "sessions" / "2026" / "12" / "26"
            d.mkdir(parents=True, exist_ok=True)
            now = int(time.time())
            limits = {"primary": {"used_percent": used, "window_minutes": 300, "resets_at": now + reset},
                      "secondary": {"used_percent": week, "window_minutes": 10080, "resets_at": now + 90000}}
            (d / f"rollout-2026-12-26T13-21-42-{ids[agent]}.jsonl").write_text(
                json.dumps({"payload": {"type": "token_count", "rate_limits": limits}}, separators=(",", ":")) + "\n{}\n", encoding="utf-8")
            a = homes[agent] / "auth.json"
            a.write_text("{}", encoding="utf-8") if auth else a.unlink(missing_ok=True)
        calls, fail = [], {}

        def fake_run(cmd, *, env, cwd, timeout, stdin_text=None):
            who = Path(env["CODEX_HOME"]).name
            calls.append((who, cmd[cmd.index("-m") + 1], cmd[cmd.index("--effort") + 1]))
            if fail.get(who):
                return subprocess.CompletedProcess(cmd, 1, json.dumps({"type": "error", "message": fail[who]}), "")
            Path(cmd[cmd.index("-o") + 1]).write_text("ок", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def ask(to, sender="hermes", **kw):
            calls.clear()
            try:
                return hub.ask_sync(to, "x", sender=sender, cwd=tmp, timeout=30, **kw)
            except hub.HubError as e:
                return f"ОТКАЗ {e}"
        sand = {k: str(Path(tmp, k)) for k in ("LOG_DIR", "MSG_DIR", "ACTIVE_DIR", "LOCK_DIR", "WORK_DIR")}
        for d in sand.values():
            os.makedirs(d)
        from hubcore import paths
        with patch.multiple(paths, COOLDOWN_PATH=str(Path(tmp, "cooldown.json")), **sand), patch.object(c, "CODEX_HOME", homes["codex"]), \
             patch.object(c, "CODEX_JIO_HOME", homes["codex_jio"]), patch.object(c, "CODEX_EXE", Path(sys.executable)), \
             patch.object(_media, "own_pc_user", lambda: True), patch.object(codex._procs, "_run", fake_run), \
             patch.dict(os.environ, {"HUB_DEPTH": "", "HUB_CHAIN": "", "HUB_TASK": "", "HUB_PARENT": "", "HUB_NO_DELEGATE": ""}):
            state("codex", 10), state("codex_jio", 20)
            ask("codex")
            expect("codex → сначала codex_jio, Sol medium", calls, [("jio", "gpt-6.2-sol", "medium")])
            ask("codex", sender="owner")
            expect("владелец выбирает аккаунт сам", [x[0] for x in calls], ["main"])
            ask("codex_main", sender="claude")
            expect("Claude: codex_main", [x[0] for x in calls], ["main"])
            ask("codex_main")
            expect("агенту codex_main не помогает обойти очередь", [x[0] for x in calls], ["jio"])
            ask("codex", sender="codex_jio")
            expect("codex_jio → codex", [x[0] for x in calls], ["main"])
            ask("codex_jio", session=ids["codex"])
            expect("сессия продолжается у своего Codex", [x[0] for x in calls], ["main"])
            expect("astra без причины", (ask("codex_jio", model="astra").startswith("ОТКАЗ"), calls), (True, []))
            state("codex_jio", 90)
            expect("запас лимита не для astra", (ask("codex_jio", model="astra", model_reason=reason).startswith("ОТКАЗ"), calls), (True, []))
            ask("codex_jio", model="luna")
            expect("luna на остатке", calls, [("jio", "gpt-6-luna", "medium")])
            state("codex_jio", 5, week=100)
            ask("codex_jio")
            expect("пустой недельный лимит — сразу основной", [x[0] for x in calls], ["main"])
            state("codex_jio", 100, reset=-5)
            ask("codex_jio")
            expect("окно сбросилось — снова codex_jio", [x[0] for x in calls], ["jio"])
            state("codex_jio", 0, auth=False)
            ask("codex_jio")
            expect("без входа — основной", [x[0] for x in calls], ["main"])
            state("codex_jio", 50)
            fail["jio"] = "You've hit your usage limit."
            got = ask("codex")
            expect("лимит кончился во время задачи", ([x[0] for x in calls], "вместо codex_jio" in got), (["jio", "main"], True))
            ask("codex_jio")
            expect("пауза помнится", [x[0] for x in calls], ["main"])
            fail.clear()
            Path(tmp, "cooldown.json").unlink(missing_ok=True)

            def plan(agent, *names):
                (homes[agent] / "models_cache.json").write_text(
                    json.dumps({"models": [{"slug": n, "visibility": "list"} for n in names]}), encoding="utf-8")
            paid = ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna")
            refreshed = []
            with patch.object(cm, "_refresh_models", refreshed.append):
                state("codex_jio", 0), plan("codex_jio", "gpt-6-luna", "gpt-5.6-luna"), plan("codex", *paid)
                got = ask("codex")
                expect("без подписки задача без model — на luna", (calls, "нет на этом аккаунте" in got), ([("jio", "gpt-6-luna", "medium")], True))
                ask("codex_jio", model="sol", effort="high")
                expect("явная sol — в основной", calls, [("main", "gpt-6.2-sol", "high")])
                ask("codex", model_reason=reason, effort="xhigh")
                expect("xhigh — в основной", calls, [("main", "gpt-6.2-sol", "xhigh")])
                ask("codex_jio", model="luna", effort="low")
                expect("luna остаётся у codex_jio", calls, [("jio", "gpt-6-luna", "low")])
                ask("codex_jio", sender="codex", model="sol")
                expect("codex сам себе не пишет", calls, [("jio", "gpt-6-luna", "medium")])
                state("codex", 100)
                ask("codex_jio", model="sol", model_reason=reason, effort="xhigh")
                expect("основной пуст — luna на своём верхнем уровне", calls, [("jio", "gpt-6-luna", "high")])
                state("codex", 10)
                expect("новые модели без известных семейств", cm.fit("codex_jio", "gpt-6.2-sol", "medium", rules, missing=("gpt-6-luna",)),
                       ("gpt-5.6-luna", "medium"))
                expect("свежий список не обновляется", refreshed, [])
                os.utime(homes["codex_jio"] / "models_cache.json", (1, 1))
                ask("codex_jio")
                expect("старый список обновляется", bool(refreshed) and refreshed[0] == homes["codex_jio"], True)
                plan("codex_jio", *paid)
                ask("codex")
                expect("после оплаты — снова Sol у codex_jio", calls, [("jio", "gpt-6.2-sol", "medium")])

                roll = next((homes["codex_jio"] / "sessions").glob("*/*/*/rollout-*.jsonl"))
                old = {"primary": {"used_percent": 100, "window_minutes": 43200, "resets_at": int(time.time()) + 900000}, "plan_type": "free"}
                roll.write_text(json.dumps({"payload": {"rate_limits": old}}, separators=(",", ":")) + "\n", encoding="utf-8")
                expect("бесплатный лимит после оплаты не считается", cm.not_ready("codex_jio"), None)
                plan("codex_jio", "gpt-6-luna")
                expect("пустой бесплатный лимит", (bool(cm.not_ready("codex_jio")), cm.retry_hint("codex_jio")), (True, " (retry in 1h0m)"))
                state("codex_jio", 50), plan("codex_jio", *paid)

                def lost(cmd, **kw):  # подписка кончилась, список ещё старый
                    if "gpt-6-luna" in cmd:
                        return fake_run(cmd, **kw)
                    calls.append(("отказ", cmd[cmd.index("-m") + 1]))
                    msg = "The 'gpt-6.2-sol' model is not supported when using Codex with a ChatGPT account."
                    return subprocess.CompletedProcess(cmd, 1, json.dumps({"type": "error", "message": msg}), "")
                with patch.object(codex._procs, "_run", lost), \
                     patch.object(cm, "_refresh_models", lambda _h: plan("codex_jio", "gpt-6-luna")):
                    ask("codex_jio")
                expect("отказ в модели — повтор на доступной", calls, [("отказ", "gpt-6.2-sol"), ("jio", "gpt-6-luna", "medium")])
            text = cm.report(rules)
            if "модели: luna" not in text:
                errors.append(f"в отчёте нет моделей аккаунта: {text}")
            if "50%" not in text or "astra" not in text:
                errors.append(f"отчёт о лимитах: {text}")
    guide = hub.agent_guide(rules)
    known = set(hub.AGENTS)
    for _task, who, how in rules["agent_guide"]:
        if not any(n in who for n in known):
            errors.append(f"agent_guide: неизвестный адресат {who}")
    if "codex" not in guide or "luna" not in guide:
        errors.append("таблица выбора агента пуста")
    if not errors:
        print("[PASS] Codex: приоритет codex_jio, переход на основной, модели по сложности, Astra с причиной, лимиты")
    return errors


def check_jio_waits_for_hub_tools() -> list[str]:
    """Первая задача после запуска Jio ждёт инструменты моста, но не виснет, если узнать состояние нельзя."""
    from unittest.mock import patch
    import antigravity_client as ac

    errors: list[str] = []
    for states, want, polls in ((["", "PENDING", "READY"], True, 3), (["READY"], True, 1), ([None], False, 1), (["ERROR"], False, 1)):
        left = list(states)
        with patch.object(ac, "_hub_mcp_state", lambda _e: left.pop(0)), patch.object(ac.time, "sleep", lambda _s: None):
            got = ac.wait_hub_tools({})
        if got != want or len(states) - len(left) != polls:
            errors.append(f"ожидание инструментов Jio {states}: {got}, опросов {len(states) - len(left)}")
    with patch.object(ac, "_hub_mcp_state", lambda _e: "PENDING"):
        if ac.wait_hub_tools({}, limit_s=0):
            errors.append("зависший сервер моста принят за готовый")
    if not errors:
        print("[PASS] Jio: первая задача ждёт инструменты моста")
    return errors


def check_jio_orchestrator() -> list[str]:
    """Режим оркестрации Jio: выбирается с причиной и без уровня; шаги исполнителя приняты, у других моделей — подмена."""
    import antigravity_client as ac
    import jio_models as jm

    errors: list[str] = []
    rules = json.loads((HUB_DIR / "rules.json").read_text(encoding="utf-8"))
    reason = "Большой рефакторинг: план и много однотипных правок"
    if jm.check_choice("orchestrator", reason, None, rules=rules) != "gemini-pro-orchestrator":
        errors.append("orchestrator не выбирается")
    for args in (("orchestrator", None, None), ("orchestrator", reason, "high")):
        try:
            jm.check_choice(*args, rules=rules)
            errors.append(f"должен быть отказ: {args}")
        except jm.ModelChoiceError:
            pass
    step = {"source": "MODEL", "type": "PLANNER_RESPONSE", "model": "gemini-flash-worker-agy"}
    for model, ok in (("gemini-pro-orchestrator", True), ("gemini-pro-orchestrator-neon", True), ("gemini-helium-xhigh", False),
                      ("gemini-4-carbon-high", False)):
        try:
            ac.check_planner_model(step, ac.observed_names(model), model)
            got = True
        except RuntimeError:
            got = False
        if got != ok:
            errors.append(f"шаг исполнителя у {model}: принят={got}")
    if "orchestrator —" not in jm.choices_help(rules):
        errors.append("режима оркестрации нет в описании инструмента")
    if not errors:
        print("[PASS] Jio: режим оркестрации с причиной, шаги исполнителя не считаются подменой")
    return errors


def check_silent_media() -> list[str]:
    """Chrome агентов запускается без звука, а правило «не проигрывать» приходит в каждой задаче агентам."""
    from unittest.mock import patch
    import hidden_desktop as hd
    import hub

    errors: list[str] = []
    cmds = []

    class Handle:
        def Close(self):
            pass
    with patch.object(hd, "spawn", lambda cmd, *a, **k: (cmds.append(cmd), (Handle(), 1))[1]):
        hd.launch_background([r"C:\Chrome\chrome.exe", "--x", "https://flow.google"])
        hd.launch_background([r"C:\Jio\Antigravity.exe", "--x"])
    if cmds[0].count("--mute-audio") != 1 or cmds[0][-1] != "https://flow.google" or "--mute-audio" in cmds[1]:
        errors.append(f"запуск окон: {cmds}")
    errors += [f"{t}: в задаче нет правила о звуке" for t in ("codex", "antigravity", "deepseek", "hermes") if hub.SILENT not in hub._wrap("claude", t, 1, "x")]
    if not errors:
        print("[PASS] звук: Chrome агентов запускается без звука, правило есть в каждой задаче")
    return errors


FAST_CHECKS = (
    "check_py_compile", "check_hub_rules_and_routing", "check_clients_and_mcp_signatures",
    "check_antigravity_hydrogen_xhigh", "check_dom_bridges", "check_argon_failover_and_questions",
    "check_bridge_tab_models_cooldown_recursion", "check_free_tier_accounts", "check_no_secrets_in_git",
    "check_no_hardcoded_paths", "check_jio_idle_rule", "check_bridge_setup_sandbox", "check_onboarding_and_rights", "check_jio_models_and_quota",
    "check_bridge_runtime_and_control", "check_journal_chain_retention_alerts", "check_agent_registry_plugin",
    "check_reliability_failures_restart_orphans",
    "check_security_store_and_routing", "check_google_ui_december_2026",
    "check_desktop_store_apps", "check_desktop_select_and_point", "check_desktop_mouse_and_text",
    "check_vids_bridge", "check_media_agents", "check_bundled_media_tools", "check_codex_agent", "check_codex_priority_and_models", "check_jio_waits_for_hub_tools", "check_jio_orchestrator", "check_silent_media",
)
LIVE_CHECKS = (
    "check_gemini_shortcut_and_processes", "check_mcp_configs", "check_agent_docs_match_rules",
    "check_bridge_setup_doctor", "check_runtime_bridge_service_and_locks",
    "check_no_plaintext_keys_on_disk", "check_background_browser",
    "check_hidden_desktop", "check_hidden_mouse",
)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Проверки мостов agent_hub")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--fast", action="store_true", help="только быстрые (перед коммитом)")
    g.add_argument("--live", action="store_true", help="только проверки настоящего ПК")
    ap.add_argument("--list", action="store_true", help="показать группы и выйти")
    args = ap.parse_args(argv)
    if args.list:
        print("fast:", ", ".join(FAST_CHECKS))
        print("live:", ", ".join(LIVE_CHECKS))
        return 0
    names = FAST_CHECKS if args.fast else LIVE_CHECKS if args.live else FAST_CHECKS + LIVE_CHECKS
    t0 = time.time()
    all_errors: list[str] = []
    all_warnings: list[str] = []
    ungrouped = sorted(n for n in globals() if n.startswith("check_") and callable(globals()[n])
                       and n not in FAST_CHECKS + LIVE_CHECKS)
    if ungrouped:
        all_errors.append(f"проверки без группы (добавьте в FAST_CHECKS или LIVE_CHECKS): {ungrouped}")
    for name in names:
        try:
            res = globals()[name]()
        except Exception as exc:  # noqa: BLE001  упавшая проверка не должна скрывать результаты остальных
            import traceback
            where = traceback.extract_tb(exc.__traceback__)[-1]
            res = [f"{name}: {type(exc).__name__}: {exc} ({Path(where.filename).name}:{where.lineno})"]
        if isinstance(res, tuple):
            errs, warns = res
            all_errors.extend(errs)
            all_warnings.extend(warns)
        else:
            all_errors.extend(res)

    for w in all_warnings:
        print(f"[WARN] {w}")
    for e in all_errors:
        print(f"[FAIL] {e}")
    group = "fast" if args.fast else "live" if args.live else "all"
    if all_errors:
        print(f"BRIDGE_AUDIT_FAILED: errors={len(all_errors)}, warnings={len(all_warnings)} ({group}, {time.time() - t0:.0f} с)")
        return 1
    print(f"ALL_BRIDGE_AUDIT_TESTS_PASSED (warnings={len(all_warnings)}) ({group}, {time.time() - t0:.0f} с)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
