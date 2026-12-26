"""
Скрытый рабочий стол Windows для агентов: их программы работают, но на экран владельца не выходят и фокус не берут.

Это отдельный объект Desktop (CreateDesktop) в той же сессии, а не «виртуальный стол» Win+Tab. Программы там
рисуются и управляются через CDP, дерево доступности и сообщения окнам. Живое окно между столами не переносится;
посмотреть на скрытый стол и поработать на нём (например, войти в аккаунт) можно через show():
python hidden_desktop.py show.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge_config as cfg  # noqa: E402

NAME = "ai_agents_hidden"
DEFAULT = "Default"
DESKTOP_ALL = 0x01FF | 0x000F0000


def enabled() -> bool:
    """Выключатель: переменная BRIDGE_HIDDEN_DESKTOP=0 возвращает прежнее поведение (всё на экране)."""
    return os.environ.get("BRIDGE_HIDDEN_DESKTOP", "1") != "0"


def _security():
    """Доступ к столу: владелец, Jio, система. Иначе агенты под Jio не увидят окон, запущенных службой, и наоборот."""
    import ntsecuritycon
    import pywintypes
    import win32api
    import win32con
    import win32security

    dacl = win32security.ACL()
    sids = [win32security.CreateWellKnownSid(win32security.WinLocalSystemSid),
            win32security.GetTokenInformation(
                win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY),
                win32security.TokenUser)[0]]
    for user in (Path(cfg.JIO_HOME).name, *cfg.WINDOWS_ACCOUNTS):
        try:
            sids.append(win32security.LookupAccountName(None, user)[0])
        except pywintypes.error:
            pass
    for sid in {str(s): s for s in sids}.values():
        dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.GENERIC_ALL, sid)
    sd = win32security.SECURITY_DESCRIPTOR()
    sd.SetSecurityDescriptorDacl(1, dacl, 0)
    sa = win32security.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = sd
    return sa


_handle = None
_handle_lock = threading.Lock()


def ensure():
    """Открывает или создаёт скрытый стол и держит его, пока жив этот процесс."""
    global _handle
    import pywintypes
    import win32con
    import win32service

    with _handle_lock:
        if _handle is None:
            try:
                _handle = win32service.OpenDesktop(NAME, 0, False, DESKTOP_ALL)
            except pywintypes.error:
                _handle = win32service.CreateDesktop(NAME, 0, win32con.GENERIC_ALL, _security())
        return _handle


def exists() -> bool:
    h = ctypes.windll.user32.OpenDesktopW(NAME, 0, False, 0x0001)
    if h:
        ctypes.windll.user32.CloseDesktop(h)
    return bool(h)


def run_on(desktop: str, fn: Callable[[], Any], timeout: float = 5.0) -> Any:
    """Выполняет fn в потоке, привязанном к столу desktop."""
    box: list = []
    err: list = []

    def runner() -> None:
        u32 = ctypes.windll.user32
        h = u32.OpenDesktopW(desktop, 0, False, 0x01FF)
        prev = None
        try:
            if h:
                prev = u32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
                u32.SetThreadDesktop(h)
            elif desktop != DEFAULT:
                raise OSError(f"Рабочий стол {desktop} недоступен")
            box.append(fn())
        except Exception as e:  # noqa: BLE001
            err.append(e)
        finally:
            if h:
                if prev:
                    u32.SetThreadDesktop(prev)
                u32.CloseDesktop(h)

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"Операция на рабочем столе {desktop} превысила тайм-аут ({timeout} с)")
    if err:
        raise err[0]
    return box[0]


def windows(desktop: str = NAME, visible_only: bool = True) -> list:
    """Окна верхнего уровня на столе: [{hwnd, title, pid}]."""
    from ctypes import wintypes

    def collect() -> list:
        u32 = ctypes.windll.user32
        out: list = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            if visible_only and not u32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            buf = ctypes.create_unicode_buffer(512)
            if pid.value != os.getpid():  # заголовок своего окна спрашивается у его потока, а он ждёт нас — взаимная блокировка
                u32.GetWindowTextW(hwnd, buf, 512)
            out.append({"hwnd": int(hwnd), "title": buf.value.strip(), "pid": int(pid.value)})
            return True

        u32.EnumWindows(cb, 0)
        return out

    if desktop != DEFAULT and not exists():
        return []
    return run_on(desktop, collect)


def desktop_of(hwnd: int) -> str:
    """Имя стола, на котором живёт окно верхнего уровня."""
    return NAME if any(w["hwnd"] == int(hwnd) for w in windows(NAME, visible_only=False)) else DEFAULT


def spawn(cmd: list, desktop: str = NAME, cwd: Optional[str] = None, flags: int = 0,
          stdout=None, stderr=None, show: Optional[int] = None):
    """Запускает программу на столе desktop (subprocess этого не умеет). Возвращает (handle, pid)."""
    import msvcrt
    import win32con
    import win32process

    if desktop != DEFAULT:
        ensure()
    si = win32process.STARTUPINFO()
    si.lpDesktop = f"WinSta0\\{desktop}"
    if show is not None:
        si.dwFlags |= win32con.STARTF_USESHOWWINDOW
        si.wShowWindow = show
    if stdout is not None:
        for f in (stdout, stderr):
            os.set_handle_inheritable(msvcrt.get_osfhandle(f.fileno()), True)
        si.dwFlags |= win32con.STARTF_USESTDHANDLES
        si.hStdOutput = msvcrt.get_osfhandle(stdout.fileno())
        si.hStdError = msvcrt.get_osfhandle(stderr.fileno())
    h, t, pid, _ = win32process.CreateProcess(None, subprocess.list2cmdline([str(c) for c in cmd]), None, None,
                                              stdout is not None, flags, None, cwd, si)
    t.Close()
    return h, pid


def launch_background(cmd: list) -> int:
    """Запуск окна моста (Chrome, Jio): на скрытом столе, а если он выключен — как раньше, на экране.
    Chrome агентов всегда без звука: на странице Flow или Vids ролик и музыка запускаются сами. В готовых файлах звук есть."""
    if Path(cmd[0]).name.lower() == "chrome.exe" and "--mute-audio" not in cmd:
        cmd = [cmd[0], "--mute-audio", *cmd[1:]]
    h, pid = spawn(cmd, NAME if enabled() else DEFAULT, flags=getattr(subprocess, "DETACHED_PROCESS", 0))
    h.Close()
    return pid


def run_captured(cmd: list, timeout: float, stop: Optional[threading.Event] = None, desktop: str = NAME) -> tuple:
    """Консольная команда на скрытом столе: (код, stdout, stderr). TimeoutExpired — как у subprocess."""
    import win32event
    import win32process

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        h, _pid = spawn(cmd, desktop, flags=subprocess.CREATE_NO_WINDOW, stdout=out, stderr=err)
        try:
            end = time.monotonic() + timeout
            while win32event.WaitForSingleObject(h, 100) != win32event.WAIT_OBJECT_0:
                if (stop and stop.is_set()) or time.monotonic() >= end:
                    win32process.TerminateProcess(h, 1)
                    raise subprocess.TimeoutExpired(cmd, timeout)
            code = win32process.GetExitCodeProcess(h)
        finally:
            h.Close()
        out.seek(0)
        err.seek(0)
        return code, out.read().decode("utf-8", "replace"), err.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- клавиатура для окон скрытого стола
# SendInput работает только на видимом столе, поэтому клавиши отправляются сообщениями прямо окну.

_VK = {"enter": 0x0D, "return": 0x0D, "escape": 0x1B, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
       "delete": 0x08, "forwarddelete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
       "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "insert": 0x2D, **{f"f{i}": 0x6F + i for i in range(1, 13)}}
_MOD = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12}


class _GuiInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("flags", ctypes.c_uint)] + [
        (n, ctypes.c_void_p) for n in ("active", "focus", "capture", "menu", "move", "caret")] + [("rc", ctypes.c_long * 4)]


def _focused(hwnd: int) -> int:
    """Окно с фокусом ввода внутри потока hwnd (вызывать на скрытом столе)."""
    u32 = ctypes.windll.user32
    info = _GuiInfo()
    info.cbSize = ctypes.sizeof(info)
    ok = u32.GetGUIThreadInfo(u32.GetWindowThreadProcessId(hwnd, None), ctypes.byref(info))
    return int((ok and info.focus) or hwnd)


def parse_keys(keys: str) -> tuple:
    """'ctrl+shift+s' → (коды модификаторов, код клавиши)."""
    parts = [p.strip().lower() for p in str(keys or "").split("+") if p.strip()]
    if not parts:
        raise ValueError("press: пустая клавиша")
    if any(p not in _MOD for p in parts[:-1]):
        raise ValueError(f"press: неизвестное сочетание {keys!r}")
    last = parts[-1]
    if last in _VK:
        vk = _VK[last]
    elif len(last) == 1 and last.isascii() and last.isalnum():
        vk = ord(last.upper())
    else:
        raise ValueError(f"press: неизвестная клавиша {last!r}")
    return [_MOD[p] for p in parts[:-1]], vk


def press(hwnd: int, keys: str) -> None:
    """Нажатие клавиши или сочетания в окне скрытого стола."""
    mods, vk = parse_keys(keys)

    def send() -> None:
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        target = _focused(hwnd)
        me, tid = k32.GetCurrentThreadId(), u32.GetWindowThreadProcessId(target, None)
        # Общее с программой состояние ctrl/shift/alt; и для обычной клавиши — чтобы чужой Shift на неё не повлиял
        attached = bool(u32.AttachThreadInput(me, tid, True))
        down, up = (0x104, 0x105) if 0x12 in mods else (0x100, 0x101)
        state = (ctypes.c_ubyte * 256)()
        try:
            for m in mods:
                state[m] = 0x80
            if attached:
                u32.SetKeyboardState(state)
            scan = u32.MapVirtualKeyW(vk, 0) << 16
            u32.PostMessageW(target, down, vk, 1 | scan)
            u32.PostMessageW(target, up, vk, 0xC0000001 | scan)
            # Ждём, пока программа разберёт клавишу: иначе занятая программа увидит её уже с ctrl/shift следующего нажатия.
            u32.SendMessageTimeoutW(target, 0, 0, 0, 0x0002, 2000, None)
            time.sleep(0.15 if mods else 0.05)
        finally:
            if attached:
                u32.SetKeyboardState((ctypes.c_ubyte * 256)())
                u32.AttachThreadInput(me, tid, False)

    run_on(NAME, send)


# Мышь: сообщения самому внутреннему окну под точкой; x, y — координаты экрана.

def _mouse_target(hwnd: int, x: int, y: int) -> int:
    import win32gui

    target = hwnd
    while True:
        inner = win32gui.ChildWindowFromPointEx(target, win32gui.ScreenToClient(target, (x, y)), 0x0001 | 0x0004)
        if not inner or inner == target:  # скрытые и прозрачные для мыши окна пропускаем
            return target
        target = inner


def _point(x: int, y: int) -> int:
    return (y & 0xFFFF) << 16 | (x & 0xFFFF)


def click_at(hwnd: int, x: int, y: int, button: str = "left", double: bool = False) -> None:
    """Клик левой или правой кнопкой, double — двойной."""
    down, up, dbl, held = {"left": (0x201, 0x202, 0x203, 1), "right": (0x204, 0x205, 0x206, 2)}[button]

    def send() -> None:
        import win32gui

        u32 = ctypes.windll.user32
        target = _mouse_target(hwnd, x, y)
        pos = _point(*win32gui.ScreenToClient(target, (x, y)))
        events = [(0x200, 0), (down, held), (up, 0)] + ([(dbl, held), (up, 0)] if double else [])
        for msg, keys in events:
            u32.PostMessageW(target, msg, keys, pos)

    run_on(NAME, send)


def wheel_at(hwnd: int, x: int, y: int, notches: int) -> None:
    """Прокрутка колёсиком: notches > 0 — вниз."""

    def send() -> None:
        target = _mouse_target(hwnd, x, y)
        for _ in range(abs(notches)):
            ctypes.windll.user32.PostMessageW(target, 0x20A, ((-120 if notches > 0 else 120) & 0xFFFF) << 16, _point(x, y))
            time.sleep(0.02)

    run_on(NAME, send)


def drag(hwnd: int, x: int, y: int, to_x: int, to_y: int) -> None:
    """Нажать в (x, y), провести до (to_x, to_y), отпустить."""

    def send() -> None:
        import win32gui

        post = ctypes.windll.user32.PostMessageW
        target = _mouse_target(hwnd, x, y)  # программа «захватывает» мышь: всё получает окно, где нажали

        def at(part: float) -> int:
            return _point(*win32gui.ScreenToClient(target, (round(x + (to_x - x) * part), round(y + (to_y - y) * part))))

        post(target, 0x200, 0, at(0))
        post(target, 0x201, 1, at(0))
        for i in range(1, 16):
            time.sleep(0.02)
            post(target, 0x200, 1, at(i / 15))
        time.sleep(0.05)
        post(target, 0x202, 0, at(1))

    run_on(NAME, send)


def type_into(hwnd: int, x: int, y: int, text: str) -> None:
    """Ставит фокус на элемент в точке (x, y) окна скрытого стола и вводит текст посимвольно."""

    def send() -> None:
        import uiautomation as ua

        u32 = ctypes.windll.user32
        u32.SetForegroundWindow(hwnd)  # только внутри скрытого стола
        with ua.UIAutomationInitializerInThread():
            ctrl = ua.ControlFromPoint(x, y)
            if ctrl is None or ctrl.GetTopLevelControl() is None or ctrl.GetTopLevelControl().NativeWindowHandle != hwnd:
                raise OSError("поле ввода перекрыто другим окном")
            ctrl.SetFocus()
        time.sleep(0.1)
        target = _focused(hwnd)
        raw = text.replace("\r\n", "\r").replace("\n", "\r").encode("utf-16-le")
        for i in range(0, len(raw), 2):
            u32.PostMessageW(target, 0x102, int.from_bytes(raw[i:i + 2], "little"), 1)
        time.sleep(0.1)

    run_on(NAME, send, timeout=10.0)


# ---------------------------------------------------------------- посмотреть на скрытый стол

VIEW_LIMIT_S = 15 * 60   # сам вернёт на обычный стол, даже если о нём забыли


def _switch(desktop: str) -> bool:
    """Показывает стол на экране."""
    u32 = ctypes.windll.user32
    h = u32.OpenDesktopW(desktop, 0, False, 0x0100)
    try:
        return bool(h and u32.SwitchDesktop(h))
    finally:
        if h:
            u32.CloseDesktop(h)


def show(limit_s: float = VIEW_LIMIT_S) -> bool:
    """Показывает скрытый стол с панелью «Вернуться» и ждёт возврата. Обычный стол возвращается при любом исходе:
    по кнопке, по времени, если панель упала."""
    import win32api
    import win32event
    import winerror

    mutex = win32event.CreateMutex(None, False, "ai_agents_hidden_view")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return False
    py = Path(sys.executable).with_name("pythonw.exe")
    ensure()
    handle, _pid = spawn([py if py.is_file() else sys.executable, os.path.abspath(__file__), "panel"], NAME)
    try:
        time.sleep(0.7)
        if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0:
            return False  # панель не запустилась — без кнопки возврата стол не показываем
        _switch(NAME)
        win32event.WaitForSingleObject(handle, int(limit_s * 1000))
        return True
    finally:
        _switch(DEFAULT)
        try:
            import win32process
            win32process.TerminateProcess(handle, 0)
        except Exception:  # noqa: BLE001
            pass
        handle.Close()
        mutex.Close()


def show_detached() -> None:
    """Показ скрытого стола из службы или «Хаба агентов»: отдельным процессом на обычном столе."""
    py = Path(sys.executable).with_name("pythonw.exe")
    h, _ = spawn([py if py.is_file() else sys.executable, os.path.abspath(__file__), "show"], DEFAULT,
                 flags=subprocess.DETACHED_PROCESS)
    h.Close()


def panel() -> None:
    """Полоса вверху скрытого стола: окна агентов и кнопка возврата."""
    import tkinter as tk

    u32 = ctypes.windll.user32
    root = tk.Tk()
    root.title("Панель агентов")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#1f2937")
    font = ("Segoe UI", 11)

    def button(parent, text, command, bg="#374151"):
        return tk.Button(parent, text=text, command=command, font=font, bg=bg, fg="white", relief="flat", padx=12, pady=6)

    tk.Label(root, text="Рабочий стол агентов", font=("Segoe UI", 11, "bold"), bg="#1f2937", fg="white").pack(side="left", padx=12)
    box = tk.Frame(root, bg="#1f2937")
    box.pack(side="left")
    button(root, "Вернуться к себе", lambda: (_switch(DEFAULT), root.destroy()), "#2563eb").pack(side="right", padx=10, pady=8)

    def start(agent: str) -> None:
        def work() -> None:
            sys.path.insert(0, str(cfg.HUB_DIR))
            import agent_launcher
            agent_launcher.start_agent(agent)
        threading.Thread(target=work, daemon=True).start()

    button(root, "Открыть Flow", lambda: start("flow")).pack(side="right", padx=4)
    button(root, "Открыть Gemini", lambda: start("argon")).pack(side="right", padx=4)
    shown: list = [None]

    def refresh() -> None:
        me = os.getpid()
        wins = [(w["hwnd"], w["title"]) for w in windows(NAME) if w["title"] and w["pid"] != me]
        if wins != shown[0]:
            shown[0] = wins
            for child in box.winfo_children():
                child.destroy()
            for hwnd, title in wins[:8]:
                def front(h=hwnd) -> None:
                    if u32.IsIconic(h):
                        u32.ShowWindow(h, 9)
                    u32.SetForegroundWindow(h)
                button(box, title[:24] + ("…" if len(title) > 24 else ""), front).pack(side="left", padx=3)
            if not wins:
                tk.Label(box, text="сейчас открытых окон нет", font=font, bg="#1f2937", fg="#9ca3af").pack(side="left")
            root.update_idletasks()
            root.geometry(f"+{max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)}+0")
        root.after(1500, refresh)

    refresh()
    root.mainloop()


# ---------------------------------------------------------------- уборка

IDLE_CLOSE_S = 6 * 3600
_KEEP = ("argongeminidata", "flowstudiodata", "antigravity_jio_bin", "hidden_desktop.py")


def close_forgotten(max_age_s: float = IDLE_CLOSE_S) -> list:
    """Просит закрыться программы, которые агенты открыли на скрытом столе и забыли: там их никто не видит.
    Окна мостов не трогает; программа с несохранённым документом останется открытой и спросит о нём."""
    import psutil

    closed = []
    for w in windows(NAME):
        if not w["title"]:
            continue
        try:
            p = psutil.Process(w["pid"])
            line = " ".join([p.exe(), *p.cmdline()]).lower()
            age = time.time() - p.create_time()
        except (psutil.Error, OSError):
            continue
        if age < max_age_s or any(k in line for k in _KEEP):
            continue
        run_on(NAME, lambda h=w["hwnd"]: ctypes.windll.user32.PostMessageW(h, 0x10, 0, 0))
        closed.append(w["title"])
    return closed


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "list"
    if command == "show":
        show(float(sys.argv[2]) if len(sys.argv) > 2 else VIEW_LIMIT_S)
    elif command == "panel":
        panel()
    elif command == "run":  # выполнить команду на скрытом столе и вернуть её код и ошибки
        rc, so, se = run_captured(sys.argv[2:], 600)
        sys.stdout.write(so)
        sys.stderr.write(se)
        sys.exit(rc)
    else:
        for item in windows(NAME):
            if item["title"]:
                print(f"w-{item['hwnd']}\t{item['title']}")
