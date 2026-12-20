"""Process-local ownership of new profile forms, under the character mutation lock."""

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from utils.config_manager import get_character_uid, get_reserved


@dataclass
class _Placeholder:
    path: Path
    name: str
    initial: dict
    disposable: bool = True


# Only opt-in, name-only creations get a record. A restart, eviction, or an
# uncertain profile save disallows both automatic deletion and stale updates.
_MAX_PENDING = 128
_pending: dict[str, _Placeholder] = {}


def track_placeholder(config_manager, name: str, role: dict) -> None:
    uid = get_character_uid(role)
    if uid is None:
        return
    if len(_pending) >= _MAX_PENDING:
        _pending.pop(next(iter(_pending)))
    path = Path(config_manager.get_runtime_config_path("characters.json"))
    _pending[uid] = _Placeholder(path, name, deepcopy(role))


def retain_profile(role: dict) -> None:
    """Adopting the profile invalidates the original form, even on a same-value save."""
    uid = get_character_uid(role)
    if uid is not None:
        _pending.pop(uid, None)


def protect_model_selection(role: dict) -> None:
    """A model edit keeps the card, but its creator can still complete the empty profile."""
    uid = get_character_uid(role)
    if uid is not None and uid in _pending:
        _pending[uid].disposable = False


def is_unchanged_placeholder(config_manager, name: str, role: dict, *, for_update: bool = False) -> bool:
    uid = get_character_uid(role)
    if uid is None or uid not in _pending:
        return False
    pending = _pending[uid]
    path = Path(config_manager.get_runtime_config_path("characters.json"))
    if (pending.path != path or pending.name != name
            or get_reserved(pending.initial, "character_id") != get_reserved(role, "character_id")):
        retain_profile(role)
        return False
    if pending.initial != role:
        pending.disposable = False
        # Model settings live under _reserved. A change to any ordinary
        # profile field means the original empty form no longer owns it.
        if ({k: v for k, v in role.items() if k != "_reserved"}
                != {k: v for k, v in pending.initial.items() if k != "_reserved"}):
            retain_profile(role)
            return False
    return for_update or pending.disposable
