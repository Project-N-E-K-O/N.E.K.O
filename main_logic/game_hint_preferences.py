"""A local opt-out for unsolicited game tips, independent of hobby creation."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from utils.file_utils import atomic_write_text


# Only games with a built-in automatic guide may store this choice.
_FILES = {"badminton": "badminton.off"}
_DISABLED = "off\n"


def _marker(identity: tuple[Path, str] | None, game_id: str) -> Path | None:
    if not isinstance(identity, tuple) or len(identity) != 2 or not isinstance(game_id, str):
        return None
    root, uid = identity
    if not isinstance(root, Path) or not root.is_absolute() or not isinstance(uid, str) or not uid.strip():
        return None
    filename = _FILES.get(game_id)
    if filename is None:
        return None
    return root / "game_hints" / sha256(uid.encode()).hexdigest() / filename


def read(identity: tuple[Path, str] | None, game_id: str) -> bool | None:
    """True means tips are disabled. Unknown state is distinct from the default."""
    if isinstance(game_id, str) and game_id not in _FILES:
        return False
    try:
        path = _marker(identity, game_id)
        if path is None:
            return None
        return True if path.read_text(encoding="ascii") == _DISABLED else None
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return None


class _Superseded(Exception):
    """The proposed change expired before publication."""


def set(
    identity: tuple[Path, str] | None, game_id: str, disabled: bool, *, authorized: Callable[[], bool] | None = None,
) -> bool | None:
    """Return True on commit, False on failure, None for a withdrawn change."""
    def check_current():
        if authorized is not None and authorized() is not True:
            raise _Superseded

    if type(disabled) is not bool:
        return False
    try:
        path = _marker(identity, game_id)
        if path is None:
            return False
        # A saved choice changes at the final replace/unlink. The controller
        # can change during staging, fsync, or backoff between attempts.
        check_current()
        if disabled:
            atomic_write_text(path, _DISABLED, encoding="ascii", before_replace=check_current)
        else:
            path.unlink(missing_ok=True)
        return True
    except _Superseded:
        return None
    except (OSError, ValueError):
        return False
