"""Short-lived permission to discard an untouched placeholder, under the character mutation lock."""

from copy import deepcopy
from pathlib import Path

from utils.config_manager import get_character_uid


# A temporary creation always gets a fresh UID. The UID alone is not permission
# to discard it. Keep only opt-in, name-only creations in this Main process.
# A restart, eviction, or a save with an uncertain outcome leaves the role intact.
_MAX_PENDING = 128
_pending: dict[str, tuple[Path, str, dict]] = {}


def track_placeholder(config_manager, name: str, role: dict) -> None:
    uid = get_character_uid(role)
    if uid is None:
        return
    if len(_pending) >= _MAX_PENDING:
        _pending.pop(next(iter(_pending)))
    path = Path(config_manager.get_runtime_config_path("characters.json"))
    _pending[uid] = (path, name, deepcopy(role))


def retain_profile(role: dict) -> None:
    """Revoke automatic cleanup before a save, including same-value writes."""
    uid = get_character_uid(role)
    if uid is not None:
        _pending.pop(uid, None)


def is_unchanged_placeholder(config_manager, name: str, role: dict) -> bool:
    uid = get_character_uid(role)
    if uid is None or uid not in _pending:
        return False
    path = Path(config_manager.get_runtime_config_path("characters.json"))
    if _pending[uid] != (path, name, role):
        # A subsequent undo must not re-enable cleanup after an observed change.
        retain_profile(role)
        return False
    return True
