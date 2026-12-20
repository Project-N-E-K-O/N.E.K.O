"""Saving settings clears only the voices whose speaker that save takes away.

Before this, every successful save of the AI service page cleared the voice of every
character, whatever had been changed.
"""
from __future__ import annotations

import asyncio
import threading
from copy import deepcopy
from types import SimpleNamespace

import pytest

from main_logic import tts_client  # Importing it also registers the TTS providers.
from main_routers.config_router import core_config as core_config_router
from utils.api_config_loader import get_free_voices
from utils.character_memory import character_config_mutation_lock
from utils.config_manager import ConfigManager, get_config_manager, get_reserved, set_reserved
from utils.config_manager import voice_rebinding
from utils.config_manager.voice_rebinding import _NOBODY, _Speakers, characters_losing_voice
from utils.voice_config import read_legacy_voice_id

pytestmark = pytest.mark.unit

QWEN_KEY = "sk-qwen-00000001"
FREE_VOICE = next(iter(get_free_voices().values()))
CONFIG = {
    "coreApi": "qwen",
    "assistApi": "qwen",
    "coreApiKey": QWEN_KEY,
    "assistApiKeyQwen": QWEN_KEY,
    "assistApiKeyMinimax": "mm-key-00000001",
    "assistApiKeyElevenlabs": "el-key-00000001",
    "assistApiKeyDoubaoTts": "db-key-00000001",
    "assistApiKeyOpenai": "sk-openai-00000001",
}
CLONES = {
    QWEN_KEY: {"cosyvoice-mine": {"provider": "cosyvoice"}},
    "__MINIMAX__00000001": {"minimax-mine": {"provider": "minimax"}},
    "__ELEVENLABS__00000001": {"eleven:mine": {"provider": "elevenlabs"}},
    "__DOUBAO_TTS__00000001": {"S_mine": {"provider": "doubao_tts"}},
}
CLONE_VOICES = {
    "Cosy": "cosyvoice-mine", "Mini": "minimax-mine", "Eleven": "eleven:mine", "Doubao": "S_mine",
}
VLLM = {
    "enableCustomApi": True, "ttsModelProvider": "vllm_omni",
    "ttsModelUrl": "http://127.0.0.1:8091/v1", "ttsModelId": "speech",
}
GSV = {
    "enableCustomApi": True, "ttsModelProvider": "gptsovits", "ttsProvider": "gptsovits",
    "ttsModelUrl": "http://127.0.0.1:9881",
}


@pytest.fixture
def manager(clean_user_data_dir):
    cm = get_config_manager("N.E.K.O")
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    cm.save_voice_storage(CLONES)
    return cm


def _set_voices(cm, voices):
    """Give the profile exactly these characters, each a copy of the bundled YUI card."""
    characters = cm.load_characters()
    template = next(iter(characters["猫娘"].values()))
    characters["猫娘"] = {name: deepcopy(template) for name in voices}
    for name, voice in voices.items():
        set_reserved(characters["猫娘"][name], "voice_id", voice)
    characters["当前猫娘"] = next(iter(voices))
    cm.save_characters(characters)


def _voices(cm):
    return {
        name: read_legacy_voice_id(
            get_reserved(entry, "voice_id", default="", legacy_keys=("voice_id",))
        )
        for name, entry in cm.load_characters()["猫娘"].items()
    }


@pytest.mark.parametrize("change", [
    {},
    {"disableTts": True},
    {"assistApi": "deepseek", "assistApiKeyDeepseek": "sk-deepseek"},
    {"assistApiKeyOpenai": "sk-openai-changed"},
    {"conversationModelProvider": "custom", "conversationModelId": "m", "conversationModelUrl": "http://127.0.0.1:1/v1"},
    {"enableCustomApi": True},
], ids=["nothing", "mute", "assist-provider", "other-key", "text-model", "custom-switch"])
def test_a_save_that_leaves_the_speakers_alone_keeps_every_voice(manager, change):
    _set_voices(manager, {**CLONE_VOICES, "Unused": FREE_VOICE})

    assert characters_losing_voice(manager, CONFIG, {**CONFIG, **change}) == {}


@pytest.mark.parametrize("field,owner", [
    ("assistApiKeyMinimax", "Mini"),
    ("assistApiKeyElevenlabs", "Eleven"),
    ("assistApiKeyDoubaoTts", "Doubao"),
])
@pytest.mark.parametrize("value", ["another-account", ""], ids=["replaced", "removed"])
def test_a_changed_key_takes_only_the_voices_of_that_account(manager, field, owner, value):
    _set_voices(manager, CLONE_VOICES)

    lost = characters_losing_voice(manager, CONFIG, {**CONFIG, field: value})

    assert lost == {owner: CLONE_VOICES[owner]}


def test_a_changed_core_key_takes_its_clones_but_not_the_providers_own_voices(manager):
    _set_voices(manager, {**CLONE_VOICES, "Preset": "Puck"})
    gemini = {**CONFIG, "coreApi": "gemini", "coreApiKey": "gm-key"}
    changed = {**CONFIG, "coreApiKey": "sk-qwen-00000002", "assistApiKeyQwen": "sk-qwen-00000002"}

    assert characters_losing_voice(manager, CONFIG, changed) == {"Cosy": "cosyvoice-mine"}
    assert characters_losing_voice(manager, gemini, {**gemini, "coreApiKey": "gm-other"}) == {}


def test_changing_the_core_provider_keeps_clones_whose_key_is_still_saved(manager):
    _set_voices(manager, {**CLONE_VOICES, "Preset": "Puck"})
    gemini = {**CONFIG, "coreApi": "gemini", "coreApiKey": "gm-key"}

    assert characters_losing_voice(manager, gemini, CONFIG) == {"Preset": "Puck"}


@pytest.mark.parametrize("before", [
    {"assistApiKeyMinimax": "another-account", "assistApiKeyElevenlabs": ""}, GSV, VLLM,
], ids=["account", "gptsovits", "vllm"])
def test_a_voice_that_starts_working_again_is_not_reported_as_lost(manager, before):
    """Bringing the account back, or dropping an engine that never knew these voices."""
    free = {"coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}
    _set_voices(manager, {**CLONE_VOICES, "Free": FREE_VOICE})

    assert characters_losing_voice(manager, {**CONFIG, **before}, CONFIG) == {}
    assert characters_losing_voice(manager, {**CONFIG, **free, **before}, {**CONFIG, **free}) == {}


def test_a_free_voice_survives_leaving_the_free_service_and_coming_back(manager):
    """Off the free service sessions set it aside and use the default voice, so nobody falls silent."""
    _set_voices(manager, {**CLONE_VOICES, "Free": FREE_VOICE})
    free = {**CONFIG, "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}

    assert characters_losing_voice(manager, free, CONFIG) == {}
    assert characters_losing_voice(manager, CONFIG, free) == {}


def test_a_speech_engine_picked_on_the_free_service_takes_the_free_voices(manager):
    _set_voices(manager, {"Current": "", "Free": FREE_VOICE})
    free = {**CONFIG, "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}

    assert characters_losing_voice(manager, free, {**free, **GSV}) == {"Free": FREE_VOICE}


def test_the_default_yui_card_is_not_warned_about_a_voice_it_gets_back_by_itself(manager):
    _set_voices(manager, {"YUI": FREE_VOICE, "Other": FREE_VOICE})
    free = {**CONFIG, "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}

    assert characters_losing_voice(manager, free, {**free, **GSV}) == {"Other": FREE_VOICE}


@pytest.fixture
def imported_voice(manager, monkeypatch):
    """A character speaking a voice imported from the MiniMax account in ``CONFIG``."""
    from utils.voice_management import providers

    def adapter(_provider):
        return SimpleNamespace(resolve_runtime=lambda cm, voice_data=None: SimpleNamespace(
            scope_id="scope-" + cm.get_core_config()["ASSIST_API_KEY_MINIMAX"], api_key="key",
        ))

    monkeypatch.setattr(providers, "get_adapter", adapter)
    manager.save_json_config("core_config.json", CONFIG)
    ref, _, _ = manager.import_remote_voice(
        "scope-mm-key-00000001", "minimax", "remote-id", {"prefix": "Voice"},
    )
    _set_voices(manager, {"Imported": ref})
    return ref


def test_an_imported_voice_is_lost_with_its_account_but_not_reported_twice(manager, imported_voice):
    ref = imported_voice
    moved = {**CONFIG, "assistApiKeyMinimax": "another-account"}

    assert characters_losing_voice(manager, CONFIG, {**CONFIG, "disableTts": True}) == {}
    assert characters_losing_voice(manager, CONFIG, moved) == {"Imported": ref}
    assert characters_losing_voice(manager, moved, {**moved, "disableTts": True}) == {}


def test_switching_to_gptsovits_takes_every_voice_it_would_speak_instead(manager):
    """It is handed the saved voice as is, and does not know these names."""
    _set_voices(manager, CLONE_VOICES)

    assert characters_losing_voice(manager, CONFIG, {**CONFIG, **GSV}) == CLONE_VOICES


def test_vllm_speaks_the_voice_in_the_settings_so_saved_ones_are_only_set_aside(manager, monkeypatch):
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: manager)
    voices = {**CLONE_VOICES, "Same": "anna"}
    _set_voices(manager, voices)
    vllm = {**CONFIG, **VLLM, "ttsVoiceId": "anna"}
    manager.save_json_config("core_config.json", vllm)
    for voice in voices.values():
        worker, _, provider = tts_client.get_tts_worker("qwen", True, voice)
        assert (provider, worker.keywords["voice"]) == ("vllm_omni", "anna")

    assert characters_losing_voice(manager, CONFIG, vllm) == {}
    for change in ({"ttsVoiceId": "bob"}, {"ttsModelUrl": "http://192.0.2.1:9000/v1"}, {"ttsModelId": "other"}):
        assert characters_losing_voice(manager, vllm, {**vllm, **change}) == {}
    assert characters_losing_voice(manager, vllm, CONFIG) == {"Same": "anna"}
    # GPT-SoVITS would be handed the saved names: whoever could be heard so far must be warned.
    assert characters_losing_voice(manager, vllm, {**CONFIG, **GSV}) == voices


def test_sharing_its_name_with_the_voice_in_the_settings_costs_a_voice_nothing(manager):
    _set_voices(manager, {"Native": "Puck"})
    gemini = {**CONFIG, "coreApi": "gemini", "coreApiKey": "gm-key"}
    vllm = {**gemini, **VLLM, "ttsVoiceId": "Puck"}

    assert characters_losing_voice(manager, gemini, vllm) == {}
    assert characters_losing_voice(manager, vllm, gemini) == {}
    assert characters_losing_voice(manager, vllm, CONFIG) == {"Native": "Puck"}


def test_a_gptsovits_voice_lives_on_its_server(manager):
    voice = "gsv:anna"
    _set_voices(manager, {"Local": voice})
    before = {**CONFIG, **GSV}

    assert characters_losing_voice(manager, before, {**before, "ttsModelUrl": before["ttsModelUrl"] + "/"}) == {}
    assert characters_losing_voice(manager, before, {**before, "assistApiKeyMinimax": "another"}) == {}
    moved = {**before, "ttsModelUrl": "http://192.0.2.1:9000/v1"}
    assert characters_losing_voice(manager, before, moved) == {"Local": voice}
    assert characters_losing_voice(manager, before, CONFIG) == {"Local": voice}


def test_keys_that_only_share_their_ending_are_different_accounts(manager):
    """Voices are filed under the last eight characters of the key, so both keys list them."""
    _set_voices(manager, CLONE_VOICES)
    changed = {**CONFIG, "assistApiKeyMinimax": "someone-else-00000001"}

    assert characters_losing_voice(manager, CONFIG, changed) == {"Mini": "minimax-mine"}


def test_a_cosyvoice_clone_belongs_to_the_key_it_is_spoken_with(manager, monkeypatch):
    """That is the Alibaba key whenever there is one, even if the speech slot has a key of its own."""
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: manager)
    _set_voices(manager, {"Cosy": "cosyvoice-mine"})
    before = {
        **CONFIG, "coreApi": "gemini", "coreApiKey": "gm-key", "enableCustomApi": True,
        "ttsModelProvider": "cosyvoice", "ttsModelApiKey": "sk-slot-00000001",
        "ttsModelUrl": "https://dashscope.aliyuncs.com/api/v1", "ttsModelId": "cosyvoice-v3-plus",
    }
    manager.save_json_config("core_config.json", before)
    _, spoken_with, provider = tts_client.get_tts_worker("gemini", True, "cosyvoice-mine")
    assert (provider, spoken_with) == ("cosyvoice", QWEN_KEY)
    assert manager.get_tts_api_key("cosyvoice") == "sk-slot-00000001"

    assert characters_losing_voice(manager, before, {**before, "ttsModelApiKey": "sk-slot-00000002"}) == {}
    # Filed under the slot's key it stays listed, but a different account would speak it.
    manager.save_voice_storage({"sk-slot-00000001": {"cosyvoice-mine": {"provider": "cosyvoice"}}})
    assert characters_losing_voice(
        manager, before, {**before, "assistApiKeyQwen": "sk-other-00000001"},
    ) == {"Cosy": "cosyvoice-mine"}


def test_a_probed_regional_address_is_not_a_change_of_account(manager):
    """Every save probes it again; an imported voice must not be unbound because a line flipped."""
    from utils.voice_management.providers import get_adapter

    before = {**CONFIG, "assistApiKeyQwenIntl": "intl-key-00000001"}
    manager.save_json_config("core_config.json", before)
    scope = get_adapter("cosyvoice_intl").resolve_runtime(manager).scope_id
    ref, _, _ = manager.import_remote_voice(scope, "cosyvoice_intl", "remote-id", {"prefix": "Voice"})
    _set_voices(manager, {"Imported": ref})
    flipped = {**before, "resolvedProviderUrls": {
        "assist:qwen_intl": "https://dashscope-us.aliyuncs.com/compatible-mode/v1",
    }}
    manager.save_json_config("core_config.json", flipped)
    assert manager.get_imported_voice(ref) is None, "the flip has to matter for this test to mean anything"

    assert characters_losing_voice(manager, before, flipped) == {}
    assert characters_losing_voice(
        manager, before, {**flipped, "assistApiKeyQwenIntl": "another-account"},
    ) == {"Imported": ref}


@pytest.mark.parametrize("engine,voice,moved", [
    ({"ttsModelProvider": "qwen_token_plan", "assistApiKeyQwenTokenPlan": "tp-key"}, "Cherry", {}),
    ({"enableCustomApi": True, "ttsModelProvider": "custom", "ttsModelId": "tts-1", "ttsVoiceId": "alloy",
      "ttsModelUrl": "http://127.0.0.1:8000/v1"}, "alloy", {"ttsModelId": "tts-1-hd"}),
], ids=["token-plan", "custom"])
def test_a_refilled_address_keeps_the_voice_the_service_still_answers_for(manager, engine, voice, moved):
    _set_voices(manager, {"Preset": voice})
    before = {**CONFIG, **engine}

    after = {**before, "ttsModelUrl": "https://elsewhere.example/v1", **moved}

    assert characters_losing_voice(manager, before, after) == {}


def test_an_old_clone_sharing_the_custom_services_voice_name_does_not_own_it(manager):
    manager.save_voice_storage({"__MINIMAX__00000001": {"alloy": {"provider": "minimax"}}})
    _set_voices(manager, {"Pinned": "alloy"})
    before = {
        **CONFIG, "enableCustomApi": True, "ttsModelProvider": "custom", "ttsModelId": "tts-1",
        "ttsModelUrl": "http://127.0.0.1:8000/v1", "ttsVoiceId": "alloy",
    }

    assert characters_losing_voice(manager, before, {**before, "assistApiKeyMinimax": "another"}) == {}


def test_a_local_speech_server_takes_the_voices_registered_on_it(manager):
    """All local servers share one voice library, but a speaker exists only where it was registered."""
    manager.save_voice_storage({**CLONES, "__LOCAL_TTS__": {"speaker-1": {"provider": "local"}}})
    _set_voices(manager, {"Local": "speaker-1", **CLONE_VOICES})
    before = {**CONFIG, "enableCustomApi": True, "ttsModelProvider": "custom", "ttsModelUrl": "ws://127.0.0.1:50000"}

    assert characters_losing_voice(manager, before, {**before, "disableTts": True}) == {}
    assert characters_losing_voice(
        manager, before, {**before, "ttsModelUrl": "ws://192.0.2.1:50000"},
    ) == {"Local": "speaker-1"}


def test_gptsovits_without_an_address_is_the_default_one(manager):
    """The settings page fills the default in on the next save; the server did not change."""
    _set_voices(manager, {"Local": "gsv:anna"})
    for blank in ("", "   ", None):
        before = {**CONFIG, **GSV, "ttsModelUrl": blank}
        assert characters_losing_voice(manager, before, {**before, "ttsModelUrl": "http://127.0.0.1:9881"}) == {}


def test_the_custom_service_answers_only_for_the_voice_set_on_the_page(manager):
    _set_voices(manager, {"Pinned": "alloy"})
    before = {
        **CONFIG, "enableCustomApi": True, "ttsModelProvider": "custom", "ttsModelId": "tts-1",
        "ttsModelUrl": "http://127.0.0.1:8000/v1", "ttsVoiceId": "alloy",
    }

    assert characters_losing_voice(manager, before, {**before, "ttsVoiceId": "echo"}) == {"Pinned": "alloy"}


@pytest.mark.parametrize("provider,picked,key_field,bucket,voice", [
    ("doubao_tts", {"ttsModelProvider": "doubao_tts"}, "assistApiKeyDoubaoTts", "__DOUBAO_TTS__", "S_mine"),
    ("mimo", {"assistApi": "mimo"}, "assistApiKeyMimo", "__MIMO__", "mimo-mine"),
])
def test_an_account_voice_is_lost_even_when_its_provider_stays_selected(
    manager, provider, picked, key_field, bucket, voice,
):
    """Picked as the speech provider it keeps answering, but no longer with this clone."""
    manager.save_voice_storage({bucket + "00000001": {voice: {"provider": provider}}})
    _set_voices(manager, {"Clone": voice})
    before = {**CONFIG, **picked, key_field: "account-00000001"}

    assert characters_losing_voice(manager, before, {**before, "disableTts": True}) == {}
    for key in ("another-account", ""):
        away = {**before, key_field: key}
        assert characters_losing_voice(manager, before, away) == {"Clone": voice}
        assert characters_losing_voice(manager, away, before) == {}, "the account came back"


def test_asking_neither_probes_the_region_nor_touches_shared_state(manager, monkeypatch):
    _set_voices(manager, {"Free": FREE_VOICE})
    touched = []
    for name in ("_ensure_ip_probe_started", "_kick_ip_probe", "_check_steam_non_mainland"):
        monkeypatch.setattr(ConfigManager, name, lambda *a, _n=name, **k: touched.append(_n))
    monkeypatch.setattr(ConfigManager, "_free_route_selected", False)
    before = {p.name: p.read_bytes() for p in manager.config_dir.iterdir() if p.is_file()}
    free = {"coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}

    characters_losing_voice(manager, CONFIG, free)

    assert touched == []
    assert ConfigManager._free_route_selected is False
    assert before == {p.name: p.read_bytes() for p in manager.config_dir.iterdir() if p.is_file()}


def test_a_region_verdict_changing_meanwhile_is_the_same_for_both_sides(manager, monkeypatch):
    """``Puck`` only exists on the overseas free route."""
    free = {"coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}
    _set_voices(manager, {"Overseas": "Puck"})
    monkeypatch.setattr(ConfigManager, "_region_cache", True)
    monkeypatch.setattr(ConfigManager, "_free_route_selected", True)
    build = voice_rebinding._manager_reading

    def withdrawn_afterwards(*args):
        view = build(*args)
        ConfigManager._region_cache = None
        return view

    monkeypatch.setattr(voice_rebinding, "_manager_reading", withdrawn_afterwards)

    assert _Speakers(manager, free, overseas=True).speaker_of("Puck") != _NOBODY
    assert _Speakers(manager, free, overseas=False).speaker_of("Puck") == _NOBODY
    ConfigManager._region_cache = True
    assert characters_losing_voice(manager, free, {**free, "disableTts": True}) == {}


@pytest.mark.parametrize("recorded", [False, True])
def test_the_region_matters_by_the_new_settings_not_by_the_route_in_use_so_far(
    manager, monkeypatch, recorded,
):
    """Coming from a paid service nothing has recorded a free route yet."""
    _set_voices(manager, {"Overseas": "Puck"})
    paid = {**CONFIG, **VLLM, "ttsVoiceId": "bob"}
    free = {**CONFIG, "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}
    monkeypatch.setattr(ConfigManager, "_free_route_selected", recorded)

    monkeypatch.setattr(ConfigManager, "_region_cache", True)
    assert characters_losing_voice(manager, paid, free) == {}
    monkeypatch.setattr(ConfigManager, "_region_cache", False)
    assert characters_losing_voice(manager, paid, free) == {"Overseas": "Puck"}
    assert ConfigManager._free_route_selected is recorded


def test_an_unknown_region_costs_nobody_a_voice_that_works_in_one_of_them(manager, monkeypatch):
    """Steam saying overseas while the probe is out is not stored, so the cache alone looks like mainland."""
    from utils.config_manager import core_config

    _set_voices(manager, {"Overseas": "Puck"})
    free = {**CONFIG, "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}
    vllm = {**free, **VLLM, "ttsVoiceId": "bob"}
    monkeypatch.setattr(ConfigManager, "_region_cache", None)
    monkeypatch.setattr(ConfigManager, "_ip_check_cache", None)
    monkeypatch.setattr(ConfigManager, "_steam_check_cache", True)

    assert characters_losing_voice(manager, vllm, free) == {}
    # Off the free service no region knows it, so it is lost wherever the user turns out to be.
    assert characters_losing_voice(manager, free, CONFIG) == {"Overseas": "Puck"}

    for owner, field in ((ConfigManager, "_ip_check_cache"), (core_config, "GEOIP_FORCE_NON_MAINLAND")):
        with monkeypatch.context() as known:
            known.setattr(owner, field, False)
            assert characters_losing_voice(manager, vllm, free) == {"Overseas": "Puck"}, field
            known.setattr(owner, field, True)
            assert characters_losing_voice(manager, vllm, free) == {}, field


# ---------------------------------------------------------------------------
# The save route
# ---------------------------------------------------------------------------


class _Request:
    def __init__(self, payload):
        from starlette.datastructures import Headers
        from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

        self._payload = payload
        self.method = "POST"
        self.base_url = "http://testserver/"
        self.url = SimpleNamespace(path="/api/config/core_api")
        self.headers = Headers({
            "content-type": "application/json",
            "origin": "http://testserver",
            "x-csrf-token": AUTOSTART_CSRF_TOKEN,
        })

    async def json(self):
        return self._payload


@pytest.fixture
def save(manager, monkeypatch):
    """POST a body to the save route; no network, no sessions, the real reload cleanup."""
    import httpx2 as httpx

    class _NoNetwork:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def post(self, *_args, **_kwargs):
            return SimpleNamespace(is_success=True)

    async def reload_characters():
        manager.cleanup_invalid_voice_ids()

    async def no_resolve(*_args, **_kwargs):
        return None

    monkeypatch.setattr(httpx, "AsyncClient", _NoNetwork)
    monkeypatch.setattr(core_config_router, "get_session_manager", dict)
    monkeypatch.setattr(core_config_router, "get_initialize_character_data", lambda: reload_characters)
    monkeypatch.setattr(core_config_router, "_auto_resolve_provider_urls_for_save", no_resolve)
    monkeypatch.setattr(core_config_router, "_core_api_save_lock", asyncio.Lock())
    manager.save_json_config("core_config.json", CONFIG)

    async def post(**change):
        return await core_config_router.update_core_config(_Request({
            "coreApi": "qwen", "assistApi": "qwen", "coreApiKey": QWEN_KEY, **change,
        }))

    return post


@pytest.mark.asyncio
async def test_saving_an_unrelated_setting_keeps_the_voices(manager, save):
    _set_voices(manager, CLONE_VOICES)

    assert (await save(disableTts=True))["success"] is True

    assert manager.load_json_config("core_config.json")["disableTts"] is True
    assert _voices(manager) == CLONE_VOICES


@pytest.mark.asyncio
async def test_saving_a_new_key_clears_only_that_accounts_voices(manager, save):
    _set_voices(manager, CLONE_VOICES)

    assert (await save(assistApiKeyElevenlabs="another-account"))["success"] is True

    assert _voices(manager) == {**CLONE_VOICES, "Eleven": ""}


@pytest.mark.asyncio
async def test_a_later_save_waits_until_the_voices_of_this_one_are_cleared(manager, save):
    """Otherwise it could bring the account back first and still lose the voice afterwards."""
    _set_voices(manager, CLONE_VOICES)

    def saved_key():
        return manager.load_json_config("core_config.json")["assistApiKeyMinimax"]

    async with character_config_mutation_lock:
        first = asyncio.create_task(save(assistApiKeyMinimax="another-account"))
        for _ in range(200):
            if saved_key() == "another-account":
                break
            await asyncio.sleep(0.02)
        second = asyncio.create_task(save(assistApiKeyMinimax=CONFIG["assistApiKeyMinimax"]))
        await asyncio.sleep(0.5)
        assert saved_key() == "another-account" and not second.done()

    assert (await first)["success"] is True and (await second)["success"] is True
    assert saved_key() == CONFIG["assistApiKeyMinimax"]
    assert _voices(manager) == {**CLONE_VOICES, "Mini": ""}


@pytest.mark.asyncio
async def test_cancelling_while_the_settings_are_written_still_clears_the_voices(manager, save, monkeypatch):
    """Saving again would compare the new settings with themselves and find nothing to clear."""
    _set_voices(manager, CLONE_VOICES)
    writing, finish = threading.Event(), threading.Event()
    write = manager.save_json_config

    def slow_write(filename, *args, **kwargs):
        if filename == "core_config.json":
            writing.set()
            assert finish.wait(10)
        return write(filename, *args, **kwargs)

    monkeypatch.setattr(manager, "save_json_config", slow_write)
    saving = asyncio.create_task(save(assistApiKeyMinimax="another-account"))
    assert await asyncio.to_thread(writing.wait, 10)
    saving.cancel()
    await asyncio.sleep(0.05)
    finish.set()

    with pytest.raises(asyncio.CancelledError):
        await saving
    assert manager.load_json_config("core_config.json")["assistApiKeyMinimax"] == "another-account"
    assert _voices(manager) == {**CLONE_VOICES, "Mini": ""}


@pytest.mark.asyncio
async def test_cancelling_the_request_does_not_leave_the_clearing_half_done(manager, save):
    """A write that outlives the locks could overwrite a voice picked afterwards."""
    _set_voices(manager, CLONE_VOICES)

    async with character_config_mutation_lock:
        saving = asyncio.create_task(save(assistApiKeyMinimax="another-account"))
        for _ in range(200):
            if manager.load_json_config("core_config.json")["assistApiKeyMinimax"] == "another-account":
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)
        saving.cancel()
        await asyncio.sleep(0.1)
        assert not saving.done() and core_config_router._core_api_save_lock.locked()

    with pytest.raises(asyncio.CancelledError):
        await saving
    assert _voices(manager) == {**CLONE_VOICES, "Mini": ""}
    assert not core_config_router._core_api_save_lock.locked()


@pytest.mark.parametrize("before,change", [
    (GSV, {**VLLM, "ttsProvider": "", "ttsVoiceId": "anna"}),
    (GSV, {"enableCustomApi": False, "ttsModelProvider": "follow_assist", "ttsProvider": ""}),
    (VLLM, GSV),
    (VLLM, {"enableCustomApi": False, "ttsModelProvider": "follow_assist"}),
    ({}, {"assistApiKeyMinimax": "another-account", "assistApiKeyElevenlabs": ""}),
    ({}, {"coreApi": "openai", "coreApiKey": "sk-openai-00000001"}),
], ids=["gptsovits-vllm", "gptsovits-off", "vllm-gptsovits", "vllm-off", "keys", "core"])
@pytest.mark.asyncio
async def test_exactly_the_characters_warned_about_end_up_without_a_voice(manager, save, before, change):
    """The regular cleanup runs on the reload too: it must not take one nobody was told about."""
    voices = {"Gsv": "gsv:anna"} if before is GSV else CLONE_VOICES
    _set_voices(manager, voices)
    manager.save_json_config("core_config.json", {**CONFIG, **before})

    warned = (await save(**change, previewVoiceChanges=True))["voices_affected"]
    assert (await save(**change))["success"] is True

    left = _voices(manager)
    assert [name for name, voice in left.items() if not voice] == warned
    speakers = _Speakers(manager, manager.load_json_config("core_config.json"), overseas=False)
    assert [name for name, voice in left.items() if voice and speakers.speaker_of(voice) == _NOBODY] == []


@pytest.mark.asyncio
async def test_a_gptsovits_voice_survives_a_detour_through_vllm(manager, save):
    _set_voices(manager, {"Gsv": "gsv:anna"})
    manager.save_json_config("core_config.json", {**CONFIG, **GSV})

    for engine in ({**VLLM, "ttsProvider": "", "ttsVoiceId": "bob"}, {**GSV, "ttsVoiceId": ""}):
        assert (await save(**engine, previewVoiceChanges=True))["voices_affected"] == []
        assert (await save(**engine))["success"] is True
        assert manager.load_json_config("core_config.json")["ttsModelProvider"] == engine["ttsModelProvider"]
        assert _voices(manager) == {"Gsv": "gsv:anna"}


@pytest.mark.asyncio
async def test_preview_names_the_characters_and_saves_nothing(manager, save):
    _set_voices(manager, CLONE_VOICES)
    before = manager.load_json_config("core_config.json")

    result = await save(assistApiKeyMinimax="another-account", previewVoiceChanges=True)

    assert result == {"success": True, "voices_affected": ["Mini"]}
    assert manager.load_json_config("core_config.json") == before
    assert _voices(manager) == CLONE_VOICES


@pytest.mark.asyncio
async def test_a_line_flip_found_while_saving_changes_neither_the_warning_nor_the_voices(
    manager, save, monkeypatch,
):
    """The preview cannot know which address the probe will pick, so neither list depends on it."""
    from utils.voice_management.providers import get_adapter

    intl = {"assistApiKeyQwenIntl": "intl-key-00000001"}
    us = {"assist:qwen_intl": "https://dashscope-us.aliyuncs.com/compatible-mode/v1"}
    manager.save_json_config("core_config.json", {**CONFIG, **intl})
    scope = get_adapter("cosyvoice_intl").resolve_runtime(manager).scope_id
    ref, _, _ = manager.import_remote_voice(scope, "cosyvoice_intl", "remote-id", {"prefix": "Voice"})
    _set_voices(manager, {"Imported": ref})

    async def probe(core_cfg, checked):
        core_cfg["resolvedProviderUrls"] = dict(checked)

    monkeypatch.setattr(core_config_router, "_auto_resolve_provider_urls_for_save", probe)

    assert (await save(previewVoiceChanges=True))["voices_affected"] == []
    assert (await save(connectivityCheckedProviderUrls=us))["success"] is True
    assert manager.load_json_config("core_config.json")["resolvedProviderUrls"] == us
    assert _voices(manager) == {"Imported": ref}


@pytest.mark.asyncio
async def test_a_voice_changed_after_it_was_judged_is_left_alone(manager):
    _set_voices(manager, {"Mini": "eleven:mine"})

    await core_config_router._clear_lost_voices(manager, {"Mini": "minimax-mine", "Deleted": "x"})

    assert _voices(manager) == {"Mini": "eleven:mine"}


@pytest.mark.asyncio
async def test_an_unreadable_character_file_is_not_replaced_by_the_cached_one(manager, save, imported_voice):
    """It may hold edits that can still be rescued by hand."""
    path = manager.get_config_path("characters.json")
    assert _voices(manager) == {"Imported": imported_voice}  # Now cached.
    path.write_bytes(path.read_bytes() + b"}")
    damaged = path.read_bytes()

    saved = await save(assistApiKeyMinimax="another-account")

    assert saved["success"] is True
    assert manager.load_json_config("core_config.json")["assistApiKeyMinimax"] == "another-account"
    assert path.read_bytes() == damaged


@pytest.mark.asyncio
async def test_a_failed_check_still_saves_and_keeps_the_voices(manager, save, monkeypatch):
    _set_voices(manager, CLONE_VOICES)

    def broken(*_args):
        raise RuntimeError("https://example.invalid?key=secret")

    monkeypatch.setattr(core_config_router, "_characters_losing_voice", broken)

    assert (await save(disableTts=True, previewVoiceChanges=True))["success"] is False
    assert "disableTts" not in manager.load_json_config("core_config.json")
    assert (await save(disableTts=True))["success"] is True
    assert _voices(manager) == CLONE_VOICES
