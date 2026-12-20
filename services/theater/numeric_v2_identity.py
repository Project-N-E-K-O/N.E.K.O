"""Stable identity projection of neko character cards for Numeric v2."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any

from utils.config_manager import delete_reserved, get_reserved, normalize_character_id
from utils.cloudsave_runtime import MaintenanceModeError
from utils.file_utils import read_json

from .llm_context import _load_player_address
from .paths import theater_root


def _numeric_v2_character_ids_from_characters(characters: Any) -> dict[str, str]:
    catgirls = characters.get("猫娘") if isinstance(characters, dict) else None
    if not isinstance(catgirls, dict):
        raise ValueError("numeric_character_config_unavailable")
    result: dict[str, str] = {}
    for name, profile in catgirls.items():
        if not isinstance(profile, dict):
            raise ValueError("numeric_character_config_unavailable")
        character_id = normalize_character_id(
            get_reserved(profile, "character_id", default="")
        )
        normalized_name = str(name or "").strip()
        if normalized_name and character_id and normalized_name not in result:
            result[normalized_name] = character_id
        else:
            raise ValueError("numeric_character_config_unavailable")
    return result


def numeric_v2_character_ids(config_manager: Any) -> dict[str, str]:
    """Return a stable identity index of currently installed neko character cards."""  # noqa: DOCSTRING_CJK

    # This index authorizes destructive storage audit. Chat's fallback profiles
    # and IDs that failed to persist cannot prove that a saved character is gone.
    try:
        characters = config_manager.load_characters(require_authoritative=True)
    except (OSError, ValueError) as exc:
        raise ValueError("numeric_character_config_unavailable") from exc
    return _numeric_v2_character_ids_from_characters(characters)


def _numeric_v2_binding_from_characters(
    config_manager: Any,
    characters: Any,
    catgirl_name: str | None = None,
) -> dict[str, str]:
    selected_name = str(
        catgirl_name
        or (characters.get("当前猫娘") if isinstance(characters, dict) else "")
        or ""
    ).strip()
    catgirls = characters.get("猫娘") if isinstance(characters, dict) else None
    profile = catgirls.get(selected_name) if isinstance(catgirls, dict) else None
    if not selected_name or not isinstance(profile, dict):
        raise ValueError("current_catgirl_unavailable")
    character_id = normalize_character_id(
        get_reserved(profile, "character_id", default="")
    )
    if not character_id:
        raise ValueError("current_catgirl_identity_unavailable")

    # character_id identifies storage, not personality content; excluding it lets existing characters with newly assigned IDs
    # continue matching their pre-migration profile_hash.
    profile_for_hash = deepcopy(profile)
    delete_reserved(profile_for_hash, "character_id")
    delete_reserved(profile_for_hash, "character_uid")
    canonical = json.dumps(
        profile_for_hash,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    profile_hash = f"sha256:{hashlib.sha256(canonical).hexdigest()}"
    return {
        "character_id": character_id,
        "catgirl_id": f"catgirl:{character_id}",
        "catgirl_name": selected_name,
        "player_address": _load_player_address(
            config_manager, characters=characters,
        ) or "你",
        "profile_revision": f"characters:{profile_hash.removeprefix('sha256:')[:16]}",
        "profile_hash": profile_hash,
    }


def numeric_v2_catgirl_binding(
    config_manager: Any,
    catgirl_name: str | None = None,
) -> dict[str, str]:
    try:
        reader = getattr(config_manager, "load_character_binding_snapshot", None)
        characters = reader(catgirl_name) if reader else config_manager.load_characters(require_authoritative=True)
    except (OSError, ValueError, MaintenanceModeError) as exc:
        raise ValueError("current_catgirl_identity_unavailable") from exc
    return _numeric_v2_binding_from_characters(config_manager, characters, catgirl_name)


def numeric_v2_cast_options_path(config_manager: Any) -> Path:
    """Locate the casting switch next to the other Numeric v2 storage."""

    return theater_root(config_manager) / "numeric_v2" / "cast_options.json"


def numeric_v2_cast_enabled(config_manager: Any) -> bool:
    """Report whether casting is switched on; off, unreadable and malformed states all mean off."""

    try:
        payload = read_json(numeric_v2_cast_options_path(config_manager))
    except Exception:  # noqa: BLE001
        return False
    return isinstance(payload, dict) and payload.get("cast_enabled") is True


def numeric_v2_cast_choices(config_manager: Any) -> list[dict[str, str]]:
    """List installed characters other than the current one; names only, never card content."""  # noqa: DOCSTRING_CJK

    try:
        # One authoritative snapshot supplies both the current character and the roster, so a
        # concurrent switch cannot leave the list filtering the old current character out of a
        # roster that already names the new one.
        characters = config_manager.load_characters(require_authoritative=True)
    except MaintenanceModeError:
        raise
    except (OSError, ValueError) as exc:
        raise ValueError("current_catgirl_identity_unavailable") from exc
    current = _numeric_v2_binding_from_characters(config_manager, characters)
    choices = [
        {"character_id": character_id, "name": name}
        for name, character_id in _numeric_v2_character_ids_from_characters(characters).items()
        if character_id != current["character_id"]
    ]
    return sorted(choices, key=lambda choice: choice["name"])


def _numeric_v2_cast_options(config_manager: Any) -> dict[str, Any]:
    """Read the switch file once; an unreadable or malformed file reads as switched off."""

    try:
        payload = read_json(numeric_v2_cast_options_path(config_manager))
    except Exception:  # noqa: BLE001
        return {}
    return payload if isinstance(payload, dict) else {}


def numeric_v2_cast_switch(config_manager: Any, *, strict: bool = False) -> dict[str, Any]:
    """Read the casting switch from its config file without touching the character roster.

    This is the first question the selector page asks: when casting is off it must be able to
    fall back to the baseline current-character flow even if the roster is temporarily unreadable.
    By default a malformed or unreadable switch file still means off, matching
    ``numeric_v2_cast_enabled``. With ``strict=True`` only a missing file or an explicit
    ``cast_enabled: false`` means off; other read/parse failures raise so the selector cannot
    mistake a failed read for a confirmed off switch.
    """

    if strict:
        try:
            payload = read_json(numeric_v2_cast_options_path(config_manager))
        except FileNotFoundError:
            return {"enabled": False, "character_id": ""}
        except Exception as exc:  # noqa: BLE001
            raise ValueError("numeric_cast_state_unavailable") from exc
        if not isinstance(payload, dict):
            raise ValueError("numeric_cast_state_unavailable")
        cast_enabled = payload.get("cast_enabled")
        if cast_enabled is False:
            return {"enabled": False, "character_id": ""}
        if cast_enabled is not True:
            raise ValueError("numeric_cast_state_unavailable")
        character_id = payload.get("cast_character_id")
        return {"enabled": True, "character_id": character_id if isinstance(character_id, str) else ""}
    payload = _numeric_v2_cast_options(config_manager)
    if payload.get("cast_enabled") is not True:
        return {"enabled": False, "character_id": ""}
    character_id = payload.get("cast_character_id")
    return {"enabled": True, "character_id": character_id if isinstance(character_id, str) else ""}


def numeric_v2_cast_state(config_manager: Any) -> dict[str, Any]:
    """Read the casting switch once and report both fields from that one snapshot.

    Reading the switch twice lets a page see ``enabled: false`` beside the id a concurrent enable
    just saved, and the page then requests another character's data while showing the switch off.
    Off, unreadable and malformed states all mean off, and switched off never names a character.
    """

    switch = numeric_v2_cast_switch(config_manager)
    if not switch["enabled"] or not switch["character_id"]:
        return switch
    installed = {choice["character_id"] for choice in numeric_v2_cast_choices(config_manager)}
    return {
        "enabled": True,
        "character_id": switch["character_id"] if switch["character_id"] in installed else "",
    }


def numeric_v2_cast_view(config_manager: Any, *, strict: bool = False) -> dict[str, Any]:
    """Report the switch, the remembered character and the candidates from one roster snapshot.

    Switched off reads only the switch config and returns no candidates, so a broken roster can
    never fail a read whose answer is already "casting is off". When ``strict=True`` only a
    missing file or an explicit off switch counts as off; other switch read/parse failures raise
    instead of returning a confirmed off result. When enabled, the remembered id is validated
    against the very list returned to the page: validating it against an earlier read could
    confirm a character the list no longer contains, which the dropdown cannot display while
    later requests still address it.
    """

    switch = numeric_v2_cast_switch(config_manager, strict=strict)
    if not switch["enabled"]:
        return {"enabled": False, "character_id": "", "characters": []}
    choices = numeric_v2_cast_choices(config_manager)
    remembered = switch["character_id"]
    if remembered not in {choice["character_id"] for choice in choices}:
        remembered = ""
    return {"enabled": True, "character_id": remembered, "characters": choices}


def numeric_v2_cast_selection(config_manager: Any) -> str:
    """Return the remembered cast character, or an empty id when unset, switched off or no longer installed."""

    return str(numeric_v2_cast_state(config_manager)["character_id"])


def numeric_v2_cast_binding(config_manager: Any, character_id: str) -> dict[str, str]:
    """Bind a Session to one installed character, located by its immutable id."""

    target = str(character_id or "").strip()
    for name, installed_id in numeric_v2_character_ids(config_manager).items():
        if installed_id == target:
            binding = numeric_v2_catgirl_binding(config_manager, catgirl_name=name)
            # The roster may change between the id index read and the card read:
            # a rename can hand this name to another character. Never bind the
            # requested id to a card that now carries a different immutable id.
            if str(binding.get("character_id") or "") != target:
                raise ValueError("theater_cast_character_unavailable")
            return binding
    raise ValueError("theater_cast_character_unavailable")


def numeric_v2_authoring_names(config_manager: Any) -> dict[str, str]:
    """Provide the author with one name snapshot; knowing the nickname does not disclose it within the story."""

    # Workshop prose uses display names, never a persisted Session identity.
    # Do not require write-back permission merely to read an author's names.
    characters = config_manager.load_characters()
    selected = str(characters.get("当前猫娘") or "").strip()
    profiles = characters.get("猫娘")
    if not selected or not isinstance(profiles, dict) or not isinstance(profiles.get(selected), dict):
        raise ValueError("current_catgirl_unavailable")
    return {"player_name": _load_player_address(config_manager, characters=characters) or "你", "catgirl_name": selected}


__all__ = [
    "numeric_v2_catgirl_binding",
    "numeric_v2_character_ids",
    "numeric_v2_authoring_names",
    "numeric_v2_cast_binding",
    "numeric_v2_cast_choices",
    "numeric_v2_cast_enabled",
    "numeric_v2_cast_options_path",
    "numeric_v2_cast_selection",
    "numeric_v2_cast_state",
    "numeric_v2_cast_switch",
    "numeric_v2_cast_view",
]
