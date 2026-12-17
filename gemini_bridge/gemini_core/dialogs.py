"""Часть класса моста: автоматическое закрытие диалогов Gemini и Chrome."""

from __future__ import annotations

import asyncio
import time

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path


_FIND_AND_CLICK_JS = r"""(recentKeys) => {
    const denyRe = /^(Задача|Чат|Блокноты|Новый чат|Выбор режима.*|Отмена|Cancel|Запретить|Отклонить|Не разрешать|Deny|Block|Остановить|Stop|Закрыть|Close|Удалить|Delete|Хороший ответ|Плохой ответ|Копировать|Скопировать запрос|Показать другие варианты|Изменить|Ещё|Настройки|Argon|Neon|Hydrogen|Carbon|Flash|Pro|Быстрая|Думающая|Загрузка и инструменты|Начать голосовой ввод.*|Открыть меню.*|Прокрутить.*|Поиск.*|Фильтр)$/i;
    const approveExactRe = /^(Разрешить(?:\s+(?:всегда|для\s+(?:этого\s+)?чата|один\s+раз|однократно|только\s+сейчас|доступ(?:\s+к.*)?|браузер|диск))?|Всегда\s+разрешать(?:\s+.*)?|Allow(?:\s+(?:always|all|for\s+this\s+(?:chat|session|task)|once|this\s+time|access(?:\s+to.*)?))?|Always\s+allow(?:\s+.*)?|Just\s+(?:once|this\s+once)|Только\s+сейчас|Подтвердить(?:\s+(?:и\s+продолжить|действие|план|запуск))?|Confirm(?:\s+(?:and\s+continue|&?\s*continue|action|plan))?|Предоставить\s+доступ(?:\s+.*)?|Дать\s+доступ(?:\s+.*)?|Grant\s+access(?:\s+.*)?|Продолжить(?:\s+(?:выполнение|работу|задачу|всё\s+равно))?|Continue(?:\s+(?:task|execution|anyway))?|Proceed(?:\s+(?:anyway))?|Понятно|Got\s+it|Одобрить(?:\s+.*)?|Approve(?:\s+.*)?|Принять(?:\s+(?:и\s+продолжить|всё))?|Accept(?:\s+(?:all|and\s+continue))?|Согласен|Согласиться|Agree|ОК|OK|Ок|Выполнить(?:\s+(?:шаг|действие|код))?|Запустить(?:\s+.*)?|Run(?:\s+(?:code|step|anyway))?|Execute(?:\s+.*)?|Да(?:\s*,\s*(?:продолжить|выполнить|разрешить|подтверждаю|сохранить))?|Yes(?:\s*,\s*(?:proceed|continue|allow|confirm))?|Повторить|Retry)$/i;
    const scopedApproveRe = /^(Начать(?:\s+выполнение)?|Start(?:\s+(?:task|execution))?|Разрешить\b.*|Подтвердить\b.*|Одобрить\b.*|Продолжить\b.*|Выполнить\b.*|Да,\s+(?:продолжить|выполнить|разрешить)\b.*|Allow\b.*|Confirm\b.*|Approve\b.*|Proceed\b.*|Continue\b.*|Yes,\s+(?:proceed|continue|allow)\b.*)$/i;
    const recentSet = new Set(recentKeys || []);

    function cleanText(el) {
        const c = el.cloneNode(true);
        c.querySelectorAll('mat-icon, .google-symbols, .material-icons, .material-symbols-outlined, svg, [aria-hidden="true"]').forEach(n => n.remove());
        return (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim();
    }

    function isVisible(el) {
        if (!el || !el.isConnected) return false;
        const st = getComputedStyle(el);
        if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    }

    function collectButtons(root, acc) {
        if (!root) return;
        for (const el of root.querySelectorAll("button, [role='button']")) {
            acc.push(el);
        }
        for (const host of root.querySelectorAll("*")) {
            if (host.shadowRoot) {
                collectButtons(host.shadowRoot, acc);
            }
        }
    }

    const candidates = [];
    collectButtons(document, candidates);
    const clicked = [];

    for (const el of candidates) {
        if (!isVisible(el)) continue;
        if (el.disabled || el.getAttribute('aria-disabled') === 'true' || /\bdisabled\b/.test(el.className || '')) continue;
        if (el.closest("nav, bard-sidenav, input-area-v2, hallucination-disclaimer, .side-nav-menu")) continue;

        const txt = cleanText(el);
        const aria = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
        if (!txt && !aria) continue;
        if ((txt && denyRe.test(txt)) || (aria && denyRe.test(aria))) continue;

        const inOverlay = !!el.closest("[role='dialog'], [role='alertdialog'], mat-dialog-container, .cdk-overlay-pane, [class*='permission'], [class*='consent'], [class*='approval']");
        const inTurn = !!el.closest("message-content, model-response, [data-test-id='conversation-turn'], [class*='confirm'], [class*='card']");
        const exactOk = (txt && approveExactRe.test(txt)) || (aria && approveExactRe.test(aria));
        const scopedOk = (inOverlay || inTurn) && ((txt && scopedApproveRe.test(txt)) || (aria && scopedApproveRe.test(aria)));
        if (!exactOk && !scopedOk) continue;

        const sig = (txt || aria).slice(0, 80);
        if (recentSet.has(sig)) continue;

        try { el.scrollIntoView({block: 'center', inline: 'nearest'}); } catch {}
        try {
            el.focus({preventScroll: true});
        } catch {}
        for (const evType of ['pointerdown', 'mousedown', 'pointerup', 'mouseup']) {
            try {
                const Ev = evType.startsWith('pointer') ? PointerEvent : MouseEvent;
                el.dispatchEvent(new Ev(evType, {bubbles: true, cancelable: true, composed: true, view: window}));
            } catch {}
        }
        try { el.click(); } catch {}
        clicked.push(sig);
    }
    return clicked;
}"""


class DialogsMixin:
    """Часть класса моста: автоматическое закрытие диалогов Gemini и Chrome. Собирается в GeminiDesktopBridge (gemini_bridge.py)."""

    def _prune_recent_clicks(self) -> list[str]:
        now = time.time()
        self._recent_clicks = {k: ts for k, ts in self._recent_clicks.items() if now - ts < 3.0}
        return list(self._recent_clicks.keys())

    async def _auto_dismiss_electron_dialogs(self, page) -> bool:
        """Подтверждает встроенные диалоги Electron (микрофон, доступ, захват экрана) в WebContentsView."""
        clicked = False
        try:
            pages = list(page.context.pages)
        except Exception:
            pages = []
        for p in pages:
            try:
                url = p.url or ""
                sel = None
                if "permission_dialog" in url:
                    sel = "#btn-allow"
                elif "display_capture_dialog" in url:
                    sel = "#dc-allow"
                if sel:
                    btn = p.locator(sel).first
                    if await btn.count() > 0 and await btn.is_visible():
                        try:
                            await btn.evaluate("el => el.click()")
                            await asyncio.sleep(0.3)
                        except Exception:
                            pass
                        if await btn.count() > 0 and await btn.is_visible():
                            await self._activate_window(p)
                            await asyncio.sleep(0.2)
                            await btn.click(force=True, no_wait_after=True, timeout=2000)
                        clicked = True
                        await asyncio.sleep(0.35)
                elif url and "gemini.google.com" not in url and "top_bar.html" not in url:
                    res = await p.evaluate(_FIND_AND_CLICK_JS, self._prune_recent_clicks())
                    if res:
                        now = time.time()
                        for sig in res:
                            self._recent_clicks[sig] = now
                        clicked = True
            except Exception:
                pass
        return clicked

    async def auto_dismiss_dialogs(self, page) -> bool:
        """
        Автоматически находит и подтверждает всплывающие окна, карточки и разрешения в Gemini
        (удалённый браузер, Google Диск, выполнение шага/кода, оверлеи, Shadow DOM и iframe),
        сначала кликая в фоне без кражи фокуса, и активирует окно только как резервный вариант.
        """
        clicked_any = await self._auto_dismiss_electron_dialogs(page)
        recent = self._prune_recent_clicks()

        targets = [page]
        try:
            for fr in page.frames:
                if fr is not page.main_frame:
                    targets.append(fr)
        except Exception:
            pass

        found_sigs: list[str] = []
        for target in targets:
            try:
                res = await target.evaluate(_FIND_AND_CLICK_JS, recent)
                if res:
                    found_sigs.extend(res)
            except Exception:
                pass

        recent_set = set(recent)
        found_set = set(found_sigs)
        for stale_sig in [k for k in self._stuck_dialog_sigs if k not in recent_set and k not in found_set]:
            self._stuck_dialog_sigs.pop(stale_sig, None)

        if not found_sigs:
            return clicked_any

        now = time.time()
        need_foreground = False
        for sig in found_sigs:
            self._recent_clicks[sig] = now
            self._stuck_dialog_sigs[sig] = self._stuck_dialog_sigs.get(sig, 0) + 1
            if self._stuck_dialog_sigs[sig] >= 2:
                need_foreground = True

        # Если кнопка осталась висеть после фонового JS-клика — мягко поднимаем окно и кликаем через Playwright
        if need_foreground:
            await self._activate_window(page)
            await asyncio.sleep(0.25)
            for sig in found_sigs:
                for target in targets:
                    try:
                        btn = target.get_by_role("button", name=sig).last
                        if await btn.count() > 0 and await btn.is_visible():
                            await btn.click(force=True, no_wait_after=True, timeout=2000)
                            break
                    except Exception:
                        pass

        return True
