"""A lock on a file that the operating system takes back when its holder is gone.

Two things in nekobox belong to one process at a time: a block of ports, and
a run directory. A file that merely exists cannot say whether whoever made it
is still there, and working that out from a process id written into it is a
race: two processes can both decide the old holder is dead, and the second
then removes what the first has just put in its place.

The operating system's own file locks have neither problem. A lock goes to
one open file at a time, and it ends with the process that holds it, however
that process ends. So nothing is ever "left behind", and nothing has to be
taken over.

The lock file itself is never removed. Removing it would let two processes
lock two different files that happen to carry the same name.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

#: Where in the file the lock sits: far past the note at its start. On Windows
#: a locked range cannot be read through another handle, and the note is there
#: to be read.
_LOCK_OFFSET = 1 << 30


def _lock(descriptor: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(descriptor, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        # flock, not lockf: it belongs to the open file, so a second attempt
        # from the same process is refused like one from any other.
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(descriptor: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(descriptor, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(descriptor, fcntl.LOCK_UN)


class HeldLock:
    """A lock this process holds. It is given up by :meth:`release`, or by the process ending."""

    def __init__(self, path: Path, descriptor: int) -> None:
        self.path = path
        self._descriptor: int | None = descriptor

    @property
    def held(self) -> bool:
        return self._descriptor is not None

    def release(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is None:
            return
        try:
            _unlock(descriptor)
        except OSError:
            pass  # closing the file gives the lock up as well
        finally:
            os.close(descriptor)


def try_hold(path: Path, *, note: dict[str, Any] | None = None) -> HeldLock | None:
    """Take the lock on ``path`` without waiting. None when someone else holds it.

    ``note`` is written into the file once the lock is held, for whoever
    wonders who has it; nothing depends on it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
    try:
        if not _lock(descriptor):
            os.close(descriptor)
            return None
        if note is not None:
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.ftruncate(descriptor, 0)
            os.write(descriptor, json.dumps(note, ensure_ascii=False).encode("utf-8"))
    except BaseException:
        os.close(descriptor)
        raise
    return HeldLock(path, descriptor)


def read_note(path: Path) -> dict[str, Any]:
    """What the holder of ``path`` wrote about itself; empty when there is nothing to read."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


__all__ = ["HeldLock", "read_note", "try_hold"]
