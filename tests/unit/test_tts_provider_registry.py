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

"""TTS provider registry visibility and UI metadata contract tests."""

from __future__ import annotations

import importlib

import pytest

from main_routers.config_router import core_config as core_config_router
from utils.tts import provider_registry

# Trigger worker-side TTSProvider registrations before querying ui_metadata().
importlib.import_module("main_logic.tts_client")

CLONE_ONLY_HOSTED_PROVIDERS = (
    "minimax",
    "elevenlabs",
    "cosyvoice",
    "doubao_tts",
    "glm_tts",
)

DROPDOWN_CONFIGURED_PROVIDERS = (
    "gptsovits",
    "vllm_omni",
    "qwen_token_plan",
    "deepseek",
    "mimo",
)


@pytest.mark.unit
@pytest.mark.parametrize("provider_key", CLONE_ONLY_HOSTED_PROVIDERS)
def test_clone_only_voice_meta_providers_hide_from_tts_config_dropdown(provider_key: str) -> None:
    """Hosted clone/design providers dispatched by voice_meta must not appear in ttsModelProvider."""
    meta_by_key = {entry["key"]: entry for entry in provider_registry.ui_metadata()}

    assert provider_key in meta_by_key
    entry = meta_by_key[provider_key]
    assert entry["tts_config_visible"] is False
    assert "clone" in entry["capabilities"]

    provider = provider_registry.get(provider_key)
    assert provider is not None
    assert provider.tts_config_visible is False


@pytest.mark.unit
@pytest.mark.parametrize("provider_key", DROPDOWN_CONFIGURED_PROVIDERS)
def test_dropdown_configured_tts_providers_remain_visible_in_tts_config(provider_key: str) -> None:
    """Providers selected via the TTS model dropdown must keep tts_config_visible=True."""
    meta_by_key = {entry["key"]: entry for entry in provider_registry.ui_metadata()}

    assert provider_key in meta_by_key
    assert meta_by_key[provider_key]["tts_config_visible"] is True

    provider = provider_registry.get(provider_key)
    assert provider is not None
    assert provider.tts_config_visible is True


@pytest.mark.unit
def test_minimax_elevenlabs_cosyvoice_keep_tts_dropdown_only_false_and_aliases() -> None:
    """MiniMax remains an LLM provider and aliases resolve to its hidden TTS entry."""
    meta_by_key = {entry["key"]: entry for entry in provider_registry.ui_metadata()}

    for key in ("minimax", "elevenlabs", "cosyvoice"):
        assert meta_by_key[key]["tts_dropdown_only"] is False
        assert meta_by_key[key]["tts_config_visible"] is False
        assert "design" in meta_by_key[key]["capabilities"]

    assert "minimax_intl" in meta_by_key["minimax"]["aliases"]
    alias_provider = provider_registry.get("minimax_intl")
    assert alias_provider is not None
    assert alias_provider.key == "minimax"
    assert alias_provider.tts_config_visible is False
    assert alias_provider.tts_dropdown_only is False


@pytest.mark.unit
def test_all_hosted_non_preset_providers_are_hidden_from_tts_config() -> None:
    """Every hosted provider without preset capability must hide from ttsModelProvider."""
    meta_by_key = {entry["key"]: entry for entry in provider_registry.ui_metadata()}

    for provider in provider_registry.all_providers():
        if provider.kind == "hosted" and "preset" not in provider.capabilities:
            assert provider.tts_config_visible is False, provider.key
            assert meta_by_key[provider.key]["tts_config_visible"] is False, provider.key

    # Generic "custom" is injected separately into every model dropdown.
    assert meta_by_key["custom"]["tts_config_visible"] is False


@pytest.mark.unit
async def test_api_providers_endpoint_exposes_tts_config_visibility() -> None:
    """The /api_providers payload must carry provider_registry visibility flags verbatim."""
    result = await core_config_router.get_api_providers_config()

    assert result["success"] is True
    assert result["tts_providers"] == provider_registry.ui_metadata()

    meta_by_key = {entry["key"]: entry for entry in result["tts_providers"]}
    for key in CLONE_ONLY_HOSTED_PROVIDERS:
        assert meta_by_key[key]["tts_config_visible"] is False
    for key in DROPDOWN_CONFIGURED_PROVIDERS:
        assert meta_by_key[key]["tts_config_visible"] is True
