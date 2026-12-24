"""Local identities for legacy cards without a permanent character UID."""

import copy
import hashlib
import json

from utils.config_manager import get_character_uid, get_reserved, normalize_character_id
from utils.config_manager.reserved_schema import migrate_catgirl_reserved


def legacy_card_revision(role: dict) -> str:
    """Bind a legacy delete confirmation to the selected card, independent of ID write-back."""
    content = copy.deepcopy(role)
    migrate_catgirl_reserved(content)
    # The local ID may have been issued in memory and later carried across
    # a roster rewrite. Check it separately from the actual selected content.
    content["_reserved"].pop("character_id", None)
    content["_reserved"].pop("delete_revision", None)
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def legacy_card_identity(role: dict) -> tuple[str, str] | None:
    if get_character_uid(role) is not None:
        return None
    local_id = normalize_character_id(get_reserved(role, "character_id"))
    return (local_id, legacy_card_revision(role)) if local_id else None


def legacy_delete_receipt(before: tuple[str, str] | None, saved_role: dict) -> dict:
    """Link only versions of the same card seen inside one locked write."""
    if before is None:
        return {}
    after = legacy_card_identity(saved_role)
    if after is None or after[0] != before[0]:
        return {}
    return {"delete_snapshot": {
        "character_id": after[0],
        "previous_revision": before[1],
        "delete_revision": after[1],
    }}
