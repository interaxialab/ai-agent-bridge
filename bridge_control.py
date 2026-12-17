"""bridge_control — состояние и жизненный цикл мостов.

    python bridge_control.py status [--json]   # одна таблица: служба, MCP-серверы, Jio, Hermes, Chrome, подключения
    python bridge_control.py start             # запустить службу pc_bridge_service, если её нет
    python bridge_control.py stop              # остановить службу (с записью причины в её пульс)
    python bridge_control.py restart [--dry-run] [--service-only] [--force]
                                               # привести всё к текущему коду: служба, MCP-серверы на старом коде,
                                               # окно Jio (если его MCP устарел и Jio ничем не занят)

Обычно вызывается через bridge.ps1 (status / start / stop / restart).
Процесс «на старом коде» — запущен раньше последней правки .py мостов (bridge_runtime.is_stale).
MCP-серверы в сессиях Claude Code приложение само не перезапускает: после restart в каждой сессии —
/mcp → Reconnect (или полный перезапуск Claude, если сессия старше переезда папки).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge_config as cfg  # noqa: E402
import bridge_runtime as rt  # noqa: E402

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MCP_SCRIPTS = {
    "claude_unified_mcp.py": "team_bridge",
    "hub_mcp.py": "agent_hub",
    "browser_mcp.py": "bridge_browser",
    "gemini_desktop_mcp.py": "gemini_desktop",
}
SERVICE_SCRIPT = "pc_bridge_service.py"
JIO_MARK = cfg.JIO_MARK


@dataclass
class Proc:
    pid: int
    ppid: int
    name: str
    created: float
    cmd: str


@dataclass
class Row:
    item: str
    state: str          # ok | warn | fail | info
    detail: str


@dataclass
class Report:
    rows: list = field(default_factory=list)
    code_changed_at: float = 0.0
    code_file: str = ""
    commit: str = ""

    def add(self, item: str, state: str, detail: str) -> None:
        self.rows.append(Row(item, state, detail))

    @property
    def problems(self) -> list:
        return [r for r in self.rows if r.state == "fail"]


# ---------------------------------------------------------------- процессы

def list_processes() -> list[Proc]:
    """Все процессы с командной строкой — через CIM (видит и процессы пользователя Jio)."""
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | ForEach-Object { "
              "[pscustomobject]@{p=$_.ProcessId; pp=$_.ParentProcessId; n=$_.Name; "
              "c=([DateTimeOffset]$_.CreationDate).ToUnixTimeMilliseconds(); l=$_.CommandLine} } "
              "| ConvertTo-Json -Compress")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=90, creationflags=CREATE_NO_WINDOW)
    data = json.loads(r.stdout or "[]")
    if isinstance(data, dict):
        data = [data]
    return [Proc(int(d["p"]), int(d.get("pp") or 0), d.get("n") or "", (d.get("c") or 0) / 1000.0, d.get("l") or "")
            for d in data]


def script_of(p: Proc) -> Optional[str]:
    if not p.name.lower().startswith("python"):
        return None
    m = re.search(r"([\w]+\.py)", p.cmd or "")
    return m.group(1) if m and not _other_copy(p.cmd) else None


def _other_copy(cmd: str) -> bool:
    """Процесс другой копии мостов на этом же ПК: чужие не показываем и не останавливаем."""
    m = re.search(r"([A-Za-z]:[\\/][^\"<>|*?]*[\\/])(?:agent_hub|claude_bridge|gemini_bridge)[\\/]\w+\.py", cmd or "")
    if not m:
        return False
    root = re.sub(r".*\.exe\s+", "", m.group(1), flags=re.I)  # «python.exe C:\…» без кавычек
    return os.path.normcase(os.path.normpath(root)) != os.path.normcase(str(cfg.BRIDGE_ROOT))


def owner_of(p: Proc, by_pid: dict) -> str:
    parent = by_pid.get(p.ppid)
    if not parent:
        return "родитель завершился"
    pn = parent.name.lower()
    if pn == "claude.exe":
        return f"Claude Code (claude.exe {parent.pid})"
    if "language_server" in pn:
        return "Antigravity Jio" if JIO_MARK.lower() in (parent.cmd or "").lower() else "Antigravity (основной)"
    if "hermes" in pn:
        return "Hermes"
    return f"{parent.name} {parent.pid}"


def _fmt(ts: float) -> str:
    return time.strftime("%d.%m %H:%M:%S", time.localtime(ts)) if ts else "?"


def _port_open(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def service_http() -> Optional[dict]:
    try:
        with urllib.request.urlopen(f"{cfg.PC_BRIDGE_URL}/api/status", timeout=15) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- status

def jio_models() -> Optional[str]:
    """Остаток квоты моделей Jio, если его language_server запущен (сам Jio не запускается)."""
    sys.path.insert(0, str(cfg.CLAUDE_BRIDGE_DIR))
    import antigravity_client as ac

    if not ac.is_jio_running():
        return None
    models = ac._read_model_catalog(ac.get_ls_environment()) or {}
    parts = []
    for name in ac.JIO_MODEL_ORDER:
        info = models.get(name) or {}
        frac = (info.get("quotaInfo") or {}).get("remainingFraction")
        parts.append(f"{name}: {'нет в каталоге' if not info else ('квота ?' if frac is None else f'{frac:.0%}')}")
    return "; ".join(parts)


def build_report(procs: Optional[list[Proc]] = None, with_doctor: bool = True, with_jio: bool = True) -> Report:
    rep = Report()
    rep.code_changed_at, rep.code_file = rt.newest_code_file()
    rep.commit = rt.git_commit()
    procs = list_processes() if procs is None else procs
    by_pid = {p.pid: p for p in procs}

    # Служба
    svc = [p for p in procs if script_of(p) == SERVICE_SCRIPT]
    http = service_http()
    if not svc and not http:
        verdict = rt.previous_run_verdict(rt.read_heartbeat()) or "пульса нет"
        rep.add("Служба pc_bridge_service", "fail", f"не запущена ({verdict}). Запуск: bridge.ps1 start")
    elif http and not svc:
        rep.add("Служба pc_bridge_service", "warn", f"на порту {cfg.PC_BRIDGE_PORT} отвечает не эта копия мостов")
    elif len(svc) > 1:
        rep.add("Служба pc_bridge_service", "fail", f"запущено {len(svc)} копий: PID {[p.pid for p in svc]}")
    else:
        started = svc[0].created if svc else 0
        stale = rt.is_stale(started, rep.code_changed_at) if started else False
        state = "warn" if stale or not http else "ok"
        detail = (f"PID {svc[0].pid if svc else '?'}, запущена {_fmt(started)}"
                  + (", на старом коде — bridge.ps1 restart" if stale else "")
                  + ("" if http else ", HTTP :%d не отвечает" % cfg.PC_BRIDGE_PORT))
        if http and http.get("vpn"):
            detail += f"; VPN: {http['vpn'].get('message', '?')}"
        rep.add("Служба pc_bridge_service", state, detail)

    # MCP-серверы
    mcps = [p for p in procs if script_of(p) in MCP_SCRIPTS]
    if not mcps:
        rep.add("MCP-серверы мостов", "info", "ни одного не запущено (их поднимают Claude, Antigravity и Hermes)")
    for p in sorted(mcps, key=lambda x: (script_of(x), x.created)):
        stale = rt.is_stale(p.created, rep.code_changed_at)
        rep.add(f"MCP {MCP_SCRIPTS[script_of(p)]}", "warn" if stale else "ok",
                f"{owner_of(p, by_pid)}, PID {p.pid}, запущен {_fmt(p.created)}"
                + (", на старом коде" if stale else ""))

    # Antigravity Jio
    jio_win = [p for p in procs if p.name.lower() == "antigravity.exe" and JIO_MARK.lower() in p.cmd.lower()
               and "--type=" not in p.cmd]
    if with_jio:
        try:
            models = jio_models()
        except Exception as exc:  # noqa: BLE001
            models = f"каталог не прочитан: {exc}"
    else:
        models = None
    if jio_win:
        rep.add("Antigravity Jio", "ok", f"окно открыто (PID {jio_win[0].pid})" + (f"; модели — {models}" if models else ""))
    else:
        rep.add("Antigravity Jio", "info", "окно закрыто — поднимется само при задаче")

    # Hermes и Chrome
    hermes = [p for p in procs if p.name.lower().startswith("hermes")]
    rep.add("Hermes", "ok" if hermes else "info", f"запущен (PID {hermes[0].pid})" if hermes else "не запущен")
    rep.add("Chrome Argon/Neon (CDP 9222)", "ok" if _port_open(9222) else "info",
            "открыт" if _port_open(9222) else "закрыт — откроется при задаче")
    rep.add("Chrome Flow (CDP 9223)", "ok" if _port_open(9223) else "info",
            "открыт" if _port_open(9223) else "закрыт — откроется при задаче")

    # Подключения
    if with_doctor:
        import bridge_setup
        found = bridge_setup.doctor(verbose=False)
        rep.add("Подключения (doctor)", "fail" if found else "ok",
                "в порядке" if not found else f"{len(found)} расхождений — bridge.ps1 doctor / install")
    return rep


def print_report(rep: Report) -> None:
    marks = {"ok": "OK", "warn": "!!", "fail": "XX", "info": "--"}
    print(f"Код мостов: {rep.commit}, последняя правка {_fmt(rep.code_changed_at)} ({rep.code_file})")
    width = max(len(r.item) for r in rep.rows)
    for r in rep.rows:
        print(f"[{marks[r.state]}] {r.item.ljust(width)}  {r.detail}")


def own_start_time() -> float:
    try:
        import psutil
        return psutil.Process().create_time()
    except Exception:  # noqa: BLE001
        return time.time()


def mcp_status_text(started_at: float, name: str, full: bool = False) -> str:
    """Текст для MCP-инструмента bridge_status: свежий ли код у этого сервера, при full — вся таблица."""
    me = rt.describe_process(started_at, name)
    lines = [f"{name}: PID {me['pid']}, запущен {me['started_at']}; код мостов {me['commit']}, "
             f"последняя правка {me['code_changed_at']} ({me['code_changed_file']}).", me["advice"]]
    if full:
        rep = build_report(with_jio=False)
        lines.append("")
        marks = {"ok": "OK", "warn": "!!", "fail": "XX", "info": "--"}
        lines += [f"[{marks[r.state]}] {r.item}: {r.detail}" for r in rep.rows]
    return "\n".join(lines)


# ---------------------------------------------------------------- start / stop / restart

def _ping(timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"{cfg.PC_BRIDGE_URL}/api/ping", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.7)
    return False


def _kill(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)


def start_service(log=print) -> bool:
    if service_http():
        if not any(script_of(p) == SERVICE_SCRIPT for p in list_processes()):
            log(f"Порт {cfg.PC_BRIDGE_PORT} занят другой копией мостов. Чтобы запустить и эту, задайте в bridge_local.json "
                "другой PC_BRIDGE_PORT.")
            return False
        log("Служба уже работает.")
        return True
    subprocess.Popen(["wscript.exe", str(cfg.HUB_DIR / "run_pc_bridge.vbs")], creationflags=CREATE_NO_WINDOW)
    ok = _ping(25)
    log("Служба запущена и отвечает." if ok else "Служба не ответила за 25 с — смотрите agent_hub/log/pc_bridge.log.")
    return ok


def stop_service(reason: str, procs: Optional[list[Proc]] = None, log=print) -> int:
    procs = list_processes() if procs is None else procs
    svc = [p for p in procs if script_of(p) == SERVICE_SCRIPT]
    hb = rt.read_heartbeat()
    if hb and any(p.pid == hb.get("pid") for p in svc):
        hb.update(stopped=reason, stopped_at=time.time())
        rt.write_heartbeat(hb)
    for p in svc:
        _kill(p.pid)
        log(f"Служба остановлена: PID {p.pid} ({reason}).")
    if not svc:
        log("Служба не была запущена.")
    return len(svc)


def restart(dry_run: bool = False, service_only: bool = False, force: bool = False, log=print) -> dict:
    procs = list_processes()
    code_mtime, code_file = rt.newest_code_file()
    log(f"Последняя правка кода мостов: {_fmt(code_mtime)} ({code_file})")
    out = {"service": None, "mcp_stopped": [], "jio_restarted": False, "reconnect_claude": False}

    svc = [p for p in procs if script_of(p) == SERVICE_SCRIPT]
    need = force or not svc or any(rt.is_stale(p.created, code_mtime) for p in svc)
    if need:
        out["service"] = "restart"
        log("Служба: " + ("будет перезапущена" if dry_run else "перезапуск"))
        if not dry_run:
            stop_service("перезапуск командой bridge restart", procs, log=lambda *_: None)
            time.sleep(0.8)
            start_service(log)
    else:
        log(f"Служба: PID {svc[0].pid} уже на новом коде.")
    if service_only:
        return out

    by_pid = {p.pid: p for p in procs}
    stale = [p for p in procs if script_of(p) in MCP_SCRIPTS and rt.is_stale(p.created, code_mtime)]
    jio_stale = [] if cfg.ANTIGRAVITY_SHARED else [p for p in stale if owner_of(p, by_pid) == "Antigravity Jio"]
    for p in stale:
        if p in jio_stale:
            continue
        log(f"MCP {MCP_SCRIPTS[script_of(p)]} ({owner_of(p, by_pid)}, PID {p.pid}) — старый код, "
            + ("будет остановлен" if dry_run else "остановлен"))
        out["mcp_stopped"].append(p.pid)
        if "Claude Code" in owner_of(p, by_pid):
            out["reconnect_claude"] = True
        if not dry_run:
            _kill(p.pid)

    if jio_stale:
        sys.path.insert(0, str(cfg.HUB_DIR))
        import jio_idle

        if jio_idle.hub_task_running():
            log("Jio: MCP на старом коде, но Jio сейчас выполняет задачу — окно не перезапускаю, "
                "повторите bridge.ps1 restart позже.")
        else:
            log("Jio: MCP на старом коде — " + ("окно будет перезапущено" if dry_run else "перезапускаю окно"))
            out["jio_restarted"] = True
            if not dry_run:
                for p in procs:
                    if JIO_MARK.lower() in (p.cmd or "").lower():
                        _kill(p.pid)
                for p in jio_stale:  # MCP-процессы Jio могут пережить своё окно
                    _kill(p.pid)
                time.sleep(2)
                sys.path.insert(0, str(cfg.CLAUDE_BRIDGE_DIR))
                import antigravity_client as ac
                env = ac.ensure_jio_running(timeout=180)
                log("Jio поднят." if env.get("ANTIGRAVITY_LS_ADDRESS") else "Jio не поднялся — см. bridge.ps1 status.")

    if out["reconnect_claude"]:
        log("Дальше: в каждой открытой сессии Claude Code — /mcp → Reconnect у team_bridge и gemini_desktop.")
    if dry_run:
        log("(пробный запуск: ничего не остановлено)")
    return out


def main(argv: Optional[list[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Состояние и перезапуск мостов")
    ap.add_argument("command", choices=["status", "start", "stop", "restart"])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--service-only", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.command == "status":
        rep = build_report()
        if a.json:
            print(json.dumps({"commit": rep.commit, "code_changed_at": rep.code_changed_at,
                              "rows": [asdict(r) for r in rep.rows]}, ensure_ascii=False, indent=1))
        else:
            print_report(rep)
        return 1 if rep.problems else 0
    if a.command == "start":
        return 0 if start_service() else 1
    if a.command == "stop":
        stop_service("остановлена командой bridge stop")
        return 0
    restart(dry_run=a.dry_run, service_only=a.service_only, force=a.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
