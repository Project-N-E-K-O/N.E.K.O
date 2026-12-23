"""A voice picked in the settings outranks the free voice the program puts on cards.

On the free service the program binds a free voice to the default YUI card, and every new
character starts with another. Both used to count like a voice somebody had picked for that
character, so the one chosen in the settings was passed over: GPT-SoVITS was asked for a
name it does not know and stayed silent, a custom endpoint was never called, and MiMo spoke
with its default voice.
"""
from __future__ import annotations

import asyncio
import threading
from copy import deepcopy
from types import SimpleNamespace

import pytest

from main_logic import tts_client
from main_logic.core import LLMSessionManager
from main_routers.config_router.core_config import _characters_losing_voice
from utils.api_config_loader import get_free_voices, get_new_character_default_voice_id
from utils.config_manager import (
    ConfigManager,
    ensure_default_yui_voice_for_free_api,
    get_config_manager,
    get_reserved,
    set_reserved,
)
from utils.voice_config import read_legacy_voice_id

pytestmark = pytest.mark.unit

FREE = {"coreApi": "free", "assistApi": "free", "coreApiKey": "free-access"}
GSV = {"ttsModelProvider": "gptsovits", "ttsModelUrl": "http://127.0.0.1:1", "ttsVoiceId": "init"}
CUSTOM = {
    "enableCustomApi": True, "ttsModelProvider": "custom", "ttsModelUrl": "http://127.0.0.1:1/v1",
    "ttsModelId": "kokoro", "ttsVoiceId": "af_heart",
}
MIMO = {
    "enableCustomApi": True, "ttsModelProvider": "mimo", "ttsProvider": "mimo",
    "assistApiKeyMimo": "mimo-key", "ttsVoiceId": "茉莉",
}
PICKED_FREE_VOICE = get_free_voices()["playfulGirl"]


@pytest.fixture(params=[False, True], ids=["mainland", "overseas"])
def manager(request, clean_user_data_dir, monkeypatch):
    """The default YUI card without a voice, and a character as newly created."""
    cm = get_config_manager("N.E.K.O")
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    cm.save_voice_storage({})
    monkeypatch.setattr(ConfigManager, "_region_cache", request.param)
    monkeypatch.setattr(ConfigManager, "_check_non_mainland", lambda self: request.param)
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)
    characters = cm.load_characters()
    yui = deepcopy(next(iter(characters["猫娘"].values())))
    yui["昵称"] = "YUI"
    set_reserved(yui, "avatar", "live2d", "model_path", "yui-origin/yui-origin.model3.json")
    new = deepcopy(yui)
    new["昵称"] = "New"
    set_reserved(yui, "voice_id", "")
    set_reserved(new, "voice_id", get_new_character_default_voice_id())
    characters["猫娘"] = {"YUI": yui, "New": new}
    characters["当前猫娘"] = "YUI"
    cm.save_characters(characters)
    return cm


def _card_voice(cm, name):
    return read_legacy_voice_id(get_reserved(
        cm.load_characters()["猫娘"][name], "voice_id", default="", legacy_keys=("voice_id",),
    ))


def _save(cm, settings):
    """Save the settings and let the program bind its voice, as saving and starting a chat do."""
    cm.save_json_config("core_config.json", {**FREE, **settings})
    asyncio.run(ensure_default_yui_voice_for_free_api(cm))


def _pick(cm, name, voice):
    characters = cm.load_characters()
    set_reserved(characters["猫娘"][name], "voice_id", voice)
    cm.save_characters(characters)


def _session(cm, name):
    session = object.__new__(LLMSessionManager)
    session._config_manager = cm
    session.lanlan_name = name
    session.character_basic_config = cm.load_characters()["猫娘"]
    session.core_api_type = cm.get_model_api_config("realtime")["api_type"]
    session._apply_voice_id_for_route(session.settings_voice_over_default(session._get_voice_id()))
    return session


def _speakers(session, cm):
    """(service speaking a text reply, whether it also speaks in a voice call)."""
    _, _, provider = tts_client.get_tts_worker(
        session.core_api_type, session._has_custom_tts(), session.voice_id,
    )
    in_call = session._resolve_session_use_tts(
        "audio", cm.get_model_api_config("realtime"), cm.get_core_config(),
    )
    return provider, in_call


@pytest.mark.parametrize("name", ["YUI", "New"])
@pytest.mark.parametrize("settings,provider", [
    (GSV, "gptsovits"),
    # Enabled before the service dropdown existed.
    ({**GSV, "ttsModelProvider": "", "gptsovitsEnabled": True}, "gptsovits"),
    (CUSTOM, "custom"),
    (MIMO, "mimo"),
], ids=["gptsovits", "gptsovits-legacy", "custom", "mimo"])
def test_the_service_picked_in_the_settings_speaks_with_its_voice(manager, settings, provider, name):
    _save(manager, settings)
    on_card = _card_voice(manager, name)
    assert on_card

    session = _session(manager, name)

    assert session.voice_id == settings["ttsVoiceId"]
    assert _speakers(session, manager) == (provider, True)
    assert _card_voice(manager, name) == on_card
    # Nothing was rewritten, so dropping the service brings the free voice back.
    _save(manager, {})
    assert _session(manager, name).voice_id == on_card


@pytest.mark.parametrize("settings", [
    {},
    {**GSV, "ttsVoiceId": ""},
    {**GSV, "ttsModelUrl": "http:///bad"},
    {**CUSTOM, "ttsModelUrl": "ws://127.0.0.1:1"},
    {**MIMO, "assistApiKeyMimo": ""},
    # Speech follows the assist API here; the voice is a leftover nobody uses.
    {"enableCustomApi": True, "ttsModelProvider": "follow_assist", "ttsVoiceId": "茉莉"},
    {
        "enableCustomApi": True, "ttsModelProvider": "follow_assist", "ttsVoiceId": "茉莉",
        "assistApi": "mimo", "assistApiKeyMimo": "mimo-key",
    },
], ids=["no-service", "no-voice", "gptsovits-bad-address", "bad-address", "no-key", "leftover-voice", "assist-default"])
def test_the_free_voice_stays_without_a_usable_choice_in_the_settings(manager, settings):
    _save(manager, settings)

    for name in ("YUI", "New"):
        assert _session(manager, name).voice_id == _card_voice(manager, name) != ""


@pytest.mark.parametrize("picked", [PICKED_FREE_VOICE, "gsv:mine"])
def test_a_voice_somebody_picked_for_a_character_still_comes_first(manager, picked):
    _save(manager, GSV)
    _pick(manager, "YUI", picked)

    assert _session(manager, "YUI").voice_id == picked


def test_saving_the_choice_keeps_the_free_voice_on_the_cards(manager):
    """It is only outranked, so there is nothing to warn about or to clear."""
    _save(manager, {})
    _pick(manager, "YUI", PICKED_FREE_VOICE)
    characters = manager.load_characters()
    characters["当前猫娘"] = "New"
    manager.save_characters(characters)

    for settings in (GSV, MIMO):
        chosen = {**FREE, **settings}
        # GPT-SoVITS and MiMo cannot speak the other free voices, as before.
        assert _characters_losing_voice(manager, FREE, chosen) == {"YUI": PICKED_FREE_VOICE}
        assert _characters_losing_voice(manager, chosen, FREE) == {}
        # Without a voice in the settings nobody is left to speak for the character.
        assert set(_characters_losing_voice(manager, chosen, {**chosen, "ttsVoiceId": ""})) == {"New"}


def test_asking_for_the_settings_voice_leaves_the_event_loop_free(manager, monkeypatch):
    """The backend servers share one loop; a slow disk must not stall them all."""
    _save(manager, GSV)
    session = _session(manager, "New")
    readers = []
    read = manager.load_json_config

    def recording_read(*args, **kwargs):
        readers.append(threading.get_ident())
        return read(*args, **kwargs)

    monkeypatch.setattr(manager, "load_json_config", recording_read)
    get_core_config = manager.get_core_config
    monkeypatch.setattr(
        manager, "get_core_config",
        lambda *args, **kwargs: readers.append(threading.get_ident()) or get_core_config(*args, **kwargs),
    )

    voice = asyncio.run(session.asettings_voice_over_default(session._get_voice_id()))

    assert voice == GSV["ttsVoiceId"]
    assert readers and threading.get_ident() not in readers


def test_reloading_the_characters_during_a_chat_keeps_the_settings_voice(manager, monkeypatch):
    from app.main_server import character_runtime

    _save(manager, GSV)
    session = _session(manager, "New")
    session.is_active, session._starting_session_count = True, 0
    session.websocket = None
    session.character_prompt = ""
    role = SimpleNamespace(
        websocket_lock=asyncio.Lock(), session_manager=session,
        sync_task=SimpleNamespace(done=lambda: False),
    )
    monkeypatch.setitem(character_runtime.role_state, "New", role)
    monkeypatch.setattr(character_runtime, "master_name", "Master")
    monkeypatch.setattr(character_runtime, "character_prompt", {"New": "prompt"})
    cards = manager.load_characters()["猫娘"]
    monkeypatch.setattr(character_runtime, "character_basic_config", cards)

    asyncio.run(character_runtime._init_character_resources("New", False))

    assert session.character_prompt == "prompt"
    assert session.voice_id == GSV["ttsVoiceId"]
    set_reserved(cards["New"], "voice_id", "gsv:mine")
    asyncio.run(character_runtime._init_character_resources("New", False))
    assert session.voice_id == "gsv:mine"
