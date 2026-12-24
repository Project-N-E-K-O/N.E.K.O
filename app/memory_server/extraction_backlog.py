"""Where fact extraction still has to start reading, kept across restarts.

Nothing is extracted while a synced version waits to be applied, and a blocked
deletion can wait days for the user's answer. The extraction loop's own cursors
live in memory, and with strong memory off there are none at all, so the start
of what is still unread is kept in ``cursors.json`` until it has been read.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from memory.cursors import (
    CURSOR_EXTRACTION_OWN_UNREAD_SINCE,
    CURSOR_EXTRACTION_OWN_UNREAD_UNTIL,
    CURSOR_EXTRACTION_UNREAD_SINCE,
)
from memory.recent import _await_recent_mutation_to_completion

from . import review, runtime

# A turn's row can be stored just before its turn time is taken.
_TURN_MARGIN = timedelta(minutes=1)
# Turn time of the latest turn put off, per character. Used under the cursor lock only.
_latest_put_off: dict[str, datetime] = {}
_LEAVE = object()


async def positions(name: str) -> tuple[datetime | None, tuple[datetime, datetime] | None]:
    """``(start, own)``: where unread messages start, and the stretch of the character's own lines still owed.

    Either is None when nothing is owed. Raises ``OSError`` when the file cannot be read.
    """
    store = runtime.cursor_store
    if store is None:
        return None, None
    cursors = await asyncio.to_thread(store.read_cursors, name)
    own = cursors.get(CURSOR_EXTRACTION_OWN_UNREAD_SINCE), cursors.get(CURSOR_EXTRACTION_OWN_UNREAD_UNTIL)
    return cursors.get(CURSOR_EXTRACTION_UNREAD_SINCE), own if None not in own else None


def forget(name: str) -> None:
    """Another character took over the name; what is kept on disk moved or went with the old one."""
    _latest_put_off.pop(name, None)


async def _update(name: str, change) -> None:
    store = runtime.cursor_store
    if store is None:
        return
    # A rename or deletion must not find its directory written again. One that starts now waits
    # for this write; one that finished while the model was busy only shows in the roster.
    with runtime.lifecycle_gate.periodic_write(name) as admitted:
        if admitted:
            if not await review.ais_character_periodic_write_admitted(name):
                raise RuntimeError("extraction_start_character_not_listed")
            await _await_recent_mutation_to_completion(store.update_cursors, name, change)


async def put_off(name: str, turn_at: datetime) -> None:
    """Remember a turn that could not be extracted; an earlier start already kept stands."""
    start = turn_at - _TURN_MARGIN

    def change(cursors):
        _latest_put_off[name] = max(turn_at, _latest_put_off.get(name, turn_at))
        cursors[CURSOR_EXTRACTION_UNREAD_SINCE] = min(start, cursors.get(CURSOR_EXTRACTION_UNREAD_SINCE, start))

    await _update(name, change)


async def read_up_to(name: str, position: datetime, *, more: bool, seen: datetime | None, own=_LEAVE) -> None:
    """The user pass has read everything before ``position``; ``more`` says later messages still wait.

    ``seen`` is the start the pass knew of. A different one was put off meanwhile
    and may lie before what the pass read, so it stands.

    ``own`` is the stretch of the character's own lines still owed, None once that
    pass is level. A caller that does not read them leaves what is kept alone.
    """

    def change(cursors):
        if own is None:
            cursors.pop(CURSOR_EXTRACTION_OWN_UNREAD_SINCE, None)
            cursors.pop(CURSOR_EXTRACTION_OWN_UNREAD_UNTIL, None)
        elif own is not _LEAVE:
            cursors[CURSOR_EXTRACTION_OWN_UNREAD_SINCE], cursors[CURSOR_EXTRACTION_OWN_UNREAD_UNTIL] = own
        if cursors.get(CURSOR_EXTRACTION_UNREAD_SINCE) != seen:
            return
        if more or _latest_put_off.get(name, position) > position:
            # A turn put off while this pass was running lies behind it and still counts.
            cursors[CURSOR_EXTRACTION_UNREAD_SINCE] = position
        else:
            _latest_put_off.pop(name, None)
            cursors.pop(CURSOR_EXTRACTION_UNREAD_SINCE, None)

    await _update(name, change)
