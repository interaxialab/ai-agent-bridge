"""
agent_launcher.py — Проверка статуса и запуск ИИ-агентов на ПК владельца
(Argon, Flow, DeepSeek, Antigravity, Hermes)
"""

import os
import sys
import glob
import time
import socket
from typing import Optional
import psutil
import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
import hidden_desktop  # noqa: E402

LOCAL_APP_DATA = os.environ.get("LOCALAPPDATA", str(cfg.OWNER_LOCALAPPDATA))

def is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.5)
        return sk.connect_ex((host, port)) == 0

def is_process_running(proc_name: str) -> bool:
    proc_name = proc_name.lower()
    for p in psutil.process_iter(["name"]):
        try:
            if proc_name in (p.info["name"] or "").lower():
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False

def _is_jio_antigravity_running() -> bool:
    try:
        cb_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "claude_bridge")
        if cb_dir not in sys.path:
            sys.path.insert(0, cb_dir)
        import antigravity_client
        return bool(antigravity_client.is_jio_running())
    except Exception:
        return is_process_running("antigravity")


def get_agents_status() -> dict:
    ag_running = _is_jio_antigravity_running()
    return {
        "claude": {
            "name": "Claude Code",
            "role": "Исполнитель кода (Sonnet / Opus) в project",
            "running": is_process_running("claude"),
            "can_start": False,
            "note": "Активен (CLI / Desktop)" if is_process_running("claude") else "Остановлен"
        },
        "antigravity": {
            "name": "Google Antigravity (Jio)",
            "role": "Фоновый агент моста (Gemini 4 Neon High), роли — jio_roles.json",
            "running": ag_running,
            "can_start": True,
            "note": "Активен в IDE (Jio)" if ag_running else "Остановлен (возможен автозапуск Jio)"
        },
        "argon": {
            "name": "Gemini 4 Argon",
            "role": "Сложная математика, физика, HTML/SVG",
            "running": is_port_open(9222),
            "can_start": True,
            "port": 9222,
            "note": "CDP порт 9222 открыт" if is_port_open(9222) else "Закрыт"
        },
        "flow": {
            "name": "Google Flow Studio (Veo)",
            "role": "Генерация видео .mp4",
            "running": is_port_open(9223),
            "can_start": True,
            "port": 9223,
            "note": "CDP порт 9223 открыт" if is_port_open(9223) else "Закрыт"
        },
        "deepseek": {
            "name": "DeepSeek Harness",
            "role": "Анализ данных, расчеты, инструменты",
            "running": is_process_running("dsh") or is_process_running("deepseek"),
            "can_start": True,
            "note": "Готов к вызовам dsh"
        },
        "hermes": {
            "name": "Hermes Agent",
            "role": "Telegram-бот, cron, быстрые ответы",
            "running": True,  # 24/7 на удалённом сервере
            "can_start": False,
            "note": "Удалённый сервер 24/7"
        }
    }

def _active_flow_profile_dir() -> Optional[str]:
    import hub
    return hub._active_chrome_profile_dir(hub.FLOW_CHROME_PROFILE)


def _kill_flow_chrome() -> None:
    import hub
    hub._kill_chrome_by_user_data_dir(hub.FLOW_CHROME_PROFILE)
    time.sleep(0.3)


def start_agent(agent_name: str, profile_dir: Optional[str] = None) -> dict:
    agent_name = (agent_name or "").lower().strip()
    
    if agent_name == "argon":
        import hub
        cur_prof = hub._active_argon_profile_dir() if is_port_open(9222) else None
        if is_port_open(9222) and (not profile_dir or (cur_prof or "").lower() == profile_dir.lower()):
            return {"ok": True, "message": "Argon уже запущен на порту 9222.", "profile_dir": cur_prof or profile_dir}
        ok = hub.ensure_gemini_running(profile_dir=profile_dir, via_service=False)
        if ok:
            return {
                "ok": True,
                "message": "Argon запущен в Chrome (порт 9222 готов).",
                "profile_dir": hub._active_argon_profile_dir() or profile_dir,
            }
        return {"ok": False, "error": "Не удалось запустить Chrome-профиль Argon на порту 9222."}

    elif agent_name == "flow":
        import hub
        if profile_dir is None:
            try:
                acc_cfg = (hub.load_rules().get("accounts") or {})
                flow_idx = hub._active_account_index(acc_cfg, "flow_list", "flow")
                if flow_idx is not None:
                    for entry in (acc_cfg.get("flow_list") or []):
                        if isinstance(entry, dict) and entry.get("index") is not None and int(entry["index"]) == int(flow_idx) and entry.get("profile_dir"):
                            profile_dir = entry["profile_dir"]
                            break
            except Exception:
                pass
        cur_prof = _active_flow_profile_dir() if is_port_open(9223) else None
        if is_port_open(9223) and (not profile_dir or (cur_prof or "").lower() == profile_dir.lower()):
            return {"ok": True, "message": "Flow Studio уже открыт на порту 9223.", "profile_dir": cur_prof or profile_dir}
        chrome = hub._find_chrome()
        if not chrome:
            return {"ok": False, "error": "Chrome не найден для запуска Flow Studio."}
        was_open = is_port_open(9223)
        _kill_flow_chrome()
        if was_open:
            time.sleep(1.5)
        user_data = r"C:\FlowStudioData"
        os.makedirs(user_data, exist_ok=True)
        cmd = [
            chrome, "--remote-debugging-port=9223", "--remote-allow-origins=*",
            f"--user-data-dir={user_data}",
            "--no-first-run",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=CalculateNativeWinOcclusion",
            "--lang=en-US",
            "--accept-lang=en-US,ja-JP,ja,en",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ]
        if profile_dir:
            cmd.append(f"--profile-directory={profile_dir}")
        cmd.append("https://flow.google")
        hidden_desktop.launch_background(cmd)
        for _ in range(20):
            time.sleep(1)
            if is_port_open(9223):
                return {"ok": True, "message": "Flow Studio успешно запущен (порт 9223 готов).", "profile_dir": _active_flow_profile_dir() or profile_dir}
        return {"ok": False, "error": "Flow Studio запущен, но CDP порт 9223 не открылся за 20 с.", "profile_dir": profile_dir}

    elif agent_name == "antigravity":
        if _is_jio_antigravity_running():
            return {"ok": True, "message": "Antigravity Jio уже активен и готов к задачам."}
        try:
            cb_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "claude_bridge")
            if cb_dir not in sys.path:
                sys.path.insert(0, cb_dir)
            import antigravity_client
            antigravity_client.ensure_jio_running(timeout=90)
            return {"ok": True, "message": "Antigravity Jio запущен и готов (language_server отвечает)."}
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось запустить Antigravity Jio: {exc}"}

    elif agent_name == "deepseek":
        return {"ok": True, "message": "DeepSeek готов к обработке задач через headless dsh."}

    elif agent_name == "hermes":
        return {"ok": True, "message": "Hermes работает 24/7 на удалённом сервере."}

    return {"ok": False, "error": f"Неизвестный агент: {agent_name}"}

if __name__ == "__main__":
    statuses = get_agents_status()
    print("Статусы агентов:")
    for k, v in statuses.items():
        print(f"[{k}] {v['name']}: {v['note']} (running={v['running']})")
