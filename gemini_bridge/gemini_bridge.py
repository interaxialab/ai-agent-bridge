"""Мост к веб-Gemini (Argon/Neon в Chrome через CDP) — точка входа.

Код разнесён по пакету gemini_core/: config, errors, state, models, accounts, windows и части класса
(tabs, dialogs, account_ui, picker, run). Прежние имена (gemini_bridge.RULES_PATH, gemini_bridge._parse_model_label …)
по-прежнему доступны и подменяются: чтение и запись gemini_bridge.<имя> уходят в модуль-владелец.
"""

import asyncio  # noqa: F401  тесты подменяют gemini_bridge.asyncio.sleep (тот же модуль у всех)
import ctypes  # noqa: F401  тесты подменяют gemini_bridge.ctypes.windll.user32
import os
import sys
import types

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gemini_core import config as _config  # noqa: E402,F401  корень мостов в sys.path
import bridge_config as cfg  # noqa: E402,F401
from gemini_core.account_ui import AccountMixin  # noqa: E402
from gemini_core.dialogs import DialogsMixin  # noqa: E402
from gemini_core.picker import PickerMixin  # noqa: E402
from gemini_core.run import RunMixin  # noqa: E402
from gemini_core.tabs import TabsMixin  # noqa: E402


class GeminiDesktopBridge(TabsMixin, DialogsMixin, AccountMixin, PickerMixin, RunMixin):
    """Управление вкладкой Gemini в Chrome моста: аккаунт, модель, режим «Задача», отправка и ответ."""


_OWNERS = {'RESPONSE_SELECTOR': 'config', 'CDP_URL': 'config', 'HUB_DIR': 'config', 'RULES_PATH': 'config', 'ARGON_COOLDOWN_PATH': 'config', 'ARGON_DOWNGRADE_COOLDOWN_MIN': 'config', 'ARGON_MODEL_UNAVAILABLE_COOLDOWN_MIN': 'config', 'ARGON_FREE_LIMIT_COOLDOWN_MIN': 'config', 'ARGON_CONTEXT_KEY': 'config', 'BRIDGE_TAB_MARKER_KEY': 'config', 'BRIDGE_TAB_MARKER_PREFIX': 'config', 'BRIDGE_TAB_STATE_PATH': 'config', '_GEMINI_APP_PATH_RE': 'config', 'GEMINI_WEB_MODELS': 'config', 'GEMINI_WEB_MODEL_PREFERENCE': 'config', 'GEMINI_WEB_EFFORT': 'config', 'GEMINI_WEB_FREE_TIER_PREFERENCE': 'config', '_LIMIT_REASON_RE': 'config', '_AGENT_MODEL_ALIASES': 'config', '_TIER_BADGE_RE': 'config', '_GEMINI4_MODEL_RE': 'config', '_LEGACY_WEAK_RE': 'config', '_LEGACY_PRO_RE': 'config', '_EFFORT_PATTERNS': 'config', '_OPTION_UNAVAILABLE_RE': 'config', '_DOWNGRADE_BANNER_RE': 'config', '_CLOSING_SIGNOFF_RE': 'config', '_CLARIFY_QUESTION_RE': 'config', '_WEAKER_TARGET_RE': 'config', 'async_playwright': 'config', 'ArgonDowngradedError': 'errors', 'ArgonAccountUnavailableError': 'errors', 'ArgonModelUnavailableError': 'errors', 'GeminiBridgeWindowError': 'errors', '_read_argon_state': 'state', '_read_argon_cooldowns': 'state', '_write_argon_cooldowns': 'state', '_mark_argon_cooldown': 'state', '_clear_argon_cooldown': 'state', '_read_argon_tab_context': 'state', '_same_account_context': 'state', '_record_argon_tab_context': 'state', '_update_argon_tab_context': 'state', '_is_gemini_host': 'state', '_parse_gemini_app_url': 'state', '_gemini_url_path': 'state', '_read_bridge_tab_state': 'state', '_write_bridge_tab_state': 'state', '_new_bridge_tab_id': 'state', '_pick_marked_tab': 'state', '_normalize_model_preference': 'models', '_parse_model_label': 'models', '_option_is_unavailable': 'models', '_choose_model_option': 'models', '_choose_effort_option': 'models', '_model_label_downgrade_reason': 'models', '_banner_downgrade_reason': 'models', '_picker_has_models': 'models', '_looks_like_clarifying_question': 'models', '_get_account_profile_dir': 'accounts', '_get_account_email': 'accounts', '_account_url_index': 'accounts', '_entry_is_disabled': 'accounts', '_entry_has_subscription': 'accounts', '_read_argon_account_tiers': 'accounts', '_argon_free_account_indices': 'accounts', '_load_argon_account_order': 'accounts', '_find_gemini_hwnds': 'windows', '_argon_profile_window_state': 'windows', '_enum_bridge_windows': 'windows', '_restore_if_minimized_sync': 'windows', '_activate_gemini_hwnd_sync': 'windows', '_FIND_AND_CLICK_JS': 'dialogs'}


def owner(name: str):
    """Модуль gemini_core, где определено имя (для patch.object в тестах)."""
    import importlib
    mod = _OWNERS.get(name)
    if mod is None:
        raise AttributeError(name)
    return importlib.import_module("gemini_core." + mod)


def __getattr__(name: str):
    if name in _OWNERS:
        return getattr(owner(name), name)
    raise AttributeError(f"module 'gemini_bridge' has no attribute {name!r}")


class _BridgeModule(types.ModuleType):
    def __setattr__(self, name, value):
        if name in _OWNERS:
            setattr(owner(name), name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(self, name):
        if name in _OWNERS:
            delattr(owner(name), name)
        else:
            super().__delattr__(name)


sys.modules[__name__].__class__ = _BridgeModule
