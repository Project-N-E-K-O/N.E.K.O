"""Locked read-modify-write for JSON config files.

Several call sites used to do ``load_json_config -> edit -> save_json_config``
without excluding each other.  When two of them interleave, the later writer
saves its stale snapshot and silently drops the other writer's change.  This
module is the single entry point that serializes the whole read/mutate/write
sequence per file and delegates the underlying locking and persistence to
:mod:`utils.config_manager.mutation_service`.

Locking model (see ``.agent/rules/neko-guide.md``, "single process + zero
event-loop blocking"):

* One ``threading.Lock`` per filename covers both the synchronous startup
  path and the async request path.  The async variant hands the *entire*
  locked section to ``asyncio.to_thread``, so the lock is only ever acquired
  inside a worker thread: it is never held across an ``await`` and never
  blocks the event loop.
* The critical section is pure disk IO plus an in-memory mutator.  Slow work
  (network probes, cross-server HTTP calls) must stay outside: compute the
  result first, then apply it here against the freshly read file.
* Cloud-save maintenance is enforced by the manager's write fence, a plain
  mode check.  ``cloudsave_writable_transaction`` is intentionally not used:
  an in-process restore holds its process guard for the whole restore, so a
  writer would queue behind it and then apply a pre-restore snapshot.
* A missing file starts from ``{}``.  A file that exists but cannot be read
  or parsed, or whose top level is not an object, raises and is left
  untouched -- it is never replaced by a partial document.

The guarantee is in-process only.  A second process writing the same file
is not covered.
"""

from __future__ import annotations

from typing import Any, Callable, TypeVar

from .mutation_service import (
    _HELD_JSON_FILES as _held,
    _JSON_FILE_LOCKS as _LOCKS,
    _JSON_FILE_LOCKS_GUARD as _LOCKS_GUARD,
    get_mutation_service,
    json_config_lock,
    json_config_read_lock,
    json_values_equal,
    load_json_config_for_update,
    load_json_config_snapshot,
    loaded_from_fallback as _loaded_from_fallback,
    run_async_mutation,
)

T = TypeVar("T")

__all__ = [
    "_LOCKS",
    "_LOCKS_GUARD",
    "_held",
    "_loaded_from_fallback",
    "aupdate_json_config",
    "json_config_lock",
    "json_config_read_lock",
    "json_values_equal",
    "load_json_config_for_update",
    "load_json_config_snapshot",
    "update_json_config",
]


def update_json_config(manager: Any, filename: str, mutator: Callable[[dict], T]) -> T:
    """Atomically read ``filename``, let ``mutator`` edit it in place, then save.

    ``mutator`` receives the current document and must be synchronous and
    quick; it must not touch the same file again.  Its return value is
    returned.  The file is written when the document changed, or when it was
    read from the bundled project fallback (so the user-owned runtime copy is
    materialized).  If ``mutator`` raises, nothing is written.

    A write goes through ``save_json_config``'s cloud-save fence.  A no-op
    update runs the same fence (when the manager has one), so a maintenance-mode
    request is refused instead of reporting a success a restore would undo.
    Both are plain mode checks that never wait on an active restore.
    """
    return get_mutation_service(manager).update_json(filename, mutator)


async def aupdate_json_config(manager: Any, filename: str, mutator: Callable[[dict], T]) -> T:
    """Async twin of :func:`update_json_config`; the locked section runs in a worker thread.

    Cancelling the caller cannot stop a worker that is already reading or
    writing, so cancellation is held back until that worker finishes.  This
    keeps any request-level lock the caller holds (``async with ...``) until
    the write has really landed or failed.
    """
    return await run_async_mutation(update_json_config, manager, filename, mutator, shield_cancel=True)
