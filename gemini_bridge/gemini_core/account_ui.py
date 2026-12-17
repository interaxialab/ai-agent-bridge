"""Часть класса моста: переключение аккаунта и профиля Chrome, проверка аккаунта вкладки."""

from __future__ import annotations

import asyncio
import re
from typing import Optional

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path
from gemini_core import accounts as _accounts  # noqa: E402
from gemini_core import errors as _errors  # noqa: E402
from gemini_core import state as _state  # noqa: E402


class AccountMixin:
    """Часть класса моста: переключение аккаунта и профиля Chrome, проверка аккаунта вкладки. Собирается в GeminiDesktopBridge (gemini_bridge.py)."""

    async def switch_account(self, page, account_index: int):
        """Переключает активный Google-аккаунт на /u/<index>/app (или /u/0 внутри профиля Chrome)."""
        prof_dir = _accounts._get_account_profile_dir(account_index)
        url_index = 0 if prof_dir else account_index
        cur_url = page.url or ""
        cur_parsed = _state._parse_gemini_app_url(cur_url)
        need_goto = cur_parsed is None or cur_parsed["url_index"] != url_index

        if need_goto:
            await page.goto(
                f"https://gemini.google.com/u/{url_index}/app",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            await asyncio.sleep(2.5)

        cur_url = page.url or ""
        if "google.com/sorry" in cur_url:
            # Очищаем временные куки блокировки запросов (NID, __Secure-ENID, COMPASS) и повторяем переход
            try:
                cookies = await page.context.cookies()
                for c in cookies:
                    if c.get("name") in ("NID", "__Secure-ENID", "COMPASS"):
                        await page.context.clear_cookies(name=c["name"], domain=c.get("domain"), path=c.get("path"))
                await page.goto(
                    f"https://gemini.google.com/u/{url_index}/app",
                    wait_until="domcontentloaded",
                    timeout=20000,
                )
                await asyncio.sleep(2)
                cur_url = page.url or ""
            except Exception:
                pass
            if "google.com/sorry" in cur_url:
                raise _errors.ArgonAccountUnavailableError(f"Google выдал проверку безопасности google.com/sorry на аккаунте /u/{account_index}.")
        if "accounts.google.com" in cur_url or "ServiceLogin" in cur_url:
            raise _errors.ArgonAccountUnavailableError(f"Аккаунт /u/{account_index} не авторизован (ServiceLogin).")

        try:
            has_signin = await page.evaluate(
                "() => !!document.querySelector(\"a[href*='ServiceLogin'], a[href*='accounts.google.com/ServiceLogin']\") "
                "&& !document.querySelector(\"div[role='textbox'], div[contenteditable='true']\")"
            )
            if has_signin:
                raise _errors.ArgonAccountUnavailableError(f"Аккаунт /u/{account_index} требует входа в Google.")
        except _errors.ArgonAccountUnavailableError:
            raise
        except Exception:
            pass

        try:
            await page.wait_for_selector(
                "rich-textarea, div[role='textbox'], div[contenteditable='true'], button[data-test-id='bard-mode-menu-button'], button[aria-label*='Выбор режима'], button[aria-label*='Select model' i], button[aria-label*='mode picker' i]",
                state="visible",
                timeout=15000,
            )
        except Exception:
            pass

        return await self._confirm_account_context(page, account_index, prof_dir, url_index)

    async def _read_page_account_email(self, page) -> Optional[str]:
        """Почта активного аккаунта из кнопки аккаунта Google на странице (если она есть)."""
        try:
            txt = await page.evaluate(
                """() => {
                    const els = [...document.querySelectorAll(
                        "a[aria-label*='Google Account' i], a[aria-label*='Аккаунт Google' i], " +
                        "button[aria-label*='Google Account' i], button[aria-label*='Аккаунт Google' i], " +
                        "a[href*='SignOutOptions'], [data-email]")];
                    return els.map(e => (e.getAttribute('data-email') || '') + ' ' + (e.getAttribute('aria-label') || '')).join(' ');
                }"""
            )
        except Exception:
            return None
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", txt or "")
        return m.group(0).lower() if m else None

    async def _confirm_account_context(self, page, account_index: int, prof_dir: Optional[str], url_index: int) -> dict:
        """Подтверждает смену аккаунта фактическим адресом и состоянием страницы (а не фактом page.goto).

        Если Google перенаправил на другой /u/<n> или кнопка аккаунта показывает другую почту —
        аккаунт недоступен. При подтверждённой смене аккаунта/профиля сбрасывает состояние прежнего
        контекста вкладки (в памяти и в _context argon_cooldown.json), не трогая cooldown аккаунтов.
        """
        cur_url = page.url or ""
        parsed = _state._parse_gemini_app_url(cur_url)
        if parsed is None or parsed["url_index"] != url_index:
            raise _errors.ArgonAccountUnavailableError(
                f"Аккаунт /u/{account_index} не подтверждён: ожидалась страница /u/{url_index}/app, "
                f"открыта «{_state._gemini_url_path(cur_url)}»."
            )
        expected_email = _accounts._get_account_email(account_index)
        if expected_email:
            page_email = await self._read_page_account_email(page)
            if page_email and page_email != expected_email:
                raise _errors.ArgonAccountUnavailableError(
                    f"Аккаунт /u/{account_index} не подтверждён: вкладка открыта под другим аккаунтом Google."
                )
        ctx = {
            "account_index": int(account_index),
            "url_index": int(url_index),
            "profile_dir": prof_dir,
            "tab_id": self._tab_id,
            "target_id": self._tab_target_id,
        }
        prev_mem = self._tab_ctx
        changed, _prev_file = _state._record_argon_tab_context(ctx)
        if changed or (prev_mem is not None and not _state._same_account_context(prev_mem, ctx)):
            self._reset_tab_context_state()
        self._tab_ctx = ctx
        return ctx

    async def _switch_chrome_profile(self, p, browser, page, acc_idx: int, prof_dir: str):
        """Перезапускает Chrome-профиль моста под нужный profile_dir и подтверждает смену по процессу Chrome."""
        import sys as _sys
        hub_dir_str = str(_config.HUB_DIR)
        if hub_dir_str not in _sys.path:
            _sys.path.insert(0, hub_dir_str)
        import hub as _hub
        cur_prof = _hub._active_argon_profile_dir()
        if (cur_prof or "").lower() == prof_dir.lower():
            return browser, page
        try:
            await browser.close()
        except Exception:
            pass
        await asyncio.sleep(4.0)
        await asyncio.to_thread(_hub.ensure_gemini_running, 40, prof_dir)
        # Смена профиля подтверждается фактическим --profile-directory процесса, а не фактом запуска.
        now_prof = _hub._active_argon_profile_dir()
        if now_prof is not None and now_prof.lower() != prof_dir.lower():
            raise _errors.ArgonAccountUnavailableError(
                f"Профиль Chrome для /u/{acc_idx} не переключился (ожидался {prof_dir}, открыт {now_prof})."
            )
        browser = await p.chromium.connect_over_cdp(self.cdp_url)
        self._tab_target_id = None  # прежний Chrome закрыт — его CDP target устарел
        page = await self._acquire_bridge_page(browser, wait_for_launch=True)
        if not page:
            raise RuntimeError(f"Профиль Chrome {prof_dir} открыт, но страница gemini.google.com не обнаружена.")
        return browser, page
