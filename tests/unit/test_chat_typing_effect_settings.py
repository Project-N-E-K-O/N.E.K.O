"""Contract tests for the chat typing-effect settings.

The switch and the style live in conversation settings (server + WebSocket
broadcast) because the desktop full chat window is in its own storage partition
and cannot see another window's localStorage. The style list is spelled out in
five places; these tests keep them identical and pin the backend validation.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from utils import preferences
from utils.conversation_settings_constants import (
    ALLOWED_CONVERSATION_SETTINGS,
    CHAT_TYPING_EFFECT_STYLES,
    CONVERSATION_RESTORE_DEFAULTS,
)

pytestmark = pytest.mark.frontend_contract

REPO_ROOT = Path(__file__).resolve().parents[2]
TYPING_EFFECT_TS = REPO_ROOT / "frontend/react-neko-chat/src/composer/typingEffect.ts"
APP_SETTINGS = REPO_ROOT / "frontend/app-shell/src/settings/app-settings.ts"
SETTINGS_STORE = REPO_ROOT / "frontend/app-shell/src/settings/app-settings-store.ts"
APP_STATE = REPO_ROOT / "frontend/app-shell/src/foundation/app-state.ts"
AVATAR_MENU = REPO_ROOT / "static/avatar/avatar-ui-menu.js"
KEYS = ("chatTypingEffectEnabled", "chatTypingEffectStyle")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _string_list(source: str, pattern: str) -> list[str]:
    match = re.search(pattern, source, re.S)
    assert match is not None, pattern
    return re.findall(r"'([^']*)'", match.group(1))


def test_backend_accepts_both_keys() -> None:
    assert set(KEYS) <= ALLOWED_CONVERSATION_SETTINGS


def test_backend_validation_keeps_only_known_values() -> None:
    validate = preferences._validate_conversation_settings
    for style in CHAT_TYPING_EFFECT_STYLES:
        assert validate({"chatTypingEffectStyle": style}) == {"chatTypingEffectStyle": style}
    for bad in ("sparkle-rain", "", True, 1, None):
        assert validate({"chatTypingEffectStyle": bad}) == {}
    assert validate({"chatTypingEffectEnabled": True}) == {"chatTypingEffectEnabled": True}
    assert validate({"chatTypingEffectEnabled": "true"}) == {}


def test_style_lists_match_everywhere_and_share_the_default() -> None:
    ts = _string_list(_read(TYPING_EFFECT_TS), r"TYPING_EFFECT_STYLES = \[([^\]]*)\] as const")
    settings = _string_list(_read(APP_SETTINGS), r"const _CHAT_TYPING_EFFECT_STYLES = \[([^\]]*)\]")
    store = _string_list(_read(SETTINGS_STORE), r"const CHAT_TYPING_EFFECT_STYLES = \[([^\]]*)\]")
    menu_block = re.search(r"const TYPING_EFFECT_STYLES = \[(.*?)\];", _read(AVATAR_MENU), re.S)
    assert menu_block is not None
    menu = re.findall(r"value: '([^']*)'", menu_block.group(1))

    assert set(ts) == set(CHAT_TYPING_EFFECT_STYLES)
    # What an old archive restores to is what the frontend starts with: off, first style.
    assert CONVERSATION_RESTORE_DEFAULTS == {"chatTypingEffectEnabled": False, "chatTypingEffectStyle": settings[0]}
    assert "chatTypingEffectEnabled: false," in _read(APP_SETTINGS)
    assert ts == settings == store == menu
    default = re.search(r"DEFAULT_TYPING_EFFECT_STYLE: TypingEffectStyle = '([^']*)'", _read(TYPING_EFFECT_TS))
    assert default is not None and default.group(1) == ts[0]
    assert f"chatTypingEffectStyle: '{ts[0]}'" in _read(APP_STATE)


def test_frontend_shares_both_keys_across_windows() -> None:
    settings = _read(APP_SETTINGS)
    shared = re.search(r"const _SHARED_SETTINGS_KEYS = \[(.*?)\];", settings, re.S)
    assert shared is not None
    for key in KEYS:
        assert f"'{key}'" in shared.group(1)
        # app-state.ts bridges window.<key> to the shared state the chat bundle reads.
        assert f"'{key}'" in _read(APP_STATE).split("const settingsBridgeKeys = [", 1)[1].split("];", 1)[0]
    # The settings store owns the values: window.<key> reads and appState share its single slot.
    store = _read(SETTINGS_STORE)
    for name in (r"WINDOW_SHIM_KEYS = Object\.freeze\(\[", r"WINDOW_STATE_SYNC_KEYS = new Set\(\["):
        block = re.search(rf"const {name}(.*?)\]\)", store, re.S)
        assert block is not None, name
        for key in KEYS:
            assert f"'{key}'" in block.group(1)
    # A purely visual switch must not reschedule proactive chat.
    non_scheduling = re.search(r"const _NON_SCHEDULING_SHARED_KEYS = \[(.*?)\];", settings, re.S)
    assert non_scheduling is not None
    for key in KEYS:
        assert f"'{key}'" in non_scheduling.group(1)


def test_settings_rows_follow_the_store_instead_of_local_storage() -> None:
    menu = _read(AVATAR_MENU)
    rows = menu.split("function appendTypingEffectRows(card) {", 1)[1].split("\n    }\n", 1)[0]
    assert "key: 'chatTypingEffectEnabled'" in rows
    assert "key: 'chatTypingEffectStyle', watch: ['chatTypingEffectEnabled']" in rows
    assert "localStorage" not in rows
    assert "localStorage" not in _read(TYPING_EFFECT_TS)
