"""Часть класса моста: выполнение задачи (перебор аккаунтов, ожидание и чтение ответа)."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Optional

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path
from gemini_core import accounts as _accounts  # noqa: E402
from gemini_core import errors as _errors  # noqa: E402
from gemini_core import models as _models  # noqa: E402
from gemini_core import state as _state  # noqa: E402
from gemini_core import windows as _windows  # noqa: E402


class RunMixin:
    """Часть класса моста: выполнение задачи (перебор аккаунтов, ожидание и чтение ответа). Собирается в GeminiDesktopBridge (gemini_bridge.py)."""

    async def _extract_last_response_text(self, page) -> str:
        responses = page.locator(_config.RESPONSE_SELECTOR + ", [data-test-id='conversation-turn']")
        cnt = await responses.count()
        if cnt <= 0:
            return ""
        try:
            return (await responses.last.evaluate("""el => {
                const c = el.cloneNode(true);
                c.querySelectorAll('math, .katex-mathml, mjx-assistive-mml').forEach(m => {
                    const t = m.querySelector('annotation');
                    m.replaceWith(document.createTextNode(t && !m.nextSibling ? t.textContent : ''));
                });
                document.body.appendChild(c);
                c.style.cssText = 'position:fixed;left:-99999px;top:0;';
                // Значки Google — это текст шрифтом Symbols («thumb_up», «content_copy»): в ответ они не нужны.
                [...c.querySelectorAll('*')].filter(e => !e.children.length
                    && /^[a-z0-9]+(_[a-z0-9]+)*$/.test((e.textContent || '').trim())
                    && /symbols|material icons/i.test(getComputedStyle(e).fontFamily)).forEach(e => e.remove());
                const s = c.innerText;
                c.remove();
                return s;
            }""") or "").strip()
        except Exception:
            return ""

    async def _execute_single_account(
        self,
        page,
        prompt: str,
        account_index: int,
        new_task_session: bool,
        timeout_seconds: int,
    ) -> str:
        self._task_mode_used = False
        self._recent_clicks.clear()
        self._stuck_dialog_sigs.clear()

        # Включаем эмуляцию фокуса CDP, чтобы окно работало в фоне без принудительного поднятия поверх всех окон
        await asyncio.to_thread(_windows._restore_if_minimized_sync)
        if await asyncio.to_thread(_windows._argon_profile_window_state) == "hidden":
            # Chrome-профиль моста жив, но без окон (фоновый режим): рендер заморожен, вкладки не видны.
            raise _errors.GeminiBridgeWindowError(
                "Chrome-профиль Argon (C:\\ArgonGeminiData) работает в фоне без видимых окон — "
                "автоматизация не запущена. Откройте окно профиля (ярлык «Gemini Мост») и повторите."
            )
        cdp = await self._enable_background_emulation(page)
        try:
            await self.switch_account(page, account_index)
            await self.auto_dismiss_dialogs(page)

            # 1. Начинаем новый чат при необходимости
            if new_task_session:
                task_loc = page.locator("gem-segmented-button button, button, [role='tab']").filter(
                    has_text=re.compile(r"^\s*(?:Задача|Task)\s*$", re.I)
                )
                has_chat_id = bool(re.search(r"/app/[^/?#]+", page.url or ""))
                has_responses = await page.locator(_config.RESPONSE_SELECTOR).count() > 0
                no_task_toggle = await task_loc.count() == 0
                if has_chat_id or has_responses or no_task_toggle:
                    new_chat_btn = page.locator("button:has-text('Новый чат'), [aria-label*='Новый чат'], a:has-text('Новый чат'), [aria-label*='New chat' i]")
                    if await new_chat_btn.count() > 0 and await new_chat_btn.first.is_visible():
                        await new_chat_btn.first.click()
                        await asyncio.sleep(1.5)
                    if re.search(r"/app/[^/?#]+", page.url or "") or await page.locator(_config.RESPONSE_SELECTOR).count() > 0:
                        m = re.search(r"/u/(\d+)/", page.url or "")
                        url_index = 0 if _accounts._get_account_profile_dir(account_index) else account_index
                        base_url = f"https://gemini.google.com/u/{m.group(1)}/app" if m else f"https://gemini.google.com/u/{url_index}/app"
                        await page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
                        await asyncio.sleep(2.0)

            # 2. Выбираем режим «Задача» до выбора модели
            task_mode_ok = await self._ensure_task_mode(page, wait_timeout_ms=12000)
            if self._free_tier_account and not task_mode_ok:
                # Без подписки Hydrogen есть только в режиме «Задача»; в обычном чате ответила бы Flash.
                raise _errors.ArgonModelUnavailableError(
                    "На аккаунте без подписки нет режима «Задача» (Hydrogen доступен только в нём)."
                )

            # 3. Принудительно выбираем модель (платный аккаунт: Neon/Carbon/Argon, без подписки: Hydrogen)
            await self.ensure_argon(page)
            # Повторно убеждаемся, что выбор модели не сбросил режим «Задача»
            task_mode_ok = await self._ensure_task_mode(page, wait_timeout_ms=3000)
            if self._free_tier_account and not task_mode_ok:
                raise _errors.ArgonDowngradedError("Выбор Hydrogen сбросил режим «Задача» на аккаунте без подписки.")
            saw_argon_chip = _models._parse_model_label(await self._read_model_label(page))["model"] in self._model_preference
            if self._confirmed_model:
                _state._update_argon_tab_context(model=self._confirmed_model, effort=self._confirmed_effort)

            # 4. Вводим задачу
            input_box = page.locator("div[role='textbox'], div[contenteditable='true']").first
            await input_box.wait_for(state="visible", timeout=15000)
            await input_box.click()
            await input_box.fill(prompt)
            await asyncio.sleep(0.5)

            # 5. Отправляем запрос
            send_btn = page.locator("button[aria-label*='Отправить'], button[aria-label*='Send'], button:has-text('Отправить')")
            if await send_btn.count() > 0 and await send_btn.first.is_visible():
                await send_btn.first.click()
            else:
                await input_box.press("Enter")

            # 6. Ждём выполнения, следим за сбросом на Flash, одобряем кнопки и текстовые вопросы Аргона
            await asyncio.sleep(2.5)
            start_time = time.time()
            stop_btn = page.locator("button[aria-label*='Остановить'], button[aria-label*='Stop']")

            stable_idle_seconds = 0.0
            REQUIRED_IDLE_SECONDS = 6.0
            seen_running = False
            auto_replies = 0
            last_replied_text = ""

            while time.time() - start_time < timeout_seconds:
                await asyncio.to_thread(_windows._restore_if_minimized_sync)

                # Сначала ловим и подтверждаем любые всплывающие кнопки/диалоги
                dialog_clicked = await self.auto_dismiss_dialogs(page)
                if dialog_clicked:
                    stable_idle_seconds = 0.0
                    await asyncio.sleep(1.5)
                    continue

                # Проверяем, не переключил ли Google модель с Argon на Flash или не выдал ли перегрузку
                downgrade_reason = await self._detect_argon_downgrade(page, saw_argon_chip)
                if downgrade_reason:
                    try:
                        if await stop_btn.count() > 0 and await stop_btn.first.is_visible():
                            await stop_btn.first.click(force=True, timeout=1500)
                    except Exception:
                        pass
                    raise _errors.ArgonDowngradedError(downgrade_reason)

                is_generating = False
                try:
                    if await stop_btn.count() > 0 and await stop_btn.first.is_visible():
                        is_generating = True
                except Exception:
                    pass

                has_spinner = False
                try:
                    spinners = page.locator("mat-progress-bar, mat-spinner, .sparkle-animation, [data-test-id*='loading'], [data-test-id*='spinner']")
                    if await spinners.count() > 0:
                        for s in await spinners.all():
                            if await s.is_visible():
                                has_spinner = True
                                break
                except Exception:
                    pass

                task_status = await self._task_status(page)
                if task_status == "running":
                    seen_running = True

                if not is_generating and not has_spinner:
                    # Проверяем, не остановился ли Аргон с уточняющим вопросом / просьбой о подтверждении в чате
                    if auto_replies < 3 and stable_idle_seconds >= 3.0:
                        latest_txt = await self._extract_last_response_text(page)
                        if latest_txt and latest_txt != last_replied_text:
                            early_err = await self._detect_argon_downgrade(page, saw_argon_chip, latest_txt)
                            if early_err:
                                raise _errors.ArgonDowngradedError(early_err)
                            if _models._looks_like_clarifying_question(latest_txt, task_status):
                                try:
                                    box = page.locator("div[role='textbox'], div[contenteditable='true']").first
                                    if await box.count() > 0 and await box.is_visible():
                                        await box.click()
                                        await box.fill(
                                            "Да, подтверждаю и разрешаю все необходимые действия "
                                            "(включая удалённый браузер, Google Диск и сохранение файлов). "
                                            "При необходимости выбери оптимальный вариант сам и выполни задачу полностью."
                                        )
                                        await asyncio.sleep(0.3)
                                        sbtn = page.locator("button[aria-label*='Отправить'], button[aria-label*='Send'], button:has-text('Отправить')")
                                        if await sbtn.count() > 0 and await sbtn.first.is_visible():
                                            await sbtn.first.click()
                                        else:
                                            await box.press("Enter")
                                        last_replied_text = latest_txt
                                        auto_replies += 1
                                        stable_idle_seconds = 0.0
                                        seen_running = False
                                        await asyncio.sleep(2.5)
                                        continue
                                except Exception:
                                    pass

                    has_model_response = await page.locator(_config.RESPONSE_SELECTOR).count() > 0
                    if task_status == "done" and (seen_running or time.time() - start_time > 20):
                        await asyncio.sleep(1.5)
                        break

                    need = REQUIRED_IDLE_SECONDS if task_status is None and not self._task_mode_used else 24.0
                    if stable_idle_seconds >= need and (has_model_response or time.time() - start_time >= 45):
                        break
                    if has_model_response or time.time() - start_time >= 45:
                        stable_idle_seconds += 1.5
                    else:
                        stable_idle_seconds = 0.0
                    await asyncio.sleep(1.5)
                else:
                    stable_idle_seconds = 0.0
                    await asyncio.sleep(1.5)

            await self.auto_dismiss_dialogs(page)

            # 7. Извлекаем ответ и финально убеждаемся, что ответ получен именно от Argon, а не Flash
            code_locator = page.locator("code-block code, pre code")
            full_code = ""
            if await code_locator.count() > 0:
                full_code = await code_locator.first.evaluate("el => el.textContent")

            response_count = await page.locator(_config.RESPONSE_SELECTOR).count()
            response_text = await self._extract_last_response_text(page)
            if response_count == 0:
                downgrade_reason = await self._detect_argon_downgrade(page, saw_argon_chip, "")
                raise _errors.ArgonDowngradedError(downgrade_reason or "Gemini не сформировал ответ (остался на стартовом экране).")
            if not response_text:
                main_container = page.locator("main, [role='main']")
                if await main_container.count() > 0:
                    candidate_text = (await main_container.first.inner_text() or "").strip()
                    if candidate_text and not re.search(
                        r"С чего начн[её]м\?|Какую задачу мне выполнить\?|Чем я могу вам помочь\?",
                        candidate_text,
                        re.I,
                    ):
                        response_text = candidate_text

            final_downgrade = await self._detect_argon_downgrade(page, saw_argon_chip, response_text)
            if final_downgrade:
                raise _errors.ArgonDowngradedError(final_downgrade)

            if full_code and full_code not in response_text:
                response_text += f"\n\n```html\n{full_code}\n```"

            return response_text.strip()
        finally:
            if cdp is not None:
                try:
                    await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
                    await cdp.detach()
                except Exception:
                    pass

    async def execute_task(self, *args, **kwargs):
        """Общая очередь agent_hub: окно одно на всех (team_bridge, gemini_desktop, другие агенты)."""
        import sys as _sys
        hub_dir_str = str(_config.HUB_DIR)
        if hub_dir_str not in _sys.path:
            _sys.path.insert(0, hub_dir_str)
        from hub import AsyncResourceLock
        async with AsyncResourceLock("gemini_app", who="execute_task"):
            return await self.execute_task_unlocked(*args, **kwargs)

    async def _ensure_cdp_running(self, profile_dir: Optional[str] = None) -> bool:
        """Автоматически запускает Chrome-профиль Argon на порту 9222, если порт закрыт."""
        import sys as _sys
        hub_dir_str = str(_config.HUB_DIR)
        if hub_dir_str not in _sys.path:
            _sys.path.insert(0, hub_dir_str)
        from hub import ensure_gemini_running
        return bool(await asyncio.to_thread(ensure_gemini_running, 40, profile_dir))

    async def execute_task_unlocked(
        self,
        prompt: str,
        account_index: int = None,
        new_task_session: bool = True,
        timeout_seconds: int = 600,
        model=None,
        effort: Optional[str] = _config.GEMINI_WEB_EFFORT,
        allow_free_tier: bool = True,
    ) -> str:
        """
        Подключается к Chrome-профилю Argon (порт 9222, при необходимости автозапускает),
        держит модель Gemini 4 (по умолчанию Neon → Carbon → Argon, уровень Extra High) без тихого сброса
        на Flash/Hydrogen, при откате/перегрузке/отсутствии модели переключается на другой аккаунт из rules.json
        и повторяет запрос, автоматически подтверждает диалоги и вопросы Аргона в фоне.
        model — имя агента (argon/neon) или модели (carbon/neon/argon/hydrogen) либо список; None — по умолчанию.

        Аккаунты без подписки идут после платных: им доступен только Hydrogen в режиме «Задача», поэтому
        на них модель — Hydrogen, а без режима «Задача» аккаунт пропускается (в обычном чате ответила бы Flash).
        allow_free_tier=False — только платные аккаунты (если нужна именно сильная модель).
        """
        requested_preference = _models._normalize_model_preference(model)
        self._model_preference = requested_preference
        self._free_tier_account = False
        self.last_run_info = {}
        self._effort = effort
        free_accounts = _accounts._argon_free_account_indices()
        account_order = _accounts._load_argon_account_order(account_index)
        if not allow_free_tier:
            account_order = [i for i in account_order if i not in free_accounts]
        if not account_order:
            raise RuntimeError(
                "Нет доступных аккаунтов Gemini 4 "
                + ("с подпиской " if not allow_free_tier else "")
                + "(все аккаунты в agent_hub/rules.json отключены"
                + (" или без подписки" if not allow_free_tier else "")
                + ")."
            )
        overall_deadline = time.time() + max(timeout_seconds, 30)
        failures: list[str] = []

        async with _config.async_playwright() as p:
            launched_now = False
            first_prof_dir = _accounts._get_account_profile_dir(account_order[0])
            try:
                browser = await p.chromium.connect_over_cdp(self.cdp_url)
            except Exception as first_err:
                launched_now = await self._ensure_cdp_running(profile_dir=first_prof_dir)
                try:
                    browser = await p.chromium.connect_over_cdp(self.cdp_url)
                except Exception as e:
                    raise ConnectionError(
                        f"Не удалось подключиться к Chrome-профилю Argon (порт 9222) "
                        f"(автозапуск={'ок' if launched_now else 'не удался'}). Ошибка: {e or first_err}"
                    )

            page = await self._acquire_bridge_page(browser, wait_for_launch=launched_now)
            if not page:
                raise RuntimeError(
                    "Окно Gemini открыто, но страница gemini.google.com не обнаружена среди активных вкладок."
                )

            for attempt_idx, acc_idx in enumerate(account_order):
                remaining = int(overall_deadline - time.time())
                if remaining < 20:
                    break

                # При переключении на резервный аккаунт всегда открываем чистый чат на нём
                use_new_chat = new_task_session if attempt_idx == 0 else True
                on_free_tier = acc_idx in free_accounts
                self._free_tier_account = on_free_tier
                self._model_preference = _config.GEMINI_WEB_FREE_TIER_PREFERENCE if on_free_tier else requested_preference
                if on_free_tier:
                    print(
                        f"[gemini_bridge] Аккаунт /u/{acc_idx} без подписки: запрос пойдёт на Hydrogen "
                        f"в режиме «Задача» (слабее Neon/Carbon/Argon).",
                        flush=True,
                    )
                try:
                    prof_dir = _accounts._get_account_profile_dir(acc_idx)
                    if prof_dir and not (attempt_idx == 0 and launched_now and prof_dir == first_prof_dir):
                        browser, page = await self._switch_chrome_profile(p, browser, page, acc_idx, prof_dir)
                    result = await self._execute_single_account(
                        page=page,
                        prompt=prompt,
                        account_index=acc_idx,
                        new_task_session=use_new_chat,
                        timeout_seconds=remaining,
                    )
                    _state._clear_argon_cooldown(acc_idx)
                    self.last_run_info = {
                        "account_index": acc_idx,
                        "model": self._confirmed_model or self._model_preference[0],
                        "free_tier": on_free_tier,
                    }
                    return result
                except _errors.ArgonDowngradedError as exc:
                    reason = str(exc)
                    if on_free_tier and _config._LIMIT_REASON_RE.search(reason):
                        minutes = _config.ARGON_FREE_LIMIT_COOLDOWN_MIN
                    elif isinstance(exc, _errors.ArgonModelUnavailableError):
                        minutes = _config.ARGON_MODEL_UNAVAILABLE_COOLDOWN_MIN
                    else:
                        minutes = _config.ARGON_DOWNGRADE_COOLDOWN_MIN
                    _state._mark_argon_cooldown(acc_idx, reason, minutes)
                    failures.append(f"/u/{acc_idx}{' (без подписки)' if on_free_tier else ''}: {reason}")
                    print(
                        f"[gemini_bridge] Аккаунт /u/{acc_idx} не удержал модель Gemini 4 ({reason}); "
                        f"пробую следующий аккаунт...",
                        flush=True,
                    )
                    continue

            raise RuntimeError(
                "Ни один из аккаунтов Gemini не ответил (платные — Neon/Carbon/Argon, "
                "без подписки — Hydrogen в режиме «Задача»): "
                + "; ".join(failures or ["истёк общий таймаут"])
            )
