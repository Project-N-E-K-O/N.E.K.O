"""Stable, local identity for file imports across the Main/Memory boundary."""

import asyncio

from utils.config_manager.reserved_schema import get_character_uid, get_reserved, normalize_character_id
from utils.file_utils import read_json_tolerating_replace


class ImportTargetChanged(Exception):
    """The selected card is no longer published under the requested name."""


async def resolve_import_target(manager, name: str, expected: str | None = None) -> str:
    """Check the published registry, never a seed copy or in-process name cache.

    Read the runtime file even for a cache hit. Another process can replace a
    card with a same-size record within one filesystem timestamp tick. Old
    profiles already have a persisted character_id before UID backfill.
    """
    path = manager.get_runtime_config_path("characters.json")
    try:
        registry = await asyncio.to_thread(read_json_tolerating_replace, path)
    except FileNotFoundError:
        raise ImportTargetChanged from None
    roles = registry.get("猫娘") if isinstance(registry, dict) else None
    if not isinstance(roles, dict):
        raise ValueError("Invalid character registry")
    return import_target_identity(roles.get(name), expected)


def import_target_identity(card, expected: str | None = None) -> str:
    """Match the selected card, including a legacy ID captured before backfill."""
    if not isinstance(card, dict):
        raise ImportTargetChanged

    uid = get_character_uid(card)
    legacy_id = normalize_character_id(get_reserved(card, "character_id", default=""))
    identity = uid or legacy_id
    if not identity:
        raise ImportTargetChanged
    # An upgrade may have assigned a UID between preview and commit. A
    # previously captured UID must never fall back to a name or a new UID.
    if expected is not None and expected != identity and not (legacy_id and expected == legacy_id):
        raise ImportTargetChanged
    return identity
