"""Which characters lose their voice when ``core_config.json`` changes.

A character's voice belongs to whoever speaks it: a cloned voice to the account
(API key) it was registered with, a preset voice to the provider or endpoint
serving it. Saving settings that leave that speaker alone must not touch the
voice; saving settings that take it away leaves a voice that would fail or fall
silent, so the caller clears it.

The question is answered by asking the dispatch rules themselves
(``utils.tts.provider_registry``) twice, once per config document, and comparing.
Nothing is written, and no region probe is started: the settings page also asks
this before the user has confirmed anything.
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from utils.voice_config import read_legacy_voice_id

if TYPE_CHECKING:
    from . import ConfigManager

_CORE_CONFIG_FILE = "core_config.json"

# The voice does not work under this config: nobody configured here knows it.
_NOBODY = ("nobody",)
# The saved voice is also the one entered in the settings, which is what the service is asked for.
_BY_SETTINGS = ("settings",)


def _manager_reading(manager: "ConfigManager", document: dict, overseas: bool) -> "ConfigManager":
    """A read-only stand-in for ``manager`` whose core_config.json is ``document``."""
    view = copy.copy(manager)
    other_files: dict[str, Any] = {}

    def load_json_config(filename, default_value=None):
        if filename == _CORE_CONFIG_FILE:
            return copy.deepcopy(document)
        if filename not in other_files:
            other_files[filename] = manager.load_json_config(filename, default_value)
        return other_files[filename]

    view.load_json_config = load_json_config
    view._read_core_config_file = lambda *, cached=True: copy.deepcopy(document)
    # Building a snapshot normally records whether a free route is selected and may
    # probe the region. Neither may happen for a document that is not (or not yet)
    # the real one; whether it depends on the region is still worked out from itself.
    view._note_free_route_selection = lambda needs_region: None
    view._check_non_mainland = lambda: overseas
    return view


def _possible_regions() -> tuple[bool, ...]:
    """Every answer "is this user overseas" may still turn out to have.

    Until the IP probe has answered, sessions run on Steam's answer or on the mainland
    default, and neither is a verdict to delete data on (``_region_verdict_is_provisional``).
    """
    from utils.config_manager import ConfigManager, core_config

    for verdict in (
        core_config.GEOIP_FORCE_NON_MAINLAND, ConfigManager._region_cache, ConfigManager._ip_check_cache,
    ):
        if verdict is not None:
            return (bool(verdict),)
    return (True, False)


class _Speakers:
    """Who speaks each voice under one config document."""

    def __init__(
        self, manager: "ConfigManager", document: dict, overseas: bool,
        settings_voice_of: "Callable[[dict, ConfigManager], str] | None" = None,
    ):
        self._document = document
        self._view = _manager_reading(manager, document, overseas)
        self._core_config = self._view.get_core_config()
        realtime = self._view.get_model_api_config("realtime", _core_config=self._core_config)
        self._core_api_type = realtime.get("api_type") or self._core_config.get("CORE_API_TYPE") or ""
        self._realtime_url = realtime.get("base_url") or ""
        self._voices = self._view.get_voices_for_current_api()
        self._settings_voice = (
            settings_voice_of(self._core_config, self._view) if settings_voice_of else ""
        )

    def _account_key(self, provider: str) -> str:
        """The key a cloned voice of ``provider`` is spoken with.

        Being listed is not enough to tell accounts apart: most voice libraries are
        filed under the last eight characters of the key only.
        """
        if provider.startswith("cosyvoice"):
            return self._view.get_cosyvoice_clone_runtime(provider).get("api_key") or ""
        return self._view.get_tts_api_key(provider) or ""

    def _server_address(self, default: str = "") -> str:
        """The self-hosted speech server in the settings, as its worker would connect to it."""
        return (str(self._document.get("ttsModelUrl") or "").strip() or default).rstrip("/")

    def speaker_of(self, voice_id: str) -> tuple | None:
        """Comparable identity of the speaker; None when the session sets this voice aside."""
        from config import GSV_VOICE_PREFIX
        from utils.config_manager import is_default_free_voice_id
        from utils.gptsovits_config import DEFAULT_GSV_API_URL
        from utils.tts import provider_registry
        from utils.tts.native_voice_registry import (
            is_free_preset_voice_id,
            resolve_native_voice_for_routing,
        )

        if self._settings_voice and is_default_free_voice_id(voice_id):
            return None  # The session speaks the settings' voice and leaves this one on the card.
        free_preset = is_free_preset_voice_id(voice_id)
        if free_preset and self._core_api_type != "free":
            return None  # Not an error: the session uses the default voice instead.
        imported = self._view.get_imported_voice(voice_id, include_inactive=True)
        if imported and imported.get("availability") != "available":
            return _NOBODY

        routed_id = imported["remote_voice_id"] if imported else voice_id
        metadata = imported or self._voices.get(voice_id)
        _, native = resolve_native_voice_for_routing(
            self._core_api_type,
            voice_id,
            self._view.voice_id_exists_in_any_storage,
            realtime_base_url=self._realtime_url,
        )
        provider = provider_registry.selected_provider(provider_registry.DispatchContext(
            core_config=self._core_config,
            cm=self._view,
            voice_id=routed_id,
            has_custom_voice=not native and not free_preset,
            voice_meta_loader=lambda: metadata,
        ))
        clone_of = str(metadata.get("provider") or "") if isinstance(metadata, dict) else ""
        if provider is None:
            if clone_of == "local":
                # Registered on that one server, though every server's voices are filed together.
                return ("core", clone_of, self._server_address())
            if clone_of:
                return ("core", clone_of, self._account_key(clone_of))
            return ("core", "", self._core_api_type) if native or free_preset else _NOBODY
        # A service picked in the settings speaks from its own list. A stored clone of another
        # provider that merely shares the name does not make the voice that account's.
        if clone_of.startswith(provider.key):
            return (provider.key, clone_of, self._account_key(clone_of))
        listed = provider_registry.is_preset_voice(provider.key, voice_id, self._core_config)
        if provider.configured_preset_voice:
            # It speaks the one voice entered in the settings whatever the character has saved,
            # so any other voice is only set aside: nobody falls silent, and it is back as soon
            # as another service is picked.
            return _BY_SETTINGS if listed else None
        if free_preset or voice_id.startswith(GSV_VOICE_PREFIX) != (provider.key == "gptsovits"):
            return _NOBODY
        if provider.key == "gptsovits":
            # A voice of a self-hosted service lives on that one server.
            return (provider.key, "", self._server_address(DEFAULT_GSV_API_URL))
        if not listed and self._view.voice_id_exists_in_any_storage(voice_id):
            return _NOBODY  # A clone whose account is not configured, the provider's own included.
        # Not compared by address: the settings page may refill it without the account changing.
        return (provider.key, "")


def characters_losing_voice(
    manager: "ConfigManager", old_document: dict, new_document: dict,
    settings_voice_of: "Callable[[dict, ConfigManager], str] | None" = None,
) -> dict[str, str]:
    """``{character name: voice_id}`` for every voice whose speaker the change takes away.

    Both arguments are raw ``core_config.json`` documents. Two kinds are never reported:
    a voice that did not work before either (this change did not break it, and the regular
    ``cleanup_invalid_voice_ids`` pass judges it on its own), and a voice sessions merely
    set aside for another one under the new settings and pick up again later: a free preset
    off the free service, a default free voice outranked by the one picked in the settings
    (``settings_voice_of`` names that one for a config snapshot, "" when there is none), or any
    voice while a service speaks the one entered in the settings.
    While the region is still unknown, a voice that would be fine in either one is kept; the
    regular cleanup judges it once the region is known.
    """
    from utils.config_manager import _is_default_yui_character, get_reserved
    from utils.tts.native_voice_registry import is_free_preset_voice_id

    characters = manager.load_characters()
    # On the free service the current default YUI card gets its free voice back by itself
    # (ensure_default_yui_voice_for_free_api), so reporting it would only be a false alarm.
    rebound_by_itself = characters.get("当前猫娘") if new_document.get("coreApi") == "free" else None

    voices: dict[str, str] = {}
    for name, character in (characters.get("猫娘") or {}).items():
        voice_id = read_legacy_voice_id(
            get_reserved(character, "voice_id", default="", legacy_keys=("voice_id",))
        )
        if (
            name == rebound_by_itself
            and is_free_preset_voice_id(voice_id)
            and _is_default_yui_character(name, character)
        ):
            continue
        if voice_id:
            voices[name] = voice_id
    if not voices:
        return {}

    # Which regional address answers is probed again on every save, after the page has asked
    # this. It is not something the user changed, and it may flip back on the next save, so
    # both sides are judged on the address in use now.
    new_document = {
        **new_document, "resolvedProviderUrls": old_document.get("resolvedProviderUrls") or {},
    }
    taken_away: set[str] = set()
    # The region verdict may land or be withdrawn at any time; it is read once, for both sides.
    for overseas in _possible_regions():
        old = _Speakers(manager, old_document, overseas, settings_voice_of)
        new = _Speakers(manager, new_document, overseas, settings_voice_of)
        for name, voice_id in list(voices.items()):
            before, after = old.speaker_of(voice_id), new.speaker_of(voice_id)
            if before == _NOBODY == after:
                continue  # Nothing to lose in this region, and nothing that speaks for keeping it.
            # Nobody knows it any more: also for a voice that was only set aside so far, because
            # the character could be heard until now. Otherwise somebody still speaks it, which is
            # a loss only when it used to be somebody else's. A voice that was set aside, or that
            # merely shares its name with the one entered in the settings, belonged to nobody else.
            if after == _NOBODY or (
                after not in (None, before) and before not in (None, _NOBODY)
                and _BY_SETTINGS not in (before, after)
            ):
                taken_away.add(name)
            else:
                del voices[name]
        if not voices:
            break  # Everybody keeps the voice, the usual answer: no need to ask for the other region.
    return {name: voice_id for name, voice_id in voices.items() if name in taken_away}
