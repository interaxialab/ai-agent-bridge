"""Окна Chrome моста в Windows: поиск, восстановление свёрнутого, активация (user32)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path
import hidden_desktop  # noqa: E402


def _find_gemini_hwnds():
    """Возвращает список (hwnd, is_iconic) видимых окон Chrome-профиля Argon (приоритетно) или Gemini Desktop."""
    _pids_seen, chrome_found, gemini_found = _enum_bridge_windows()
    return chrome_found if chrome_found else gemini_found


def _argon_profile_window_state() -> str:
    """'visible' — у Chrome-профиля Argon есть видимое (в т.ч. свёрнутое) окно;
    'hidden' — процессы профиля есть, а окон нет (фоновый режим Chrome);
    'unknown' — процессы профиля не видны (нет прав на cmdline, другая сессия) — не блокируем."""
    try:
        pids_seen, chrome_found, _gemini = _enum_bridge_windows()
    except Exception:
        return "unknown"
    if chrome_found:
        return "visible"
    return "hidden" if pids_seen else "unknown"


def _enum_bridge_windows():
    """(есть_процессы_профиля_Argon, окна Chrome-профиля Argon, окна Gemini Desktop)."""
    chrome_pids = set()
    gemini_pids = set()
    try:
        import psutil
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            name = (p.info.get("name") or "").lower()
            if name == "chrome.exe":
                cmdline = " ".join(p.info.get("cmdline") or []).lower()
                if "argongeminidata" in cmdline:
                    chrome_pids.add(p.info["pid"])
            elif name == "gemini.exe":
                gemini_pids.add(p.info["pid"])
    except Exception:
        pass

    chrome_found = []
    gemini_found = []
    _enum_desktop(hidden_desktop.DEFAULT, chrome_pids, gemini_pids, chrome_found, gemini_found)
    if not chrome_found:
        # Обычно Chrome моста работает на скрытом столе, на экране его нет.
        _enum_desktop(hidden_desktop.NAME, chrome_pids, gemini_pids, chrome_found, gemini_found)
    return bool(chrome_pids), chrome_found, gemini_found


def _enum_desktop(desktop, chrome_pids, gemini_pids, chrome_found, gemini_found):
    """Дополняет списки (hwnd, свёрнуто) окнами указанного рабочего стола."""
    u32 = ctypes.windll.user32
    hDesk = u32.OpenDesktopW(desktop, 0, False, 0x01FF)
    if not hDesk and desktop != hidden_desktop.DEFAULT:
        return
    prev_desk = None
    try:
        if hDesk:
            prev_desk = u32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
            u32.SetThreadDesktop(hDesk)

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _):
            if not u32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            buf = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, buf, 256)
            title = (buf.value or "").strip()
            if not title:
                return True
            entry = (int(hwnd), bool(u32.IsIconic(hwnd)))
            if pid.value in chrome_pids:
                chrome_found.append(entry)
            elif pid.value in gemini_pids or (not chrome_pids and not gemini_pids and title == "Gemini"):
                gemini_found.append(entry)
            return True

        u32.EnumWindows(_cb, 0)
    except Exception:
        pass
    finally:
        if hDesk:
            try:
                if prev_desk:
                    u32.SetThreadDesktop(prev_desk)
                u32.CloseDesktop(hDesk)
            except Exception:
                pass


def _restore_if_minimized_sync() -> bool:
    """Если окно Gemini свёрнуто, мягко разворачивает его без кражи фокуса, чтобы Chromium не замораживал рендер."""
    u32 = ctypes.windll.user32
    restored = False
    for hwnd, iconic in _find_gemini_hwnds():
        if iconic:
            u32.ShowWindowAsync(hwnd, 4)  # SW_SHOWNOACTIVATE
            restored = True
    return restored


def _activate_gemini_hwnd_sync() -> bool:
    """Разворачивает и выводит окно Gemini на передний план Windows (резерв, если фоновый клик не сработал)."""
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    wins = _find_gemini_hwnds()
    if not wins:
        return False

    hwnd, iconic = wins[0]
    if hidden_desktop.desktop_of(hwnd) == hidden_desktop.NAME:
        # На скрытом столе окно никому не мешает: делаем его активным там, на экран владельца не выводим.
        hidden_desktop.run_on(hidden_desktop.NAME, lambda: (u32.ShowWindow(hwnd, 9 if iconic else 5), u32.SetForegroundWindow(hwnd)))
        return True
    hDesk = u32.OpenDesktopW("Default", 0, False, 0x01FF)
    prev_desk = None
    ok = False
    try:
        if hDesk:
            prev_desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
            u32.SetThreadDesktop(hDesk)
        if iconic or u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            u32.ShowWindow(hwnd, 5)  # SW_SHOW
        fg = u32.GetForegroundWindow()
        if fg == hwnd:
            return True
        fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = k32.GetCurrentThreadId()
        tgt_tid = u32.GetWindowThreadProcessId(hwnd, None)
        if fg_tid and fg_tid != cur_tid:
            u32.AttachThreadInput(cur_tid, fg_tid, True)
        if tgt_tid and tgt_tid != cur_tid:
            u32.AttachThreadInput(cur_tid, tgt_tid, True)
        try:
            u32.BringWindowToTop(hwnd)
            ok = bool(u32.SetForegroundWindow(hwnd))
            if not ok or u32.GetForegroundWindow() != hwnd:
                u32.keybd_event(0x12, 0, 0, 0)  # ALT down
                u32.keybd_event(0x12, 0, 2, 0)  # ALT up
                ok = bool(u32.SetForegroundWindow(hwnd))
        finally:
            if fg_tid and fg_tid != cur_tid:
                u32.AttachThreadInput(cur_tid, fg_tid, False)
            if tgt_tid and tgt_tid != cur_tid:
                u32.AttachThreadInput(cur_tid, tgt_tid, False)
        ok = ok or (u32.GetForegroundWindow() == hwnd)
    except Exception:
        ok = False
    finally:
        if hDesk:
            try:
                if prev_desk:
                    u32.SetThreadDesktop(prev_desk)
                u32.CloseDesktop(hDesk)
            except Exception:
                pass

    if not ok:
        try:
            import sys
            hub_dir = str(_config.HUB_DIR)
            if hub_dir not in sys.path:
                sys.path.insert(0, hub_dir)
            import desktop_bridge
            res = desktop_bridge.desktop.focus_window(window_id=str(hwnd))
            if not res.get("ok"):
                res = desktop_bridge.desktop.focus_window(title="Gemini")
            ok = bool(res.get("ok"))
        except Exception:
            pass
    return ok
