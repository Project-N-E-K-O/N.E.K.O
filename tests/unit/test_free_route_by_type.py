# -*- coding: utf-8 -*-
"""The free service is recognised by its type; its route is read in one place.

Before: each site looked for ``lanlan.tech`` / ``lanlan.app`` in a URL. Now the
caller says whether the slot is the free service (core API type ``free``, the
``free`` request dialect, a worker started for the free provider) and
``utils.free_route`` reads which route the region rewrite produced.

The before/after tests run every address the product produces for the free
service (its profile URLs through the real region rewrite: mainland, overseas,
livestream) and for the other built-in providers through both the old rule
(kept in ``legacy_endpoint_dialect``) and the new one, and require the same
answer. Only synthetic data, no network.
"""

from __future__ import annotations

import pytest

import utils.config_manager as config_manager_pkg
from config.api_profiles import DEFAULT_ASSIST_API_PROFILES, DEFAULT_CORE_API_PROFILES
from utils.config_manager import core_config as core_config_mod
from utils.config_manager.legacy_endpoint_dialect import (
    legacy_free_domain_route,
    legacy_free_mainland_voice_route,
    legacy_free_tier_host,
    legacy_free_tier_logprob_endpoint,
    legacy_is_lanlan_app_url,
)
from utils.decision_client import routing
from utils.free_route import (
    FREE_ROUTE_MAINLAND,
    FREE_ROUTE_OVERSEAS,
    free_route_region,
    is_free_mainland_route,
    is_free_overseas_route,
)
from utils.tts.native_voice_registry import is_free_lanlan_app_route, is_free_lanlan_tech_route

pytestmark = pytest.mark.unit

_FREE_TTS_URL = "wss://www.lanlan.tech/tts"  # what the StepFun-protocol TTS paths rewrite
_STEP_TTS_URL = "wss://api.stepfun.com/v1/realtime/audio?model=step-tts-2"
_FREE_PROFILE_URLS = (
    DEFAULT_CORE_API_PROFILES["free"]["CORE_URL"],
    DEFAULT_ASSIST_API_PROFILES["free"]["OPENROUTER_URL"],
    _FREE_TTS_URL,
)
# Region scenarios of the rewrite: (overseas verdict, livestream server_prefix or None).
_SCENARIOS = {
    "mainland": (False, None),
    "overseas": (True, None),
    "livestream": (False, "http://127.0.0.1:8080/tok"),
    "livestream_overseas": (True, "https://relay.example/tok"),
    "livestream_bad_prefix_overseas": (True, "localhost:8080/tok"),
}


class _Rewriter(core_config_mod.CoreConfigMixin):
    """Bare carrier of the real region rewrite."""


def _rewrite(url: str, scenario: str, monkeypatch) -> str:
    overseas, prefix = _SCENARIOS[scenario]
    monkeypatch.setattr(config_manager_pkg, "is_livestream_active", lambda: prefix is not None)
    monkeypatch.setattr(config_manager_pkg, "get_livestream_config", lambda: {"server_prefix": prefix or ""})
    return _Rewriter()._adjust_free_api_url(url, True, non_mainland=overseas)


def _other_provider_urls() -> list[tuple[str, str]]:
    """(type, URL) of every other built-in provider (core and assist profiles)."""
    pairs = []
    for key, profile in DEFAULT_CORE_API_PROFILES.items():
        if key != "free":
            pairs.append((key, str(profile.get("CORE_URL") or "")))
    for key, profile in DEFAULT_ASSIST_API_PROFILES.items():
        if key != "free":
            pairs.append((key, str(profile.get("OPENROUTER_URL") or "")))
    return pairs + [("step", _STEP_TTS_URL)]


@pytest.fixture(params=sorted(_SCENARIOS))
def produced_free_urls(request, monkeypatch) -> list[str]:
    return [_rewrite(url, request.param, monkeypatch) for url in _FREE_PROFILE_URLS]


# --- the route reader --------------------------------------------------------


def test_the_rewrite_produces_exactly_the_two_routes(monkeypatch):
    for url in _FREE_PROFILE_URLS:
        assert free_route_region(True, _rewrite(url, "mainland", monkeypatch)) == FREE_ROUTE_MAINLAND
        assert free_route_region(True, _rewrite(url, "overseas", monkeypatch)) == FREE_ROUTE_OVERSEAS
        # Livestream replaces the free address with its own prefix: neither route.
        assert free_route_region(True, _rewrite(url, "livestream", monkeypatch)) == ""


@pytest.mark.parametrize("url", [*_FREE_PROFILE_URLS, "https://www.lanlan.app/text/v1", "www.lanlan.app"])
def test_not_free_by_type_is_never_a_free_route(url):
    # The type decides; a free-looking address under another type is not the free service.
    assert free_route_region(False, url) == ""
    assert not is_free_mainland_route(False, url)
    assert not is_free_overseas_route(False, url)


@pytest.mark.parametrize("url", ["https://custom.example/v1/lanlan.tech", "https://lanlan.tech.evil.example/v1",
                                 "", None, "http://[::1", "not a url"])
def test_an_address_merely_mentioning_the_service_is_no_route(url):
    assert free_route_region(True, url) == ""


# --- before / after: every site on every produced address ---------------------


@pytest.mark.parametrize("core_type", ["free", "FREE", "qwen", "step", "gemini", "", None])
def test_native_voice_registry_routes_match_the_old_host_rule(core_type, produced_free_urls):
    urls = produced_free_urls + [u for _, u in _other_provider_urls()] + [
        "www.lanlan.app", "lanlan.tech", "https://x.lanlan.app/core", "https://custom.example/v1/lanlan.tech",
    ]
    for url in urls:
        assert is_free_lanlan_app_route(core_type, url) is legacy_free_domain_route(core_type, url, "lanlan.app")
        assert is_free_lanlan_tech_route(core_type, url) is legacy_free_domain_route(core_type, url, "lanlan.tech")


def test_free_preset_voice_sites_match_the_old_substring_rule(produced_free_urls):
    """/voices, self-settings voice catalog, realtime free preset delivery (CORE_URL / realtime base_url)."""
    cases = [("free", url) for url in produced_free_urls] + _other_provider_urls()
    for core_type, url in cases:
        old = legacy_free_mainland_voice_route(core_type, url)
        assert is_free_mainland_route(core_type == "free", url) is old, (core_type, url)
        assert is_free_lanlan_tech_route(core_type, url) is old, (core_type, url)


@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
@pytest.mark.parametrize("is_free", [True, False])
def test_step_protocol_tts_language_field_matches_the_old_rule(is_free, scenario, monkeypatch):
    """StepFun-protocol TTS worker and voice preview: the URL each builds, then lanlan.app or not."""
    tts_url = _rewrite(_FREE_TTS_URL, scenario, monkeypatch) if is_free else _STEP_TTS_URL
    assert is_free_overseas_route(is_free, tts_url) is legacy_is_lanlan_app_url(tts_url)


# --- decision routing ---------------------------------------------------------


def _slot(url: str, dialect: str, protocol: str) -> dict:
    return {"model": "m", "base_url": url, "decision_url": url, "decision_protocol": protocol,
            "api_key": "k", "provider_type": "openai_compatible", "api_protocol": dialect}


@pytest.mark.parametrize("enabled", [False, True])
def test_decision_routing_free_tier_matches_the_old_host_tables(enabled, produced_free_urls, monkeypatch):
    monkeypatch.setattr(routing, "FREE_TIER_NEW_PROMPTS_ENABLED", enabled)
    cases = [("free", url) for url in produced_free_urls] + [
        (key, url) for key, url in _other_provider_urls() if url.startswith("http")
    ]
    for dialect, url in cases:
        if dialect in routing.NATIVE_DECISION_SITES_BY_DIALECT:
            continue  # per-site native decision vendors, unrelated to the free tier
        native = _slot(url, dialect, "systemone")
        old_native = enabled or not legacy_free_tier_host(url)
        assert routing.native_decision_usable(native, routing.SITE_MASTER_EMOTION) is old_native, (dialect, url)

        chat = _slot(url, dialect, "chat_fallback")
        if dialect in routing.LOGPROB_CHAT_DIALECTS:
            continue  # vendors with logprobs, unrelated to the free tier
        old_logprobs = legacy_free_tier_logprob_endpoint(url) and enabled
        assert routing.chat_logprobs_usable(chat) is bool(old_logprobs), (dialect, url)


def test_a_custom_slot_on_a_free_address_is_not_the_free_tier(monkeypatch):
    # No free dialect: hand-entering the free service's address is not choosing it.
    monkeypatch.setattr(routing, "FREE_TIER_NEW_PROMPTS_ENABLED", False)
    for url in ("https://www.lanlan.tech/text/v1", "https://www.lanlan.app/text/v1"):
        assert routing.native_decision_usable(_slot(url, "", "systemone"), routing.SITE_MASTER_EMOTION)


# --- the sites that offer the free preset voices --------------------------------


class _VoiceListConfigManager:
    def __init__(self, core_type: str, core_url: str):
        self._core = {"CORE_API_TYPE": core_type, "CORE_URL": core_url}

    async def aensure_region_resolved(self):
        return True

    def get_voices_for_current_api(self, for_listing=False):
        return {}

    async def aget_core_config(self):
        return dict(self._core)

    def get_core_config(self):
        return dict(self._core)

    async def aload_characters(self):
        return {"猫娘": {}}

    def voice_id_exists_in_any_storage(self, voice_id):
        return False


def _patch_voice_sources(monkeypatch):
    from utils.tts import native_voice_registry, provider_registry

    monkeypatch.setattr(provider_registry, "selected_provider_key", lambda *_a, **_k: None)
    monkeypatch.setattr(native_voice_registry, "get_active_realtime_native_provider_for_ui", lambda *_a: None)
    monkeypatch.setattr("utils.api_config_loader.get_free_voices", lambda: {"Free A": "voice-free-a"})


def _voice_list_cases(produced_free_urls):
    return [("free", url) for url in produced_free_urls] + [
        (key, url) for key, url in _other_provider_urls() if key in DEFAULT_CORE_API_PROFILES
    ]


@pytest.mark.asyncio
async def test_voices_endpoint_offers_free_presets_as_before(produced_free_urls, monkeypatch):
    from main_routers.characters_router import voice_preview

    _patch_voice_sources(monkeypatch)
    monkeypatch.setattr(voice_preview, "get_active_realtime_native_provider_for_ui", lambda *_a: None)
    for core_type, url in _voice_list_cases(produced_free_urls):
        monkeypatch.setattr(voice_preview, "get_config_manager", lambda: _VoiceListConfigManager(core_type, url))
        result = await voice_preview.get_voices()
        assert ("free_voices" in result) is legacy_free_mainland_voice_route(core_type, url), (core_type, url)


@pytest.mark.asyncio
async def test_self_settings_voice_catalog_offers_free_presets_as_before(produced_free_urls, monkeypatch):
    from main_logic.self_settings import service

    _patch_voice_sources(monkeypatch)
    for core_type, url in _voice_list_cases(produced_free_urls):
        catalog = await service._collect_available_voices(_VoiceListConfigManager(core_type, url))
        assert ("voice-free-a" in catalog) is legacy_free_mainland_voice_route(core_type, url), (core_type, url)
