"""Часть класса моста: меню моделей, режим «Задача», глубина рассуждений, обнаружение сброса модели."""

from __future__ import annotations

import asyncio
import re
from typing import Optional

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path
from gemini_core import errors as _errors  # noqa: E402
from gemini_core import models as _models  # noqa: E402


class PickerMixin:
    """Часть класса моста: меню моделей, режим «Задача», глубина рассуждений, обнаружение сброса модели. Собирается в GeminiDesktopBridge (gemini_bridge.py)."""

    async def _model_button(self, page):
        """Кнопка выбора модели в поле ввода (по data-test-id, aria-label или тексту модели)."""
        for cand in (
            page.locator("button[data-test-id='bard-mode-menu-button']"),
            page.locator("button[aria-label*='Выбор режима'], button[aria-label*='Select model' i], button[aria-label*='mode picker' i]"),
        ):
            try:
                for i in range(await cand.count() - 1, -1, -1):
                    b = cand.nth(i)
                    if await b.is_visible():
                        return b
            except Exception:
                pass
        # Запасной поиск по тексту: кнопка должна называть модель, а не тариф
        # («Google AI Pro», «Upgrade to Ultra» — бейдж/реклама, не пикер).
        cand = page.locator("button").filter(
            has_text=re.compile(r"Flash|\bFast\b|Argon|Carbon|Neon|Hydrogen|\d(?:\.\d)?\s*Pro|Thinking|Быстрая|Думающая", re.I)
        )
        try:
            for i in range(await cand.count() - 1, -1, -1):
                b = cand.nth(i)
                if not await b.is_visible():
                    continue
                txt = (await b.inner_text() or "")
                if _models._parse_model_label(txt)["model"] and not _config._OPTION_UNAVAILABLE_RE.search(txt):
                    return b
        except Exception:
            pass
        return None

    async def _read_picker_options(self, page) -> list:
        """Видимые пункты открытого пикера моделей: [{i, text, aria, disabled, checked}].

        Каждому пункту ставится data-ixb-opt, чтобы кликнуть ровно тот пункт, который разобрали.
        """
        try:
            opts = await page.evaluate(
                """() => {
                    const sel = "[role='menuitemradio'], [role='menuitem'], [role='menuitemcheckbox'], [role='option'], mat-option";
                    document.querySelectorAll('[data-ixb-opt]').forEach(e => e.removeAttribute('data-ixb-opt'));
                    const out = [];
                    let i = 0;
                    for (const el of document.querySelectorAll(sel)) {
                        const r = el.getBoundingClientRect();
                        if (!(r.width > 0 && r.height > 0)) continue;
                        const c = el.cloneNode(true);
                        c.querySelectorAll('mat-icon, .google-symbols, .material-icons, .material-symbols-outlined, svg').forEach(n => n.remove());
                        const text = (c.innerText || c.textContent || '').replace(/\\s+/g, ' ').trim();
                        const aria = (el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
                        const disabled = el.getAttribute('aria-disabled') === 'true' || el.hasAttribute('disabled')
                            || /\\b(?:disabled|mat-mdc-list-item-disabled)\\b/.test(el.className || '');
                        const checked = el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true'
                            || el.getAttribute('aria-current') === 'true';
                        el.setAttribute('data-ixb-opt', String(i));
                        out.push({i, text, aria, disabled, checked});
                        i++;
                    }
                    return out;
                }"""
            )
        except Exception:
            return []
        return opts if isinstance(opts, list) else []

    async def _click_picker_option(self, page, opt: dict) -> bool:
        try:
            loc = page.locator(f"[data-ixb-opt='{int(opt['i'])}']").first
            if await loc.count() == 0:
                return False
            await loc.click()
            return True
        except Exception:
            return False

    async def _read_active_model(self, page) -> dict:
        """Активная модель по тексту кнопки; если на кнопке только значок — по отмеченному пункту пикера."""
        label = await self._read_model_label(page)
        info = _models._parse_model_label(label)
        if info["model"]:
            return info
        btn = await self._model_button(page)
        if btn is None:
            return info
        try:
            await btn.click()
            await asyncio.sleep(0.6)
            for opt in await self._read_picker_options(page):
                if opt.get("checked"):
                    picked = _models._parse_model_label(f"{opt.get('text') or ''} {opt.get('aria') or ''}")
                    if picked["model"]:
                        info = {"model": picked["model"], "effort": info["effort"] or picked["effort"], "label": label}
                        break
        except Exception:
            pass
        finally:
            try:
                await page.keyboard.press("Escape")
                await asyncio.sleep(0.25)
            except Exception:
                pass
        return info

    async def _read_model_label(self, page) -> str:
        btn = await self._model_button(page)
        if btn is None:
            return ""
        try:
            txt = (await btn.inner_text() or "").strip()
        except Exception:
            txt = ""
        try:
            aria = (await btn.get_attribute("aria-label") or "").strip()
        except Exception:
            aria = ""
        return f"{txt} {aria}".strip()

    _task_mode_used = False

    async def _task_status(self, page):
        """Плашка статуса задачи справа вверху: 'done', 'running' или None (плашки нет)."""
        try:
            t = await page.evaluate("""() => {
                const re = /^(Завершен[оа]?|Готово|Completed|Done|Ошибка|Остановлен[оа]?|Stopped|Failed|Выполняется|В процессе|Работает|Running|In progress)$/i;
                const el = [...document.querySelectorAll('header *, [class*=status], .remy-plan-pill, button, span, div')]
                  .find(e => e.offsetParent && e.children.length === 0 && re.test((e.innerText || '').trim()));
                return el ? el.innerText.trim() : null;
            }""")
        except Exception:
            return None
        if not t:
            return None
        return "running" if re.match(r"(?i)^(Выполняется|В процессе|Работает|Running|In progress)$", t) else "done"

    async def _task_mode_active(self, page) -> bool:
        """Переключатель «Задача» / «Task» под полем ввода выбран (aria-pressed/aria-selected/aria-checked или gem-segmented-button-selected)."""
        try:
            return bool(await page.evaluate("""() => {
                const els = [...document.querySelectorAll('button,[role=tab],[role=radio]')]
                  .filter(e => e.offsetParent && /^(?:задача|task)$/i.test((e.innerText || '').trim()));
                return els.some(e => {
                    if (
                        e.getAttribute('aria-pressed') === 'true' ||
                        e.getAttribute('aria-selected') === 'true' ||
                        e.getAttribute('aria-checked') === 'true'
                    ) {
                        return true;
                    }
                    const seg = e.closest('gem-segmented-button');
                    return !!(seg && seg.classList.contains('gem-segmented-button-selected'));
                });
            }"""))
        except Exception:
            return False

    async def _ensure_task_mode(self, page, wait_timeout_ms: int = 10000) -> bool:
        """Ждёт появления переключателя «Задача» / «Task» и гарантированно переводит его в активное состояние."""
        task_toggle = page.locator("gem-segmented-button button, button, [role='tab']").filter(
            has_text=re.compile(r"^\s*(?:Задача|Task)\s*$", re.I)
        )
        if await task_toggle.count() == 0:
            try:
                await task_toggle.first.wait_for(state="visible", timeout=wait_timeout_ms)
            except Exception:
                return False

        if await task_toggle.count() == 0:
            return False

        try:
            if not await task_toggle.first.is_visible():
                await task_toggle.first.wait_for(state="visible", timeout=wait_timeout_ms)
        except Exception:
            return False

        self._task_mode_used = True
        for _ in range(3):
            if await self._task_mode_active(page):
                return True
            try:
                await task_toggle.first.click()
                await asyncio.sleep(0.8)
            except Exception:
                pass
            if await self._task_mode_active(page):
                return True
            try:
                await task_toggle.first.evaluate("el => el.click()")
                await asyncio.sleep(0.8)
            except Exception:
                pass
            if await self._task_mode_active(page):
                return True
        return await self._task_mode_active(page)

    async def _ensure_effort(self, page, effort: Optional[str]) -> bool:
        """Выбирает уровень рассуждений (по умолчанию Extra High) и перечитывает его.

        Не критично: если пункта нет (модель без выбора уровня), задача идёт с моделью по умолчанию.
        """
        if not effort:
            return True
        info = await self._read_active_model(page)
        if info.get("effort") == effort:
            self._confirmed_effort = effort
            return True
        btn = await self._model_button(page)
        if btn is None:
            return False
        try:
            await btn.click()
            await asyncio.sleep(0.8)
            options = await self._read_picker_options(page)
            choice = _models._choose_effort_option(options, effort)
            if choice is None:
                # уровень может быть в подменю «Рассуждения» / «Reasoning»
                for opt in options:
                    if re.search(r"Рассужд|Reasoning|Thinking\s+level|Уровень", f"{opt.get('text')} {opt.get('aria')}", re.I):
                        await self._click_picker_option(page, opt)
                        await asyncio.sleep(0.6)
                        choice = _models._choose_effort_option(await self._read_picker_options(page), effort)
                        break
            if choice is None or not await self._click_picker_option(page, choice):
                return False
            await asyncio.sleep(1.0)
        except Exception:
            return False
        finally:
            try:
                await page.keyboard.press("Escape")
                await asyncio.sleep(0.25)
            except Exception:
                pass
        info = await self._read_active_model(page)
        if info.get("effort") == effort:
            self._confirmed_effort = effort
            return True
        return False

    async def ensure_argon(self, page, attempts: int = 4, preference=None, effort: Optional[str] = "__default__"):
        """Выбирает мощную модель Gemini 4 по очереди (по умолчанию Neon → Carbon → Argon) и уровень Extra High.

        После клика перечитывает активную модель на кнопке/в пикере. Если ни одной модели из очереди на
        аккаунте нет (или они недоступны по тарифу) — ArgonModelUnavailableError: запрос не уходит на слабую модель.
        """
        pref = _models._normalize_model_preference(preference if preference is not None else self._model_preference)
        if effort == "__default__":
            effort = self._effort
        last = ""
        for _ in range(attempts):
            btn = await self._model_button(page)
            if btn is None:
                if await self._task_mode_active(page):
                    return True
                await asyncio.sleep(1.0)
                continue
            active = await self._read_active_model(page)
            last = active.get("label") or last
            if active.get("model") in pref:
                self._confirmed_model = active["model"]
                await self._ensure_effort(page, effort)
                return True
            btn = await self._model_button(page)
            if btn is None:
                continue
            await btn.click()
            await asyncio.sleep(0.9)
            options = await self._read_picker_options(page)
            choice, unavailable = _models._choose_model_option(options, pref)
            if choice is None:
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
                if _models._picker_has_models(options):
                    missing = [m for m in pref if m not in unavailable]
                    parts = []
                    if unavailable:
                        parts.append("недоступны: " + ", ".join(unavailable))
                    if missing:
                        parts.append("нет в списке: " + ", ".join(missing))
                    raise _errors.ArgonModelUnavailableError(
                        "На аккаунте нет нужной модели Gemini 4 (" + "; ".join(parts) + "). Переключение на другой аккаунт."
                    )
                await asyncio.sleep(0.8)
                continue
            if not await self._click_picker_option(page, choice):
                continue
            await asyncio.sleep(1.2)
            active = await self._read_active_model(page)
            last = active.get("label") or last
            if active.get("model") == choice["model"]:
                self._confirmed_model = active["model"]
                await self._ensure_effort(page, effort)
                return True
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
        raise _errors.ArgonDowngradedError(
            f"Не удалось удержать модель Gemini 4 ({' / '.join(pref)}) (на кнопке модели: «{last}»). "
            f"Переключение на другой аккаунт."
        )

    async def _detect_argon_downgrade(
        self,
        page,
        saw_argon_chip: bool,
        response_text: str = "",
    ) -> Optional[str]:
        """Возвращает причину сброса с Neon/Argon на Flash/Hydrogen / перегрузки серверов или None, если всё ок."""
        label = await self._read_model_label(page)
        if label:
            reason = _models._model_label_downgrade_reason(label, self._model_preference, saw_argon_chip)
            if reason:
                return reason

        try:
            banner_txt = await page.evaluate("""() => {
                const sels = "[role='alert'], [role='status'], simple-snack-bar, mat-snack-bar-container, .cdk-overlay-pane, [class*='toast'], [class*='snack'], [class*='banner'], [class*='notice'], [class*='warning']";
                const texts = [...document.querySelectorAll(sels)]
                  .filter(e => e.getBoundingClientRect().width > 0)
                  .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())
                  .filter(Boolean);
                return texts.join(' | ').slice(0, 800);
            }""")
            if banner_txt and _models._banner_downgrade_reason(banner_txt, self._model_preference):
                return f"Уведомление Gemini: {banner_txt[:220]}"
        except Exception:
            pass

        clean_resp = (response_text or "").strip()
        if clean_resp and len(clean_resp) < 600 and _models._banner_downgrade_reason(clean_resp, self._model_preference):
            return f"Ответ Gemini о перегрузке/сбросе: {clean_resp[:220]}"

        return None
