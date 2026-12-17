"""Часть класса моста: рабочая вкладка Gemini (метка, CDP-цель, фоновая эмуляция фокуса)."""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path
from gemini_core import state as _state  # noqa: E402
from gemini_core import windows as _windows  # noqa: E402


class TabsMixin:
    """Часть класса моста: рабочая вкладка Gemini (метка, CDP-цель, фоновая эмуляция фокуса). Собирается в GeminiDesktopBridge (gemini_bridge.py)."""

    def __init__(self, cdp_url=_config.CDP_URL):
        self.cdp_url = cdp_url
        self._recent_clicks: dict[str, float] = {}
        self._stuck_dialog_sigs: dict[str, int] = {}
        self._tab_id: Optional[str] = None
        self._tab_target_id: Optional[str] = None
        self._tab_ctx: Optional[dict] = None
        self._model_preference: tuple = _config.GEMINI_WEB_MODEL_PREFERENCE
        self._effort: Optional[str] = _config.GEMINI_WEB_EFFORT
        self._confirmed_model: Optional[str] = None
        self._confirmed_effort: Optional[str] = None
        # Текущий аккаунт без подписки: модель — Hydrogen, обязателен режим «Задача».
        self._free_tier_account: bool = False
        # Чем ответили в последнем запуске (аккаунт, модель, бесплатный ли) — для журнала вызывающего.
        self.last_run_info: dict = {}

    def _reset_tab_context_state(self) -> None:
        """Сбрасывает всё, что относится к прежнему аккаунту/профилю вкладки."""
        self._recent_clicks.clear()
        self._stuck_dialog_sigs.clear()
        self._task_mode_used = False
        self._confirmed_model = None
        self._confirmed_effort = None

    async def _activate_window(self, page):
        """Разворачивает и активирует окно Gemini, когда фоновый клик не сработал."""
        await asyncio.to_thread(_windows._activate_gemini_hwnd_sync)
        try:
            await page.bring_to_front()
        except Exception:
            pass
        try:
            await page.evaluate("() => { try { window.focus(); } catch {} }")
        except Exception:
            pass

    async def _enable_background_emulation(self, page):
        """Включает CDP focus-emulation, чтобы фоновое окно Gemini не усыплялось Chromium."""
        try:
            cdp = await page.context.new_cdp_session(page)
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
            return cdp
        except Exception:
            return None

    async def _read_tab_marker(self, page) -> Optional[str]:
        try:
            val = await page.evaluate(
                "(k) => { try { return window.sessionStorage.getItem(k); } catch (e) { return null; } }",
                _config.BRIDGE_TAB_MARKER_KEY,
            )
        except Exception:
            return None
        return val if isinstance(val, str) and val.startswith(_config.BRIDGE_TAB_MARKER_PREFIX) else None

    async def _page_target_id(self, page) -> Optional[str]:
        """CDP targetId вкладки (устойчив к переходам по адресам внутри вкладки)."""
        cdp = None
        try:
            cdp = await page.context.new_cdp_session(page)
            info = await cdp.send("Target.getTargetInfo")
            return ((info or {}).get("targetInfo") or {}).get("targetId")
        except Exception:
            return None
        finally:
            if cdp is not None:
                try:
                    await cdp.detach()
                except Exception:
                    pass

    async def _page_has_user_draft(self, page) -> bool:
        """True, если в поле ввода вкладки уже набран текст (это вкладка пользователя — не трогаем)."""
        try:
            return bool(await page.evaluate(
                "() => [...document.querySelectorAll(\"div[role='textbox'], div[contenteditable='true'], textarea\")]"
                ".some(e => ((e.innerText || e.value || '').trim().length > 0))"
            ))
        except Exception:
            return True

    async def _mark_bridge_tab(self, page) -> bool:
        """Помечает вкладку как рабочую вкладку моста и запоминает её CDP target."""
        tab_id = self._tab_id or _state._new_bridge_tab_id()
        try:
            ok = await page.evaluate(
                "([k, v]) => { try { window.sessionStorage.setItem(k, v); return window.sessionStorage.getItem(k) === v; }"
                " catch (e) { return false; } }",
                [_config.BRIDGE_TAB_MARKER_KEY, tab_id],
            )
        except Exception:
            return False
        if not ok:
            return False
        self._tab_id = tab_id
        self._tab_target_id = await self._page_target_id(page)
        state = _state._read_bridge_tab_state()
        if state.get("tab_id") != tab_id or state.get("target_id") != self._tab_target_id:
            state = {"tab_id": tab_id, "target_id": self._tab_target_id}
        state["marked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _state._write_bridge_tab_state(state)
        return True

    async def get_gemini_page(self, browser):
        """Рабочая вкладка моста: сначала по метке в sessionStorage, затем безопасный «подхват».

        Вкладку с открытым чатом (/app/<id>) или с набранным текстом без метки не берём — это может быть
        вкладка пользователя; тогда вызывающий откроет новую вкладку и пометит её.
        """
        candidates = []
        for ctx in getattr(browser, "contexts", None) or []:
            for page in getattr(ctx, "pages", None) or []:
                if _state._is_gemini_host(getattr(page, "url", "") or ""):
                    candidates.append(page)
        if not candidates:
            return None

        cached = _state._read_bridge_tab_state()
        marked = []
        for page in candidates:
            marker = await self._read_tab_marker(page)
            if marker:
                marked.append((page, marker, None))
        if marked:
            if len(marked) > 1:
                marked = [(pg, mk, await self._page_target_id(pg)) for pg, mk, _ in marked]
            cached_target = self._tab_target_id or cached.get("target_id")
            preferred = self._tab_id or cached.get("tab_id")
            page, marker, target_id = _state._pick_marked_tab(marked, preferred, cached_target)
            self._tab_id = marker
            self._tab_target_id = target_id or self._tab_target_id
            return page

        for page in candidates:
            parsed = _state._parse_gemini_app_url(getattr(page, "url", "") or "")
            if not parsed or parsed.get("chat_id"):
                continue
            if await self._page_has_user_draft(page):
                continue
            if await self._mark_bridge_tab(page):
                return page
        return None

    async def _open_bridge_tab(self, browser):
        """Открывает новую вкладку Gemini в профиле моста и помечает её."""
        contexts = getattr(browser, "contexts", None) or []
        if not contexts:
            return None
        page = await contexts[0].new_page()
        await page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2.5)
        await self._mark_bridge_tab(page)
        return page

    async def _acquire_bridge_page(self, browser, wait_for_launch: bool = False):
        page = await self.get_gemini_page(browser)
        if not page and wait_for_launch:
            for _ in range(8):
                await asyncio.sleep(1.0)
                page = await self.get_gemini_page(browser)
                if page:
                    break
        if not page and getattr(browser, "contexts", None):
            try:
                page = await self._open_bridge_tab(browser)
            except Exception:
                page = await self.get_gemini_page(browser)
        return page
