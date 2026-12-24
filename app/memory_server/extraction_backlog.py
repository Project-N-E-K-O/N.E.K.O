"""Where fact extraction still has to start reading, kept across restarts.

Nothing is extracted while a synced version waits to be applied, and a blocked
deletion can wait days for the user's answer. The extraction loop's own cursors
live in memory, and with strong memory off there are none at all, so the start
of what is still unread is kept in ``cursors.json`` until it has been read.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from memory.cursors import CURSOR_EXTRACTION_OWN_UNREAD_SINCE, CURSOR_EXTRACTION_UNREAD_SINCE
from memory.recent import _await_recent_mutation_to_completion

from . import runtime

# A turn's row can be stored just before its turn time is taken.
_TURN_MARGIN = timedelta(minutes=1)
# Turn time of the latest turn put off, per character. Used under the cursor lock only.
_latest_put_off: dict[str, datetime] = {}


async def unread_since(name: str) -> datetime | None:
    """The start of the messages still to be read, or None when nothing is owed."""
    store = runtime.cursor_store
    return await store.aget_cursor(name, CURSOR_EXTRACTION_UNREAD_SINCE) if store is not None else None


async def own_lines_unread_since(name: str) -> datetime | None:
    """Where the pass over the character's own lines stands, when it is behind the user pass."""
    store = runtime.cursor_store
    return await store.aget_cursor(name, CURSOR_EXTRACTION_OWN_UNREAD_SINCE) if store is not None else None


async def _update(name: str, change) -> None:
    store = runtime.cursor_store
    if store is None:
        return
    # A rename or deletion must not find its directory written again.
    with runtime.lifecycle_gate.periodic_write(name) as admitted:
        if admitted:
            await _await_recent_mutation_to_completion(store.update_cursors, name, change)


async def put_off(name: str, turn_at: datetime) -> None:
    """Remember a turn that could not be extracted; an earlier start already kept stands."""
    start = turn_at - _TURN_MARGIN

    def change(cursors):
        _latest_put_off[name] = max(turn_at, _latest_put_off.get(name, turn_at))
        cursors[CURSOR_EXTRACTION_UNREAD_SINCE] = min(start, cursors.get(CURSOR_EXTRACTION_UNREAD_SINCE, start))

    await _update(name, change)


async def read_up_to(name: str, position: datetime, *, more: bool, seen: datetime | None) -> None:
    """The user pass has read everything before ``position``; ``more`` says later messages still wait.

    ``seen`` is the start the pass knew of. A different one was put off meanwhile
    and may lie before what the pass read, so it stands.
    """

    def change(cursors):
        if cursors.get(CURSOR_EXTRACTION_UNREAD_SINCE) != seen:
            return
        if more or _latest_put_off.get(name, position) > position:
            # A turn put off while this pass was running lies behind it and still counts.
            cursors[CURSOR_EXTRACTION_UNREAD_SINCE] = position
            return
        _latest_put_off.pop(name, None)
        cursors.pop(CURSOR_EXTRACTION_UNREAD_SINCE, None)
        cursors.pop(CURSOR_EXTRACTION_OWN_UNREAD_SINCE, None)

    await _update(name, change)


async def keep_positions(name: str, user_pass: datetime, own_pass: datetime | None, *, seen: datetime | None) -> None:
    """Both passes of the extraction loop, while either still has messages to read (``seen`` as above)."""

    def change(cursors):
        if cursors.get(CURSOR_EXTRACTION_UNREAD_SINCE) == seen:
            cursors[CURSOR_EXTRACTION_UNREAD_SINCE] = user_pass
        if own_pass is None:
            cursors.pop(CURSOR_EXTRACTION_OWN_UNREAD_SINCE, None)
        else:
            cursors[CURSOR_EXTRACTION_OWN_UNREAD_SINCE] = own_pass

    await _update(name, change)
