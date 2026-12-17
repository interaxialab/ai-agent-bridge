"""
desktop_bridge.py — Модуль интеграции agent-desktop (Vercel Labs) для agent_hub.
Позволяет ИИ-агентам управлять десктопными приложениями на ПК владельца (Windows)
через дерево доступности (Accessibility Tree) БЕЗ скриншотов и без захвата мыши.
"""

import ctypes
import inspect
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("desktop_bridge")

import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402
import hidden_desktop as hd  # noqa: E402
# Путь к исполняемому файлу agent-desktop
LOCAL_EXE = str(cfg.AGENT_DESKTOP_EXE)
CMD_WRAPPER = str(cfg.AGENT_DESKTOP_CMD)
DEFAULT_SCREENSHOT_DIR = str(cfg.SCREENSHOT_DIR)
MAX_BATCH_STEPS = 25
LAUNCH_GRACE_S = 3.0   # обычные программы agent-desktop запускает быстрее
LAUNCH_TIMEOUT_S = 25.0
MAX_STEP_WAIT_MS = 10000
# Общий предел времени одного пакета run_steps: ожидания урезаются до остатка, после него пакет останавливается
MAX_BATCH_TOTAL_MS = 60000
# Действия, разрешённые в пакете. Вложенный run_steps и служебные методы (_...) запрещены:
# иначе вложенность обходит MAX_BATCH_STEPS, а методы с результатом не-словарём роняют пакет.
BATCH_ACTIONS = frozenset({
    "click", "click_point", "scroll", "drag", "find_text", "select", "set_value", "type_text", "clear", "press", "launch", "close_app",
    "focus_window", "snapshot", "find", "list_windows", "list_apps",
    "wait", "sleep", "screenshot", "capture_window_screenshot",
})


def _run_on_default_desktop(worker_fn, timeout: float = 5.0) -> Any:
    """Выполняет функцию в потоке, привязанном к WinSta0\\Default, чтобы не зависеть от сессии."""
    return hd.run_on(hd.DEFAULT, worker_fn, timeout)


def _hwnd_of(window_id: Any) -> Optional[int]:
    """'w-133452' или '133452' → HWND."""
    raw = str(window_id or "").strip()
    try:
        return int(raw[2:] if raw.startswith("w-") else raw)
    except ValueError:
        return None


def get_agent_desktop_bin() -> str:
    """Возвращает актуальный путь к бинарнику agent-desktop."""
    if os.path.isfile(LOCAL_EXE):
        return LOCAL_EXE
    cmd = shutil.which("agent-desktop")
    if cmd:
        return cmd
    if os.path.isfile(CMD_WRAPPER):
        return CMD_WRAPPER
    return "agent-desktop"


class DesktopBridge:
    """Обертка над agent-desktop CLI для вызова из Python и моста agent_hub."""

    def __init__(self, bin_path: Optional[str] = None):
        self.bin_path = bin_path or get_agent_desktop_bin()
        self._launched: Dict[str, str] = {}  # имя, с которым запускали → id окна («calc» → окно CalculatorApp.exe)
        self._snap_window: Dict[str, int] = {}  # снимок скрытого стола → окно: по @ref видно, где выполнять действие
        self._shots: Dict[int, tuple] = {}  # окно → (ширина и высота окна, ширина снимка): для click_point
        self._last_hidden: Optional[int] = None  # скрытое окно, с которым работали последним (для press без окна)
        self._screen_used = False  # последним было окно на экране владельца: press без окна допустим только тогда

    def run_command(self, args: List[str], timeout: float = 30,
                    stop: Optional[threading.Event] = None, desktop: str = hd.DEFAULT) -> Dict[str, Any]:
        """Запускает команду agent-desktop и возвращает разобранный JSON-ответ. stop — прервать ожидание раньше."""
        cmd = [self.bin_path] + args
        try:
            if desktop != hd.DEFAULT:
                code, stdout, stderr = hd.run_captured(cmd, timeout, stop, desktop)
                return self._parse_output(code, stdout.strip(), stderr.strip())
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace"
            )
            end = time.monotonic() + timeout
            while True:
                try:
                    left = max(0.05, end - time.monotonic())
                    stdout, stderr = proc.communicate(timeout=min(left, 0.3) if stop else left)
                    break
                except subprocess.TimeoutExpired:
                    if (stop and stop.is_set()) or time.monotonic() >= end:
                        proc.kill()
                        proc.communicate()
                        raise
            return self._parse_output(proc.returncode, stdout.strip(), stderr.strip())
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Тайм-аут выполнения команды ({timeout} с)"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @staticmethod
    def _parse_output(code: int, stdout: str, stderr: str) -> Dict[str, Any]:
        if stdout:
            try:
                return json.loads(stdout)
            except json.JSONDecodeError:
                return {"ok": False, "raw": stdout, "stderr": stderr}

        if stderr:
            try:
                return json.loads(stderr)
            except json.JSONDecodeError:
                return {"ok": False, "error": stderr}

        return {"ok": code == 0}

    # =========================================================================
    # Наблюдение (Observation)
    # =========================================================================

    def status(self) -> Dict[str, Any]:
        """Проверяет состояние адаптера и права доступа."""
        return self.run_command(["status"])

    def list_apps(self) -> Dict[str, Any]:
        """Возвращает список всех запущенных GUI-приложений."""
        res = self.run_command(["list-apps"])
        if res.get("ok") and res.get("data"):
            return res
        
        # Win32 Fallback при сбое CLI (например, при изоляции десктопа)
        try:
            wins = self.get_visible_windows_win32()
            apps_seen = {}
            for w in wins:
                app_name = w.get("app") or w.get("title")
                if app_name and app_name not in apps_seen:
                    apps_seen[app_name] = {
                        "name": app_name,
                        "window_count": 1,
                        "pid": w.get("pid"),
                        "active_window": w.get("title")
                    }
                elif app_name in apps_seen:
                    apps_seen[app_name]["window_count"] += 1
            return {
                "ok": True,
                "command": "list-apps",
                "source": "win32_fallback",
                "data": list(apps_seen.values())
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def list_windows(self, app: Optional[str] = None) -> Dict[str, Any]:
        """Окна на экране владельца и на скрытом столе агентов (у вторых "desktop": "hidden")."""
        res = self._list_windows_on_screen(app)
        hidden = self._hidden_windows(app)
        if hidden:
            res = {**res, "ok": True, "data": hidden + list(res.get("data") or [])}
        return res

    def _hidden_windows(self, app: Optional[str] = None) -> List[Dict[str, Any]]:
        """Окна программ агентов на скрытом столе (служебные окна без заголовка пропускаются)."""
        import psutil

        try:
            wins = hd.windows()
        except Exception:  # noqa: BLE001
            return []
        out = []
        for w in wins:
            if not w["title"]:
                continue
            try:
                name = psutil.Process(w["pid"]).name()
            except psutil.Error:
                name = ""
            if app and app.lower() not in name.lower() and app.lower() not in w["title"].lower():
                continue
            out.append({"id": f"w-{w['hwnd']}", "app_name": name, "title": w["title"], "pid": w["pid"], "desktop": "hidden"})
        return out

    def _hidden_hwnd(self, app: Optional[str] = None, window_id: Optional[str] = None) -> Optional[int]:
        """Окно скрытого стола по window_id или имени; None — окно на экране либо не найдено."""
        if window_id:
            hwnd = _hwnd_of(window_id)
            return hwnd if any(_hwnd_of(w["id"]) == hwnd for w in self._hidden_windows()) else None
        wins = self._hidden_windows(app) if app else []
        key = self._app_key(app) if app else ""
        exact = [w for w in wins if self._app_key(w["app_name"]) == key]
        launched = _hwnd_of(self._launched.get(key))
        for w in exact or wins:
            if _hwnd_of(w["id"]) == launched:
                return launched
        return _hwnd_of((exact or wins)[0]["id"]) if wins else None

    def _ref_desktop(self, ref: str) -> str:
        """Стол, к которому относится @ref (по снимку, из которого он взят)."""
        snap = str(ref or "").lstrip("@").split(":")[0]
        hwnd = self._snap_window.get(snap)
        if hwnd:
            self._last_hidden = hwnd
            return hd.NAME
        self._last_hidden = None
        self._screen_used = True
        return hd.DEFAULT

    def _list_windows_on_screen(self, app: Optional[str] = None) -> Dict[str, Any]:
        args = ["list-windows"]
        if app:
            args.extend(["--app", app])
        res = self.run_command(args)
        if res.get("ok") and res.get("data"):
            return res

        # Win32 Fallback
        try:
            wins = self.get_visible_windows_win32(app_filter=app)
            return {
                "ok": True,
                "command": "list-windows",
                "source": "win32_fallback",
                "data": wins
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_visible_windows_win32(self, app_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Получает список видимых окон на основном десктопе WinSta0\\Default."""
        import win32gui, win32process

        def worker() -> List[Dict[str, Any]]:
            windows: List[Dict[str, Any]] = []

            def cb(hwnd, _):
                if win32gui.IsWindowVisible(hwnd):
                    title = win32gui.GetWindowText(hwnd).strip()
                    if title:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        app_name = ""
                        try:
                            import win32api
                            h_proc = win32api.OpenProcess(0x0400 | 0x0010, False, pid)
                            if h_proc:
                                app_name = os.path.basename(win32process.GetModuleFileNameEx(h_proc, 0))
                                win32api.CloseHandle(h_proc)
                        except Exception:
                            pass

                        target_app = app_name or title
                        if not app_filter or (app_filter.lower() in title.lower() or app_filter.lower() in target_app.lower()):
                            windows.append({
                                "id": str(hwnd),
                                "hwnd": hwnd,
                                "title": title,
                                "app": target_app,
                                "pid": pid
                            })
                return True

            win32gui.EnumWindows(cb, None)
            return windows

        return _run_on_default_desktop(worker, timeout=5.0)

    def _resolve_target_hwnd(
        self,
        app: Optional[str] = None,
        window_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> Optional[int]:
        """Преобразует window_id (в т.ч. 'w-133452') или имя приложения/заголовок в HWND."""
        if window_id and _hwnd_of(window_id):
            return _hwnd_of(window_id)
        flt = app or title
        if flt:
            hidden = self._hidden_hwnd(app=flt)
            if hidden:
                return hidden
            wins = self.get_visible_windows_win32(app_filter=flt)
            if wins:
                return int(wins[0]["hwnd"])
        return None

    def capture_window_screenshot(
        self,
        app: Optional[str] = None,
        window_id: Optional[str] = None,
        title: Optional[str] = None,
        max_width: int = 1280,
        output_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Делает фоновый снимок конкретного окна через Win32 PrintWindow (без переключения фокуса)
        и сохраняет его в PNG, возвращая путь к файлу и размеры.
        """
        try:
            import win32gui, win32ui
            from PIL import Image
        except ImportError as exc:
            return {"ok": False, "error": f"Не хватает зависимостей для скриншота (pywin32/Pillow): {exc}"}

        try:
            hwnd = self._resolve_target_hwnd(app=app, window_id=window_id, title=title)
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось найти окно: {exc}"}

        if not hwnd:
            return {"ok": False, "error": "Окно не найдено для capture_window_screenshot"}

        def worker() -> Dict[str, Any]:
            if not win32gui.IsWindow(hwnd):
                return {"ok": False, "error": f"Недействительный HWND: {hwnd}"}

            win_title = win32gui.GetWindowText(hwnd).strip()
            is_minimized = bool(win32gui.IsIconic(hwnd))
            if is_minimized:
                # У свёрнутого окна GetWindowRect даёт заголовок 160x28 за экраном — снимать нечего
                return {
                    "ok": False,
                    "error": "Окно свёрнуто — разверните его (focus_window) и повторите снимок",
                    "minimized": True,
                    "hwnd": hwnd,
                    "title": win_title,
                }
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            width = right - left
            height = bottom - top
            if width <= 0 or height <= 0:
                return {"ok": False, "error": f"Некорректный размер окна ({width}x{height})", "minimized": is_minimized}

            hwnd_dc = None
            mfc_dc = None
            save_dc = None
            save_bitmap = None
            try:
                hwnd_dc = win32gui.GetWindowDC(hwnd)
                mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
                save_dc = mfc_dc.CreateCompatibleDC()
                save_bitmap = win32ui.CreateBitmap()
                save_bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
                save_dc.SelectObject(save_bitmap)

                # PW_RENDERFULLCONTENT (2) захватывает DWM/Electron/браузеры в фоне, fallback 0 для классического Win32
                pw_ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
                if not pw_ok:
                    pw_ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)
                if not pw_ok:
                    # Без PrintWindow битмап пустой — отдавать чёрную картинку как успех нельзя
                    return {
                        "ok": False,
                        "error": "PrintWindow не смог нарисовать окно (оба режима)",
                        "pw_ok": False,
                        "hwnd": hwnd,
                        "title": win_title,
                    }

                bmp_info = save_bitmap.GetInfo()
                bmp_bytes = save_bitmap.GetBitmapBits(True)
                img = Image.frombuffer(
                    "RGB",
                    (bmp_info["bmWidth"], bmp_info["bmHeight"]),
                    bmp_bytes,
                    "raw",
                    "BGRX",
                    0,
                    1,
                )
            finally:
                if save_bitmap is not None:
                    try:
                        win32gui.DeleteObject(save_bitmap.GetHandle())
                    except Exception:
                        pass
                if save_dc is not None:
                    try:
                        save_dc.DeleteDC()
                    except Exception:
                        pass
                if mfc_dc is not None:
                    try:
                        mfc_dc.DeleteDC()
                    except Exception:
                        pass
                if hwnd_dc is not None:
                    try:
                        win32gui.ReleaseDC(hwnd, hwnd_dc)
                    except Exception:
                        pass

            if max_width and max_width > 0 and img.width > max_width:
                new_h = max(1, int(img.height * (max_width / img.width)))
                img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)

            target_dir = Path(output_dir or DEFAULT_SCREENSHOT_DIR)
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                target_dir = Path(tempfile.gettempdir()) / "agent_desktop_screenshots"
                target_dir.mkdir(parents=True, exist_ok=True)

            self._shots[hwnd] = (width, height, img.width)
            out_path = target_dir / f"snap_{hwnd}_{int(time.time() * 1000)}.png"
            img.save(str(out_path), format="PNG", optimize=True)

            try:
                existing = sorted(target_dir.glob("snap_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
                for stale in existing[30:]:
                    stale.unlink(missing_ok=True)
            except Exception:
                pass

            return {
                "ok": True,
                "command": "screenshot",
                "pw_ok": bool(pw_ok),
                "minimized": is_minimized,
                "hwnd": hwnd,
                "title": win_title,
                "width": img.width,
                "height": img.height,
                "screenshot_path": str(out_path),
            }

        try:
            return hd.run_on(hd.desktop_of(hwnd), worker, timeout=8.0)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def snapshot(
        self,
        app: Optional[str] = None,
        window_id: Optional[str] = None,
        interactive_only: bool = True,
        compact: bool = True,
        max_depth: int = 8,
        timeout_ms: int = 5000,
        include_screenshot: bool = False,
    ) -> Dict[str, Any]:
        """
        Захват дерева доступности элементов окна в виде JSON со ссылками @ref.
        При include_screenshot=True дополнительно делает фоновый PNG-снимок окна через PrintWindow.
        """
        hidden = self._hidden_hwnd(app=app, window_id=window_id) if (app or window_id) else None
        if hidden:
            app, window_id = None, f"w-{hidden}"
        desktop = hd.NAME if hidden else hd.DEFAULT
        args = ["snapshot"]
        if app:
            args.extend(["--app", app])
        if window_id:
            args.extend(["--window-id", str(window_id)])
        if interactive_only:
            args.append("-i")
        if compact:
            args.append("--compact")
        if max_depth:
            args.extend(["--max-depth", str(max_depth)])
        if timeout_ms:
            args.extend(["--timeout-ms", str(timeout_ms)])
        res = self.run_command(args, timeout=timeout_ms // 1000 + 5, desktop=desktop)
        self._remember_refs(res, hidden)
        if not (res.get("ok") and res.get("data")):
            try:
                tree = self.snapshot_uiautomation_fallback(app=app, window_id=window_id, max_depth=max_depth)
                if tree:
                    res = {
                        "ok": True,
                        "command": "snapshot",
                        "source": "uiautomation_fallback",
                        "data": tree
                    }
            except Exception as e:
                logger.warning(f"UIAutomation fallback error: {e}")

        if include_screenshot:
            shot_win_id = window_id
            if not shot_win_id and isinstance(res.get("data"), dict):
                win_meta = res["data"].get("window")
                if isinstance(win_meta, dict):
                    shot_win_id = win_meta.get("id") or win_meta.get("hwnd")
            shot = self.capture_window_screenshot(app=app, window_id=shot_win_id)
            res["screenshot"] = shot
            if shot.get("ok"):
                res["screenshot_path"] = shot["screenshot_path"]

        return res

    def _remember_refs(self, res: Dict[str, Any], hidden: Optional[int]) -> None:
        """Запоминает, что @ref из этого ответа относятся к окну скрытого стола."""
        self._last_hidden = hidden
        self._screen_used = not hidden and bool(res.get("ok"))
        snap = (res.get("data") or {}).get("snapshot_id") if isinstance(res.get("data"), dict) else None
        if hidden and snap:
            self._snap_window[str(snap)] = hidden
            while len(self._snap_window) > 200:
                self._snap_window.pop(next(iter(self._snap_window)))

    def snapshot_uiautomation_fallback(
        self,
        app: Optional[str] = None,
        window_id: Optional[str] = None,
        max_depth: int = 6
    ) -> Optional[Dict[str, Any]]:
        """Захват дерева окна через uiautomation."""
        try:
            import uiautomation as auto
        except ImportError:
            return None

        try:
            target_hwnd = self._resolve_target_hwnd(app=app, window_id=window_id)
        except Exception:
            target_hwnd = None
        if not target_hwnd:
            return None

        result_tree = {}

        def worker():
            nonlocal result_tree
            with auto.UIAutomationInitializerInThread():
                root_ctrl = auto.ControlFromHandle(target_hwnd)
                if not root_ctrl:
                    return

                counter = [0]
                def serialize_node(c, depth=0):
                    if depth > max_depth:
                        return None
                    counter[0] += 1
                    ref_id = f"@ref:{counter[0]}"
                    node = {
                        "ref": ref_id,
                        "role": c.ControlTypeName,
                        "name": c.Name or "",
                        "auto_id": c.AutomationId or "",
                    }
                    children = []
                    try:
                        for ch in c.GetChildren():
                            sn = serialize_node(ch, depth + 1)
                            if sn:
                                children.append(sn)
                    except Exception:
                        pass
                    if children:
                        node["children"] = children
                    return node

                result_tree = serialize_node(root_ctrl)

        hd.run_on(hd.desktop_of(target_hwnd), worker, timeout=8.0)
        return result_tree if result_tree else None

    def find(
        self,
        role: Optional[str] = None,
        name: Optional[str] = None,
        app: Optional[str] = None,
        window_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Ищет конкретные элементы по роли (button, textfield, etc.) или имени."""
        hidden = self._hidden_hwnd(app=app, window_id=window_id) if (app or window_id) else None
        if hidden:
            app, window_id = None, f"w-{hidden}"
        args = ["find"]
        if role:
            args.extend(["--role", role])
        if name:
            args.extend(["--name", name])
        if app:
            args.extend(["--app", app])
        if window_id:
            args.extend(["--window-id", str(window_id)])
        res = self.run_command(args, desktop=hd.NAME if hidden else hd.DEFAULT)
        self._remember_refs(res, hidden)
        return res

    def get_property(self, ref: str, prop: str = "text") -> Dict[str, Any]:
        """Считывает свойство элемента (text, value, bounds, role)."""
        return self.run_command(["get", ref, "--property", prop], desktop=self._ref_desktop(ref))

    # =========================================================================
    # Действия с элементами (Interaction)
    # =========================================================================

    def click(self, ref: str) -> Dict[str, Any]:
        """Кликает по элементу по его @ref ссылке (программно, без захвата мыши)."""
        return self.run_command(["click", ref], desktop=self._ref_desktop(ref))

    def select(self, ref: str, value: str) -> Dict[str, Any]:
        """Выбирает пункт value в списке или выпадающем списке."""
        desk = self._ref_desktop(ref)
        res = self.run_command(["select", ref, value], desktop=desk)
        err = res.get("error")
        if desk != hd.NAME or not (isinstance(err, dict) and err.get("code") == "POLICY_DENIED"):
            return res
        # Список на сайте в Chrome agent-desktop без фокуса не открывает: набираем название пункта, как с клавиатуры.
        typed = self._type_hidden(ref, value)
        if not typed.get("ok"):
            return typed
        now = None
        for _ in range(10):
            now = ((self.get_property(ref, "value").get("data") or {}).get("value")) or ""
            if now.strip() == value.strip():
                return {"ok": True, "command": "select", "desktop": "hidden", "value": now}
            time.sleep(0.2)
        return {"ok": False, "command": "select", "error": f"Пункт «{value}» не выбран, сейчас «{now}». Сделайте snapshot."}

    def _window_point(self, window_id: str, *points: tuple) -> tuple:
        """Точки снимка окна → (окно, точки на экране, точки в окне). ValueError — почему нельзя."""
        import win32gui

        hwnd = _hwnd_of(window_id)
        shot = self._shots.get(hwnd)
        if not shot:
            raise ValueError("Сначала сделайте снимок этого окна (desktop_snapshot с include_screenshot=true и тем же "
                             "window_id) или найдите надпись через find_text: координаты берутся оттуда")
        width, height, shot_width = shot
        try:
            left, top, right, bottom = hd.run_on(hd.desktop_of(hwnd), lambda: win32gui.GetWindowRect(hwnd))
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"Окно {window_id} не найдено: {e}") from e
        if (right - left, bottom - top) != (width, height):
            raise ValueError("Размер окна изменился после снимка; сделайте новый")
        scale = width / shot_width
        screen, inner = [], []
        for x, y in points:
            px, py = int((x + 0.5) * scale), int((y + 0.5) * scale)
            if x < 0 or y < 0 or px >= width or py >= height:
                raise ValueError(f"Точка {x},{y} вне окна")
            screen.append((left + px, top + py))
            inner.append((px, py))
        hidden = self._hidden_hwnd(window_id=window_id)
        self._last_hidden, self._screen_used = hidden, not hidden
        return hwnd, screen, inner, bool(hidden)

    ONLY_HIDDEN = ("Это действие работает только с окнами скрытого стола: на экране оно мешало бы владельцу. "
                   "Запустите свою копию программы через launch")

    def click_point(self, window_id: str, x: int, y: int, button: str = "left", double: bool = False) -> Dict[str, Any]:
        """Кликает по точке окна без мыши; x, y — пиксели последнего снимка этого окна (снимок бывает уменьшен)."""
        out: Dict[str, Any] = {"ok": False, "command": "click-point"}
        if button not in ("left", "right"):
            return {**out, "error": "button: left или right"}
        try:
            hwnd, [(sx, sy)], [(px, py)], hidden = self._window_point(window_id, (x, y))
            if not hidden:
                if button != "left" or double:
                    return {**out, "error": self.ONLY_HIDDEN}
                res = self.run_command(["mouse-click", "--window-id", f"w-{hwnd}", "--window-xy", f"{px},{py}"])
                return {**res, "note": "Нажат элемент под точкой. Холсту (canvas) сама точка так не передаётся — проверьте snapshot."}
            before = {i["name"] for i in self._menu_items(hwnd, False)[1]} if button == "right" else set()
            hd.click_at(hwnd, sx, sy, button, double)
        except Exception as e:  # noqa: BLE001
            return {**out, "error": str(e)}
        out = {"ok": True, "command": "click-point", "desktop": "hidden", "note": "Проверьте результат через snapshot."}
        if button == "right":
            menu = self._open_menu(hwnd, before)
            out.update({"menu": menu, "note": "Открылось меню: выберите пункт через click по ref или закройте press escape."}
                       if menu else {"note": "Меню не видно; проверьте снимком окна."})
        return out

    def _menu_items(self, hwnd: int, surface: bool) -> tuple:
        """(ответ snapshot, пункты меню с ref) окна скрытого стола; surface — только всплывшее меню Windows."""
        res = self.run_command(["snapshot", "--window-id", f"w-{hwnd}", *(["--surface", "menu"] if surface else [])],
                               desktop=hd.NAME)
        items, todo = [], [(res.get("data") or {}).get("tree") or {}] if res.get("ok") else []
        while todo:
            node = todo.pop(0)
            todo[:0] = node.get("children") or []
            if str(node.get("role") or "").startswith("menuitem") and node.get("ref_id") and node.get("name"):
                items.append({"ref": node["ref_id"], "name": node["name"],
                              **({"disabled": True} if "disabled" in (node.get("states") or []) else {})})
        return res, items

    def _open_menu(self, hwnd: int, before: set) -> List[Dict[str, Any]]:
        """Пункты меню, появившегося после правого клика; before — названия пунктов, которые были и до него."""
        for _ in range(4):
            time.sleep(0.3)
            for surface in (True, False):  # меню, нарисованное самой программой, видно только в общем дереве окна
                res, items = self._menu_items(hwnd, surface)
                items = [i for i in items if surface or i["name"] not in before]
                if items:
                    self._remember_refs(res, hwnd)
                    return items
        return []

    def scroll(self, window_id: str, amount: int = 3, x: Optional[int] = None, y: Optional[int] = None) -> Dict[str, Any]:
        """Прокручивает колёсиком: amount > 0 — вниз, < 0 — вверх; x, y — где (по умолчанию середина окна)."""
        out: Dict[str, Any] = {"ok": False, "command": "scroll"}
        try:
            amount = max(-50, min(50, int(amount)))
            if not amount:
                return {**out, "error": "amount: на сколько делений прокрутить (больше нуля — вниз, меньше — вверх)"}
            if x is None or y is None:
                self._ensure_shot(window_id)
                width, height, shot_width = self._shots[_hwnd_of(window_id)]
                x, y = shot_width // 2, int(height * shot_width / width) // 2
            hwnd, [(sx, sy)], _inner, hidden = self._window_point(window_id, (x, y))
            if not hidden:
                return {**out, "error": self.ONLY_HIDDEN}
            hd.wheel_at(hwnd, sx, sy, amount)
            time.sleep(0.6)  # прокрутка плавная: иначе снимок застанет её на середине
        except Exception as e:  # noqa: BLE001
            return {**out, "error": str(e)}
        return {"ok": True, "command": "scroll", "desktop": "hidden", "note": "Старые ref и координаты устарели: сделайте snapshot."}

    def drag(self, window_id: str, x: int, y: int, to_x: int, to_y: int) -> Dict[str, Any]:
        """Перетаскивает мышью внутри окна из (x, y) в (to_x, to_y): ползунки, холст, выделение текста."""
        out: Dict[str, Any] = {"ok": False, "command": "drag"}
        try:
            hwnd, [(x1, y1), (x2, y2)], _inner, hidden = self._window_point(window_id, (x, y), (to_x, to_y))
            if not hidden:
                return {**out, "error": self.ONLY_HIDDEN}
            hd.drag(hwnd, x1, y1, x2, y2)
        except Exception as e:  # noqa: BLE001
            return {**out, "error": str(e)}
        return {"ok": True, "command": "drag", "desktop": "hidden", "note": "Проверьте результат через snapshot."}

    def _ensure_shot(self, window_id: str) -> None:
        """Размер окна для координат, если снимка ещё не было: как у снимка по умолчанию (ширина до 1280)."""
        import win32gui

        hwnd = _hwnd_of(window_id)
        left, top, right, bottom = hd.run_on(hd.desktop_of(hwnd), lambda: win32gui.GetWindowRect(hwnd))
        size = (right - left, bottom - top)
        if self._shots.get(hwnd, ())[:2] != size:
            self._shots[hwnd] = (*size, min(size[0], 1280))

    def find_text(self, window_id: str, text: str = "") -> Dict[str, Any]:
        """Читает надписи с картинки окна; text — найти конкретную. x, y в ответе — середина надписи для click_point."""
        import window_text
        from PIL import Image

        out: Dict[str, Any] = {"ok": False, "command": "find-text"}
        shot: Dict[str, Any] = {}
        try:
            self._ensure_shot(window_id)
            hwnd = _hwnd_of(window_id)
            base = self._shots[hwnd]
            shot = self.capture_window_screenshot(window_id=window_id, max_width=0)  # в полном размере, чтобы прочитать мелкое
            if not shot.get("ok"):
                return {**shot, "command": "find-text"}
            if self._shots[hwnd][:2] != base[:2]:
                base = (*self._shots[hwnd][:2], min(self._shots[hwnd][0], 1280))
            self._shots[hwnd] = base  # координаты — как на обычном снимке этого окна
            with Image.open(shot["screenshot_path"]) as image:
                passes = window_text.read(image)
            found = window_text.locate(passes, text) if text.strip() else window_text.all_text(passes)
        except Exception as e:  # noqa: BLE001
            return {**out, "error": str(e)}
        finally:
            if shot.get("screenshot_path"):
                Path(shot["screenshot_path"]).unlink(missing_ok=True)
        ratio = base[2] / base[0]
        items = [{"text": b["text"], "x": int((b["x"] + b["w"] / 2) * ratio), "y": int((b["y"] + b["h"] / 2) * ratio),
                  **({"approx": True} if b.get("approx") else {})} for b in found]
        if text.strip() and not items:
            return {**out, "error": f"Надписи «{text}» на окне не видно. Без text вернётся весь текст окна"}
        return {"ok": True, "command": "find-text", "window_id": window_id, "total": len(items), "items": items[:200]}

    def set_value(self, ref: str, value: str) -> Dict[str, Any]:
        """Устанавливает значение поля ввода (быстрее и надежнее набора)."""
        return self.run_command(["set-value", ref, value], desktop=self._ref_desktop(ref))

    def type_text(self, ref: str, text: str, headed: bool = True) -> Dict[str, Any]:
        """Вводит текст клавишами в поле."""
        if self._ref_desktop(ref) == hd.NAME:
            return self._type_hidden(ref, text)
        args = ["type", ref, text]
        if headed:
            args.append("--headed")
        return self.run_command(args)

    def clear(self, ref: str) -> Dict[str, Any]:
        """Очищает поле ввода."""
        return self.run_command(["clear", ref], desktop=self._ref_desktop(ref))

    def _type_hidden(self, ref: str, text: str) -> Dict[str, Any]:
        """Ввод в окно скрытого стола: настоящих клавиш там нет, символы отправляются полю напрямую."""
        hwnd = self._last_hidden
        res = self.run_command(["get", ref, "--property", "bounds"], desktop=hd.NAME)
        box = (res.get("data") or {}).get("value") if isinstance(res.get("data"), dict) else None
        if not res.get("ok") or not isinstance(box, dict):
            return res if not res.get("ok") else {"ok": False, "error": "Не удалось узнать место поля; используйте set_value"}
        try:
            hd.type_into(hwnd, int(box["x"] + box["width"] / 2), int(box["y"] + box["height"] / 2), text)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "command": "type", "error": f"{e}. Попробуйте set_value."}
        return {"ok": True, "command": "type", "desktop": "hidden", "note": "Проверьте результат через snapshot."}

    def press(self, keys: str, app: Optional[str] = None, window_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Отправляет нажатие клавиши или сочетания (enter, escape, ctrl+c, ctrl+s, etc.) в окно app / window_id,
        без них — в окно, с которым работали последним.
        """
        hwnd = self._hidden_hwnd(app=app, window_id=window_id) if (app or window_id) else self._last_hidden
        if not hwnd:
            if hd.enabled() and not (self._screen_used or app or window_id):
                return {"ok": False, "command": "press", "error": "Неизвестно, какому окну нажимать: укажите app или window_id. "
                        "Без окна клавиши попали бы в программу, с которой сейчас работает владелец."}
            if app or window_id:
                target = self._resolve_target_hwnd(app=app, window_id=window_id)
                if target and any(w["hwnd"] == target for w in self._windows_quiet()):
                    self.focus_window(window_id=str(window_id) if window_id else f"w-{target}")
                if not target or _run_on_default_desktop(ctypes.windll.user32.GetForegroundWindow) != target:
                    return {"ok": False, "command": "press", "error": "Окно закрыто или не стало активным; клавиши не отправлены, "
                            "чтобы не попасть в другую программу"}
            return self.run_command(["press", keys])
        if not any(w["hwnd"] == hwnd for w in hd.windows()):
            # Окно закрылось: отправить клавиши «куда-нибудь» нельзя — они попадут в программу владельца.
            return {"ok": False, "command": "press", "error": "Окно на скрытом столе закрыто; укажите app или window_id"}
        self._last_hidden = hwnd
        try:
            hd.press(hwnd, keys)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "command": "press", "error": str(e)}
        return {"ok": True, "command": "press", "desktop": "hidden", "note": "Проверьте результат через snapshot."}

    # =========================================================================
    # Управление окнами и приложениями
    # =========================================================================

    def launch(self, app_path_or_name: str, activate: bool = True, visible: bool = False) -> Dict[str, Any]:
        """Запускает приложение на скрытом столе агентов; visible=True — на экране владельца."""
        if visible or not hd.enabled():
            self._last_hidden, self._screen_used = None, True
            return self._launch_on_screen(app_path_or_name, activate)
        return self._launch_hidden(app_path_or_name)

    @staticmethod
    def _find_program(name: str) -> Optional[str]:
        """Полный путь программы: как есть, из PATH или из App Paths (так «Выполнить» находит excel, winword)."""
        import winreg

        raw = str(name or "").strip().strip('"')
        if os.path.isfile(raw):
            return raw
        found = shutil.which(raw)
        if found or os.path.dirname(raw):
            return found
        exe = raw if raw.lower().endswith(".exe") else raw + ".exe"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                path = winreg.QueryValue(root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}").strip('"')
            except OSError:
                continue
            if os.path.isfile(path):
                return path
        return None

    def _launch_hidden(self, name: str) -> Dict[str, Any]:
        path = self._find_program(name)
        if not path:
            return {"ok": False, "command": "launch", "error": {"code": "APP_NOT_FOUND", "message": f"Программа «{name}» не найдена"}}
        if not path.lower().endswith(".exe"):
            return {"ok": False, "command": "launch", "error": f"«{name}» — не программа (.exe)"}
        before = {w["id"] for w in self._hidden_windows()}
        on_screen = {w["hwnd"] for w in self._windows_quiet()}
        try:
            handle, _pid = hd.spawn([path])
            handle.Close()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "command": "launch", "error": str(e)}
        end = time.monotonic() + LAUNCH_TIMEOUT_S
        while time.monotonic() < end:
            time.sleep(0.3)
            new = [w for w in self._hidden_windows() if w["id"] not in before]
            if new:
                self._launched[self._app_key(name)] = new[0]["id"]
                self._last_hidden = _hwnd_of(new[0]["id"])
                return {"ok": True, "command": "launch", "desktop": "hidden", "windows": [
                    {"id": w["id"], "app": w["app_name"], "title": w["title"], "pid": w["pid"]} for w in new]}
            shown = [w for w in self._windows_quiet() if w["hwnd"] not in on_screen
                     and self._app_key(w["app"]) in (self._app_key(path), "applicationframehost")]
            if shown:
                # Программа с одним экземпляром передала запуск уже открытой копии либо это приложение Store.
                info = self._window_info(shown[0])
                self._launched[self._app_key(name)] = info["id"]
                self._last_hidden = None
                self._screen_used = True
                return {"ok": True, "command": "launch", "desktop": "screen", "windows": [info],
                        "note": "Эта программа не работает на скрытом столе: окно открылось на экране владельца. Закончите — закройте его."}
        return {"ok": False, "command": "launch", "error": f"«{name}»: за {LAUNCH_TIMEOUT_S:.0f} с новое окно не появилось"}

    def _launch_on_screen(self, app_path_or_name: str, activate: bool = True) -> Dict[str, Any]:
        # Store-приложения (mspaint) есть только как псевдонимы в WindowsApps: agent-desktop находит их по полному пути.
        alias = shutil.which(app_path_or_name) if not os.path.dirname(app_path_or_name) else None
        args = ["launch", alias if alias and "\\windowsapps\\" in alias.lower() else app_path_or_name]
        if activate:
            args.append("--activate")
        before = {w["hwnd"] for w in self._windows_quiet()}
        box: List[Dict[str, Any]] = []
        stop = threading.Event()
        t = threading.Thread(target=lambda: box.append(self.run_command(args, LAUNCH_TIMEOUT_S + 5, stop)), daemon=True)
        t.start()
        t.join(LAUNCH_GRACE_S)
        # Приложения из Store (calc, notepad) запускает программа-заглушка: agent-desktop до тайм-аута ждёт окно
        # у её процесса, а настоящее окно принадлежит другому. Поэтому следим за новыми окнами сами.
        end = time.monotonic() + LAUNCH_TIMEOUT_S
        new: List[Dict[str, Any]] = []
        while t.is_alive() and time.monotonic() < end:
            new = [w for w in self._windows_quiet() if w["hwnd"] not in before]
            if new:
                break
            t.join(0.5)
        if t.is_alive():
            # Ждать дальше нечего, а незавершённый launch держит замок agent-desktop и тормозит следующие команды.
            stop.set()
            t.join(3)
            box.clear()
        if box and not box[0].get("ok"):
            return box[0]
        if not new:
            new = [w for w in self._windows_quiet() if w["hwnd"] not in before]
        res = box[0] if box else {"ok": bool(new), "command": "launch", "source": "new_window"}
        if new:
            found = [self._window_info(w) for w in new]
            res = {**res, "windows": found}
            if len(found) == 1:
                self._launched[self._app_key(app_path_or_name)] = found[0]["id"]
        elif not box:
            res["error"] = f"«{app_path_or_name}»: за {LAUNCH_TIMEOUT_S} с новое окно не появилось"
        return res

    @staticmethod
    def _app_key(name: str) -> str:
        base = os.path.basename(str(name or "").strip().strip('"')).lower()
        return base[:-4] if base.endswith(".exe") else base

    def _windows_quiet(self) -> List[Dict[str, Any]]:
        try:
            return self.get_visible_windows_win32()
        except Exception:  # noqa: BLE001
            return []

    def _window_info(self, win: Dict[str, Any]) -> Dict[str, Any]:
        """id, приложение и заголовок окна; имя Store-приложения знает только agent-desktop (Win32 видит ApplicationFrameHost)."""
        wid = f"w-{win['hwnd']}"
        for w in (self.run_command(["list-windows"], timeout=10).get("data") or []):
            if w.get("id") == wid:
                return {"id": wid, "app": w.get("app_name"), "title": (w.get("title") or "").strip("\u200e\u200f "), "pid": w.get("pid")}
        return {"id": wid, "app": win.get("app"), "title": win.get("title"), "pid": win.get("pid")}

    def close_app(self, app: Optional[str] = None, force: bool = False, window_id: Optional[str] = None) -> Dict[str, Any]:
        """Закрывает приложение по имени или одно окно по window_id."""
        if window_id:
            hwnd = self._resolve_target_hwnd(window_id=window_id)
            return self._close_windows([hwnd]) if hwnd else {"ok": False, "error": f"Неверный window_id: {window_id}"}
        if not app:
            return {"ok": False, "error": "close_app: нужен app или window_id"}
        key = self._app_key(app)
        hidden = [w for w in self._hidden_windows() if self._app_key(w["app_name"]) == key
                  or w["title"].lower() == app.strip().lower() or w["id"] == self._launched.get(key)]
        if hidden:
            # Своя копия агента на скрытом столе; одноимённую программу владельца на экране не трогаем.
            self._launched.pop(key, None)
            return self._close_windows([_hwnd_of(w["id"]) for w in hidden])
        args = ["close-app", app]
        if force:
            args.append("--force")
        res = self.run_command(args)
        err = res.get("error")
        if res.get("ok") or not (isinstance(err, dict) and err.get("code") == "APP_NOT_FOUND"):
            return res
        # Store-приложения agent-desktop по имени процесса не находит, хотя показывает их окна: закрываем сами окна.
        # Имя сравниваем целиком: по части имени можно закрыть чужое.
        wins = self.run_command(["list-windows"], timeout=10).get("data") or []
        launched = self._launched.get(key)
        hit = [w for w in wins if self._app_key(w.get("app_name")) == key
               or (w.get("title") or "").strip("\u200e\u200f ").lower() == app.strip().lower()]
        hit = hit or [w for w in wins if w.get("id") == launched]
        if not hit:
            return res
        self._launched.pop(key, None)
        return self._close_windows([int(str(w["id"])[2:]) for w in hit])

    def _close_windows(self, hwnds: List[int], wait_s: float = 4.0) -> Dict[str, Any]:
        """Просит окна закрыться (WM_CLOSE, как крестик) и проверяет, что они закрылись."""
        import win32con
        import win32gui

        def post() -> Optional[str]:
            for h in hwnds:
                if not win32gui.IsWindow(h):
                    return f"Окно w-{h} не найдено"
                if win32gui.GetClassName(h) in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                    return "Рабочий стол и панель задач закрывать нельзя"
            for h in hwnds:
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
            return None

        def still_open() -> List[int]:
            return [h for h in hwnds if win32gui.IsWindow(h) and win32gui.IsWindowVisible(h)]

        try:
            desk = hd.desktop_of(hwnds[0])
            err = hd.run_on(desk, post)
            if err:
                return {"ok": False, "command": "close-app", "error": err}
            end = time.monotonic() + wait_s
            left = hd.run_on(desk, still_open)
            while left and time.monotonic() < end:
                time.sleep(0.2)
                left = hd.run_on(desk, still_open)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "command": "close-app", "error": str(e)}
        ids = [f"w-{h}" for h in hwnds]
        if left:
            return {"ok": False, "command": "close-app", "source": "window", "windows": ids,
                    "error": "Окно не закрылось: возможно, программа спрашивает о сохранении. Сделайте snapshot."}
        return {"ok": True, "command": "close-app", "source": "window", "windows": ids}

    def focus_window(
        self,
        window_id: Optional[str] = None,
        app: Optional[str] = None,
        title: Optional[str] = None
    ) -> Dict[str, Any]:
        """Выводит окно на передний план (окно скрытого стола — только внутри него, на экран не выходит)."""
        hidden = self._hidden_hwnd(app=app or title, window_id=window_id)
        if hidden:
            def restore() -> None:
                u32 = ctypes.windll.user32
                if u32.IsIconic(hidden):
                    u32.ShowWindow(hidden, 9)
                u32.SetForegroundWindow(hidden)

            hd.run_on(hd.NAME, restore)
            self._last_hidden = hidden
            return {"ok": True, "command": "focus-window", "desktop": "hidden", "window_id": f"w-{hidden}"}
        self._last_hidden = None
        self._screen_used = True
        args = ["focus-window"]
        if window_id:
            args.extend(["--window-id", str(window_id)])
        if app:
            args.extend(["--app", app])
        if title:
            args.extend(["--title", title])
        if len(args) > 1:
            res = self.run_command(args)
            if res.get("ok"):
                return res

        # Win32 fallback
        try:
            import win32gui, win32con, win32process
            hwnd = self._resolve_target_hwnd(app=app, window_id=window_id, title=title)
            if not hwnd:
                return {"ok": False, "error": "Окно не найдено для focus_window"}

            def worker() -> Dict[str, Any]:
                u32 = ctypes.windll.user32
                k32 = ctypes.windll.kernel32
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                fg = u32.GetForegroundWindow()
                fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
                cur_tid = k32.GetCurrentThreadId()
                tgt_tid, _ = win32process.GetWindowThreadProcessId(hwnd)
                if fg_tid and fg_tid != cur_tid:
                    u32.AttachThreadInput(cur_tid, fg_tid, True)
                if tgt_tid and tgt_tid != cur_tid:
                    u32.AttachThreadInput(cur_tid, tgt_tid, True)
                try:
                    u32.BringWindowToTop(hwnd)
                    if not u32.SetForegroundWindow(hwnd):
                        # Краткий Alt снимает системную блокировку смены фокуса Windows
                        u32.keybd_event(0x12, 0, 0, 0)
                        u32.keybd_event(0x12, 0, 2, 0)
                        u32.SetForegroundWindow(hwnd)
                finally:
                    if fg_tid and fg_tid != cur_tid:
                        u32.AttachThreadInput(cur_tid, fg_tid, False)
                    if tgt_tid and tgt_tid != cur_tid:
                        u32.AttachThreadInput(cur_tid, tgt_tid, False)
                return {"ok": True, "command": "focus-window", "source": "win32_fallback", "hwnd": hwnd}

            return _run_on_default_desktop(worker, timeout=5.0)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def run_steps(
        self,
        steps: List[Dict[str, Any]],
        stop_on_error: bool = True,
        snapshot_after: bool = False,
        app: Optional[str] = None,
        window_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Выполняет последовательность действий десктопа за один вызов (пакетный режим).
        Разрешены действия из BATCH_ACTIONS; весь пакет укладывается в MAX_BATCH_TOTAL_MS.
        """
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "Параметр steps должен быть непустым списком шагов"}
        if len(steps) > MAX_BATCH_STEPS:
            return {"ok": False, "error": f"Слишком много шагов ({len(steps)}); максимум {MAX_BATCH_STEPS}"}

        results: List[Dict[str, Any]] = []
        all_ok = True
        deadline = time.monotonic() + MAX_BATCH_TOTAL_MS / 1000.0

        def remaining_ms() -> int:
            return max(0, int((deadline - time.monotonic()) * 1000))

        def stopped(idx: int, error: str) -> Dict[str, Any]:
            return {
                "ok": False,
                "command": "run_steps",
                "completed": idx - 1,
                "total": len(steps),
                "error": error,
                "results": results,
            }

        def clamp_ms(raw: Any, default: int) -> int:
            try:
                value = int(raw) if raw is not None else default
            except (TypeError, ValueError):
                value = default
            return min(max(value, 0), MAX_STEP_WAIT_MS, remaining_ms())

        for idx, step in enumerate(steps, start=1):
            if remaining_ms() <= 0:
                return stopped(idx, f"Превышен общий предел пакета ({MAX_BATCH_TOTAL_MS} мс); шаг {idx} не выполнен")

            if not isinstance(step, dict) or not step.get("action"):
                err_res = {"step": idx, "ok": False, "error": "Каждый шаг должен быть словарём с полем 'action'"}
                results.append(err_res)
                all_ok = False
                if stop_on_error:
                    return stopped(idx, err_res["error"])
                continue

            act = str(step["action"]).strip().lower().replace("-", "_")
            if act not in BATCH_ACTIONS:
                err_res = {
                    "step": idx,
                    "action": act,
                    "ok": False,
                    "error": f"Действие '{act}' недоступно в пакете. Доступны: {', '.join(sorted(BATCH_ACTIONS))}",
                }
                results.append(err_res)
                all_ok = False
                if stop_on_error:
                    return stopped(idx, err_res["error"])
                continue

            if act in ("wait", "sleep"):
                raw = step.get("ms") if step.get("ms") is not None else step.get("delay_ms")
                ms = clamp_ms(raw, 200)
                time.sleep(ms / 1000.0)
                step_res: Dict[str, Any] = {"ok": True, "command": "wait", "ms": ms}
            else:
                params = {k: v for k, v in step.items() if k not in ("action", "delay_ms") and v is not None}
                if act in ("snapshot", "focus_window", "screenshot", "capture_window_screenshot"):
                    if app and "app" not in params:
                        params["app"] = app
                    if window_id and "window_id" not in params:
                        params["window_id"] = window_id
                if act in ("screenshot", "capture_window_screenshot"):
                    try:
                        mw = int(params.get("max_width", 1280))
                    except (TypeError, ValueError):
                        mw = 1280
                    step_res = self.capture_window_screenshot(
                        app=params.get("app"),
                        window_id=params.get("window_id"),
                        title=params.get("title"),
                        max_width=mw,
                    )
                else:
                    step_res = execute_desktop_action(act, **params)
                if not isinstance(step_res, dict):
                    step_res = {"ok": True, "data": step_res}

            delay_ms = step.get("delay_ms")
            if delay_ms is not None and act not in ("wait", "sleep"):
                clamped = clamp_ms(delay_ms, 0)
                if clamped > 0:
                    time.sleep(clamped / 1000.0)

            entry = {"step": idx, "action": act, **step_res}
            results.append(entry)
            if not step_res.get("ok"):
                all_ok = False
                if stop_on_error:
                    return stopped(idx, step_res.get("error") or f"Шаг {idx} ({act}) завершился с ошибкой")

        out: Dict[str, Any] = {
            "ok": all_ok,
            "command": "run_steps",
            "completed": len(results),
            "total": len(steps),
            "results": results,
        }
        if snapshot_after:
            out["snapshot"] = self.snapshot(app=app, window_id=window_id)
        return out

    def clipboard_get(self) -> Dict[str, Any]:
        """Читает текст из буфера обмена."""
        return self.run_command(["clipboard-get"])

    def clipboard_set(self, text: str) -> Dict[str, Any]:
        """Записывает текст в буфер обмена."""
        return self.run_command(["clipboard-set", text])


# Глобальный синглтон
desktop = DesktopBridge()


def execute_desktop_action(action: str, **kwargs) -> Dict[str, Any]:
    """Универсальная точка входа для моста и агентов."""
    action = action.lower().replace("-", "_")
    handler = getattr(desktop, action, None)
    if not handler or not callable(handler):
        return {
            "ok": False,
            "error": f"Неизвестное действие: '{action}'. Доступны: status, list_apps, list_windows, snapshot, find, click, click_point, scroll, drag, find_text, select, set_value, type_text, clear, press, launch, close_app, focus_window, clipboard_get, clipboard_set"
        }
    try:
        sig = inspect.signature(handler)
        params = sig.parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        call_kwargs = dict(kwargs)
        if "app_path_or_name" in params and "app_path_or_name" not in call_kwargs and "app" in call_kwargs:
            call_kwargs["app_path_or_name"] = call_kwargs["app"]
        if "app" in params and "app" not in call_kwargs and "app_path_or_name" in call_kwargs:
            call_kwargs["app"] = call_kwargs["app_path_or_name"]
        if not accepts_var_kw:
            call_kwargs = {k: v for k, v in call_kwargs.items() if k in params}
        return handler(**call_kwargs)
    except Exception as ex:
        return {"ok": False, "error": str(ex)}


if __name__ == "__main__":
    st = desktop.status()
    print("Desktop Bridge Status:", json.dumps(st, indent=2, ensure_ascii=False))
