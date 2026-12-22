"""Exercise a true unset startup and the opt-out on the same host code."""
from types import SimpleNamespace

import pytest

from config import session_settings
from main_logic import live_plugin
from main_logic.role_runtime import runtime, settings


pytestmark = pytest.mark.unit


@pytest.mark.parametrize("value, enabled, explicit", [
    (None, True, False), ("0", False, False), ("false", False, False),
    ("", False, False), ("unknown", False, False), ("basic", False, False),
    ("1", True, True), (" TRUE ", True, True), ("on", True, True), ("Yes", True, True),
])
def test_default_does_not_activate_preconfigured_model_routes(monkeypatch, value, enabled, explicit):
    if value is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", value)
    for key in (
        "NEKO_DELIBERATION", "NEKO_DELIBERATION_PROPOSALS", "NEKO_BROWSER_VIEWING", "NEKO_OPENAI_LIVE_PLUGINS",
    ):
        monkeypatch.setenv(key, "1")
    monkeypatch.setenv("NEKO_BROWSER_COMPANION_EXTENSION_ID", "a" * 32)

    assert session_settings.role_runtime_enabled() is settings.enabled() is enabled
    assert settings.full_enabled() is explicit
    assert live_plugin.enabled() is explicit
    assert settings.deliberation_enabled() is settings.proposals_enabled() is explicit
    assert settings.browser_extension() == ("a" * 32 if explicit else None)


@pytest.mark.asyncio
async def test_fresh_character_has_local_features_and_no_implicit_reasoner(monkeypatch, tmp_path):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    monkeypatch.delenv("NEKO_OFFLINE_REVIEW", raising=False)
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setattr(settings, "_reasoner_factory", lambda: pytest.fail("unexpected paid model"))
    manager = SimpleNamespace(
        lanlan_name="Test",
        character_basic_config={"Test": {"_reserved": {"character_uid": "a" * 32}}},
        _config_manager=SimpleNamespace(app_docs_dir=tmp_path),
        user_language="zh-CN",
    )
    owner = runtime.get_runtime(manager)
    assert owner is not None
    try:
        assert owner is runtime.get_runtime(manager)
        for name in ("expression", "games", "work", "life", "stage"):
            assert owner.component(name) is not None, name
        assert owner.component("reviews") is None
        assert owner.component("local_research") is None
    finally:
        await owner.aclose()
    assert not owner.kernel.list_sessions()
