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

"""Unified per-character lifecycle gate for the memory server.

Coordinates foreground request admission, ContextVar lease isolation for
detached background tasks, race-free request draining using Python 3.11
``asyncio.timeout_at``, deadline-bounded lock acquisition, and cross-generation
SQLite engine disposal.

Production instances bind dynamically to ``runtime`` and ``review`` globals via
``SlotBinding`` so every test monkeypatch that rebinds module containers stays
coherent without stale aliases.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from enum import Enum
from typing import Any

from ._shared import logger
from .task_registry import CharacterTaskRegistry, SlotBinding


class CharacterLifecyclePhase(str, Enum):
    """Lifecycle phase of one character identity in the memory server."""

    LIVE = "live"
    PUBLICATION_HELD = "publication_held"
    RELEASING = "releasing"
    RETIRED = "retired"


class CharacterLifecycleGate:
    """Single lifecycle gate for foreground admission, drain, and release.

    All production container reads and writes go through ``SlotBinding.get()``
    so module-level ``monkeypatch.setattr`` / ``patch.object`` replacements in
    tests are observed immediately. Standalone instances created without
    bindings use self-owned containers for isolated unit testing.
    """

    def __init__(
        self,
        *,
        task_registry: CharacterTaskRegistry | None = None,
        task_registry_binding: SlotBinding | None = None,
        active_requests_binding: SlotBinding | None = None,
        request_events_binding: SlotBinding | None = None,
        deferred_time_managers_binding: SlotBinding | None = None,
        admitted_context_binding: SlotBinding | None = None,
        drain_timeout_binding: SlotBinding | None = None,
        background_tasks_binding: SlotBinding | None = None,
        time_manager_binding: SlotBinding | None = None,
        publication_admitted_binding: SlotBinding | None = None,
        publication_held_binding: SlotBinding | None = None,
        periodic_write_admitted_binding: SlotBinding | None = None,
        default_drain_timeout_seconds: float = 2.0,
    ) -> None:
        self._task_registry = task_registry
        self._task_registry_binding = task_registry_binding
        self._active_requests_binding = active_requests_binding
        self._request_events_binding = request_events_binding
        self._deferred_time_managers_binding = deferred_time_managers_binding
        self._admitted_context_binding = admitted_context_binding
        self._drain_timeout_binding = drain_timeout_binding
        self._background_tasks_binding = background_tasks_binding
        self._time_manager_binding = time_manager_binding
        self._publication_admitted_binding = publication_admitted_binding
        self._publication_held_binding = publication_held_binding
        self._periodic_write_admitted_binding = periodic_write_admitted_binding
        self._default_drain_timeout_seconds = default_drain_timeout_seconds

        # Active release depth per character (pure lifecycle-gate metadata).
        self._releasing_counts: dict[str, int] = {}

        # Self-owned containers used only when constructed without bindings.
        self._owned_task_registry: CharacterTaskRegistry | None = (
            None
            if (task_registry is not None or task_registry_binding is not None)
            else CharacterTaskRegistry(lifecycle_gate=self)
        )
        self._owned_active_requests: dict[str, int] = {}
        self._owned_request_events: dict[str, asyncio.Event] = {}
        self._owned_deferred_time_managers: list[Any] = []
        self._owned_admitted_context: ContextVar[frozenset[str]] = ContextVar(
            "standalone_lifecycle_gate_admitted_context",
            default=frozenset(),
        )
        self._owned_background_tasks: set[asyncio.Task] = set()
        self._owned_time_manager: Any = None

    @classmethod
    def bind_memory_server(
        cls,
        *,
        runtime_module: Any,
        review_module: Any = "app.memory_server.review",
    ) -> "CharacterLifecycleGate":
        """Build the production gate late-bound to ``runtime`` and ``review``."""
        return cls(
            task_registry_binding=SlotBinding(
                review_module, "task_registry", import_if_missing=True,
            ),
            active_requests_binding=SlotBinding(
                runtime_module, "_active_character_requests",
            ),
            request_events_binding=SlotBinding(
                runtime_module, "_active_character_request_events",
            ),
            deferred_time_managers_binding=SlotBinding(
                runtime_module, "_deferred_time_managers",
            ),
            admitted_context_binding=SlotBinding(
                runtime_module, "_admitted_character_context",
            ),
            drain_timeout_binding=SlotBinding(
                runtime_module, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS",
            ),
            background_tasks_binding=SlotBinding(
                runtime_module, "_BACKGROUND_TASKS",
            ),
            time_manager_binding=SlotBinding(
                runtime_module, "time_manager",
            ),
            publication_admitted_binding=SlotBinding(
                runtime_module, "_is_character_publication_admitted",
            ),
            publication_held_binding=SlotBinding(
                review_module, "is_character_publication_held", import_if_missing=True,
            ),
            periodic_write_admitted_binding=SlotBinding(
                review_module,
                "is_character_periodic_write_admitted",
                import_if_missing=True,
            ),
        )

    # ── Dynamic container accessors (never cached) ───────────────────────

    def _get_task_registry(self) -> CharacterTaskRegistry:
        if self._task_registry_binding is not None:
            return self._task_registry_binding.get()
        if self._task_registry is not None:
            return self._task_registry
        assert self._owned_task_registry is not None
        return self._owned_task_registry

    def _active_requests(self) -> dict[str, int]:
        if self._active_requests_binding is not None:
            return self._active_requests_binding.get()
        return self._owned_active_requests

    def _request_events(self) -> dict[str, asyncio.Event]:
        if self._request_events_binding is not None:
            return self._request_events_binding.get()
        return self._owned_request_events

    def _deferred_time_managers(self) -> list[Any]:
        if self._deferred_time_managers_binding is not None:
            return self._deferred_time_managers_binding.get()
        return self._owned_deferred_time_managers

    def _admitted_context(self) -> ContextVar[frozenset[str]]:
        if self._admitted_context_binding is not None:
            return self._admitted_context_binding.get()
        return self._owned_admitted_context

    def _drain_timeout_seconds(self) -> float:
        if self._drain_timeout_binding is not None:
            return float(self._drain_timeout_binding.get())
        return self._default_drain_timeout_seconds

    def _background_tasks(self) -> set[asyncio.Task]:
        if self._background_tasks_binding is not None:
            return self._background_tasks_binding.get()
        return self._owned_background_tasks

    def _current_time_manager(self) -> Any:
        if self._time_manager_binding is not None:
            return self._time_manager_binding.get(None)
        return self._owned_time_manager

    # ── Lifecycle phase & admission predicates ───────────────────────────

    def is_publication_held(self, lanlan_name: str) -> bool:
        """Return whether ``lanlan_name`` is currently under a publication hold."""
        if self._publication_held_binding is not None:
            checker = self._publication_held_binding.get()
            return bool(checker(lanlan_name))
        return self._get_task_registry().is_publication_held(lanlan_name)

    def is_retired(self, lanlan_name: str) -> bool:
        """Return whether ``lanlan_name`` is currently retired from derived tasks."""
        return self._get_task_registry().is_retired(lanlan_name)

    def is_publication_admitted(self, lanlan_name: str) -> bool:
        """Return whether new writes may open storage for ``lanlan_name``."""
        return not self.is_publication_held(lanlan_name)

    def _check_publication_admitted(self, lanlan_name: str) -> bool:
        if self._publication_admitted_binding is not None:
            checker = self._publication_admitted_binding.get()
            return bool(checker(lanlan_name))
        return self.is_publication_admitted(lanlan_name)

    def is_periodic_write_admitted(self, lanlan_name: str) -> bool:
        """Return whether optional/periodic writes are admitted for ``lanlan_name``."""
        if self._periodic_write_admitted_binding is not None:
            checker = self._periodic_write_admitted_binding.get()
            return bool(checker(lanlan_name))
        return self._get_task_registry().is_periodic_write_admitted(lanlan_name)

    def is_in_admitted_context(self, lanlan_name: str) -> bool:
        """Return whether the current task holds an active admission lease."""
        return lanlan_name in self._admitted_context().get()

    def is_engine_admitted(self, lanlan_name: str) -> bool:
        """Allow a request admitted before a publication hold to finish."""
        return (
            self.is_in_admitted_context(lanlan_name)
            or self._check_publication_admitted(lanlan_name)
        )

    def phase_of(self, lanlan_name: str) -> CharacterLifecyclePhase:
        """Return the current lifecycle phase derived from live gate state."""
        if self._releasing_counts.get(lanlan_name, 0) > 0:
            return CharacterLifecyclePhase.RELEASING
        if self.is_publication_held(lanlan_name):
            return CharacterLifecyclePhase.PUBLICATION_HELD
        if self.is_retired(lanlan_name):
            return CharacterLifecyclePhase.RETIRED
        return CharacterLifecyclePhase.LIVE

    @contextmanager
    def releasing_character(self, lanlan_name: str) -> Iterator[None]:
        """Mark ``lanlan_name`` as actively draining/releasing within this block."""
        self._releasing_counts[lanlan_name] = (
            self._releasing_counts.get(lanlan_name, 0) + 1
        )
        try:
            yield
        finally:
            remaining = self._releasing_counts.get(lanlan_name, 0) - 1
            if remaining > 0:
                self._releasing_counts[lanlan_name] = remaining
            else:
                self._releasing_counts.pop(lanlan_name, None)

    # ── Foreground request admission & race-free drain ───────────────────

    def begin_foreground_request(
        self,
        lanlan_name: str,
    ) -> Token[frozenset[str]] | None:
        """Atomically admit one foreground request before its first await."""
        if not self._check_publication_admitted(lanlan_name):
            return None
        active = self._active_requests()
        active[lanlan_name] = active.get(lanlan_name, 0) + 1
        ctx_var = self._admitted_context()
        return ctx_var.set(ctx_var.get() | {lanlan_name})

    def end_foreground_request(
        self,
        lanlan_name: str,
        context_token: Token[frozenset[str]],
    ) -> None:
        """Release one admitted foreground request and wake drain waiters on zero."""
        self._admitted_context().reset(context_token)
        self.finish_foreground_request(lanlan_name)

    def finish_foreground_request(self, lanlan_name: str) -> None:
        """Decrement active foreground writes; atomically pop and set event on 1->0."""
        active = self._active_requests()
        remaining = active.get(lanlan_name, 0) - 1
        if remaining > 0:
            active[lanlan_name] = remaining
            return
        active.pop(lanlan_name, None)
        event = self._request_events().pop(lanlan_name, None)
        if event is not None:
            event.set()

    @contextmanager
    def admit_foreground_write(self, lanlan_name: str) -> Iterator[bool]:
        """Context manager admitting one foreground write request."""
        context_token = self.begin_foreground_request(lanlan_name)
        if context_token is None:
            yield False
            return
        try:
            yield True
        finally:
            self.end_foreground_request(lanlan_name, context_token)

    @contextmanager
    def optional_character_write(self, name: str) -> Iterator[bool]:
        """Count a read's optional JSON work without admitting new engine access."""
        if not self.is_periodic_write_admitted(name):
            yield False
            return
        active = self._active_requests()
        active[name] = active.get(name, 0) + 1
        try:
            yield True
        finally:
            self.finish_foreground_request(name)

    async def acquire_within_deadline(
        self,
        lock: asyncio.Lock,
        deadline: float,
    ) -> bool:
        """Acquire one asyncio lock without exceeding ``deadline``."""
        loop = asyncio.get_running_loop()
        if deadline <= loop.time():
            return False
        try:
            async with asyncio.timeout_at(deadline):
                await lock.acquire()
        except TimeoutError:
            return False
        if loop.time() >= deadline:
            lock.release()
            return False
        return True

    async def wait_for_foreground_requests(
        self,
        lanlan_name: str,
        deadline: float | None = None,
    ) -> bool:
        """Drain admitted foreground writes without calling ``event.clear()``.

        Events are created lazily on the current running loop only while active
        requests remain positive, and are popped and signaled atomically in
        ``finish_foreground_request`` when the count transitions ``1 -> 0``.
        """
        if self._active_requests().get(lanlan_name, 0) <= 0:
            return True
        loop = asyncio.get_running_loop()
        if deadline is None:
            deadline = loop.time() + self._drain_timeout_seconds()
        if deadline <= loop.time():
            return False
        try:
            async with asyncio.timeout_at(deadline):
                while self._active_requests().get(lanlan_name, 0) > 0:
                    events = self._request_events()
                    event = events.get(lanlan_name)
                    event_loop = getattr(event, "_loop", None)
                    if (
                        event is None
                        or event.is_set()
                        or (event_loop is not None and event_loop is not loop)
                    ):
                        event = asyncio.Event()
                        events[lanlan_name] = event
                    if self._active_requests().get(lanlan_name, 0) <= 0:
                        break
                    await event.wait()
        except TimeoutError:
            return False
        return True

    # ── Detached background tasks (never inherit admission lease) ────────

    def spawn_detached_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Create a background task with empty admission context and strong ref."""
        ctx_var = self._admitted_context()
        context_token = ctx_var.set(frozenset())
        try:
            task = asyncio.create_task(coro)
        finally:
            ctx_var.reset(context_token)
        return self.track_background_task(task)

    def track_background_task(self, task: asyncio.Task) -> asyncio.Task:
        """Keep detached work alive and log unhandled exceptions on completion."""
        tasks = self._background_tasks()
        tasks.add(task)

        def _on_done(done_task: asyncio.Task) -> None:
            tasks.discard(done_task)
            current_tasks = self._background_tasks()
            if current_tasks is not tasks:
                current_tasks.discard(done_task)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc:
                    logger.warning(f"[MemoryServer] 后台任务异常: {exc}")

        task.add_done_callback(_on_done)
        return task

    # ── Deferred TimeIndexedMemory bookkeeping & engine disposal ─────────

    def defer_time_manager_cleanup(self, manager: Any) -> None:
        """Retain an old TimeIndexedMemory generation until process shutdown."""
        if manager is None:
            return
        deferred = self._deferred_time_managers()
        if any(existing is manager for existing in deferred):
            return
        deferred.append(manager)
        logger.info("[MemoryServer] 旧的 TimeIndexedMemory 已加入延迟清理队列")

    def dispose_character_engines_across_generations(
        self,
        lanlan_name: str,
    ) -> tuple[int, int]:
        """Dispose one character's SQLite engines across current and deferred managers."""
        managers: list[Any] = []
        seen: set[int] = set()
        current = self._current_time_manager()
        deferred = self._deferred_time_managers()
        for manager in (current, *deferred):
            if manager is None or id(manager) in seen:
                continue
            seen.add(id(manager))
            managers.append(manager)

        released_count = 0
        errors: list[tuple[int, Exception]] = []
        for index, manager in enumerate(managers):
            try:
                if manager.dispose_engine(lanlan_name, retain_on_failure=True):
                    released_count += 1
            except Exception as exc:
                errors.append((index, exc))

        if errors:
            summary = ", ".join(
                f"manager[{index}]={type(exc).__name__}: {exc}"
                for index, exc in errors
            )
            raise RuntimeError(
                f"failed to dispose character engines: {summary}"
            ) from errors[0][1]

        return len(managers), released_count
