"""Выбор модели и режима в меню Gemini: разбор подписей, признаки сброса на слабую модель, уточняющие вопросы."""

from __future__ import annotations

import re
from typing import Optional

from gemini_core import config as _config  # noqa: F401  корень мостов в sys.path


def _normalize_model_preference(preference) -> tuple:
    """Очередь моделей: имя агента (argon/neon), одна модель или список; неизвестное — по умолчанию."""
    if preference is None:
        return _config.GEMINI_WEB_MODEL_PREFERENCE
    if isinstance(preference, str):
        key = preference.strip().lower()
        if key in _config._AGENT_MODEL_ALIASES:
            # «argon» и «neon» — имена агентов моста: прежняя очередь Neon → Carbon → Argon
            return _config._AGENT_MODEL_ALIASES[key]
        preference = [key]
    out = []
    for item in preference:
        name = str(item or "").strip().lower()
        if name.startswith("gemini-4-"):
            name = name[len("gemini-4-"):].split("-")[0]
        if name in _config.GEMINI_WEB_MODELS and name not in out:
            out.append(name)
    return tuple(out) or _config.GEMINI_WEB_MODEL_PREFERENCE


def _parse_model_label(text: str) -> dict:
    """Модель и уровень рассуждений из текста кнопки/пункта пикера.

    Бейджи тарифа («Google AI Pro», «AI Ultra», одиночные «Pro»/«Ultra») моделью не считаются.
    model: carbon | neon | argon | hydrogen | flash | pro (устаревший «2.5 Pro») | None.
    effort: xhigh | high | medium | low | None.
    """
    raw = re.sub(r"\s+", " ", text or "").strip()
    clean = _config._TIER_BADGE_RE.sub(" ", raw)
    model = None
    m = _config._GEMINI4_MODEL_RE.search(clean)
    if m:
        model = m.group(1).lower()
    elif _config._LEGACY_WEAK_RE.search(clean):
        model = "flash"
    elif _config._LEGACY_PRO_RE.search(clean):
        model = "pro"
    effort = None
    for name, rx in _config._EFFORT_PATTERNS:
        if rx.search(clean):
            effort = name
            break
    return {"model": model, "effort": effort, "label": raw}


def _option_is_unavailable(opt: dict) -> bool:
    if not isinstance(opt, dict):
        return True
    if opt.get("disabled"):
        return True
    txt = f"{opt.get('text') or ''} {opt.get('aria') or ''}"
    return bool(_config._OPTION_UNAVAILABLE_RE.search(txt))


def _choose_model_option(options: list, preference) -> tuple[Optional[dict], list]:
    """Первый доступный пункт пикера по очереди моделей.

    Возвращает (пункт или None, [модели из очереди, которые в пикере есть, но недоступны]).
    """
    pref = _normalize_model_preference(preference)
    parsed = []
    for opt in options or []:
        info = _parse_model_label(f"{opt.get('text') or ''} {opt.get('aria') or ''}")
        parsed.append((opt, info))
    unavailable = []
    for model in pref:
        for opt, info in parsed:
            if info["model"] != model:
                continue
            if _option_is_unavailable(opt):
                if model not in unavailable:
                    unavailable.append(model)
                continue
            return dict(opt, model=model), unavailable
    return None, unavailable


def _choose_effort_option(options: list, effort: str) -> Optional[dict]:
    """Пункт уровня рассуждений (Extra High и т.п.), который не является пунктом модели."""
    for opt in options or []:
        info = _parse_model_label(f"{opt.get('text') or ''} {opt.get('aria') or ''}")
        if info["effort"] == effort and info["model"] is None and not _option_is_unavailable(opt):
            return dict(opt, effort=effort)
    return None


def _model_label_downgrade_reason(label: str, preference, saw_strong_chip: bool) -> Optional[str]:
    """Причина отказа по тексту кнопки модели или None.

    Слабая модель (Flash/Hydrogen/устаревшая Pro), не входящая в очередь, — сброс. Пустой разбор
    (только значок или бейдж тарифа «Google AI Pro») сбросом не считается.
    """
    pref = _normalize_model_preference(preference)
    info = _parse_model_label(label)
    model = info["model"]
    if model is None or model in pref:
        return None
    if model in ("flash", "hydrogen"):
        return f"Модель переключилась на Flash/Hydrogen («{info['label']}»)"
    if saw_strong_chip:
        return f"Модель сменилась с {' / '.join(pref)} на «{info['label']}»"
    return None


def _banner_downgrade_reason(text: str, preference) -> Optional[str]:
    """Фрагмент баннера/ответа о сбросе модели, перегрузке или лимите, либо None.

    Если Hydrogen — нужная модель (аккаунт без подписки), «переключено на Hydrogen» сбросом не считается;
    переход на Flash/«быструю»/«другую» модель и лимиты считаются всегда.
    """
    pref = _normalize_model_preference(preference)
    for m in _config._DOWNGRADE_BANNER_RE.finditer(text or ""):
        frag = m.group(0)
        if "hydrogen" in pref and re.search(r"hydrogen", frag, re.I) and not _config._WEAKER_TARGET_RE.search(frag):
            continue
        return frag
    return None


def _picker_has_models(options: list) -> bool:
    return any(
        _parse_model_label(f"{o.get('text') or ''} {o.get('aria') or ''}")["model"] for o in (options or [])
    )


def _looks_like_clarifying_question(text: str, task_status: Optional[str]) -> bool:
    """Распознаёт промежуточный текстовый вопрос/запрос подтверждения от Аргона в чате."""
    clean = (text or "").strip()
    if not clean or len(clean) > 2500:
        return False
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    tail = "\n".join(lines[-4:])[-450:]
    if "?" not in tail:
        return False
    if _config._CLOSING_SIGNOFF_RE.search(tail):
        return False
    if task_status == "done" and len(clean) > 700:
        return False
    return bool(_config._CLARIFY_QUESTION_RE.search(tail))
