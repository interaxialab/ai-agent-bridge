"""Настройки моста к веб-Gemini: адрес CDP, файлы состояния, модели Gemini 4 и шаблоны текста страницы."""

from __future__ import annotations

import re

import sys as _bsys, os as _bos  # корень мостов — для bridge_config
_bsys.path.insert(0, _bos.path.dirname(_bos.path.dirname(_bos.path.dirname(_bos.path.abspath(__file__)))))
import bridge_config as cfg  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402,F401  тесты подменяют gemini_bridge.async_playwright


CDP_URL = cfg.GEMINI_CDP_URL

HUB_DIR = cfg.HUB_DIR
RULES_PATH = getattr(cfg, "RULES_PATH", cfg.HUB_DIR / "rules.json")  # getattr: модуль могут загрузить процессы, начатые до обновления моста
ARGON_COOLDOWN_PATH = HUB_DIR / "state" / "argon_cooldown.json"
ARGON_DOWNGRADE_COOLDOWN_MIN = 15.0
# Модели нет на аккаунте (тариф/регион): дольше, чем при разовом сбросе на Flash.
ARGON_MODEL_UNAVAILABLE_COOLDOWN_MIN = 60.0
# Аккаунт без подписки упёрся в лимит задач: лимит суточный, часто дёргать его незачем.
ARGON_FREE_LIMIT_COOLDOWN_MIN = 180.0
# Служебная запись контекста вкладки в argon_cooldown.json (не cooldown аккаунта).
ARGON_CONTEXT_KEY = "_context"

# Рабочая вкладка помечается в sessionStorage: метка живёт в вкладке при переходах
# /app ↔ /u/<n>/app ↔ /app/<chat_id> (тот же origin) и не появляется во вкладках пользователя.
BRIDGE_TAB_MARKER_KEY = "project_bridge_tab_id"
BRIDGE_TAB_MARKER_PREFIX = "ixb-"
BRIDGE_TAB_STATE_PATH = HUB_DIR / "state" / "gemini_bridge_tab.json"
_GEMINI_APP_PATH_RE = re.compile(r"^(?:/u/(\d+))?/app(?:/([A-Za-z0-9_-]+))?/?$")

GEMINI_WEB_MODELS = ("carbon", "neon", "argon", "hydrogen")
# Порядок выбора по умолчанию (как раньше: Neon → Carbon → Argon); Hydrogen и Flash — слабые.
GEMINI_WEB_MODEL_PREFERENCE = ("neon", "carbon", "argon")
GEMINI_WEB_EFFORT = "xhigh"
# Аккаунт без подписки (has_subscription=false в rules.json): из Gemini 4 ему доступен только Hydrogen,
# и только в режиме «Задача». Это слабее Neon/Carbon/Argon, но лучше, чем не ответить вовсе,
# поэтому такие аккаунты идут в очереди после платных, а не исключаются.
GEMINI_WEB_FREE_TIER_PREFERENCE = ("hydrogen",)
_LIMIT_REASON_RE = re.compile(r"лимит|limit", re.I)
# Имена агентов моста (rules.json) → очередь моделей: обратная совместимость argon/neon.
_AGENT_MODEL_ALIASES = {
    "argon": GEMINI_WEB_MODEL_PREFERENCE,
    "neon": GEMINI_WEB_MODEL_PREFERENCE,
}

_TIER_BADGE_RE = re.compile(
    r"\b(?:Google\s+)?AI\s+(?:Pro|Ultra|Plus|Premium)\b|\bGoogle\s+One(?:\s+AI\s+Premium)?\b",
    re.I,
)
_GEMINI4_MODEL_RE = re.compile(r"\b(Carbon|Neon|Argon|Hydrogen)\b", re.I)
_LEGACY_WEAK_RE = re.compile(r"\b(?:\d(?:\.\d)?\s*)?Flash(?:-?Lite)?\b|\bFast\b|\bБыстр(?:ая|ую|ой|ый)\b", re.I)
_LEGACY_PRO_RE = re.compile(r"\b\d(?:\.\d)?\s*Pro\b|\bGemini\s+Pro\b", re.I)
_EFFORT_PATTERNS = (
    ("xhigh", re.compile(r"\bExtra[\s-]*High\b|\bX[\s-]?High\b|Очень\s+высок\w*|Сверхвысок\w*|Экстра\w*", re.I)),
    ("high", re.compile(r"\bHigh\b|\bВысок\w*", re.I)),
    ("medium", re.compile(r"\bMedium\b|\bСредн\w*", re.I)),
    ("low", re.compile(r"\bLow\b|\bНизк\w*|\bМинимальн\w*", re.I)),
)
_OPTION_UNAVAILABLE_RE = re.compile(
    r"Недоступ\w*|\bUnavailable\b|Not\s+available|\bUpgrade\b|Обнов\w*\s+(?:план|тариф|подписк)\w*|"
    r"Улучш\w*\s+(?:план|тариф)\w*|Оформ\w*\s+подписк\w*|Get\s+Google\s+AI|Try\s+Google\s+AI|"
    r"Попроб\w*\s+Google\s+AI|\bSubscribe\b|Лимит\w*\s+исчерпан|limit\s+reached",
    re.I,
)

_DOWNGRADE_BANNER_RE = re.compile(
    # A. Явная смена модели на слабую: глагол и цель рядом, без перехода через «|» и перевод строки.
    r"(?:переключ(?:ил\w*|ен\w*|ён\w*|ается|аемся)\s+на|модел\w*\s+(?:была\s+)?изменен\w*\s+на|переведен\w*\s+на|"
    r"switched\s+(?:you\s+)?to|model\s+(?:was\s+)?changed\s+to)"
    r"[^|\n]{0,40}?"
    r"(?:\bflash\b|\bhydrogen\b|быстр(?:ая|ую|ой)\s+модел\w*|«быстр\w*»|друг(?:ая|ую)\s+модел\w*|"
    r"a\s+(?:faster|lighter|different)\s+model)"
    r"|(?:сейчас\s+)?используется\s+(?:модель\s+)?(?:gemini\s*)?(?:\d(?:\.\d)?\s*)?(?:flash|hydrogen)\b"
    r"|\bnow\s+using\s+(?:gemini\s*)?(?:\d(?:\.\d)?\s*)?(?:flash|hydrogen)\b"
    # B. «Использована другая модель».
    r"|using\s+a\s+different\s+model|different\s+model\s+(?:was|is\s+being)\s+used|"
    r"ответ\s+(?:дан|сгенерирован|подготовлен)\s+другой\s+модел\w*"
    # C. Перегрузка и лимиты.
    r"|сервер[аы]?\s+(?:сейчас\s+)?(?:перегружен\w*|загружен\w*|занят\w*)|"
    r"высокая\s+нагрузк\w*|недоступн\w*\s+из-за\s+(?:высокой\s+)?нагрузк\w*|"
    r"лимит\s+(?:\w+\s+){0,2}исчерпан|(?:вы\s+)?достиг\w*\s+(?:\w+\s+){0,2}лимит\w*|"
    r"servers?\s+(?:are\s+|is\s+)?(?:currently\s+)?(?:busy|overloaded)|"
    r"experiencing\s+(?:unusually\s+)?high\s+(?:traffic|demand)|"
    r"(?:due\s+to|because\s+of)\s+(?:unusually\s+)?high\s+demand|"
    r"\b(?:model|service|gemini|server|it)\s+(?:is\s+)?(?:currently\s+)?temporarily\s+unavailable|"
    r"reached\s+(?:your\s+)?(?:daily\s+|usage\s+)?limit",
    re.I,
)

_CLOSING_SIGNOFF_RE = re.compile(
    r"(?:чем\s+(?:ещ[её]\s+)?(?:я\s+)?могу\s+(?:вам\s+)?помочь|"
    r"могу\s+(?:ли\s+)?(?:я\s+)?(?:ещ[её]\s+)?чем-то\s+помочь|"
    r"нужна\s+(?:ли\s+)?(?:ещ[её]\s+)?помощь|"
    r"есть\s+(?:ли\s+)?(?:какие-то\s+|другие\s+|дополнительные\s+)?вопросы|"
    r"как(?:ие)?\s+ещ[её]\s+задачи|"
    r"how\s+else\s+can\s+i\s+help|anything\s+else\s+i\s+can\s+help|"
    r"do\s+you\s+have\s+any\s+(?:other\s+|further\s+)?questions|"
    r"let\s+me\s+know\s+if\s+you\s+need)",
    re.I,
)

_CLARIFY_QUESTION_RE = re.compile(
    r"(?:подтверд\w*|разреш\w*|продолж\w*|выполн\w*|приступ\w*|сохран\w*|"
    r"хотите\s*,?\s*чтобы|нужно\s+ли|стоит\s+ли|можно\s+ли|могу\s+(?:ли\s+)?я|"
    r"перейти\s+к|выбер\w*|уточн\w*|соглас\w*|да\s+или\s+нет|"
    r"confirm|proceed|continue|permission|allow|would\s+you\s+like|"
    r"should\s+i|do\s+you\s+want|shall\s+i|which\s+option|approve)",
    re.I,
)


_WEAKER_TARGET_RE = re.compile(r"flash|быстр|друг|faster|lighter|different", re.I)

# Блок ответа: прежняя вёрстка (Angular) и новая (декабрь 2026, часть аккаунтов).
RESPONSE_SELECTOR = ".model-response-text, message-content, [data-test-id='model-response']"
