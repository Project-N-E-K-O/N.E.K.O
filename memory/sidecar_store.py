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

"""Shared base class and singleton lifecycle coordinator for character sidecar stores.

The four per-character JSON sidecar stores (``anti_repeat``,
``anti_repeat_effects``, ``startup_greeting_history``, ``user_directives``)
share identical concurrency, path-confinement, write-fence, sequence-fence,
and three-state lifecycle (``evict`` / ``retire`` / ``revive``) invariants.

All module-owned patch targets (``_PENDING_RETIREMENTS``, ``atomic_write_json``,
``asyncio``, singleton slots and locks) are accessed through late-binding
callables so existing module-level monkeypatches and ``conftest.py`` autouse
cleanup fixtures remain 100% effective.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable, Iterable
from typing import Any, Optional

from utils.config_manager import get_config_manager
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")


class CharacterSidecarStoreBase:
    """Shared lock, path, sequence-fence, and lifecycle base for character sidecars.

    Subclasses own their payload schema, read normalization, and domain query or
    mutation APIs while inheriting:

    - Per-character data locks (``_get_lock``) and separate writer locks
      (``_get_write_lock``) with strict lock order: data lock -> write lock.
    - Read path resolution (``_file_path``, never creates directories) and
      write path gating (``_write_file_path``: process write fence, memory-root
      confinement, retirement no-makedirs guard, lazy ``ensure_character_dir``).
    - Monotonic sequence-fenced atomic snapshot flushing (``_flush_snapshot``,
      ``aflush_staged``, ``flush_staged_detached``) under the cloud-save
      writable transaction barrier.
    - Three-state lifecycle methods with distinct semantics:
      ``evict_character`` drops cache, advances sequence fence, lifts retirement;
      ``retire_character`` drops cache, advances sequence fence, forbids lazy
      directory creation;
      ``revive_character`` lifts retirement without touching a live identity's
      cache or sequence fence (while still dropping stale cache from a
      previously retired identity).
    """

    # Class-level defaults keep ``cls.__new__(cls)`` test fixtures functional
    # even when ``__init__`` is bypassed.
    _sidecar_filename: str = ""
    _log_prefix: str = "[SidecarStore]"
    _logger: Any = logger
    _pending_retirements_getter: Callable[[], Any] | None = None
    _writer: Callable[[str, Any], None] | None = None
    _name_resolver: Callable[[Optional[str]], Optional[str]] | None = None
    _asyncio_getter: Callable[[], Any] | None = None
    _detached_sync_fallback: bool = False
    _pop_cache_on_write_fence: bool = False
    _log_error_type_only: bool = False

    def __init__(
        self,
        *,
        filename: str,
        config_manager: Any = None,
        log_prefix: str = "[SidecarStore]",
        logger_instance: Any = None,
        pending_retirements_getter: Callable[[], Any] | None = None,
        writer: Callable[[str, Any], None] | None = None,
        name_resolver: Callable[[Optional[str]], Optional[str]] | None = None,
        asyncio_getter: Callable[[], Any] | None = None,
        detached_sync_fallback: bool = False,
        pop_cache_on_write_fence: bool = False,
        log_error_type_only: bool = False,
    ) -> None:
        self._sidecar_filename = filename
        self._log_prefix = log_prefix
        self._logger = logger_instance if logger_instance is not None else logger
        self._config_manager = (
            config_manager if config_manager is not None else get_config_manager()
        )
        self._pending_retirements_getter = pending_retirements_getter
        self._writer = writer
        self._name_resolver = name_resolver
        self._asyncio_getter = asyncio_getter
        self._detached_sync_fallback = detached_sync_fallback
        self._pop_cache_on_write_fence = pop_cache_on_write_fence
        self._log_error_type_only = log_error_type_only

        self._cache: dict[str, Any] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._write_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._staged_seq: dict[str, int] = {}
        self._written_seq: dict[str, int] = {}
        self._retired: set[str] = set()
        self._detached_flushes: set[asyncio.Task] = set()

    # -- name / lock / path helpers --

    def _resolve_character_name(self, name: Optional[str]) -> Optional[str]:
        if self._name_resolver is not None:
            return self._name_resolver(name)
        return name if name else None

    def _get_lock(self, name: str) -> threading.Lock:
        lock = self._locks.get(name)
        if lock is None:
            with self._locks_guard:
                lock = self._locks.setdefault(name, threading.Lock())
        return lock

    def _get_write_lock(self, name: str) -> threading.Lock:
        lock = self._write_locks.get(name)
        if lock is None:
            with self._locks_guard:
                lock = self._write_locks.setdefault(name, threading.Lock())
        return lock

    def _file_path(self, name: str) -> str:
        """Return the storage path for reading; never creates the character directory."""
        return os.path.join(
            str(self._config_manager.memory_dir),
            name,
            self._sidecar_filename,
        )

    def _write_file_path(self, name: str) -> Optional[str]:
        """Return the save target, or None when fenced, unsafe, or retired-and-absent.

        Refuses writes while the process-wide rename/delete write fence is held,
        refuses names that resolve outside ``memory_dir``, and forbids lazy
        directory creation for retired names (which may only write into a
        directory that still exists on disk).
        """
        from memory import _is_within_memory_root, ensure_character_dir
        from utils.character_memory import is_character_write_fenced

        if is_character_write_fenced(name):
            return None

        memory_dir = self._config_manager.memory_dir
        character_dir = os.path.join(str(memory_dir), name)
        if not _is_within_memory_root(str(memory_dir), name, character_dir):
            return None
        if name in getattr(self, "_retired", ()):
            if not os.path.isdir(character_dir):
                return None
            return os.path.join(character_dir, self._sidecar_filename)
        return os.path.join(
            ensure_character_dir(memory_dir, name),
            self._sidecar_filename,
        )

    def _write_payload(self, target: str, payload: Any) -> None:
        """Persist ``payload`` to ``target`` via the late-bound module writer."""
        if self._writer is not None:
            self._writer(target, payload)
            return
        atomic_write_json(target, payload, indent=2, ensure_ascii=False)

    def _next_stage_seq_unlocked(self, name: str) -> int:
        """Increment and return the staged sequence counter. Caller holds the data lock."""
        seq = self._staged_seq.get(name, 0) + 1
        self._staged_seq[name] = seq
        return seq

    def _format_refused_write_error(self, name: str) -> str:
        """Build the RuntimeError message when ``raise_on_error=True`` hits a write refusal."""
        return (
            f"{self._log_prefix} sidecar refused the write: "
            f"{name} is retired, write-fenced, or has no directory"
        )

    # -- ordered snapshot persistence --

    def _flush_snapshot(
        self,
        name: str,
        payload: Any,
        seq: int,
        *,
        raise_on_error: bool = False,
    ) -> None:
        """Write one staged snapshot without holding the data lock.

        Enters ``cloudsave_writable_transaction`` before taking the per-character
        write lock so a snapshot staged prior to a cloud-save import cannot
        overwrite the imported file. Sequence numbers drop stale writes that
        arrive out of order.
        """
        try:
            from utils.cloudsave_runtime import cloudsave_writable_transaction

            with cloudsave_writable_transaction(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/{self._sidecar_filename}",
            ):
                with self._get_write_lock(name):
                    if seq <= self._written_seq.get(name, 0):
                        return
                    target = self._write_file_path(name)
                    if target is None:
                        self._written_seq[name] = seq
                        if self._pop_cache_on_write_fence:
                            from utils.character_memory import (
                                is_character_write_fenced,
                            )

                            if is_character_write_fenced(name):
                                self._cache.pop(name, None)
                        self._logger.debug(
                            "%s skip save for removed character %s",
                            self._log_prefix,
                            name,
                        )
                        if raise_on_error:
                            raise RuntimeError(self._format_refused_write_error(name))
                        return
                    self._write_payload(target, payload)
                    self._written_seq[name] = seq
        except Exception as exc:
            err_detail = type(exc).__name__ if self._log_error_type_only else exc
            self._logger.warning(
                "%s save failed for %s: %s",
                self._log_prefix,
                name,
                err_detail,
            )
            if raise_on_error:
                raise

    def _asyncio_module(self) -> Any:
        if self._asyncio_getter is not None:
            return self._asyncio_getter()
        return asyncio

    async def aflush_staged(self, staged: Optional[tuple[str, Any, int]]) -> None:
        """Persist a staged snapshot off the event loop."""
        if staged is None:
            return
        name, payload, seq = staged
        await self._asyncio_module().to_thread(
            self._flush_snapshot, name, payload, seq
        )

    def flush_staged_detached(self, staged: Optional[tuple[str, Any, int]]) -> None:
        """Schedule a staged snapshot flush without introducing a caller cancellation point."""
        if staged is None:
            return
        aio = self._asyncio_module()
        try:
            loop = aio.get_running_loop()
        except RuntimeError:
            if self._detached_sync_fallback:
                self._flush_snapshot(*staged)
                return
            self._logger.debug(
                "%s detached flush skipped: no running loop",
                self._log_prefix,
            )
            return

        task = loop.create_task(self.aflush_staged(staged))
        self._detached_flushes.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._detached_flushes.discard(finished)
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is not None:
                err_detail = (
                    type(exc).__name__ if self._log_error_type_only else exc
                )
                self._logger.debug(
                    "%s detached flush failed: %s",
                    self._log_prefix,
                    err_detail,
                )

        task.add_done_callback(_done)

    # -- three-state character lifecycle --

    def seed_pending_retirements(self) -> None:
        """Copy pending module-level retirements into ``self._retired``.

        Callers building a lazy process singleton must hold the module singleton
        lock across this call and singleton publication so concurrent
        ``retire`` / ``revive`` calls cannot be lost between copy and publish.
        """
        if self._pending_retirements_getter is None:
            return
        pending = self._pending_retirements_getter()
        if pending is not None:
            self._retired.update(pending)

    def _evict_unlocked(self, name: str) -> None:
        """Drop cached state and raise the sequence fence.

        Caller holds ``_get_lock(name)`` and ``_get_write_lock(name)``.
        Subclasses may override to drop extra per-character structures and
        must call ``super()._evict_unlocked(name)``.
        """
        fence = max(
            self._staged_seq.get(name, 0),
            self._written_seq.get(name, 0),
        )
        self._cache.pop(name, None)
        self._staged_seq[name] = fence
        self._written_seq[name] = fence

    def _on_after_retire(self, name: str) -> None:
        """Optional subclass hook executed after ``retire_character`` releases locks."""

    def evict_character(self, name: str) -> None:
        """Forget a LIVE identity whose file changed underneath us and lift retirement."""
        resolved = self._resolve_character_name(name)
        if not resolved:
            return
        with self._get_lock(resolved):
            with self._get_write_lock(resolved):
                self._evict_unlocked(resolved)
                self._retired.discard(resolved)

    def revive_character(self, name: str) -> None:
        """Lift retirement without dropping a live identity's cache or sequence fence.

        For a character that is already live (not in ``_retired``), return early
        so staged-but-unflushed snapshots are not discarded. For a character that
        was retired, drop stale cache and advance the sequence fence before
        lifting retirement so a reused name cannot flush the deleted identity's
        cached payload.
        """
        resolved = self._resolve_character_name(name)
        if not resolved:
            return
        with self._get_lock(resolved):
            with self._get_write_lock(resolved):
                if resolved not in self._retired:
                    return
                self._evict_unlocked(resolved)
                self._retired.discard(resolved)

    def retire_character(self, name: str) -> None:
        """Drop cached state, fence staged writes, and forbid lazy dir creation."""
        resolved = self._resolve_character_name(name)
        if not resolved:
            return
        with self._get_lock(resolved):
            with self._get_write_lock(resolved):
                self._evict_unlocked(resolved)
                self._retired.add(resolved)
        self._on_after_retire(resolved)


class SidecarSingletonController:
    """Lazy process-singleton and pre-construction retirement coordinator.

    Reads the owning module's singleton slot, ``_PENDING_RETIREMENTS`` set, and
    lock through late-binding callables so test monkeypatches and ``conftest.py``
    autouse resets always act on the authoritative module globals.
    """

    def __init__(
        self,
        *,
        factory: Callable[[], CharacterSidecarStoreBase],
        instance_getter: Callable[[], CharacterSidecarStoreBase | None],
        instance_setter: Callable[[CharacterSidecarStoreBase], None],
        pending_retirements_getter: Callable[[], Any],
        lock_getter: Callable[[], threading.Lock],
        skip_empty_names: bool = False,
    ) -> None:
        self._factory = factory
        self._instance_getter = instance_getter
        self._instance_setter = instance_setter
        self._pending_retirements_getter = pending_retirements_getter
        self._lock_getter = lock_getter
        self._skip_empty_names = skip_empty_names

    def record_pending_retirement(
        self,
        character_names: Iterable[str],
        *,
        retired: bool,
    ) -> CharacterSidecarStoreBase | None:
        """Update the pending-retirement set and return the singleton under one lock."""
        with self._lock_getter():
            pending = self._pending_retirements_getter()
            for character_name in character_names:
                if self._skip_empty_names and not character_name:
                    continue
                if retired:
                    pending.add(character_name)
                else:
                    pending.discard(character_name)
            return self._instance_getter()

    def get_instance(self) -> CharacterSidecarStoreBase:
        """Return the process singleton, atomically seeding pending retirements on first build."""
        existing = self._instance_getter()
        if existing is not None:
            return existing
        with self._lock_getter():
            existing = self._instance_getter()
            if existing is None:
                built = self._factory()
                built.seed_pending_retirements()
                self._instance_setter(built)
                return built
            return existing

    def evict(self, *character_names: str) -> None:
        """Evict loaded identities without creating the global singleton."""
        names = list(dict.fromkeys(character_names))
        store = self.record_pending_retirement(names, retired=False)
        if store is None:
            return
        for character_name in names:
            store.evict_character(character_name)

    def revive(self, *character_names: str) -> None:
        """Lift retirement for live identities without creating the global singleton."""
        names = list(dict.fromkeys(character_names))
        store = self.record_pending_retirement(names, retired=False)
        if store is None:
            return
        for character_name in names:
            store.revive_character(character_name)

    def retire(self, *character_names: str) -> None:
        """Retire removed identities without creating the global singleton."""
        names = list(dict.fromkeys(character_names))
        store = self.record_pending_retirement(names, retired=True)
        if store is None:
            return
        for character_name in names:
            store.retire_character(character_name)
