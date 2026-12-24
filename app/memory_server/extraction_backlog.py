"""Where fact extraction still has to start reading, kept across restarts.

Nothing is extracted while a synced version waits to be applied, and a blocked
deletion can wait days for the user's answer. The extraction loop's own cursor
lives in memory, and with strong memory off there is none at all, so the start
of what is still unread is kept in ``cursors.json`` until it has been read.
"""

from __future__ import annotations

from datetime import datetime

from memory.cursors import CURSOR_EXTRACTION_UNREAD_SINCE
from memory.recent import _await_recent_mutation_to_completion

from . import runtime


async def unread_since(name: str) -> datetime | None:
    """The start of the messages still to be read, or None when nothing is owed."""
    store = runtime.cursor_store
    return await store.aget_cursor(name, CURSOR_EXTRACTION_UNREAD_SINCE) if store is not None else None


async def keep_unread(name: str, start: datetime) -> None:
    """Remember that messages from ``start`` on are unread; an earlier start already kept stands."""
    known = await unread_since(name)
    if known is None or start < known:
        await read_up_to(name, start)


async def read_up_to(name: str, position: datetime | None) -> None:
    """Move the start to ``position``; None says everything has been read."""
    store = runtime.cursor_store
    if store is None or await unread_since(name) == position:
        return
    # A rename or deletion must not find its directory written again.
    with runtime.lifecycle_gate.periodic_write(name) as admitted:
        if not admitted:
            return
        if position is None:
            await _await_recent_mutation_to_completion(store.clear_cursor, name, CURSOR_EXTRACTION_UNREAD_SINCE)
        else:
            await _await_recent_mutation_to_completion(store.set_cursor, name, CURSOR_EXTRACTION_UNREAD_SINCE, position)
