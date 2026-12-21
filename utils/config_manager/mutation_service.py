# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unified configuration mutation service for ``utils.config_manager``.

Centralizes atomic JSON writes, concurrency serialization, explicit lock
ordering, cloud-save write-fence enforcement, read-cache invalidation,
rollback-on-error semantics, retried startup migrations, and cancellation-safe
``save_*`` / ``asave_*`` async duals (offloaded via ``asyncio.to_thread``).

Lock hierarchy (acquire strictly top-down; never nest across domains):

1. Async request-level locks (e.g. ``character_config_mutation_lock`` in
   ``utils.character_memory``) -- coroutine-level only, never hold a sync
   persistence lock across an ``await``; async writes shield the worker thread
   so cancellation never drops the request lock before persistence settles.
2. Per-domain persistence locks (acquired inside worker threads for async
   callers or directly on sync startup paths):
   - ``json_file:<filename>``: non-reentrant ``threading.Lock`` per filename,
     paired with thread-local reentrancy detection that raises ``RuntimeError``
     immediately on nested updates or snapshot reads inside a mutator.
   - ``characters``: ``_characters_reload_lock`` (``RLock``, outer) ->
     ``_characters_cache_lock`` (``Lock``, inner).
   - ``voice_storage``: ``VOICE_STORAGE_LOCK`` (``RLock``).
   - ``workshop``: ``_workshop_config_lock`` (``RLock``, outer) ->
     ``_last_good_workshop_config_lock`` (``Lock``, inner).
   - ``root_state``: ``root_state_transaction()`` (``utils.root_state_lock``).
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import json
import os
import sys
import threading
import time
import weakref
from contextlib import AbstractContextManager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from utils.file_utils import atomic_write_json
from utils.root_state_lock import root_state_transaction

from ._shared import logger

T = TypeVar("T")

LOCK_ORDER: tuple[str, ...] = (
    "async_request_lock",
    "json_file",
    "characters_reload -> characters_cache",
    "voice_storage",
    "workshop_config -> last_good_workshop_config",
    "root_state",
)

class _ForkSafeLock:
    """Identity-preserving ``threading.Lock`` wrapper resettable in-place after POSIX ``fork()``.

    Tracks the acquiring thread id so if the holding thread itself ever calls
    ``os.fork()`` (forbidden by contract inside mutation critical sections, but
    defended here), the child re-acquires the replacement lock so exiting the
    parent's ``with`` block does not raise ``RuntimeError``.
    """

    __slots__ = ("_lock", "_owner_tid", "__weakref__")

    def __init__(self) -> None:
        """Create an unlocked underlying ``threading.Lock``."""
        self._lock = threading.Lock()
        self._owner_tid: int | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        """Acquire the underlying lock."""
        acquired = self._lock.acquire(blocking, timeout)
        if acquired:
            self._owner_tid = threading.get_ident()
        return acquired

    def release(self) -> None:
        """Release the underlying lock."""
        if self._owner_tid == threading.get_ident():
            self._owner_tid = None
        self._lock.release()

    def locked(self) -> bool:
        """Return whether the underlying lock is currently held."""
        return self._lock.locked()

    def __enter__(self) -> bool:
        """Enter the context manager by acquiring the underlying lock."""
        return self.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Exit the context manager by releasing the underlying lock."""
        self.release()

    def _reset_after_fork(self) -> None:
        """Replace the underlying lock in-place in a POSIX forked child."""
        held_by_current = self._owner_tid == threading.get_ident()
        self._lock = threading.Lock()
        self._owner_tid = None
        if held_by_current:
            self.acquire()

    def __repr__(self) -> str:
        """Return a readable representation including the wrapped lock."""
        return f"<_ForkSafeLock wrapping {self._lock!r}>"


class _ForkSafeRLock:
    """Identity-preserving ``threading.RLock`` wrapper resettable in-place after POSIX ``fork()``.

    Tracks owner thread id and reentrant hold depth so if the holding thread
    itself ever calls ``os.fork()``, the child re-acquires the fresh lock to
    the same depth before returning to any enclosing ``with`` blocks.
    """

    __slots__ = ("_lock", "_owner_tid", "_depth", "__weakref__")

    def __init__(self) -> None:
        """Create an unlocked underlying ``threading.RLock``."""
        self._lock = threading.RLock()
        self._owner_tid: int | None = None
        self._depth: int = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        """Acquire the underlying reentrant lock."""
        acquired = self._lock.acquire(blocking, timeout)
        if acquired:
            self._owner_tid = threading.get_ident()
            self._depth += 1
        return acquired

    def release(self) -> None:
        """Release the underlying reentrant lock."""
        tid = threading.get_ident()
        if self._owner_tid == tid and self._depth > 0:
            self._depth -= 1
            if self._depth == 0:
                self._owner_tid = None
        self._lock.release()

    def __enter__(self) -> bool:
        """Enter the context manager by acquiring the underlying reentrant lock."""
        return self.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Exit the context manager by releasing the underlying reentrant lock."""
        self.release()

    def _reset_after_fork(self) -> None:
        """Replace the underlying reentrant lock in-place in a POSIX forked child."""
        held_depth = self._depth if self._owner_tid == threading.get_ident() else 0
        self._lock = threading.RLock()
        self._owner_tid = None
        self._depth = 0
        for _ in range(held_depth):
            self.acquire()

    def __repr__(self) -> str:
        """Return a readable representation including the wrapped reentrant lock."""
        return f"<_ForkSafeRLock wrapping {self._lock!r}>"


# Per-filename non-reentrant locks shared with json_update.py.
_JSON_FILE_LOCKS: dict[str, _ForkSafeLock] = {}
_JSON_FILE_LOCKS_GUARD = _ForkSafeLock()
# Track filenames actively mutated by the current thread so nested update or
# snapshot-read calls fail loudly instead of deadlocking or losing updates.
_HELD_JSON_FILES = threading.local()

# Guards lazy service attachment and lazy per-manager lock initialization on
# bare __new__ instances that bypass ConfigManager.__init__. Uses a reentrant
# fork-safe lock so weakref GC eviction callbacks triggered on the same thread
# while holding the guard never self-deadlock.
_SERVICE_INIT_GUARD = _ForkSafeRLock()

# Leaf guard and weak registry for per-manager/per-file fork-safe locks so
# POSIX fork() resets them in-place without retaining dead manager instances.
_TRACKED_LOCKS_GUARD = _ForkSafeRLock()
_TRACKED_FORK_SAFE_LOCKS: weakref.WeakSet[Any] = weakref.WeakSet()

# Single process-wide lock serializing voice_storage.json read-modify-write
# operations (re-exported by imported_voices.py as VOICE_STORAGE_LOCK).
VOICE_STORAGE_LOCK = _ForkSafeRLock()

# Fallback service registries for managers that reject setattr (e.g. __slots__
# classes without a _config_mutation_service slot). Managers supporting weak
# references are stored in _FALLBACK_SERVICES_WEAK and auto-evicted on GC;
# pure __slots__ managers without __weakref__ use a bounded strong map so
# repeated get_mutation_service() calls still share one service and lock set.
_FALLBACK_SERVICES_WEAK: dict[int, tuple[weakref.ref[Any], ConfigMutationService]] = {}
_FALLBACK_SERVICES_STRONG: dict[int, ConfigMutationService] = {}
_MAX_STRONG_FALLBACK_SERVICES = 256


def _reset_mutation_locks_after_fork() -> None:
    """Reset module-level mutation locks in-place in a POSIX forked child.

    Callers must not invoke ``os.fork()`` while holding any config mutation
    lock. As defense-in-depth, each ``_ForkSafeLock`` / ``_ForkSafeRLock``
    preserves object identity (for callers that imported ``VOICE_STORAGE_LOCK``
    or guard locks by value), clears locks held by dead parent threads, and
    re-acquires the replacement lock to the same depth if the forking thread
    itself held it so exiting enclosing ``with`` blocks never raises
    ``RuntimeError``.
    """
    _JSON_FILE_LOCKS.clear()
    _JSON_FILE_LOCKS_GUARD._reset_after_fork()
    _HELD_JSON_FILES.__dict__.clear()
    _SERVICE_INIT_GUARD._reset_after_fork()
    _TRACKED_LOCKS_GUARD._reset_after_fork()
    VOICE_STORAGE_LOCK._reset_after_fork()
    for tracked_lock in list(_TRACKED_FORK_SAFE_LOCKS):
        tracked_lock._reset_after_fork()
    _FALLBACK_SERVICES_WEAK.clear()
    _FALLBACK_SERVICES_STRONG.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_mutation_locks_after_fork)


@dataclass(frozen=True)
class RetryMutationOutcome:
    """Outcome of a retried locked JSON mutation."""

    succeeded: bool
    result: Any = None


def create_fork_safe_lock() -> _ForkSafeLock:
    """Create a ``_ForkSafeLock`` registered for POSIX ``fork()`` in-place reset."""
    lock = _ForkSafeLock()
    with _TRACKED_LOCKS_GUARD:
        _TRACKED_FORK_SAFE_LOCKS.add(lock)
    return lock


def create_fork_safe_rlock() -> _ForkSafeRLock:
    """Create a ``_ForkSafeRLock`` registered for POSIX ``fork()`` in-place reset."""
    lock = _ForkSafeRLock()
    with _TRACKED_LOCKS_GUARD:
        _TRACKED_FORK_SAFE_LOCKS.add(lock)
    return lock


def get_voice_storage_lock() -> _ForkSafeRLock:
    """Return the process-wide reentrant lock guarding ``voice_storage.json`` RMW."""
    return VOICE_STORAGE_LOCK


def json_config_lock(filename: str) -> _ForkSafeLock:
    """Return the process-wide lock that serializes updates of ``filename``."""
    with _JSON_FILE_LOCKS_GUARD:
        lock = _JSON_FILE_LOCKS.get(filename)
        if lock is None:
            lock = _JSON_FILE_LOCKS[filename] = create_fork_safe_lock()
        return lock


def json_values_equal(a: Any, b: Any) -> bool:
    """Compare as serialized JSON, so ``1`` / ``True`` / ``1.0`` stay distinct.

    Plain ``==`` treats ``True == 1``; repairing a legacy ``1`` to ``True``
    would then look like a no-op and never reach the disk.
    """
    try:
        return json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(
            b, sort_keys=True, ensure_ascii=False
        )
    except (TypeError, ValueError):
        return False


def validate_json_object(filename: str, data: Any) -> dict:
    """Validate that a parsed JSON configuration document has an object root."""
    if not isinstance(data, dict):
        raise ValueError(f"{filename} top-level value is not a JSON object")
    return data


def load_json_config_for_update(manager: Any, filename: str) -> dict:
    """Read ``filename`` for a write: only a missing file defaults to ``{}``.

    ``default_value`` is deliberately not passed: the loader would turn a parse
    or permission error into the default, and the caller would then overwrite
    the damaged file with a near-empty document.
    """
    try:
        data = manager.load_json_config(filename)
    except FileNotFoundError:
        return {}
    return validate_json_object(filename, data)


def loaded_from_fallback(manager: Any, filename: str) -> bool:
    """Whether the document came from the bundled project copy, not the runtime root.

    ``load_json_config`` falls back to ``project_config_dir`` while the runtime
    file is missing; ``save_json_config`` always writes the runtime copy. An
    explicit update must materialize that user-owned copy even when nothing
    changed, or a later app update to the bundled file would silently change
    what the user just saved.
    """
    get_source = getattr(manager, "get_config_path", None)
    get_runtime = getattr(manager, "get_runtime_config_path", None)
    if get_source is None or get_runtime is None:
        return False
    if Path(get_runtime(filename)).exists():
        return False
    return Path(get_source(filename)).exists()


@contextmanager
def json_config_read_lock(filename: str) -> Iterator[None]:
    """Hold ``filename``'s update lock around a read that decides on it.

    The lock is not reentrant, so taking it from inside the file's own mutator
    raises immediately instead of deadlocking.
    """
    held: set[str] = _HELD_JSON_FILES.__dict__.setdefault("filenames", set())
    if filename in held:
        raise RuntimeError(f"snapshot read of {filename} from inside its own mutator")
    with json_config_lock(filename):
        yield


def load_json_config_snapshot(manager: Any, filename: str) -> dict:
    """Run :func:`load_json_config_for_update` under the file's update lock."""
    with json_config_read_lock(filename):
        return load_json_config_for_update(manager, filename)


async def run_async_mutation(
    func: Callable[..., T],
    *args: Any,
    shield_cancel: bool = True,
    **kwargs: Any,
) -> T:
    """Execute a synchronous config mutation in a worker thread without blocking the loop.

    When ``shield_cancel`` is True (the default), caller cancellation waits for
    the in-flight worker thread to finish before re-raising ``CancelledError``.
    This prevents callers holding coroutine-level request locks (``async with``)
    from releasing those locks while the disk write is still in progress.
    """
    if not shield_cancel:
        return await asyncio.to_thread(func, *args, **kwargs)

    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    func_call = functools.partial(ctx.run, func, *args, **kwargs)
    completion: asyncio.Future[T] = loop.create_future()

    def _finish_ok(value: T) -> None:
        if not completion.done():
            completion.set_result(value)

    def _finish_err(exc: BaseException) -> None:
        if not completion.done():
            completion.set_exception(exc)

    def _thread_entry() -> None:
        try:
            value = func_call()
        except BaseException as exc:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_finish_err, exc)
        else:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_finish_ok, value)

    # Submit directly to the default executor so there is no wrapper asyncio.Task
    # that a bulk cancellation of asyncio.all_tasks() can mark done before the
    # worker thread actually returns.
    executor_fut = loop.run_in_executor(None, _thread_entry)
    try:
        return await asyncio.shield(completion)
    except asyncio.CancelledError:
        while not completion.done():
            try:
                await asyncio.wait({completion})
            except asyncio.CancelledError:
                continue
        if not completion.cancelled():
            # Retrieve any worker exception so the event loop does not emit an
            # unretrieved-exception warning after cancellation propagates.
            completion.exception()
        raise
    finally:
        if executor_fut.done() and not executor_fut.cancelled():
            executor_fut.exception()


def _file_signature(path: str | os.PathLike[str]) -> tuple[int, int]:
    """Return ``(st_mtime_ns, st_size)`` for cache invalidation checks."""
    stat_result = os.stat(path)
    return (stat_result.st_mtime_ns, stat_result.st_size)


class ConfigMutationService:
    """Cohesive mutation coordinator for a single ``ConfigManager`` instance."""

    def __init__(self, manager: Any, *, _weak_manager: bool = False) -> None:
        """Bind the mutation service to ``manager``."""
        if _weak_manager:
            self._manager_ref: weakref.ref[Any] | None = weakref.ref(manager)
            self._manager_obj: Any = None
        else:
            self._manager_ref = None
            self._manager_obj = manager
        self._fallback_locks: dict[str, Any] = {}

    @property
    def _manager(self) -> Any:
        if self._manager_ref is not None:
            resolved = self._manager_ref()
            if resolved is None:
                raise ReferenceError("underlying ConfigManager has been garbage-collected")
            return resolved
        return self._manager_obj

    @property
    def manager(self) -> Any:
        """Return the underlying config manager bound to this service."""
        return self._manager

    # ------------------------------------------------------------------
    # Write fence, validation, and lock helpers
    # ------------------------------------------------------------------

    def assert_writable(
        self,
        target: str,
        *,
        operation: str = "save",
        bypass_write_fence: bool = False,
    ) -> None:
        """Enforce the cloud-save write fence without queuing behind a restore.

        Uses ``assert_cloudsave_writable`` (a plain mode check) rather than
        ``cloudsave_writable_transaction`` so a concurrent in-process restore
        rejects mutations immediately instead of letting stale snapshots queue.
        """
        if bypass_write_fence:
            return
        from utils.cloudsave_runtime import assert_cloudsave_writable

        assert_cloudsave_writable(self._manager, operation=operation, target=target)

    @staticmethod
    def validate_json_object(filename: str, data: Any) -> dict:
        """Ensure ``data`` is a JSON object root (``dict``)."""
        return validate_json_object(filename, data)

    def _get_or_create_manager_lock(self, attr_name: str, factory: Callable[[], Any]) -> Any:
        """Return ``manager.<attr_name>``, lazily creating it once on bare ``__new__`` instances."""
        lock = getattr(self._manager, attr_name, None)
        if lock is not None:
            return lock
        fallback = self._fallback_locks.get(attr_name)
        if fallback is not None:
            return fallback
        with _SERVICE_INIT_GUARD:
            lock = getattr(self._manager, attr_name, None)
            if lock is not None:
                return lock
            fallback = self._fallback_locks.get(attr_name)
            if fallback is not None:
                return fallback
            lock = factory()
            try:
                setattr(self._manager, attr_name, lock)
            except (AttributeError, TypeError):
                self._fallback_locks[attr_name] = lock
        return lock

    def json_file_lock(self, filename: str) -> _ForkSafeLock:
        """Return the process-wide lock serializing mutations for ``filename``."""
        return json_config_lock(filename)

    def json_read_lock(self, filename: str) -> AbstractContextManager[None]:
        """Return a context manager holding ``filename``'s update lock for reads."""
        return json_config_read_lock(filename)

    def voice_storage_lock(self) -> _ForkSafeRLock:
        """Return the process-wide reentrant lock for ``voice_storage.json``."""
        return get_voice_storage_lock()

    def characters_reload_lock(self) -> _ForkSafeRLock:
        """Return the manager's outer ``_characters_reload_lock`` (lazy-safe)."""
        return self._get_or_create_manager_lock("_characters_reload_lock", create_fork_safe_rlock)

    def characters_cache_lock(self) -> _ForkSafeLock:
        """Return the manager's inner ``_characters_cache_lock`` (lazy-safe)."""
        return self._get_or_create_manager_lock("_characters_cache_lock", create_fork_safe_lock)

    def workshop_config_lock(self) -> threading.RLock:
        """Return the manager's outer ``_workshop_config_lock`` (lazy-safe)."""
        accessor = getattr(self._manager, "workshop_config_lock", None)
        if callable(accessor):
            try:
                lock = accessor()
                if lock is not None:
                    return lock
            except AttributeError:
                # Bare __new__ instances without _workshop_config_lock fall back to lazy lock creation.
                pass
        return self._get_or_create_manager_lock("_workshop_config_lock", threading.RLock)

    def workshop_last_good_lock(self) -> threading.Lock:
        """Return the manager's inner ``_last_good_workshop_config_lock`` (lazy-safe)."""
        return self._get_or_create_manager_lock("_last_good_workshop_config_lock", threading.Lock)

    # ------------------------------------------------------------------
    # Atomic JSON writes and locked read-modify-write
    # ------------------------------------------------------------------

    def write_json_atomic(
        self,
        path: str | os.PathLike[str],
        data: Any,
        *,
        target: str | None = None,
        indent: int = 2,
        ensure_ascii: bool = False,
        bypass_write_fence: bool = False,
        ensure_dir: bool = True,
        invalidate_cache: bool = True,
        writer: Callable[..., Any] | None = None,
    ) -> None:
        """Check write fence, ensure config dir, write JSON atomically, and invalidate cache."""
        if target is not None:
            self.assert_writable(
                target,
                operation="save",
                bypass_write_fence=bypass_write_fence,
            )
        if ensure_dir:
            ensure_config_directory = getattr(self._manager, "ensure_config_directory", None)
            if callable(ensure_config_directory):
                ensure_config_directory()

        write_fn = writer if writer is not None else atomic_write_json
        try:
            write_fn(path, data, ensure_ascii=ensure_ascii, indent=indent)
        finally:
            if invalidate_cache:
                from utils.config_manager import read_cache

                read_cache.invalidate(path)

    def save_json_config(
        self,
        filename: str,
        data: Any,
        *,
        bypass_write_fence: bool = False,
        writer: Callable[..., Any] | None = None,
    ) -> None:
        """Atomically save a JSON config under ``config_dir`` and invalidate ``read_cache``."""
        self.assert_writable(
            filename,
            operation="save",
            bypass_write_fence=bypass_write_fence,
        )
        self._manager.ensure_config_directory()
        config_path = Path(self._manager.config_dir) / filename
        try:
            self.write_json_atomic(
                config_path,
                data,
                target=None,
                indent=2,
                ensure_ascii=False,
                bypass_write_fence=True,
                ensure_dir=False,
                invalidate_cache=True,
                writer=writer,
            )
        except Exception as exc:
            print(f"Error saving {filename}: {exc}", file=sys.stderr)
            raise

    async def asave_json_config(
        self,
        filename: str,
        data: Any,
        *,
        bypass_write_fence: bool = False,
    ) -> None:
        """Async dual of :meth:`save_json_config` executed off the event loop."""
        save_fn = getattr(self._manager, "save_json_config", None)
        if not callable(save_fn):
            save_fn = self.save_json_config
        kwargs: dict[str, Any] = {}
        if bypass_write_fence:
            kwargs["bypass_write_fence"] = True
        await run_async_mutation(save_fn, filename, data, **kwargs)

    def read_json_snapshot(self, filename: str) -> dict:
        """Read ``filename`` under its update lock so it never races ``os.replace``."""
        return load_json_config_snapshot(self._manager, filename)

    def update_json(self, filename: str, mutator: Callable[[dict], T]) -> T:
        """Atomically read ``filename``, let ``mutator`` edit it in place, then save.

        If ``mutator`` raises, nothing is written to disk and the file lock is
        released cleanly. No-op updates still run ``assert_json_config_writable``
        so maintenance mode is never masked as a false success.
        """
        held: set[str] = _HELD_JSON_FILES.__dict__.setdefault("filenames", set())
        if filename in held:
            raise RuntimeError(f"nested update of {filename} from inside its own mutator")
        with json_config_lock(filename):
            held.add(filename)
            try:
                data = load_json_config_for_update(self._manager, filename)
                before = deepcopy(data)
                result = mutator(data)
                if not json_values_equal(data, before) or loaded_from_fallback(self._manager, filename):
                    self._manager.save_json_config(filename, data)
                else:
                    assert_writable = getattr(self._manager, "assert_json_config_writable", None)
                    if callable(assert_writable):
                        assert_writable(filename)
                return result
            finally:
                held.discard(filename)

    async def aupdate_json(self, filename: str, mutator: Callable[[dict], T]) -> T:
        """Async dual of :meth:`update_json` with cancellation shielding."""
        return await run_async_mutation(self.update_json, filename, mutator, shield_cancel=True)

    async def run_async(
        self,
        func: Callable[..., T],
        *args: Any,
        shield_cancel: bool = True,
        **kwargs: Any,
    ) -> T:
        """Execute a synchronous config mutation off the event loop with cancellation shielding."""
        return await run_async_mutation(
            func,
            *args,
            shield_cancel=shield_cancel,
            **kwargs,
        )

    def mutate_with_retry(
        self,
        operation: Callable[[], T],
        *,
        attempts: int = 3,
        retry_delay_s: float = 0.1,
        sleep_fn: Callable[[float], Any] | None = None,
        abort_exceptions: tuple[type[BaseException], ...] = (),
        on_abort: Callable[[Exception], None] | None = None,
        on_os_error: Callable[[int, int, OSError], None] | None = None,
        on_maintenance: Callable[[Exception], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> RetryMutationOutcome:
        """Run a synchronous mutation with bounded retry on transient ``OSError``.

        Exceptions listed in ``abort_exceptions`` are checked before ``OSError``
        so specific ``OSError`` subclasses (such as ``FileNotFoundError`` or
        ``filelock.Timeout``) abort immediately without retrying.
        """
        if attempts < 1:
            raise ValueError("attempts must be >= 1")
        sleeper = sleep_fn if sleep_fn is not None else time.sleep
        for attempt in range(attempts):
            try:
                result = operation()
            except Exception as exc:
                if abort_exceptions and isinstance(exc, abort_exceptions):
                    if on_abort is not None:
                        on_abort(exc)
                    return RetryMutationOutcome(False)
                if isinstance(exc, OSError):
                    if on_os_error is not None:
                        on_os_error(attempt + 1, attempts, exc)
                    if attempt == attempts - 1:
                        return RetryMutationOutcome(False)
                    sleeper(retry_delay_s * (attempt + 1))
                    continue
                from utils.cloudsave_runtime import MaintenanceModeError

                if isinstance(exc, MaintenanceModeError):
                    if on_maintenance is not None:
                        on_maintenance(exc)
                    return RetryMutationOutcome(False)
                if on_error is not None:
                    on_error(exc)
                return RetryMutationOutcome(False)
            return RetryMutationOutcome(True, result)
        return RetryMutationOutcome(False)

    def update_json_with_retry(
        self,
        filename: str,
        mutator: Callable[[dict], T],
        *,
        attempts: int = 3,
        retry_delay_s: float = 0.1,
        updater: Callable[[Any, str, Callable[[dict], T]], T] | None = None,
        sleep_fn: Callable[[float], Any] | None = None,
        on_os_error: Callable[[int, int, OSError], None] | None = None,
        on_maintenance: Callable[[Exception], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> RetryMutationOutcome:
        """Run a locked JSON update with bounded retry on transient ``OSError``.

        Used by startup migrations that may encounter brief Windows antivirus
        or Explorer sharing locks during ``os.replace``. Non-``OSError``
        failures (corrupt JSON, non-dict root, cloud-save maintenance mode) are
        never retried so files remain untouched.
        """
        def _run_once() -> T:
            if updater is not None:
                return updater(self._manager, filename, mutator)
            return self.update_json(filename, mutator)

        return self.mutate_with_retry(
            _run_once,
            attempts=attempts,
            retry_delay_s=retry_delay_s,
            sleep_fn=sleep_fn,
            on_os_error=on_os_error,
            on_maintenance=on_maintenance,
            on_error=on_error,
        )

    def mutate_locked_json_file_with_retry(
        self,
        path: str | os.PathLike[str],
        mutator: Callable[[Any], tuple[bool, T]],
        *,
        lock: AbstractContextManager[Any],
        writer: Callable[[Any], None],
        attempts: int = 3,
        retry_delay_s: float = 0.1,
        sleep_fn: Callable[[float], Any] | None = None,
        abort_exceptions: tuple[type[BaseException], ...] = (FileNotFoundError,),
        on_abort: Callable[[Exception], None] | None = None,
        on_os_error: Callable[[int, int, OSError], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> RetryMutationOutcome:
        """Run a locked raw-JSON file read-modify-write with bounded ``OSError`` retry.

        Preserves unknown keys and formatting choices of external state files
        (such as ``subscriptions.json``) while centralizing retry/backoff and
        non-retryable error handling in :class:`ConfigMutationService`.
        """
        file_path = Path(path)

        def _rewrite_once() -> T:
            with lock:
                document = json.loads(file_path.read_text(encoding="utf-8"))
                should_write, result = mutator(document)
                if should_write:
                    writer(document)
                return result

        return self.mutate_with_retry(
            _rewrite_once,
            attempts=attempts,
            retry_delay_s=retry_delay_s,
            sleep_fn=sleep_fn,
            abort_exceptions=abort_exceptions,
            on_abort=on_abort,
            on_os_error=on_os_error,
            on_error=on_error,
        )

    # ------------------------------------------------------------------
    # Local state file writes (root_state / cloudsave_local_state / tombstones)
    # ------------------------------------------------------------------

    def save_local_state(
        self,
        path: str | os.PathLike[str],
        data: Any,
        operation: str,
        *,
        use_root_state_lock: bool = False,
        lock_factory: Callable[[], AbstractContextManager[Any]] | None = None,
    ) -> None:
        """Persist a local anchor-root state file with directory validation."""
        def _write() -> None:
            if not self._manager.ensure_local_state_directory():
                self._manager._raise_local_state_directory_error(operation)
            self._manager._save_local_state_json_file(path, data, operation)

        if use_root_state_lock:
            txn_factory = lock_factory if lock_factory is not None else root_state_transaction
            with txn_factory():
                _write()
        else:
            _write()

    async def asave_root_state(self, data: Any) -> None:
        """Async dual of ``save_root_state``."""
        await run_async_mutation(self._manager.save_root_state, data)

    async def asave_cloudsave_local_state(self, data: Any) -> None:
        """Async dual of ``save_cloudsave_local_state``."""
        await run_async_mutation(self._manager.save_cloudsave_local_state, data)

    async def asave_character_tombstones_state(self, data: Any) -> None:
        """Async dual of ``save_character_tombstones_state``."""
        await run_async_mutation(self._manager.save_character_tombstones_state, data)

    # ------------------------------------------------------------------
    # Character config writes (reload lock -> cache lock ordering)
    # ------------------------------------------------------------------

    def save_characters(
        self,
        data: Any,
        character_json_path: str | os.PathLike[str] | None = None,
        *,
        bypass_write_fence: bool = False,
        seed_cache: bool = True,
        writer: Callable[..., Any] | None = None,
        signature_fn: Callable[[Any], tuple[int, int]] | None = None,
    ) -> None:
        """Atomically persist ``characters.json`` and refresh its in-memory cache.

        Strictly acquires ``_characters_reload_lock`` before
        ``_characters_cache_lock``. If the atomic write raises, the in-memory
        cache and dirty flags remain completely unchanged.
        """
        if character_json_path is None:
            character_json_path = str(self._manager.get_runtime_config_path("characters.json"))

        self.assert_writable(
            "characters.json",
            operation="save",
            bypass_write_fence=bypass_write_fence,
        )

        write_fn = writer if writer is not None else atomic_write_json
        sig_fn = signature_fn if signature_fn is not None else _file_signature

        with self.characters_reload_lock():
            self._manager.ensure_config_directory()
            write_fn(character_json_path, data, ensure_ascii=False, indent=2)
            try:
                new_mtime = sig_fn(character_json_path)
            except OSError:
                new_mtime = None
            with self.characters_cache_lock():
                if seed_cache:
                    self._manager._characters_cache = deepcopy(data)
                    self._manager._characters_cache_mtime = new_mtime
                    self._manager._characters_cache_path = character_json_path
                    self._manager._characters_dirty = False
                    clear_backoff = getattr(
                        self._manager,
                        "_clear_characters_persist_backoff_locked",
                        None,
                    )
                    if callable(clear_backoff):
                        clear_backoff()
                elif (
                    getattr(self._manager, "_characters_cache", None) is not None
                    and getattr(self._manager, "_characters_cache_path", None) == character_json_path
                ):
                    self._manager._characters_cache["当前猫娘"] = data["当前猫娘"]
                    self._manager._characters_cache_mtime = None

        # Run background SDK warmup strictly outside both locks.
        from utils.module_warmup import request_config_rewarm

        request_config_rewarm("characters", only={"cosyvoice_clone"})

    async def asave_characters(
        self,
        data: Any,
        character_json_path: str | os.PathLike[str] | None = None,
        *,
        bypass_write_fence: bool = False,
        seed_cache: bool = True,
    ) -> None:
        """Async dual of :meth:`save_characters` executed off the event loop."""
        save_fn = getattr(self._manager, "save_characters", None)
        if not callable(save_fn):
            save_fn = self.save_characters
        kwargs: dict[str, Any] = {"bypass_write_fence": bypass_write_fence}
        if seed_cache is not True:
            kwargs["seed_cache"] = seed_cache
        await run_async_mutation(save_fn, data, character_json_path, **kwargs)

    def update_characters_cache_clean(
        self,
        data: Any,
        *,
        mtime: tuple[int, int] | None,
        path: str,
    ) -> None:
        """Store a clean characters snapshot in memory under ``characters_cache_lock``."""
        with self.characters_cache_lock():
            self._manager._characters_cache = deepcopy(data)
            self._manager._characters_cache_mtime = mtime
            self._manager._characters_cache_path = path
            self._manager._characters_dirty = False
            clear_backoff = getattr(
                self._manager,
                "_clear_characters_persist_backoff_locked",
                None,
            )
            if callable(clear_backoff):
                clear_backoff()

    def mark_characters_cache_dirty(
        self,
        data: Any,
        *,
        mtime: tuple[int, int] | None,
        path: str,
    ) -> None:
        """Store an unpersisted migration snapshot in memory and advance retry backoff."""
        with self.characters_cache_lock():
            self._manager._characters_cache = deepcopy(data)
            self._manager._characters_cache_mtime = mtime
            self._manager._characters_cache_path = path
            self._manager._characters_dirty = True
            note_failure = getattr(
                self._manager,
                "_note_characters_persist_failure_locked",
                None,
            )
            if callable(note_failure):
                note_failure()

    def note_characters_persist_failure(
        self,
        *,
        current_catgirl: str | None = None,
        mark_dirty: bool = False,
    ) -> None:
        """Record a character persistence failure under ``characters_cache_lock``."""
        with self.characters_cache_lock():
            if current_catgirl is not None:
                cache = getattr(self._manager, "_characters_cache", None)
                if cache is not None:
                    cache["当前猫娘"] = current_catgirl
            if mark_dirty:
                self._manager._characters_dirty = True
            note_failure = getattr(
                self._manager,
                "_note_characters_persist_failure_locked",
                None,
            )
            if callable(note_failure):
                note_failure()

    def mutate_characters(
        self,
        mutator: Callable[[dict], tuple[bool, T]],
        *,
        character_json_path: str | os.PathLike[str] | None = None,
        bypass_write_fence: bool = False,
        seed_cache: bool = True,
    ) -> T:
        """Execute a locked read-modify-write against ``characters.json`` via manager hooks.

        Holds ``characters_reload_lock`` across ``load_characters`` ->
        ``mutator(character_data)`` -> conditional ``save_characters``.
        If ``mutator`` raises, nothing is written and the lock is released cleanly.
        """
        with self.characters_reload_lock():
            character_data = (
                self._manager.load_characters()
                if character_json_path is None
                else self._manager.load_characters(character_json_path)
            )
            should_persist, result = mutator(character_data)
            if should_persist:
                if character_json_path is None and not bypass_write_fence and seed_cache is True:
                    self._manager.save_characters(character_data)
                else:
                    kwargs: dict[str, Any] = {}
                    if bypass_write_fence:
                        kwargs["bypass_write_fence"] = True
                    if seed_cache is not True:
                        kwargs["seed_cache"] = seed_cache
                    self._manager.save_characters(
                        character_data,
                        character_json_path=character_json_path,
                        **kwargs,
                    )
            return result

    async def amutate_characters(
        self,
        mutator: Callable[[dict], tuple[bool, T]],
        *,
        character_json_path: str | os.PathLike[str] | None = None,
        bypass_write_fence: bool = False,
        seed_cache: bool = True,
    ) -> T:
        """Async dual of :meth:`mutate_characters` executed off the event loop."""
        return await run_async_mutation(
            self.mutate_characters,
            mutator,
            character_json_path=character_json_path,
            bypass_write_fence=bypass_write_fence,
            seed_cache=seed_cache,
        )

    def mutate_characters_file(
        self,
        mutator: Callable[[dict], tuple[bool, T]],
        *,
        character_json_path: str | os.PathLike[str] | None = None,
        bypass_write_fence: bool = False,
        seed_cache: bool = True,
        missing_result: T | None = None,
        on_read_error: Callable[[Exception], None] | None = None,
        on_invalid_root: Callable[[], None] | None = None,
    ) -> T | None:
        """Execute a locked read-modify-write directly on the raw runtime ``characters.json``.

        Reads the file directly without falling back to default profiles when
        the file is missing, unreadable, or has a non-object JSON root so
        startup backfills never overwrite a damaged user file with defaults.
        """
        if character_json_path is None:
            character_json_path = str(self._manager.get_runtime_config_path("characters.json"))
        else:
            character_json_path = str(character_json_path)

        with self.characters_reload_lock():
            if not os.path.isfile(character_json_path):
                return missing_result
            try:
                with open(character_json_path, "r", encoding="utf-8") as handle:
                    on_disk = json.load(handle)
            except (OSError, ValueError) as read_err:
                if on_read_error is not None:
                    on_read_error(read_err)
                    return missing_result
                raise
            if not isinstance(on_disk, dict):
                if on_invalid_root is not None:
                    on_invalid_root()
                    return missing_result
                raise ValueError("characters.json top-level value is not a JSON object")

            should_persist, result = mutator(on_disk)
            if should_persist:
                kwargs: dict[str, Any] = {}
                if bypass_write_fence:
                    kwargs["bypass_write_fence"] = True
                if seed_cache is not True:
                    kwargs["seed_cache"] = seed_cache
                self._manager.save_characters(
                    on_disk,
                    character_json_path=character_json_path,
                    **kwargs,
                )
            return result

    async def amutate_characters_file(
        self,
        mutator: Callable[[dict], tuple[bool, T]],
        *,
        character_json_path: str | os.PathLike[str] | None = None,
        bypass_write_fence: bool = False,
        seed_cache: bool = True,
        missing_result: T | None = None,
        on_read_error: Callable[[Exception], None] | None = None,
        on_invalid_root: Callable[[], None] | None = None,
    ) -> T | None:
        """Async dual of :meth:`mutate_characters_file` executed off the event loop."""
        return await run_async_mutation(
            self.mutate_characters_file,
            mutator,
            character_json_path=character_json_path,
            bypass_write_fence=bypass_write_fence,
            seed_cache=seed_cache,
            missing_result=missing_result,
            on_read_error=on_read_error,
            on_invalid_root=on_invalid_root,
        )

    # ------------------------------------------------------------------
    # Voice storage writes (serialized under VOICE_STORAGE_LOCK)
    # ------------------------------------------------------------------

    def save_voice_storage(self, data: Any, *, log: Any = None) -> None:
        """Save ``voice_storage.json`` through ``manager.save_json_config``."""
        active_logger = log if log is not None else logger
        try:
            self._manager.save_json_config("voice_storage.json", data)
        except Exception as exc:
            active_logger.error("保存音色配置失败: %s", exc)
            raise

    async def asave_voice_storage(self, data: Any) -> None:
        """Async dual of :meth:`save_voice_storage`."""
        save_fn = getattr(self._manager, "save_voice_storage", None)
        if not callable(save_fn):
            save_fn = self.save_voice_storage
        await run_async_mutation(save_fn, data)

    def mutate_voice_storage(
        self,
        mutator: Callable[[dict], tuple[bool, T]],
    ) -> T:
        """Execute a serialized read-modify-write against ``voice_storage.json``.

        ``mutator`` receives the validated storage dict and returns
        ``(should_persist, result)``. If ``mutator`` raises, nothing is
        written and ``VOICE_STORAGE_LOCK`` is released cleanly.
        """
        with self.voice_storage_lock():
            storage = self._manager._load_voice_storage_for_write()
            should_persist, result = mutator(storage)
            if should_persist:
                self._manager.save_voice_storage(storage)
            return result

    async def amutate_voice_storage(
        self,
        mutator: Callable[[dict], tuple[bool, T]],
    ) -> T:
        """Async dual of :meth:`mutate_voice_storage`."""
        return await run_async_mutation(self.mutate_voice_storage, mutator)

    # ------------------------------------------------------------------
    # Workshop config writes (workshop lock -> last-good cache lock)
    # ------------------------------------------------------------------

    def save_workshop_config(
        self,
        config_data: Any,
        *,
        writer: Callable[..., Any] | None = None,
        log: Any = None,
    ) -> None:
        """Atomically save ``workshop_config.json`` and refresh last-known-good cache."""
        active_logger = log if log is not None else logger
        config_path = str(self._manager.get_runtime_config_path("workshop_config.json"))
        write_fn = writer if writer is not None else atomic_write_json
        try:
            self.assert_writable("workshop_config.json", operation="save")
            self._manager.ensure_config_directory()
            write_fn(config_path, config_data, indent=4, ensure_ascii=False)

            if isinstance(config_data, dict):
                snapshot = dict(config_data)
                with self.workshop_last_good_lock():
                    self._manager._workshop_config_generation = (
                        getattr(self._manager, "_workshop_config_generation", 0) + 1
                    )
                    self._manager._last_good_workshop_config = snapshot

            active_logger.info(f"成功保存workshop配置: {config_data}")
        except Exception as exc:
            error_msg = f"保存workshop配置失败: {exc}"
            active_logger.error(error_msg)
            print(error_msg)
            raise

    async def asave_workshop_config(self, config_data: Any) -> None:
        """Async dual of :meth:`save_workshop_config`, serialized under ``workshop_config_lock``."""
        save_fn = getattr(self._manager, "save_workshop_config", None)
        if not callable(save_fn):
            save_fn = self.save_workshop_config

        def _save_locked() -> None:
            with self.workshop_config_lock():
                save_fn(config_data)

        await run_async_mutation(_save_locked)


def _lookup_fallback_service_locked(manager: Any) -> ConfigMutationService | None:
    """Return a cached fallback service for ``manager`` (caller holds ``_SERVICE_INIT_GUARD``)."""
    mgr_id = id(manager)
    weak_entry = _FALLBACK_SERVICES_WEAK.get(mgr_id)
    if weak_entry is not None:
        ref, svc = weak_entry
        if ref() is manager:
            return svc
        _FALLBACK_SERVICES_WEAK.pop(mgr_id, None)
    strong_svc = _FALLBACK_SERVICES_STRONG.get(mgr_id)
    if strong_svc is not None:
        if strong_svc.manager is manager:
            return strong_svc
        _FALLBACK_SERVICES_STRONG.pop(mgr_id, None)
    return None


def _store_fallback_service_locked(manager: Any) -> ConfigMutationService:
    """Create and cache a shared fallback service for a slotted/read-only ``manager``."""
    mgr_id = id(manager)

    def _evict(dead_ref: weakref.ref[Any]) -> None:
        with _SERVICE_INIT_GUARD:
            current = _FALLBACK_SERVICES_WEAK.get(mgr_id)
            if current is not None and current[0] is dead_ref:
                _FALLBACK_SERVICES_WEAK.pop(mgr_id, None)

    try:
        ref = weakref.ref(manager, _evict)
    except TypeError:
        service = ConfigMutationService(manager)
        if (
            mgr_id not in _FALLBACK_SERVICES_STRONG
            and len(_FALLBACK_SERVICES_STRONG) >= _MAX_STRONG_FALLBACK_SERVICES
        ):
            oldest_key = next(iter(_FALLBACK_SERVICES_STRONG))
            _FALLBACK_SERVICES_STRONG.pop(oldest_key, None)
        _FALLBACK_SERVICES_STRONG[mgr_id] = service
        return service

    service = ConfigMutationService(manager, _weak_manager=True)
    _FALLBACK_SERVICES_WEAK[mgr_id] = (ref, service)
    return service


def get_mutation_service(manager: Any) -> ConfigMutationService:
    """Return the ``ConfigMutationService`` attached to ``manager`` (lazy, thread-safe)."""
    service = getattr(manager, "_config_mutation_service", None)
    if isinstance(service, ConfigMutationService) and service.manager is manager:
        return service
    with _SERVICE_INIT_GUARD:
        service = getattr(manager, "_config_mutation_service", None)
        if isinstance(service, ConfigMutationService) and service.manager is manager:
            return service
        cached = _lookup_fallback_service_locked(manager)
        if cached is not None:
            return cached
        service = ConfigMutationService(manager)
        try:
            setattr(manager, "_config_mutation_service", service)
        except (AttributeError, TypeError):
            return _store_fallback_service_locked(manager)
    return service
