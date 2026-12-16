"""Conversation settings completeness predates optional companion preferences."""

import pytest

from utils.cloudsave_runtime import bindings
from utils.conversation_settings_constants import (
    ALLOWED_CONVERSATION_SETTINGS,
    CONVERSATION_SETTINGS_RESET_KEY,
)


@pytest.mark.unit
@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("extra", [
    {},
    {"companionHobbies": False},
    {"companionFocus": True},
    {"companionHobbies": False, "companionFocus": True},
])
def test_restore_distinguishes_missing_legacy_keys_from_optional_companion_keys(monkeypatch, partial, extra):
    monkeypatch.setattr(bindings, "_load_user_preferences_entries", lambda manager, *, strict: [])
    legacy = ALLOWED_CONVERSATION_SETTINGS - {"companionHobbies", "companionFocus"}
    settings = {key: False for key in legacy}
    if partial:
        del settings["focusModeEnabled"]
    settings.update(extra)

    payload = bindings._build_runtime_preferences_payload(None, settings)
    restored = next(entry for entry in payload if entry["model_path"] == bindings.GLOBAL_CONVERSATION_KEY)

    if partial:
        assert restored[CONVERSATION_SETTINGS_RESET_KEY] is True
    else:
        assert CONVERSATION_SETTINGS_RESET_KEY not in restored
    assert {key: restored[key] for key in ALLOWED_CONVERSATION_SETTINGS if key in restored} == settings
