# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Clone-TTS credential isolation and fail-closed dispatch/preview tests."""

from __future__ import annotations

import json
from functools import partial

import pytest
from starlette.requests import Request

from main_logic import tts_client
from main_routers.characters_router import voice_preview
from utils.config_manager import get_config_manager
from utils.tts import provider_registry

# Saving the settings calls the memory server and the agent server; see the fixture.
pytestmark = pytest.mark.usefixtures("no_sibling_services")


def _write_core_config(cm, data: dict) -> None:
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    cm.save_json_config("core_config.json", data)


@pytest.mark.unit
def test_cosyvoice_clone_runtime_does_not_leak_deepseek_or_grok_key(clean_user_data_dir) -> None:
    """Core=Grok + Assist=DeepSeek with empty Qwen key must not feed DeepSeek/Grok keys to DashScope."""
    cm = get_config_manager("N.E.K.O")
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": False,
    })

    runtime = cm.get_cosyvoice_clone_runtime("cosyvoice")

    assert runtime["provider"] == "cosyvoice"
    assert runtime["api_key"] == ""
    assert runtime["storage_key"] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("extra_config",),
    [
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "https://custom-tts.example/v1",
                "ttsModelId": "tts-1",
                "ttsModelApiKey": "sk-custom-tts-secret",
            },
        ),
        (
            {
                "assistApi": "qwen_intl",
                "assistApiKeyQwenIntl": "sk-qwen-intl-secret",
                "enableCustomApi": False,
            },
        ),
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "https://dashscope.aliyuncs.com.evil.example/v1",
                "ttsModelId": "cosyvoice-v3-plus",
                "ttsModelApiKey": "sk-spoofed-host",
            },
        ),
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "https://dashscope.aliyuncs.com:8443/compatible-mode/v1",
                "ttsModelId": "cosyvoice-v3-plus",
                "ttsModelApiKey": "sk-nonstandard-port",
            },
        ),
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "http://dashscope.aliyuncs.com/api/v1",
                "ttsModelId": "cosyvoice-v3-plus",
                "ttsModelApiKey": "sk-plaintext-http",
            },
        ),
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "http://dashscope.aliyuncs.com:443/api/v1",
                "ttsModelId": "cosyvoice-v3-plus",
                "ttsModelApiKey": "sk-plaintext-443",
            },
        ),
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "https://dashscope-intl.aliyuncs.com:443/compatible-mode/v1",
                "ttsModelId": "cosyvoice-v3-plus",
                "ttsModelApiKey": "sk-intl-443",
            },
        ),
        (
            {
                "enableCustomApi": True,
                "ttsModelProvider": "custom",
                "ttsModelUrl": "https://user:pass@dashscope.aliyuncs.com:443/api/v1",
                "ttsModelId": "cosyvoice-v3-plus",
                "ttsModelApiKey": "sk-userinfo-443",
            },
        ),
    ],
    ids=[
        "custom-openai-tts",
        "qwen-intl-assist",
        "spoofed-dashscope-host",
        "nonstandard-port-8443",
        "plaintext-http",
        "plaintext-http-443",
        "intl-explicit-443",
        "userinfo-explicit-443",
    ],
)
def test_cosyvoice_clone_runtime_rejects_non_domestic_dashscope_fallback(
    clean_user_data_dir, extra_config: dict,
) -> None:
    """Legacy tts_custom fallback must reject custom, international, and spoofed hosts."""
    cm = get_config_manager("N.E.K.O")
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        **extra_config,
    })

    runtime = cm.get_cosyvoice_clone_runtime("cosyvoice")

    assert runtime["api_key"] == ""
    assert runtime["storage_key"] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    "legacy_url",
    [
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope.aliyuncs.com:443/compatible-mode/v1",
        "https://dashscope.aliyuncs.com:443/api/v1",
        "wss://dashscope.aliyuncs.com/api-ws/v1/inference",
        "wss://dashscope.aliyuncs.com:443/api-ws/v1/inference",
    ],
)
def test_cosyvoice_clone_runtime_preserves_legacy_domestic_dashscope_slot(
    clean_user_data_dir, legacy_url: str,
) -> None:
    """Legacy tts_custom slot pointing to domestic dashscope.aliyuncs.com still works."""
    cm = get_config_manager("N.E.K.O")
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "custom",
        "ttsModelUrl": legacy_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-dashscope",
    })

    runtime = cm.get_cosyvoice_clone_runtime("cosyvoice")

    assert runtime["api_key"] == "sk-legacy-dashscope"
    assert runtime["base_url"] == legacy_url
    assert runtime["storage_key"] == "sk-legacy-dashscope"


@pytest.mark.unit
def test_cosyvoice_clone_runtime_uses_key_book_qwen_key_with_grok_and_deepseek(clean_user_data_dir) -> None:
    """Saving assistApiKeyQwen in Key Book works cleanly even when Core=Grok and Assist=DeepSeek."""
    cm = get_config_manager("N.E.K.O")
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "sk-qwen-cn-book",
        "enableCustomApi": False,
    })

    runtime = cm.get_cosyvoice_clone_runtime("cosyvoice")

    assert runtime["api_key"] == "sk-qwen-cn-book"
    assert runtime["storage_key"] == "sk-qwen-cn-book"
    assert "dashscope.aliyuncs.com" in runtime["base_url"]


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["cosyvoice", "cosyvoice_intl"])
@pytest.mark.parametrize(
    "bad_key",
    ["", "   ", "sk-***masked", "__NEKO_SECRET_MASKED__", "••••••••••••"],
)
def test_cosyvoice_clone_resolve_fails_closed_when_key_missing(
    monkeypatch, provider: str, bad_key: str,
) -> None:
    """Both domestic and international CosyVoice clones must fail closed to dummy_tts_worker."""
    class _CM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False, "api_key": "sk-foreign-deepseek"}

        def get_cosyvoice_clone_runtime(self, requested_provider):
            assert requested_provider == provider
            return {"provider": requested_provider, "api_key": bad_key, "base_url": ""}

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _CM())
    monkeypatch.setattr(
        tts_client,
        "_get_voice_meta",
        lambda _voice_id: {"provider": provider, "source": "clone"},
    )

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-demo",
    )

    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None


@pytest.mark.unit
def test_cosyvoice_legacy_unmetadated_voice_uses_qwen_key_or_fails_closed(
    clean_user_data_dir, monkeypatch,
) -> None:
    """Manual CosyVoice voice_ids without voice_meta receive the Qwen key when set and fail closed otherwise."""
    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _voice_id: None)

    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
    })
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-orphan",
    )
    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None

    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "sk-qwen-cn-book",
    })
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-orphan",
    )
    assert worker is tts_client.cosyvoice_vc_tts_worker
    assert api_key == "sk-qwen-cn-book"
    assert provider_key == "cosyvoice"


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["minimax", "minimax_intl"])
@pytest.mark.parametrize(
    "bad_key",
    [None, "", "   ", "mm-***masked", "__NEKO_SECRET_MASKED__", "••••••••••••"],
)
def test_minimax_clone_resolve_fails_closed_when_key_missing(
    monkeypatch, provider: str, bad_key: str | None,
) -> None:
    """Both domestic and international MiniMax clones must fail closed to dummy_tts_worker."""
    class _CM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False, "api_key": "sk-foreign-deepseek"}

        def get_tts_api_key(self, requested_provider):
            assert requested_provider == provider
            return bad_key

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _CM())
    monkeypatch.setattr(
        tts_client,
        "_get_voice_meta",
        lambda _voice_id: {"provider": provider, "source": "clone"},
    )

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="minimax-voice-001",
    )

    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["minimax", "minimax_intl"])
def test_minimax_clone_resolve_succeeds_with_key(monkeypatch, provider: str) -> None:
    """MiniMax clones still resolve to minimax_tts_worker when the matching key is present."""
    class _CM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False}

        def get_tts_api_key(self, requested_provider):
            assert requested_provider == provider
            return "  mm-valid-key  "

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _CM())
    monkeypatch.setattr(
        tts_client,
        "_get_voice_meta",
        lambda _voice_id: {"provider": provider, "source": "clone"},
    )

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="minimax-voice-001",
    )

    assert isinstance(worker, partial)
    assert worker.func is tts_client.minimax_tts_worker
    assert api_key == "mm-valid-key"
    assert provider_key == "minimax"


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_key",
    [None, "", "   ", "el-***masked", "__NEKO_SECRET_MASKED__", "••••••••••••"],
)
def test_elevenlabs_clone_resolve_fails_closed_when_key_missing(
    monkeypatch, bad_key: str | None,
) -> None:
    """ElevenLabs clones must fail closed to dummy_tts_worker on missing or masked keys."""
    class _CM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False, "api_key": "sk-foreign-deepseek"}

        def get_tts_api_key(self, requested_provider):
            assert requested_provider == "elevenlabs"
            return bad_key

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _CM())
    monkeypatch.setattr(
        tts_client,
        "_get_voice_meta",
        lambda _voice_id: {"provider": "elevenlabs", "source": "clone"},
    )

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="eleven:voice-001",
    )

    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None


@pytest.mark.unit
def test_elevenlabs_clone_resolve_succeeds_with_key(monkeypatch) -> None:
    """ElevenLabs clones still resolve to elevenlabs_tts_worker when a valid key is present."""
    class _CM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False}

        def get_tts_api_key(self, requested_provider):
            assert requested_provider == "elevenlabs"
            return "  el-valid-key  "

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _CM())
    monkeypatch.setattr(
        tts_client,
        "_get_voice_meta",
        lambda _voice_id: {"provider": "elevenlabs", "source": "clone"},
    )

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="eleven:voice-001",
    )

    assert isinstance(worker, partial)
    assert worker.func is tts_client.elevenlabs_tts_worker
    assert api_key == "el-valid-key"
    assert provider_key == "elevenlabs"


@pytest.mark.unit
def test_clone_providers_disable_default_key_fallback_in_registry() -> None:
    """All 5 hosted clone-only providers must opt out of default tts_config key fallback."""
    for key in ("minimax", "minimax_intl", "elevenlabs", "cosyvoice", "doubao_tts", "glm_tts"):
        provider = provider_registry.get(key)
        assert provider is not None
        assert provider.allows_default_key_fallback is False
        assert provider_registry.allows_default_key_fallback(key) is False


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["cosyvoice", "cosyvoice_intl"])
async def test_cosyvoice_voice_preview_fails_closed_when_key_missing(
    monkeypatch, provider: str,
) -> None:
    """Voice preview for domestic and international CosyVoice must reject missing keys instead of leaking AUDIO_API_KEY."""
    class _CM:
        async def aensure_region_resolved(self):
            return True

        def get_voices_for_current_api(self):
            return {"cosy-demo": {"provider": provider, "source": "clone"}}

        async def aget_model_api_config(self, model_type):
            return {"api_key": "sk-foreign-deepseek", "base_url": "https://api.deepseek.com/v1"}

        async def aget_core_config(self):
            return {"AUDIO_API_KEY": "sk-foreign-grok"}

        def get_cosyvoice_clone_runtime(self, requested_provider):
            assert requested_provider == provider
            return {"provider": requested_provider, "api_key": "", "base_url": ""}

    monkeypatch.setattr(voice_preview, "get_config_manager", lambda: _CM())

    request = Request({"type": "http", "headers": [], "query_string": b""})
    response = await voice_preview.get_voice_preview(request, voice_id="cosy-demo")

    assert response.status_code == 400
    payload = json.loads(response.body)
    assert payload["success"] is False
    assert payload["code"] == "TTS_AUDIO_API_KEY_MISSING"


def _neutralize_core_config_save_side_effects(monkeypatch):
    from main_routers.config_router import core_config as core_config_router

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(core_config_router, "get_session_manager", lambda: {})
    monkeypatch.setattr(core_config_router, "get_initialize_character_data", lambda: _noop)
    monkeypatch.setattr(core_config_router, "ensure_default_yui_voice_for_free_api", _noop)
    monkeypatch.setattr(core_config_router, "_auto_resolve_provider_urls_for_save", _noop)
    return core_config_router


def _make_core_config_post_request(payload: dict):
    from types import SimpleNamespace
    from starlette.datastructures import Headers
    from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

    class _FakeRequest:
        def __init__(self, body: dict):
            self._body = body
            self.method = "POST"
            self.base_url = "http://testserver/"
            self.url = SimpleNamespace(path="/api/config/core_api")
            self.headers = Headers({
                "content-type": "application/json",
                "origin": "http://testserver",
                "x-csrf-token": AUTOSTART_CSRF_TOKEN,
            })

        async def json(self):
            return self._body

    return _FakeRequest(payload)


@pytest.mark.unit
@pytest.mark.parametrize(
    "legacy_url",
    [
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope.aliyuncs.com:443/compatible-mode/v1",
        "wss://dashscope.aliyuncs.com:443/api-ws/v1/inference",
    ],
)
@pytest.mark.parametrize("qwen_submission", ["omitted", "masked"])
async def test_update_core_config_migrates_legacy_cosyvoice_domestic_dashscope_key_to_key_book(
    clean_user_data_dir, monkeypatch, legacy_url: str, qwen_submission: str,
) -> None:
    """Leaving legacy cosyvoice + domestic DashScope URL must preserve the slot key in assistApiKeyQwen."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": legacy_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-cosyvoice-only",
    })

    shown = await core_config_router.get_core_config_api()
    assert shown["assistApiKeyQwen"] == core_config_router.CORE_CONFIG_SECRET_SENTINEL

    payload = {
        "coreApi": "grok",
        "assistApi": "deepseek",
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelUrl": "https://api.deepseek.com/v1",
        "ttsModelId": "",
        "ttsModelApiKey": "",
    }
    if qwen_submission == "masked":
        payload["assistApiKeyQwen"] = core_config_router.CORE_CONFIG_SECRET_SENTINEL

    result = await core_config_router.update_core_config(_make_core_config_post_request(payload))

    assert result["success"] is True
    saved = cm.load_json_config("core_config.json", {})
    assert saved["ttsModelProvider"] == "follow_assist"
    assert saved["ttsModelApiKey"] == ""
    assert saved["assistApiKeyQwen"] == "sk-legacy-cosyvoice-only"
    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == "sk-legacy-cosyvoice-only"


@pytest.mark.unit
@pytest.mark.parametrize(
    "rejected_url",
    [
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "https://api.deepseek.com/v1",
        "https://dashscope.aliyuncs.com:8443/compatible-mode/v1",
        "http://dashscope.aliyuncs.com/api/v1",
        "https://dashscope.aliyuncs.com.evil.example/v1",
        "",
    ],
)
async def test_update_core_config_does_not_migrate_non_domestic_dashscope_cosyvoice_slot(
    clean_user_data_dir, monkeypatch, rejected_url: str,
) -> None:
    """Non-domestic, nonstandard-port, plaintext, or spoofed CosyVoice slot URLs must never migrate keys."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": rejected_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-foreign-or-intl-key",
    })

    shown = await core_config_router.get_core_config_api()
    assert shown["assistApiKeyQwen"] == ""

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "assistApi": "deepseek",
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))

    assert result["success"] is True
    saved = cm.load_json_config("core_config.json", {})
    assert saved.get("assistApiKeyQwen", "") == ""
    assert saved["ttsModelApiKey"] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("stored_qwen_key", "submitted_qwen_key", "expected_qwen_key"),
    [
        ("sk-existing-qwen", None, "sk-existing-qwen"),
        ("", "", ""),
        ("", "sk-new-qwen", "sk-new-qwen"),
        ("sk-existing-qwen", "", ""),
    ],
    ids=["keep-existing", "explicit-clear-empty", "explicit-new-key", "explicit-clear-existing"],
)
async def test_update_core_config_legacy_cosyvoice_respects_existing_or_explicit_qwen_key(
    clean_user_data_dir,
    monkeypatch,
    stored_qwen_key: str,
    submitted_qwen_key: str | None,
    expected_qwen_key: str,
) -> None:
    """Legacy CosyVoice migration must never overwrite an existing or explicitly updated assistApiKeyQwen."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": stored_qwen_key,
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-slot-key",
    })

    payload = {
        "coreApi": "grok",
        "assistApi": "deepseek",
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }
    if submitted_qwen_key is not None:
        payload["assistApiKeyQwen"] = submitted_qwen_key

    result = await core_config_router.update_core_config(_make_core_config_post_request(payload))

    assert result["success"] is True
    saved = cm.load_json_config("core_config.json", {})
    assert saved.get("assistApiKeyQwen", "") == expected_qwen_key
    assert saved["ttsModelApiKey"] == ""


@pytest.mark.unit
async def test_update_core_config_legacy_cosyvoice_does_not_shadow_active_qwen_core_fallback(
    clean_user_data_dir, monkeypatch,
) -> None:
    """When coreApi='qwen' already supplies Qwen via coreApiKey, legacy cosyvoice slot key must not shadow it."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "qwen",
        "coreApiKey": "sk-core-qwen-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-qwen-B",
    })

    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == "sk-core-qwen-A"

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwen": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))

    assert result["success"] is True
    saved = cm.load_json_config("core_config.json", {})
    assert saved.get("assistApiKeyQwen", "") == ""
    assert saved["coreApiKey"] == "sk-core-qwen-A"
    assert saved["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == "sk-core-qwen-A"


@pytest.mark.unit
@pytest.mark.parametrize(
    "legacy_url",
    [
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope.aliyuncs.com:443/compatible-mode/v1",
    ],
)
async def test_update_core_config_switching_core_to_qwen_promotes_legacy_cosyvoice_slot_key(
    clean_user_data_dir, monkeypatch, legacy_url: str,
) -> None:
    """Switching coreApi to 'qwen' with masked keys promotes a verified legacy domestic CosyVoice slot key."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": legacy_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-qwen-B",
    })

    shown = await core_config_router.get_core_config_api()
    assert shown["assistApiKeyQwen"] == core_config_router.CORE_CONFIG_SECRET_SENTINEL

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwen": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))

    assert result["success"] is True, result
    saved = cm.load_json_config("core_config.json", {})
    assert saved["coreApi"] == "qwen"
    assert saved["coreApiKey"] == "sk-slot-qwen-B"
    assert saved["assistApiKeyGrok"] == "sk-grok-secret"
    assert saved["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == "sk-slot-qwen-B"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("slot_url", "submitted_qwen_key"),
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", ""),
        ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "__NEKO_SECRET_MASKED__"),
        ("https://api.deepseek.com/v1", "__NEKO_SECRET_MASKED__"),
    ],
    ids=["explicit-clear-qwen", "intl-dashscope-url", "non-dashscope-url"],
)
async def test_update_core_config_switching_core_to_qwen_rejects_cleared_or_unverified_slot(
    clean_user_data_dir, monkeypatch, slot_url: str, submitted_qwen_key: str,
) -> None:
    """Core switch to qwen must reject an explicitly cleared Qwen key or non-domestic slot URL."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-unusable",
    })

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwen": submitted_qwen_key,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))

    assert result["success"] is False


@pytest.mark.unit
async def test_update_core_config_switching_assist_to_qwen_migrates_legacy_cosyvoice_slot_key(
    clean_user_data_dir, monkeypatch,
) -> None:
    """Switching assistApi to 'qwen' while coreApi stays 'grok' must migrate the legacy slot key instead of borrowing Grok's key."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-qwen-B",
    })

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "qwen",
        "assistApiKeyQwen": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))

    assert result["success"] is True, result
    saved = cm.load_json_config("core_config.json", {})
    assert saved["assistApi"] == "qwen"
    assert saved["assistApiKeyQwen"] == "sk-slot-qwen-B"
    assert saved["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == "sk-slot-qwen-B"


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["doubao_tts", "glm_tts"])
@pytest.mark.parametrize(
    "bad_key",
    [None, "", "   ", "sk-***masked", "__NEKO_SECRET_MASKED__", "••••••••••••"],
)
def test_doubao_and_glm_clone_resolve_reject_all_secret_placeholders(
    monkeypatch, provider: str, bad_key: str | None,
) -> None:
    """Doubao and GLM clone resolvers must symmetrically reject sentinel and bullet masks."""
    class _CM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False, "api_key": "sk-foreign-deepseek"}

        def get_tts_api_key(self, requested_provider):
            assert requested_provider == provider
            return bad_key

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _CM())
    monkeypatch.setattr(
        tts_client,
        "_get_voice_meta",
        lambda _voice_id: {"provider": provider, "source": "clone"},
    )

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="clone-voice-001",
    )

    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None


@pytest.mark.unit
def test_cosyvoice_unmetadated_fallback_fails_closed_when_cm_lacks_runtime_helper(monkeypatch) -> None:
    """A minimal config manager lacking get_cosyvoice_clone_runtime must fail closed to dummy_tts_worker."""
    class _BareCM:
        def get_core_config(self):
            return {"TTS_PROVIDER": "", "GPTSOVITS_ENABLED": False}

        def load_json_config(self, filename, default=None):
            return {}

        def get_model_api_config(self, model_type):
            return {"is_custom": False, "api_key": "sk-foreign-deepseek"}

    monkeypatch.setattr(tts_client, "get_config_manager", lambda: _BareCM())
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _voice_id: None)

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-orphan",
    )

    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None


@pytest.mark.unit
def test_cosyvoice_unmetadated_fallback_supports_intl_only_and_aligns_dual_key_region(
    clean_user_data_dir, monkeypatch,
) -> None:
    """Unmetadated CosyVoice fallback must support intl-only keys and keep key + URL region aligned."""
    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _voice_id: None)

    # 1. Intl-only user (empty domestic key, valid intl key) -> binds intl base_url + intl key.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "sk-qwen-intl-only",
    })
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-intl-orphan",
    )
    assert isinstance(worker, partial)
    assert worker.func is tts_client.cosyvoice_vc_tts_worker
    assert "dashscope-intl.aliyuncs.com" in worker.keywords["base_url"]
    assert api_key == "sk-qwen-intl-only"
    assert provider_key == "cosyvoice"

    # 2. Dual-key user with assistApi='qwen_intl' -> tts_custom is intl -> picks intl key + intl URL.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "qwen_intl",
        "assistApiKeyQwen": "sk-qwen-cn-key",
        "assistApiKeyQwenIntl": "sk-qwen-intl-key",
    })
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-dual-orphan",
    )
    assert isinstance(worker, partial)
    assert worker.func is tts_client.cosyvoice_vc_tts_worker
    assert "dashscope-intl.aliyuncs.com" in worker.keywords["base_url"]
    assert api_key == "sk-qwen-intl-key"
    assert provider_key == "cosyvoice"

    # 3. Legacy intl tts_custom URL (ttsModelProvider='cosyvoice') but only domestic key available
    # -> binds domestic URL so key + URL region match instead of hitting intl URL with domestic key.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyQwen": "sk-qwen-cn-only",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "",
    })
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-cn-override",
    )
    assert isinstance(worker, partial)
    assert worker.func is tts_client.cosyvoice_vc_tts_worker
    assert "dashscope.aliyuncs.com" in worker.keywords["base_url"]
    assert "dashscope-intl" not in worker.keywords["base_url"]
    assert api_key == "sk-qwen-cn-only"
    assert provider_key == "cosyvoice"


@pytest.mark.unit
@pytest.mark.parametrize(
    "legacy_intl_url",
    [
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "https://dashscope-us.aliyuncs.com:443/compatible-mode/v1",
    ],
)
async def test_update_core_config_migrates_and_promotes_legacy_intl_cosyvoice_slot(
    clean_user_data_dir, monkeypatch, legacy_intl_url: str,
) -> None:
    """Legacy active intl DashScope cosyvoice slots hydrate, migrate, and promote assistApiKeyQwenIntl."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": legacy_intl_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-intl-only",
    })

    shown = await core_config_router.get_core_config_api()
    assert shown["assistApiKeyQwen"] == ""
    assert shown["assistApiKeyQwenIntl"] == core_config_router.CORE_CONFIG_SECRET_SENTINEL

    # Leaving cosyvoice migrates the intl key into assistApiKeyQwenIntl (never assistApiKeyQwen).
    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "assistApi": "deepseek",
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
        "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
    }))
    assert result["success"] is True
    saved = cm.load_json_config("core_config.json", {})
    assert saved.get("assistApiKeyQwen", "") == ""
    assert saved["assistApiKeyQwenIntl"] == "sk-legacy-intl-only"
    assert saved["ttsModelApiKey"] == ""

    # Switching coreApi to qwen_intl with masked keys promotes the legacy intl key directly.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": legacy_intl_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-intl-only",
    })
    promoted = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen_intl",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert promoted["success"] is True, promoted
    saved_promoted = cm.load_json_config("core_config.json", {})
    assert saved_promoted["coreApi"] == "qwen_intl"
    assert saved_promoted["coreApiKey"] == "sk-legacy-intl-only"
    assert saved_promoted["ttsModelApiKey"] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("slot_url", "target_core", "book_field"),
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen", "assistApiKeyQwen"),
        ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen_intl", "assistApiKeyQwenIntl"),
    ],
)
async def test_inactive_custom_api_disables_legacy_cosyvoice_hydration_migration_and_promotion(
    clean_user_data_dir, monkeypatch, slot_url: str, target_core: str, book_field: str,
) -> None:
    """When enableCustomApi is False, stale ttsModelApiKey must never hydrate, migrate, or promote."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": False,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-inactive-stale-slot",
    })

    shown = await core_config_router.get_core_config_api()
    assert shown[book_field] == ""

    migrated = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert migrated["success"] is True, migrated
    saved = cm.load_json_config("core_config.json", {})
    assert saved.get(book_field, "") == ""

    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": False,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-inactive-stale-slot",
    })
    promoted = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": target_core,
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert promoted["success"] is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("target_core", "book_field", "slot_url", "clone_provider"),
    [
        ("qwen", "assistApiKeyQwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice"),
        ("qwen_intl", "assistApiKeyQwenIntl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "cosyvoice_intl"),
    ],
)
async def test_core_switch_does_not_promote_unshown_legacy_slot_when_assist_fallback_active(
    clean_user_data_dir,
    monkeypatch,
    target_core: str,
    book_field: str,
    slot_url: str,
    clone_provider: str,
) -> None:
    """When GET shows the active coreApiKey fallback for assistApi=qwen[_intl], switching coreApi must fail closed instead of promoting an unshown slot key."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    initial = {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-fallback-A",
        "assistApi": target_core,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    }
    _write_core_config(cm, initial)

    shown = await core_config_router.get_core_config_api()
    assert shown[book_field] == core_config_router.CORE_CONFIG_SECRET_SENTINEL
    assert shown["assist_api_key_display"] == core_config_router.mask_core_config_secret_for_display(
        "sk-grok-fallback-A"
    )
    # Clone runtime preserves key provenance: it must use the verified DashScope slot B
    # rather than Grok's cross-provider coreApiKey A.
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-slot-dashscope-B"

    # Switching coreApi to qwen[_intl] with masked keys must neither silently promote
    # the unshown legacy slot B nor cross-promote Grok's key A; it fails closed cleanly.
    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": target_core,
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": target_core,
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert result["success"] is False
    assert result["error"] == "API Key不能为空"
    saved = cm.load_json_config("core_config.json", {})
    assert saved["coreApi"] == "grok"
    assert saved["coreApiKey"] == "sk-grok-fallback-A"
    assert saved[book_field] == ""
    assert saved["ttsModelApiKey"] == "sk-slot-dashscope-B"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("target_core", "book_field", "slot_url"),
    [
        ("qwen", "assistApiKeyQwen", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        ("qwen_intl", "assistApiKeyQwenIntl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    ],
)
async def test_core_switch_from_free_promotes_legacy_cosyvoice_slot_even_when_assist_matches(
    clean_user_data_dir, monkeypatch, target_core: str, book_field: str, slot_url: str,
) -> None:
    """When coreApi='free' (free-access), there is no effective core fallback so GET hydrates and core switch promotes the verified legacy slot key."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "free",
        "coreApiKey": "free-access",
        "assistApi": target_core,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    })

    shown = await core_config_router.get_core_config_api()
    assert shown[book_field] == core_config_router.CORE_CONFIG_SECRET_SENTINEL
    assert shown["assist_api_key_display"] == core_config_router.mask_core_config_secret_for_display(
        "sk-slot-dashscope-B"
    )

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": target_core,
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": target_core,
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert result["success"] is True, result
    saved = cm.load_json_config("core_config.json", {})
    assert saved["coreApi"] == target_core
    assert saved["coreApiKey"] == "sk-slot-dashscope-B"
    assert saved["ttsModelApiKey"] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("provider_key", "book_field", "slot_url", "clone_provider"),
    [
        ("qwen", "assistApiKeyQwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice"),
        ("qwen_intl", "assistApiKeyQwenIntl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "cosyvoice_intl"),
    ],
)
async def test_leaving_legacy_cosyvoice_migrates_slot_key_even_when_foreign_core_assist_retained(
    clean_user_data_dir,
    monkeypatch,
    provider_key: str,
    book_field: str,
    slot_url: str,
    clone_provider: str,
) -> None:
    """Leaving legacy cosyvoice migrates the verified DashScope slot key whether assistApi switches away or stays on qwen[_intl] under a foreign coreApi, while leaving same-provider qwen[_intl] core keys intact."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    base_cfg = {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-fallback-A",
        "assistApi": provider_key,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    }

    # 1. Switching assistApi away (qwen[_intl] -> deepseek) migrates slot B.
    _write_core_config(cm, dict(base_cfg))
    switched = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert switched["success"] is True, switched
    saved_switched = cm.load_json_config("core_config.json", {})
    assert saved_switched["assistApi"] == "deepseek"
    assert saved_switched[book_field] == "sk-slot-dashscope-B"
    assert saved_switched["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-slot-dashscope-B"

    # 2. Keeping coreApi='grok' + assistApi=qwen[_intl] unchanged still migrates slot B
    #    because Grok's cross-provider coreApiKey is not a valid DashScope clone credential;
    #    skipping migration would silently delete the only usable DashScope key.
    _write_core_config(cm, dict(base_cfg))
    retained = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": provider_key,
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert retained["success"] is True, retained
    saved_retained = cm.load_json_config("core_config.json", {})
    assert saved_retained["assistApi"] == provider_key
    assert saved_retained[book_field] == "sk-slot-dashscope-B"
    assert saved_retained["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-slot-dashscope-B"

    # 3. Switching away from a same-provider qwen[_intl] core preserves its original
    #    coreApiKey A in the Key Book and never overwrites A with legacy slot B.
    _write_core_config(cm, {
        "coreApi": provider_key,
        "coreApiKey": "sk-same-vendor-core-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    })
    left_qwen_core = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": "sk-grok-new-G",
        "assistApi": "deepseek",
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert left_qwen_core["success"] is True, left_qwen_core
    saved_left = cm.load_json_config("core_config.json", {})
    assert saved_left["coreApi"] == "grok"
    assert saved_left["coreApiKey"] == "sk-grok-new-G"
    assert saved_left[book_field] == "sk-same-vendor-core-A"
    assert saved_left["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-same-vendor-core-A"


@pytest.mark.unit
async def test_legacy_config_omitting_core_api_defaults_to_qwen_fallback_and_is_not_shadowed(
    clean_user_data_dir, monkeypatch,
) -> None:
    """When coreApi is omitted in core_config.json, it defaults to 'qwen' and must not be shadowed by a legacy slot key."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApiKey": "sk-default-qwen-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    })

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwen": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert result["success"] is True, result
    saved = cm.load_json_config("core_config.json", {})
    assert saved.get("assistApiKeyQwen", "") == ""
    assert saved["coreApiKey"] == "sk-default-qwen-A"
    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == "sk-default-qwen-A"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("plaintext_slot_url", "book_field", "expected_host", "voice_meta"),
    [
        (
            "http://dashscope.aliyuncs.com/api/v1",
            "assistApiKeyQwen",
            "dashscope.aliyuncs.com",
            None,
        ),
        (
            "ws://dashscope.aliyuncs.com/api-ws/v1/inference",
            "assistApiKeyQwen",
            "dashscope.aliyuncs.com",
            None,
        ),
        (
            "http://dashscope-intl.aliyuncs.com/api/v1",
            "assistApiKeyQwenIntl",
            "dashscope-intl.aliyuncs.com",
            None,
        ),
        (
            "ws://dashscope-intl.aliyuncs.com/api-ws/v1/inference",
            "assistApiKeyQwenIntl",
            "dashscope-intl.aliyuncs.com",
            None,
        ),
        (
            "http://dashscope.aliyuncs.com/api/v1",
            "assistApiKeyQwen",
            "dashscope.aliyuncs.com",
            {"provider": "cosyvoice", "source": "clone"},
        ),
        (
            "ws://dashscope.aliyuncs.com/api-ws/v1/inference",
            "assistApiKeyQwen",
            "dashscope.aliyuncs.com",
            {"provider": "cosyvoice", "source": "clone"},
        ),
        (
            "http://dashscope-intl.aliyuncs.com/api/v1",
            "assistApiKeyQwenIntl",
            "dashscope-intl.aliyuncs.com",
            {"provider": "cosyvoice_intl", "source": "clone"},
        ),
        (
            "ws://dashscope-intl.aliyuncs.com/api-ws/v1/inference",
            "assistApiKeyQwenIntl",
            "dashscope-intl.aliyuncs.com",
            {"provider": "cosyvoice_intl", "source": "clone"},
        ),
    ],
)
def test_cosyvoice_dispatch_binds_https_runtime_url_when_legacy_slot_is_plaintext(
    clean_user_data_dir,
    monkeypatch,
    plaintext_slot_url: str,
    book_field: str,
    expected_host: str,
    voice_meta: dict | None,
) -> None:
    """Plaintext http:// or ws:// DashScope legacy slots must bind a verified HTTPS runtime URL on both explicit and unmetadated CosyVoice paths."""
    from utils.dashscope_region import dashscope_ws_url_from_base

    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _voice_id: voice_meta)

    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        book_field: "sk-qwen-key-book",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": plaintext_slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "",
    })

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-tls-guard",
    )

    assert isinstance(worker, partial)
    assert worker.func is tts_client.cosyvoice_vc_tts_worker
    bound_url = worker.keywords["base_url"]
    assert bound_url.startswith("https://"), bound_url
    assert expected_host in bound_url
    derived_ws = dashscope_ws_url_from_base(bound_url, "inference")
    assert derived_ws == f"wss://{expected_host}/api-ws/v1/inference"
    assert api_key == "sk-qwen-key-book"
    assert provider_key == "cosyvoice"


@pytest.mark.unit
@pytest.mark.parametrize(
    "plaintext_url",
    [
        "http://dashscope.aliyuncs.com/api/v1",
        "ws://dashscope.aliyuncs.com/api-ws/v1/inference",
    ],
)
def test_cosyvoice_worker_never_downgrades_sdk_websocket_to_cleartext_from_tts_custom(
    monkeypatch, plaintext_url: str,
) -> None:
    """Even when invoked directly without a bound base_url, cosyvoice_vc_tts_worker must ignore plaintext tts_custom URLs and keep wss://."""
    import queue
    import sys
    import threading
    import types

    from main_logic.tts_client._infra import TTS_SHUTDOWN_SENTINEL
    from main_logic.tts_client.workers import cosyvoice as cosy_mod

    observed_urls: list[tuple[str, str]] = []

    class _FakeCallback:
        pass

    class _FakeAudioFormat:
        OGG_OPUS_24KHZ_MONO_32KBPS = "ogg"
        OGG_OPUS_48KHZ_MONO_64KBPS = "ogg"

    root = types.ModuleType("dashscope")
    root.api_key = ""
    root.base_websocket_api_url = ""
    root.base_http_api_url = ""

    class _FakeSynthesizer:
        def __init__(self, **_kwargs):
            observed_urls.append((root.base_websocket_api_url, root.base_http_api_url))

        def streaming_call(self, _text):
            return None

        def streaming_complete(self):
            return None

        def close(self):
            return None

    audio = types.ModuleType("dashscope.audio")
    tts_v2 = types.ModuleType("dashscope.audio.tts_v2")
    tts_v2.ResultCallback = _FakeCallback
    tts_v2.SpeechSynthesizer = _FakeSynthesizer
    tts_v2.AudioFormat = _FakeAudioFormat
    audio.tts_v2 = tts_v2
    root.audio = audio

    monkeypatch.setitem(sys.modules, "dashscope", root)
    monkeypatch.setitem(sys.modules, "dashscope.audio", audio)
    monkeypatch.setitem(sys.modules, "dashscope.audio.tts_v2", tts_v2)
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _vid: {})
    monkeypatch.setattr(
        cosy_mod,
        "get_config_manager",
        lambda: types.SimpleNamespace(
            get_model_api_config=lambda _slot: {"base_url": plaintext_url},
        ),
    )

    request_q: queue.Queue = queue.Queue()
    response_q: queue.Queue = queue.Queue()
    worker_thread = threading.Thread(
        target=cosy_mod.cosyvoice_vc_tts_worker,
        args=(request_q, response_q, "sk-qwen-key-book", "cosyvoice-v3-plus-direct"),
        daemon=True,
    )
    worker_thread.start()
    try:
        assert response_q.get(timeout=5) == ("__ready__", True)
        request_q.put(("speech-1", "Hello there, this is a TLS verification sentence."))
        request_q.put((None, None))
        deadline = threading.Event()
        for _ in range(100):
            if observed_urls:
                break
            deadline.wait(0.02)
    finally:
        request_q.put((TTS_SHUTDOWN_SENTINEL, None))
        worker_thread.join(timeout=5)

    assert observed_urls, "expected cosyvoice_vc_tts_worker to build a synthesizer"
    ws_url, http_url = observed_urls[0]
    assert ws_url == "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    assert http_url == "https://dashscope.aliyuncs.com/api/v1"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("qwen_provider", "clone_provider", "slot_url", "expected_host"),
    [
        ("qwen", "cosyvoice", "https://dashscope.aliyuncs.com/compatible-mode/v1", "dashscope.aliyuncs.com"),
        ("qwen_intl", "cosyvoice_intl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "dashscope-intl.aliyuncs.com"),
    ],
)
@pytest.mark.parametrize("voice_meta_mode", ["unmetadated", "explicit"])
def test_cosyvoice_clone_runtime_and_dispatch_ignore_cross_provider_assist_fallback(
    clean_user_data_dir,
    monkeypatch,
    qwen_provider: str,
    clone_provider: str,
    slot_url: str,
    expected_host: str,
    voice_meta_mode: str,
) -> None:
    """Core=Grok + Assist=qwen[_intl] with empty Key Book must never leak Grok's key to DashScope; it uses a verified legacy slot or fails closed, while same-provider coreApi works."""
    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    voice_meta = (
        None
        if voice_meta_mode == "unmetadated"
        else {"provider": clone_provider, "source": "clone"}
    )
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _voice_id: voice_meta)

    # (a) Valid legacy DashScope slot exists -> use verified DashScope slot key, never Grok's key.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-foreign-A",
        "assistApi": qwen_provider,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-dashscope-slot-B",
    })
    runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert runtime["api_key"] == "sk-dashscope-slot-B"
    assert runtime["base_url"] == slot_url
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-provenance",
    )
    assert api_key == "sk-dashscope-slot-B"
    assert provider_key == "cosyvoice"
    if clone_provider == "cosyvoice_intl":
        assert isinstance(worker, partial)
        assert worker.func is tts_client.cosyvoice_vc_tts_worker
        assert expected_host in worker.keywords["base_url"]
    else:
        assert worker is tts_client.cosyvoice_vc_tts_worker

    # (b) No verified legacy DashScope slot (both custom API disabled and follow_assist) ->
    #     never send Grok's key to DashScope; fail closed to dummy_tts_worker.
    for extra in (
        {"enableCustomApi": False},
        {"enableCustomApi": True, "ttsModelProvider": "follow_assist", "ttsModelUrl": "", "ttsModelApiKey": ""},
    ):
        _write_core_config(cm, {
            "coreApi": "grok",
            "coreApiKey": "sk-grok-foreign-A",
            "assistApi": qwen_provider,
            "assistApiKeyQwen": "",
            "assistApiKeyQwenIntl": "",
            **extra,
        })
        assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == ""
        worker, api_key, provider_key = tts_client.get_tts_worker(
            core_api_type="grok",
            has_custom_voice=True,
            voice_id="cosyvoice-v3-plus-provenance",
        )
        assert worker is tts_client.dummy_tts_worker
        assert api_key is None
        assert provider_key is None

    # (c) Same-provider coreApi == qwen[_intl] -> still uses same-provider coreApiKey.
    _write_core_config(cm, {
        "coreApi": qwen_provider,
        "coreApiKey": "sk-same-vendor-core",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": False,
    })
    same_vendor_runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert same_vendor_runtime["api_key"] == "sk-same-vendor-core"
    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type=qwen_provider,
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-provenance",
    )
    assert api_key == "sk-same-vendor-core"
    assert provider_key == "cosyvoice"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("legacy_intl_url", "expected_host"),
    [
        ("https://dashscope-intl.aliyuncs.com/api/v1", "dashscope-intl.aliyuncs.com"),
        ("wss://dashscope-us.aliyuncs.com:443/api-ws/v1/inference", "dashscope-us.aliyuncs.com"),
    ],
)
def test_cosyvoice_intl_pre_save_legacy_slot_works_for_runtime_and_unmetadated_dispatch(
    clean_user_data_dir, monkeypatch, legacy_intl_url: str, expected_host: str,
) -> None:
    """Before the user's first settings save, an enabled verified HTTPS/WSS intl legacy CosyVoice slot works for intl runtime and unmetadated dispatch while plaintext URLs remain rejected."""
    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _voice_id: None)

    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": legacy_intl_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-intl-slot",
    })

    intl_runtime = cm.get_cosyvoice_clone_runtime("cosyvoice_intl")
    assert intl_runtime["api_key"] == "sk-legacy-intl-slot"
    assert intl_runtime["base_url"] == legacy_intl_url
    assert intl_runtime["storage_key"].startswith("__COSYVOICE_INTL__")
    # Domestic runtime must still reject an international legacy URL.
    assert cm.get_cosyvoice_clone_runtime("cosyvoice")["api_key"] == ""

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-intl-presave",
    )
    assert isinstance(worker, partial)
    assert worker.func is tts_client.cosyvoice_vc_tts_worker
    assert expected_host in worker.keywords["base_url"]
    assert api_key == "sk-legacy-intl-slot"
    assert provider_key == "cosyvoice"

    # Plaintext intl legacy slots must remain rejected (fail closed).
    for plaintext_url in (
        "http://dashscope-intl.aliyuncs.com/api/v1",
        "ws://dashscope-intl.aliyuncs.com/api-ws/v1/inference",
    ):
        _write_core_config(cm, {
            "coreApi": "grok",
            "coreApiKey": "sk-grok-secret",
            "assistApi": "deepseek",
            "assistApiKeyQwen": "",
            "assistApiKeyQwenIntl": "",
            "enableCustomApi": True,
            "ttsModelProvider": "cosyvoice",
            "ttsModelUrl": plaintext_url,
            "ttsModelId": "cosyvoice-v3-plus",
            "ttsModelApiKey": "sk-plaintext-intl-rejected",
        })
        assert cm.get_cosyvoice_clone_runtime("cosyvoice_intl")["api_key"] == ""
        worker, api_key, provider_key = tts_client.get_tts_worker(
            core_api_type="grok",
            has_custom_voice=True,
            voice_id="cosyvoice-v3-plus-intl-presave",
        )
        assert worker is tts_client.dummy_tts_worker
        assert api_key is None
        assert provider_key is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("provider_key", "book_field", "slot_url", "clone_provider"),
    [
        ("qwen", "assistApiKeyQwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice"),
        ("qwen_intl", "assistApiKeyQwenIntl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "cosyvoice_intl"),
    ],
)
async def test_legacy_cosyvoice_migration_distinguishes_changed_foreign_core_from_same_provider_rotation(
    clean_user_data_dir,
    monkeypatch,
    provider_key: str,
    book_field: str,
    slot_url: str,
    clone_provider: str,
) -> None:
    """Switching to a different foreign coreApi+key must migrate slot B instead of treating it as the same fallback; rotating the same-provider qwen[_intl] coreApiKey must skip migration so B does not shadow the new key."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)

    # (a) coreApi='grok'('A') -> 'openai'('C') while keeping assistApi=qwen[_intl] and
    #     leaving legacy cosyvoice -> old fallback A is gone, so slot B must migrate.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-old-A",
        "assistApi": provider_key,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    })
    switched_foreign = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "openai",
        "coreApiKey": "sk-openai-new-C",
        "assistApi": provider_key,
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert switched_foreign["success"] is True, switched_foreign
    saved_foreign = cm.load_json_config("core_config.json", {})
    assert saved_foreign["coreApi"] == "openai"
    assert saved_foreign["coreApiKey"] == "sk-openai-new-C"
    assert saved_foreign[book_field] == "sk-slot-dashscope-B"
    assert saved_foreign["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-slot-dashscope-B"

    # (b) coreApi=qwen[_intl]('A') -> qwen[_intl]('C') (same-provider core key rotation)
    #     while leaving legacy cosyvoice -> skip migration so slot B never shadows new key C.
    _write_core_config(cm, {
        "coreApi": provider_key,
        "coreApiKey": "sk-qwen-old-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    })
    rotated_same_vendor = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": provider_key,
        "coreApiKey": "sk-qwen-rotated-C",
        "assistApi": "deepseek",
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert rotated_same_vendor["success"] is True, rotated_same_vendor
    saved_rotated = cm.load_json_config("core_config.json", {})
    assert saved_rotated["coreApi"] == provider_key
    assert saved_rotated["coreApiKey"] == "sk-qwen-rotated-C"
    assert saved_rotated.get(book_field, "") == ""
    assert saved_rotated["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-qwen-rotated-C"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("target_core", "book_field", "slot_url", "clone_provider"),
    [
        ("qwen", "assistApiKeyQwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice"),
        ("qwen_intl", "assistApiKeyQwenIntl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "cosyvoice_intl"),
    ],
)
async def test_core_switch_with_custom_api_enabled_preserves_clone_credential_continuity(
    clean_user_data_dir,
    monkeypatch,
    target_core: str,
    book_field: str,
    slot_url: str,
    clone_provider: str,
) -> None:
    """With enableCustomApi=True, switching coreApi from grok to qwen[_intl] with masked keys clears stale coreApiKey, preserves Grok's key, migrates slot B, and keeps clone runtime continuously on slot B and the same voice storage partition."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-fallback-A",
        "assistApi": target_core,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-slot-dashscope-B",
    })

    before_runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert before_runtime["api_key"] == "sk-slot-dashscope-B"

    result = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": target_core,
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": target_core,
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert result["success"] is True, result

    saved = cm.load_json_config("core_config.json", {})
    assert saved["coreApi"] == target_core
    assert saved["coreApiKey"] == ""
    assert saved["assistApiKeyGrok"] == "sk-grok-fallback-A"
    assert saved[book_field] == "sk-slot-dashscope-B"
    assert saved["ttsModelApiKey"] == ""

    after_runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert after_runtime["api_key"] == before_runtime["api_key"] == "sk-slot-dashscope-B"
    assert after_runtime["storage_key"] == before_runtime["storage_key"]


@pytest.mark.unit
def test_cosyvoice_intl_unmetadated_fallback_binds_intl_provider_and_model(
    clean_user_data_dir, monkeypatch,
) -> None:
    """Unmetadated CosyVoice fallback to cosyvoice_intl must pass voice_provider='cosyvoice_intl' so DashScope SDK receives the intl default model (cosyvoice-v3-plus) while preserving enrolled model priority."""
    import queue
    import sys
    import threading
    import types

    from main_logic.tts_client._infra import TTS_SHUTDOWN_SENTINEL
    from main_logic.tts_client.workers import cosyvoice as cosy_mod

    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    monkeypatch.setattr(cosy_mod, "get_config_manager", lambda: cm)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "sk-qwen-intl-only",
    })

    def _run_dispatched_worker(voice_meta: dict | None, voice_id: str) -> tuple[str, str]:
        monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _vid: voice_meta)
        worker, api_key, provider_key = tts_client.get_tts_worker(
            core_api_type="grok",
            has_custom_voice=True,
            voice_id=voice_id,
        )
        assert isinstance(worker, partial)
        assert worker.func is tts_client.cosyvoice_vc_tts_worker
        assert worker.keywords["voice_provider"] == "cosyvoice_intl"
        assert api_key == "sk-qwen-intl-only"
        assert provider_key == "cosyvoice"

        observed: list[tuple[str, str]] = []

        class _FakeCallback:
            pass

        class _FakeAudioFormat:
            OGG_OPUS_24KHZ_MONO_32KBPS = "ogg"
            OGG_OPUS_48KHZ_MONO_64KBPS = "ogg"

        root = types.ModuleType("dashscope")
        root.api_key = ""
        root.base_websocket_api_url = ""
        root.base_http_api_url = ""

        class _FakeSynthesizer:
            def __init__(self, **kwargs):
                observed.append((kwargs["model"], root.base_websocket_api_url))

            def streaming_call(self, _text):
                return None

            def streaming_complete(self):
                return None

            def close(self):
                return None

        audio = types.ModuleType("dashscope.audio")
        tts_v2 = types.ModuleType("dashscope.audio.tts_v2")
        tts_v2.ResultCallback = _FakeCallback
        tts_v2.SpeechSynthesizer = _FakeSynthesizer
        tts_v2.AudioFormat = _FakeAudioFormat
        audio.tts_v2 = tts_v2
        root.audio = audio

        monkeypatch.setitem(sys.modules, "dashscope", root)
        monkeypatch.setitem(sys.modules, "dashscope.audio", audio)
        monkeypatch.setitem(sys.modules, "dashscope.audio.tts_v2", tts_v2)

        request_q: queue.Queue = queue.Queue()
        response_q: queue.Queue = queue.Queue()
        thread = threading.Thread(
            target=worker,
            args=(request_q, response_q, api_key, voice_id),
            daemon=True,
        )
        thread.start()
        try:
            assert response_q.get(timeout=5) == ("__ready__", True)
            request_q.put(("speech-1", "Hello there, verifying intl CosyVoice model selection."))
            request_q.put((None, None))
            waiter = threading.Event()
            for _ in range(100):
                if observed:
                    break
                waiter.wait(0.02)
        finally:
            request_q.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=5)
        assert observed, "expected SpeechSynthesizer to be constructed"
        return observed[0]

    # 1. Unmetadated voice -> uses intl default model cosyvoice-v3-plus (never domestic v3.5-plus).
    unmetadated_model, unmetadated_ws = _run_dispatched_worker(None, "cosyvoice-v3-plus-intl-orphan")
    assert unmetadated_model == "cosyvoice-v3-plus"
    assert unmetadated_ws == "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference"

    # 2. Enrolled voice with explicit clone_model retains its enrolled model priority.
    enrolled_model, enrolled_ws = _run_dispatched_worker(
        {"provider": "cosyvoice_intl", "clone_model": "cosyvoice-v3-flash"},
        "cosyvoice-v3-flash-intl-enrolled",
    )
    assert enrolled_model == "cosyvoice-v3-flash"
    assert enrolled_ws == "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("clone_provider", "slot_url"),
    [
        ("cosyvoice", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        ("cosyvoice_intl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    ],
)
@pytest.mark.parametrize(
    "masked_key",
    ["••••••••••••", "********", "sk-***masked", "__NEKO_SECRET_MASKED__"],
)
def test_cosyvoice_clone_runtime_rejects_masked_placeholders_in_legacy_slot(
    clean_user_data_dir, monkeypatch, clone_provider: str, slot_url: str, masked_key: str,
) -> None:
    """Masked placeholders stored in a legacy CosyVoice slot must never be returned as usable API keys."""
    cm = get_config_manager("N.E.K.O")
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    monkeypatch.setattr(tts_client, "_get_voice_meta", lambda _vid: None)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": masked_key,
    })

    runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert runtime["api_key"] == ""
    assert runtime["storage_key"] == ""

    worker, api_key, provider_key = tts_client.get_tts_worker(
        core_api_type="grok",
        has_custom_voice=True,
        voice_id="cosyvoice-v3-plus-masked-slot",
    )
    assert worker is tts_client.dummy_tts_worker
    assert api_key is None
    assert provider_key is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("clone_provider", "upper_key_field", "raw_key_field"),
    [
        ("cosyvoice", "ASSIST_API_KEY_QWEN", "assistApiKeyQwen"),
        ("cosyvoice_intl", "ASSIST_API_KEY_QWEN_INTL", "assistApiKeyQwenIntl"),
    ],
)
def test_cosyvoice_clone_runtime_concurrent_save_never_leaks_foreign_core_key(
    clean_user_data_dir,
    monkeypatch,
    clone_provider: str,
    upper_key_field: str,
    raw_key_field: str,
) -> None:
    """If a concurrent save writes a new dedicated Qwen key between get_core_config() and reading core_config.json, get_cosyvoice_clone_runtime must return the new dedicated key and never leak the stale foreign coreApiKey."""
    cm = get_config_manager("N.E.K.O")
    # Disk already holds the newly saved dedicated key (Read #2).
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-foreign-A",
        "assistApi": "qwen_intl" if clone_provider == "cosyvoice_intl" else "qwen",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        raw_key_field: "sk-new-dedicated-qwen-C",
        "enableCustomApi": False,
    })
    # Stale Read #1 from get_core_config() still echoed Grok's coreApiKey as fallback.
    stale_snapshot = {
        "CORE_API_TYPE": "grok",
        "CORE_API_KEY": "sk-grok-foreign-A",
        "ASSIST_API_KEY_QWEN": "",
        "ASSIST_API_KEY_QWEN_INTL": "",
        upper_key_field: "sk-grok-foreign-A",
        "ENABLE_CUSTOM_API": False,
    }
    monkeypatch.setattr(cm, "get_core_config", lambda: dict(stale_snapshot))

    runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert runtime["api_key"] == "sk-new-dedicated-qwen-C"
    assert runtime["api_key"] != "sk-grok-foreign-A"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("book_field", "slot_url", "clone_provider"),
    [
        ("assistApiKeyQwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice"),
        ("assistApiKeyQwenIntl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "cosyvoice_intl"),
    ],
)
@pytest.mark.parametrize(
    "stale_placeholder",
    ["••••••••••••", "********", "sk-***masked", "__NEKO_SECRET_MASKED__"],
)
async def test_legacy_cosyvoice_migration_replaces_stale_masked_placeholder_in_key_book(
    clean_user_data_dir,
    monkeypatch,
    book_field: str,
    slot_url: str,
    clone_provider: str,
    stale_placeholder: str,
) -> None:
    """A masked placeholder lingering in assistApiKeyQwen[_Intl] must not block migrating a verified legacy CosyVoice slot key, while an explicit empty clear is still respected."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    base_cfg = {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        book_field: stale_placeholder,
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-real-legacy-slot-key",
    }

    # 1. Masked/omitted book submission: stale placeholder must be replaced by real legacy slot key.
    _write_core_config(cm, dict(base_cfg))
    shown = await core_config_router.get_core_config_api()
    assert shown[book_field] == core_config_router.CORE_CONFIG_SECRET_SENTINEL

    migrated = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert migrated["success"] is True, migrated
    saved = cm.load_json_config("core_config.json", {})
    assert saved[book_field] == "sk-real-legacy-slot-key"
    assert saved["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-real-legacy-slot-key"

    # 2. Explicit empty string clear: still honored and must not migrate the legacy slot key.
    _write_core_config(cm, dict(base_cfg))
    cleared = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        book_field: "",
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert cleared["success"] is True, cleared
    saved_cleared = cm.load_json_config("core_config.json", {})
    assert saved_cleared[book_field] == ""
    assert saved_cleared["ttsModelApiKey"] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    "legacy_us_url",
    [
        "https://dashscope-us.aliyuncs.com/api/v1",
        "wss://dashscope-us.aliyuncs.com/api-ws/v1/inference",
    ],
)
@pytest.mark.parametrize(
    "probe_mode",
    ["probe_singapore", "frontend_checked_singapore", "probe_both_fail"],
)
async def test_migrating_legacy_us_intl_cosyvoice_slot_preserves_endpoint_and_voice_scope(
    clean_user_data_dir, monkeypatch, legacy_us_url: str, probe_mode: str,
) -> None:
    """Migrating a legacy US DashScope CosyVoice slot pins cosyvoiceIntlBaseUrl independently of resolvedProviderUrls['assist:qwen_intl'], keeping voice preview, character binding, and scope_id intact across Singapore probes, frontend-checked URLs, and probe failures."""
    from main_routers.config_router import connectivity as connectivity_router
    from main_routers.config_router import core_config as core_config_router
    from utils.voice_management.providers import get_adapter

    async def _noop(*_args, **_kwargs):
        return None

    # Keep the real _auto_resolve_provider_urls_for_save and _characters_losing_voice active;
    # only stub session reload and network probing.
    monkeypatch.setattr(core_config_router, "get_session_manager", lambda: {})
    monkeypatch.setattr(core_config_router, "get_initialize_character_data", lambda: _noop)
    monkeypatch.setattr(core_config_router, "ensure_default_yui_voice_for_free_api", _noop)

    sg_compat_url = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    probed_url_lists: list[list[str]] = []

    async def _fake_probe(urls, *_args, **_kwargs):
        probed_url_lists.append(list(urls))
        if probe_mode == "probe_both_fail":
            return {
                "success": False,
                "error": "simulated network failure",
                "error_code": "CONNECTION_ERROR",
                "resolved_url": None,
            }
        return {
            "success": True,
            "error": None,
            "error_code": None,
            "resolved_url": sg_compat_url if sg_compat_url in urls else urls[0],
        }

    monkeypatch.setattr(connectivity_router, "_test_connectivity_candidates", _fake_probe)

    cm = get_config_manager("N.E.K.O")
    adapter = get_adapter("cosyvoice_intl")

    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "qwen_intl",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": legacy_us_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-us-legacy-slot",
    })
    before_clone = cm.get_cosyvoice_clone_runtime("cosyvoice_intl")
    before_mgmt = adapter.resolve_runtime(cm)
    assert before_clone["api_key"] == "sk-us-legacy-slot"
    assert "dashscope-us.aliyuncs.com" in before_clone["base_url"]
    assert before_mgmt.base_url == "https://dashscope-us.aliyuncs.com/api/v1"

    # Snapshot characters.json and voice_storage.json so later tests on the same
    # pytest worker (e.g. test_voice_rebinding.py) keep the bundled YUI template.
    orig_characters = cm.load_characters()
    orig_voice_storage = cm.load_voice_storage()
    try:
        # Import a US-scoped voice and bind it to a character card.
        imported_ref, _, _ = cm.import_remote_voice(
            before_mgmt.scope_id,
            "cosyvoice_intl",
            "remote-us-voice-001",
            {"prefix": "USVoice", "dashscope_base_url": before_mgmt.base_url, "clone_model": "cosyvoice-v3-plus"},
        )
        cm.save_characters({
            "当前猫娘": "USCat",
            "主人": {"档案": {"昵称": "Master"}},
            "猫娘": {"USCat": {"档案": {"名字": "USCat"}, "_reserved": {"voice_id": imported_ref}}},
        })

        payload = {
            "coreApi": "grok",
            "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
            "assistApi": "qwen_intl",
            "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
            "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
            "enableCustomApi": True,
            "ttsModelProvider": "follow_assist",
            "ttsModelApiKey": "",
        }
        if probe_mode == "frontend_checked_singapore":
            payload["connectivityCheckedProviderUrls"] = {"assist:qwen_intl": sg_compat_url}

        # Preview must report zero affected voices even though voice_rebinding resets resolvedProviderUrls.
        preview = await core_config_router.update_core_config(
            _make_core_config_post_request({**payload, "previewVoiceChanges": True})
        )
        assert preview == {"success": True, "voices_affected": []}

        # Real save with real _auto_resolve_provider_urls_for_save must keep character binding and US scope_id.
        migrated = await core_config_router.update_core_config(_make_core_config_post_request(payload))
        assert migrated["success"] is True, migrated
        probed_qwen_intl = [urls for urls in probed_url_lists if sg_compat_url in urls]
        if probe_mode == "frontend_checked_singapore":
            assert probed_qwen_intl == []
        else:
            assert probed_qwen_intl != []
        saved = cm.load_json_config("core_config.json", {})
        assert saved["assistApiKeyQwenIntl"] == "sk-us-legacy-slot"
        assert saved["cosyvoiceIntlBaseUrl"] == "https://dashscope-us.aliyuncs.com/api/v1"
        if probe_mode == "probe_both_fail":
            assert "assist:qwen_intl" not in saved.get("resolvedProviderUrls", {})
        else:
            assert saved["resolvedProviderUrls"]["assist:qwen_intl"] == sg_compat_url

        after_clone = cm.get_cosyvoice_clone_runtime("cosyvoice_intl")
        after_mgmt = adapter.resolve_runtime(cm)
        assert after_clone["api_key"] == "sk-us-legacy-slot"
        assert after_clone["base_url"] == "https://dashscope-us.aliyuncs.com/api/v1"
        assert after_mgmt.base_url == before_mgmt.base_url == "https://dashscope-us.aliyuncs.com/api/v1"
        assert after_mgmt.scope_id == before_mgmt.scope_id
        assert cm.get_imported_voice(imported_ref) is not None
        chars_after = cm.load_characters()
        assert chars_after["猫娘"]["USCat"]["_reserved"]["voice_id"] == imported_ref
    finally:
        cm.save_characters(orig_characters)
        cm.save_voice_storage(orig_voice_storage)


@pytest.mark.unit
async def test_cosyvoice_intl_base_url_pin_lifecycle_on_promotion_backfill_and_key_change(
    clean_user_data_dir, monkeypatch,
) -> None:
    """Promoting a legacy US slot pins cosyvoiceIntlBaseUrl, retains it across coreApi backfill, and clears it when the intl key is replaced, cleared, or rotated."""
    from utils.voice_management.providers import get_adapter

    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    adapter = get_adapter("cosyvoice_intl")
    sg_compat_url = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"

    # 1. Core switch grok -> qwen_intl promotes legacy US slot and pins cosyvoiceIntlBaseUrl.
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-secret",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": "https://dashscope-us.aliyuncs.com/api/v1",
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-us-legacy-slot",
    })
    before_scope = adapter.resolve_runtime(cm).scope_id
    promoted = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen_intl",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert promoted["success"] is True, promoted
    saved = cm.load_json_config("core_config.json", {})
    assert saved["coreApi"] == "qwen_intl"
    assert saved["coreApiKey"] == "sk-us-legacy-slot"
    assert saved["cosyvoiceIntlBaseUrl"] == "https://dashscope-us.aliyuncs.com/api/v1"
    assert saved["resolvedProviderUrls"]["assist:qwen_intl"] == sg_compat_url
    assert adapter.resolve_runtime(cm).scope_id == before_scope

    # 2. Switching coreApi back to grok backfills sk-us-legacy-slot into assistApiKeyQwenIntl;
    #    cosyvoiceIntlBaseUrl stays pinned to preserve continuity for the same key.
    back_to_grok = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    }))
    assert back_to_grok["success"] is True, back_to_grok
    saved_grok = cm.load_json_config("core_config.json", {})
    assert saved_grok["assistApiKeyQwenIntl"] == "sk-us-legacy-slot"
    assert saved_grok["cosyvoiceIntlBaseUrl"] == "https://dashscope-us.aliyuncs.com/api/v1"
    assert adapter.resolve_runtime(cm).scope_id == before_scope

    # 3. Replacing assistApiKeyQwenIntl with a new key clears cosyvoiceIntlBaseUrl so the new
    #    account falls back cleanly to resolvedProviderUrls['assist:qwen_intl'] (Singapore).
    replaced = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": "sk-new-sg-account",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    }))
    assert replaced["success"] is True, replaced
    saved_replaced = cm.load_json_config("core_config.json", {})
    assert "cosyvoiceIntlBaseUrl" not in saved_replaced
    assert cm.get_cosyvoice_clone_runtime("cosyvoice_intl")["base_url"] == sg_compat_url

    # 4. Rotating coreApiKey while on coreApi='qwen_intl' (with empty Key Book) also clears the pin.
    _write_core_config(cm, {
        "coreApi": "qwen_intl",
        "coreApiKey": "sk-us-legacy-slot",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwenIntl": "",
        "cosyvoiceIntlBaseUrl": "https://dashscope-us.aliyuncs.com/api/v1",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    })
    rotated = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen_intl",
        "coreApiKey": "sk-new-sg-core-key",
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    }))
    assert rotated["success"] is True, rotated
    saved_rotated = cm.load_json_config("core_config.json", {})
    assert "cosyvoiceIntlBaseUrl" not in saved_rotated
    assert cm.get_cosyvoice_clone_runtime("cosyvoice_intl")["base_url"] == sg_compat_url

    # 5. Clearing a redundant assistApiKeyQwenIntl copy when coreApi='qwen_intl' still holds
    #    the same key A must keep cosyvoiceIntlBaseUrl pinned (effective clone key unchanged).
    _write_core_config(cm, {
        "coreApi": "qwen_intl",
        "coreApiKey": "sk-us-key-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwenIntl": "sk-us-key-A",
        "cosyvoiceIntlBaseUrl": "https://dashscope-us.aliyuncs.com/api/v1",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    })
    before_redundant_scope = adapter.resolve_runtime(cm).scope_id
    cleared_redundant = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "qwen_intl",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": "",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    }))
    assert cleared_redundant["success"] is True, cleared_redundant
    saved_redundant = cm.load_json_config("core_config.json", {})
    assert saved_redundant["assistApiKeyQwenIntl"] == ""
    assert saved_redundant["cosyvoiceIntlBaseUrl"] == "https://dashscope-us.aliyuncs.com/api/v1"
    assert adapter.resolve_runtime(cm).scope_id == before_redundant_scope

    # 6. Switching away from coreApi='qwen_intl'('A') when Key Book previously held a
    #    distinct US-pinned key 'B' backfills 'A' into assistApiKeyQwenIntl (effective
    #    clone key changes B -> A), so B's US pin must be cleared instead of attached to A.
    _write_core_config(cm, {
        "coreApi": "qwen_intl",
        "coreApiKey": "sk-sg-core-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwenIntl": "sk-us-book-B",
        "assistApiKeyGrok": "sk-grok-secret",
        "cosyvoiceIntlBaseUrl": "https://dashscope-us.aliyuncs.com/api/v1",
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    })
    switched_backfill = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": "grok",
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        "assistApiKeyQwenIntl": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApiKeyGrok": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "resolvedProviderUrls": {"assist:qwen_intl": sg_compat_url},
        "enableCustomApi": False,
    }))
    assert switched_backfill["success"] is True, switched_backfill
    saved_backfill = cm.load_json_config("core_config.json", {})
    assert saved_backfill["assistApiKeyQwenIntl"] == "sk-sg-core-A"
    assert "cosyvoiceIntlBaseUrl" not in saved_backfill
    assert cm.get_cosyvoice_clone_runtime("cosyvoice_intl")["base_url"] == sg_compat_url


@pytest.mark.unit
@pytest.mark.parametrize(
    ("provider_key", "book_field", "upper_key_field", "slot_url", "clone_provider"),
    [
        ("qwen", "assistApiKeyQwen", "ASSIST_API_KEY_QWEN", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice"),
        ("qwen_intl", "assistApiKeyQwenIntl", "ASSIST_API_KEY_QWEN_INTL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "cosyvoice_intl"),
    ],
)
async def test_masked_placeholder_in_qwen_book_falls_back_to_same_provider_core_key_and_clears_on_save(
    clean_user_data_dir,
    monkeypatch,
    provider_key: str,
    book_field: str,
    upper_key_field: str,
    slot_url: str,
    clone_provider: str,
) -> None:
    """A stale masked placeholder in assistApiKeyQwen[_Intl] must not block fallback to same-provider coreApiKey, and leaving a legacy CosyVoice slot clears that placeholder cleanly."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": provider_key,
        "coreApiKey": "sk-same-vendor-core-A",
        "assistApi": "deepseek",
        "assistApiKeyDeepseek": "sk-deepseek-secret",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        book_field: "••••••••••••",
        "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice",
        "ttsModelUrl": slot_url,
        "ttsModelId": "cosyvoice-v3-plus",
        "ttsModelApiKey": "sk-legacy-slot-B",
    })

    # Before save: get_core_config() and clone runtime ignore the stale placeholder and use coreApiKey.
    assert cm.get_core_config()[upper_key_field] == "sk-same-vendor-core-A"
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-same-vendor-core-A"

    # Leaving legacy cosyvoice skips slot migration (now_core_with_key=True) AND clears the stale mask.
    res = await core_config_router.update_core_config(_make_core_config_post_request({
        "coreApi": provider_key,
        "coreApiKey": core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "assistApi": "deepseek",
        book_field: core_config_router.CORE_CONFIG_SECRET_SENTINEL,
        "enableCustomApi": True,
        "ttsModelProvider": "follow_assist",
        "ttsModelApiKey": "",
    }))
    assert res["success"] is True, res
    saved = cm.load_json_config("core_config.json", {})
    assert saved[book_field] == ""
    assert saved["coreApiKey"] == "sk-same-vendor-core-A"
    assert saved["ttsModelApiKey"] == ""
    assert cm.get_core_config()[upper_key_field] == "sk-same-vendor-core-A"
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-same-vendor-core-A"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("provider_key", "book_field", "upper_key_field", "image_provider"),
    [
        ("qwen", "assistApiKeyQwen", "ASSIST_API_KEY_QWEN", "qwen"),
        ("qwen_intl", "assistApiKeyQwenIntl", "ASSIST_API_KEY_QWEN_INTL", "qwen_intl"),
    ],
)
@pytest.mark.parametrize("stale_mask", ["••••••••••••", "********", "sk-***masked", "__NEKO_SECRET_MASKED__"])
async def test_stale_masked_placeholder_in_qwen_book_never_triggers_cross_provider_fallback(
    clean_user_data_dir,
    monkeypatch,
    provider_key: str,
    book_field: str,
    upper_key_field: str,
    image_provider: str,
    stale_mask: str,
) -> None:
    """When coreApi='grok' and assistApi='qwen'/'qwen_intl', a stale masked placeholder in assistApiKeyQwen[_Intl] must resolve to '' (never Grok's coreApiKey) in get_core_config(), image generation, and GET /api/config/core_api."""
    cm = get_config_manager("N.E.K.O")
    core_config_router = _neutralize_core_config_save_side_effects(monkeypatch)
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-grok-foreign-secret",
        "assistApi": provider_key,
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        book_field: stale_mask,
        "enableCustomApi": True,
        "imageModelProvider": image_provider,
    })

    resolved = cm.get_core_config()
    assert resolved[upper_key_field] == ""
    assert cm.get_model_api_config("image")["api_key"] == ""

    shown = await core_config_router.get_core_config_api()
    assert shown[book_field] == ""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("clone_provider", "upper_key_field", "raw_key_field"),
    [
        ("cosyvoice", "ASSIST_API_KEY_QWEN", "assistApiKeyQwen"),
        ("cosyvoice_intl", "ASSIST_API_KEY_QWEN_INTL", "assistApiKeyQwenIntl"),
    ],
)
@pytest.mark.parametrize("mocked_key", ["sk-monkeypatched-dedicated", ""])
def test_cosyvoice_clone_runtime_does_not_override_get_core_config_with_unrelated_disk_key(
    clean_user_data_dir,
    monkeypatch,
    clone_provider: str,
    upper_key_field: str,
    raw_key_field: str,
    mocked_key: str,
) -> None:
    """When get_core_config() returns a non-foreign dedicated key (or empty string), an unrelated assistApiKeyQwen[_Intl] left on disk must not override it."""
    cm = get_config_manager("N.E.K.O")
    _write_core_config(cm, {
        "coreApi": "grok",
        "coreApiKey": "sk-disk-grok-key",
        "assistApi": "deepseek",
        "assistApiKeyQwen": "",
        "assistApiKeyQwenIntl": "",
        raw_key_field: "sk-unrelated-disk-key",
        "enableCustomApi": False,
    })
    monkeypatch.setattr(cm, "get_core_config", lambda: {
        "CORE_API_TYPE": "openai",
        "AUDIO_API_KEY": "sk-main-audio",
        "ASSIST_API_KEY_QWEN": "",
        "ASSIST_API_KEY_QWEN_INTL": "",
        upper_key_field: mocked_key,
        "ENABLE_CUSTOM_API": False,
    })

    runtime = cm.get_cosyvoice_clone_runtime(clone_provider)
    assert runtime["api_key"] == mocked_key
