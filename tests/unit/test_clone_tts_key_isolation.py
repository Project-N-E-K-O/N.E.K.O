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
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-grok-fallback-A"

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
async def test_leaving_legacy_cosyvoice_migrates_slot_key_when_assist_fallback_removed_but_skips_if_retained(
    clean_user_data_dir,
    monkeypatch,
    provider_key: str,
    book_field: str,
    slot_url: str,
    clone_provider: str,
) -> None:
    """Leaving legacy cosyvoice preserves the DashScope slot key if assistApi switches away from qwen[_intl], while keeping active fallback unshadowed if assistApi stays."""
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

    # 1. Switching assistApi away (qwen[_intl] -> deepseek) removes the old fallback:
    #    preserve the verified DashScope slot key B in assistApiKeyQwen[_Intl].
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

    # 2. Keeping assistApi on qwen[_intl] keeps the existing fallback active post-save:
    #    skip migration so slot B does not silently shadow fallback A.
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
    assert saved_retained.get(book_field, "") == ""
    assert saved_retained["ttsModelApiKey"] == ""
    assert cm.get_cosyvoice_clone_runtime(clone_provider)["api_key"] == "sk-grok-fallback-A"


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
