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

"""Unified per-character background task registry and admission coordinator.

Consolidates the per-character single-slot task maps, companion metadata maps,
multi-slot task sets, spawn locks, and retirement/publication-hold admission
state behind one ``CharacterTaskRegistry`` abstraction.

Production instances bind to module globals in ``review``, ``post_turn``, and
``runtime`` via ``SlotBinding``, resolving ``getattr(module, attr_name)`` on
every read and write instead of caching container references at construction
time. Standalone instances created with no bindings own private containers for
isolated unit tests.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
import importlib
import sys
from typing import Any, NamedTuple

from fastapi import HTTPException

from config.prompts._gender import prompt_character

from ._shared import logger, validate_character_name_param


_UNSET = object()
DEFAULT_RELEASED_CLAIM_TOKEN_LIMIT = 4096


class WorkshopPublicationHold(NamedTuple):
    """A Workshop deletion outlives Main's process-local generation counter."""

    held: bool
    generation: int | None
    character_uid: str


AdmissionClaim = tuple[bool, int | None] | WorkshopPublicationHold


def track_detached_background_task(
    task: asyncio.Task,
    background_tasks: set[asyncio.Task],
    *,
    current_tasks_getter: Callable[[], set[asyncio.Task]] | None = None,
) -> asyncio.Task:
    """Keep a detached background task alive and log unhandled exceptions on completion."""
    background_tasks.add(task)

    def _on_done(done_task: asyncio.Task) -> None:
        background_tasks.discard(done_task)
        if current_tasks_getter is not None:
            current_tasks = current_tasks_getter()
            if current_tasks is not background_tasks:
                current_tasks.discard(done_task)
        if not done_task.cancelled():
            exc = done_task.exception()
            if exc:
                logger.warning(f"[MemoryServer] 后台任务异常: {exc}")

    task.add_done_callback(_on_done)
    return task


def spawn_detached_task_with_context(
    coro: Coroutine[Any, Any, Any],
    *,
    admitted_context: ContextVar[frozenset[str]],
    background_tasks: set[asyncio.Task],
    current_tasks_getter: Callable[[], set[asyncio.Task]] | None = None,
    track_task: Callable[[asyncio.Task], asyncio.Task] | None = None,
) -> asyncio.Task:
    """Create a detached task with an empty admission context and strong ref."""
    context_token = admitted_context.set(frozenset())
    try:
        task = asyncio.create_task(coro)
    finally:
        admitted_context.reset(context_token)
    if track_task is not None:
        return track_task(task)
    return track_detached_background_task(
        task,
        background_tasks,
        current_tasks_getter=current_tasks_getter,
    )


class CharacterTaskKind(str, Enum):
    """Per-character background task categories managed by the registry."""

    CORRECTION = "correction"
    COMPRESS_BACKUP = "compress_backup"
    INTROSPECTION = "introspection"
    PINNED_REVIEW = "pinned_review"
    PERSONA_REFINE = "persona_refine"
    REFLECTION_REFINE = "reflection_refine"
    SCOPED_REFINE = "scoped_refine"
    POST_TURN = "post_turn"  # multi-slot
    DRAINING_BACKUP = "draining_backup"  # multi-slot


SINGLE_SLOT_KINDS: tuple[CharacterTaskKind, ...] = (
    CharacterTaskKind.CORRECTION,
    CharacterTaskKind.COMPRESS_BACKUP,
    CharacterTaskKind.INTROSPECTION,
    CharacterTaskKind.PINNED_REVIEW,
    CharacterTaskKind.PERSONA_REFINE,
    CharacterTaskKind.REFLECTION_REFINE,
    CharacterTaskKind.SCOPED_REFINE,
)

MULTI_SLOT_KINDS: tuple[CharacterTaskKind, ...] = (
    CharacterTaskKind.POST_TURN,
    CharacterTaskKind.DRAINING_BACKUP,
)

DERIVED_TASK_KINDS: tuple[CharacterTaskKind, ...] = (
    *SINGLE_SLOT_KINDS,
    CharacterTaskKind.DRAINING_BACKUP,
)

ALL_TASK_KINDS: tuple[CharacterTaskKind, ...] = (
    *SINGLE_SLOT_KINDS,
    CharacterTaskKind.DRAINING_BACKUP,
    CharacterTaskKind.POST_TURN,
)

SINGLE_SLOT_ATTR_NAMES: dict[CharacterTaskKind, str] = {
    CharacterTaskKind.CORRECTION: "correction_tasks",
    CharacterTaskKind.COMPRESS_BACKUP: "compress_backup_tasks",
    CharacterTaskKind.INTROSPECTION: "introspection_tasks",
    CharacterTaskKind.PINNED_REVIEW: "pinned_review_tasks",
    CharacterTaskKind.PERSONA_REFINE: "persona_refine_tasks",
    CharacterTaskKind.REFLECTION_REFINE: "reflection_refine_tasks",
    CharacterTaskKind.SCOPED_REFINE: "scoped_refine_tasks",
}


@dataclass(frozen=True)
class SlotBinding:
    """Late-binding accessor for a mutable attribute on a module or object.

    Each ``get()`` call dynamically evaluates ``getattr(target, attr_name)`` so
    test monkeypatches that rebind a module global (for example
    ``monkeypatch.setattr(review, "compress_backup_tasks", {})``) take effect
    without any stale container alias.
    """

    target: Any
    attr_name: str
    import_if_missing: bool = False

    def resolve_target(self) -> Any:
        """Resolve the bound module or object without caching its attributes."""
        if isinstance(self.target, str):
            module = sys.modules.get(self.target)
            if module is None:
                if not self.import_if_missing:
                    return None
                module = importlib.import_module(self.target)
            return module
        if callable(self.target):
            return self.target()
        return self.target

    def get(self, default: Any = _UNSET) -> Any:
        """Read ``attr_name`` dynamically from the resolved target."""
        owner = self.resolve_target()
        if owner is None:
            if default is _UNSET:
                raise AttributeError(
                    f"Late-bound target {self.target!r} is not loaded for {self.attr_name!r}"
                )
            return default
        if default is _UNSET:
            return getattr(owner, self.attr_name)
        return getattr(owner, self.attr_name, default)


def _forget_directive_recent_lines(character_name: str) -> None:
    """Clear buffered directive-extraction lines for a character being drained."""
    try:
        from memory.directive_extraction import forget_recent_lines

        forget_recent_lines(character_name)
    except Exception:  # pragma: no cover - defensive
        pass


class CharacterTaskRegistry:
    """Single registry for per-character background tasks and admission state.

    When constructed with ``SlotBinding`` instances (via
    ``bind_memory_server``), every container read and write delegates through
    ``SlotBinding.get()`` so module-level monkeypatches remain the single
    source of truth. When constructed without bindings, private in-memory
    containers are created for isolated testing.
    """

    def __init__(
        self,
        *,
        single_slot_bindings: Mapping[CharacterTaskKind, SlotBinding] | None = None,
        multi_slot_bindings: Mapping[CharacterTaskKind, SlotBinding] | None = None,
        correction_cancel_flags_binding: SlotBinding | None = None,
        compress_backup_generations_binding: SlotBinding | None = None,
        spawn_locks_binding: SlotBinding | None = None,
        retired_names_binding: SlotBinding | None = None,
        publication_held_names_binding: SlotBinding | None = None,
        admission_claims_binding: SlotBinding | None = None,
        released_claim_tokens_binding: SlotBinding | None = None,
        released_claim_token_limit_binding: SlotBinding | None = None,
        spawner_binding: SlotBinding | None = None,
        admitted_context_binding: SlotBinding | None = None,
        background_tasks_binding: SlotBinding | None = None,
        generation_capturer_binding: SlotBinding | None = None,
        config_manager_binding: SlotBinding | None = None,
        periodic_write_admitted_binding: SlotBinding | None = None,
        publication_held_checker_binding: SlotBinding | None = None,
        lifecycle_gate: Any = None,
        released_claim_token_limit: int = DEFAULT_RELEASED_CLAIM_TOKEN_LIMIT,
    ) -> None:
        self._single_slot_bindings: dict[CharacterTaskKind, SlotBinding] = dict(
            single_slot_bindings or {}
        )
        self._multi_slot_bindings: dict[CharacterTaskKind, SlotBinding] = dict(
            multi_slot_bindings or {}
        )
        self._correction_cancel_flags_binding = correction_cancel_flags_binding
        self._compress_backup_generations_binding = compress_backup_generations_binding
        self._spawn_locks_binding = spawn_locks_binding
        self._retired_names_binding = retired_names_binding
        self._publication_held_names_binding = publication_held_names_binding
        self._admission_claims_binding = admission_claims_binding
        self._released_claim_tokens_binding = released_claim_tokens_binding
        self._released_claim_token_limit_binding = released_claim_token_limit_binding
        self._spawner_binding = spawner_binding
        self._admitted_context_binding = admitted_context_binding
        self._background_tasks_binding = background_tasks_binding
        self._generation_capturer_binding = generation_capturer_binding
        self._config_manager_binding = config_manager_binding
        self._periodic_write_admitted_binding = periodic_write_admitted_binding
        self._publication_held_checker_binding = publication_held_checker_binding
        self._lifecycle_gate = lifecycle_gate
        self._default_released_claim_token_limit = released_claim_token_limit

        # Self-owned fallback containers for standalone test instances.
        # Production instances always read through SlotBinding.get() instead.
        self._owned_single_slots: dict[CharacterTaskKind, dict[str, asyncio.Task]] = {
            kind: {} for kind in SINGLE_SLOT_KINDS
        }
        self._owned_multi_slots: dict[CharacterTaskKind, dict[str, set[asyncio.Task]]] = {
            kind: {} for kind in MULTI_SLOT_KINDS
        }
        self._owned_correction_cancel_flags: dict[str, asyncio.Event] = {}
        self._owned_compress_backup_generations: dict[str, tuple[str, int] | None] = {}
        self._owned_spawn_locks: dict[str, asyncio.Lock] = {}
        self._owned_retired_names: set[str] = set()
        self._owned_publication_held_names: set[str] = set()
        self._owned_admission_claims: dict[str, dict[str, AdmissionClaim]] = {}
        self._owned_released_claim_tokens: OrderedDict[tuple[str, str], None] = (
            OrderedDict()
        )
        self._owned_background_tasks: set[asyncio.Task] = set()
        self._owned_admitted_context: ContextVar[frozenset[str]] = ContextVar(
            "standalone_task_registry_admitted_context",
            default=frozenset(),
        )

    @classmethod
    def bind_memory_server(
        cls,
        *,
        review_module: Any,
        post_turn_module: Any = "app.memory_server.post_turn",
        runtime_module: Any = "app.memory_server.runtime",
    ) -> "CharacterTaskRegistry":
        """Build the production registry late-bound to memory_server module globals."""
        single_bindings = {
            kind: SlotBinding(review_module, attr_name)
            for kind, attr_name in SINGLE_SLOT_ATTR_NAMES.items()
        }
        multi_bindings = {
            CharacterTaskKind.POST_TURN: SlotBinding(
                post_turn_module,
                "_character_post_turn_tasks",
                import_if_missing=True,
            ),
            CharacterTaskKind.DRAINING_BACKUP: SlotBinding(
                review_module,
                "_draining_backups",
            ),
        }
        def _resolve_fallback_runtime() -> Any:
            if isinstance(runtime_module, str):
                return importlib.import_module(runtime_module)
            return runtime_module

        def _resolve_review_runtime() -> Any:
            bound_runtime = getattr(review_module, "runtime", None)
            if bound_runtime is not None:
                return bound_runtime
            return _resolve_fallback_runtime()

        def _resolve_runtime_for_attr(attr_name: str) -> Any:
            bound_runtime = getattr(review_module, "runtime", None)
            if bound_runtime is not None and hasattr(bound_runtime, attr_name):
                return bound_runtime
            return _resolve_fallback_runtime()

        return cls(
            single_slot_bindings=single_bindings,
            multi_slot_bindings=multi_bindings,
            correction_cancel_flags_binding=SlotBinding(
                review_module, "correction_cancel_flags",
            ),
            compress_backup_generations_binding=SlotBinding(
                review_module, "compress_backup_task_generations",
            ),
            spawn_locks_binding=SlotBinding(
                review_module, "_review_spawn_locks",
            ),
            retired_names_binding=SlotBinding(
                review_module, "_retired_derived_task_names",
            ),
            publication_held_names_binding=SlotBinding(
                review_module, "_publication_held_derived_task_names",
            ),
            admission_claims_binding=SlotBinding(
                review_module, "_derived_task_admission_claims",
            ),
            released_claim_tokens_binding=SlotBinding(
                review_module, "_released_derived_task_claim_tokens",
            ),
            released_claim_token_limit_binding=SlotBinding(
                review_module, "_RELEASED_DERIVED_TASK_CLAIM_TOKEN_LIMIT",
            ),
            spawner_binding=SlotBinding(
                lambda: _resolve_runtime_for_attr("_spawn_background_task"),
                "_spawn_background_task",
            ),
            admitted_context_binding=SlotBinding(
                lambda: _resolve_runtime_for_attr("_admitted_character_context"),
                "_admitted_character_context",
            ),
            background_tasks_binding=SlotBinding(
                lambda: _resolve_runtime_for_attr("_BACKGROUND_TASKS"),
                "_BACKGROUND_TASKS",
            ),
            generation_capturer_binding=SlotBinding(
                review_module, "_capture_character_admission_generation",
            ),
            config_manager_binding=SlotBinding(
                _resolve_review_runtime, "_config_manager",
            ),
            periodic_write_admitted_binding=SlotBinding(
                review_module, "is_character_periodic_write_admitted",
            ),
            publication_held_checker_binding=SlotBinding(
                review_module, "is_character_publication_held",
            ),
        )

    # ── Dynamic container accessors (zero cached production references) ──

    def slot_map(self, kind: CharacterTaskKind) -> dict[str, asyncio.Task]:
        """Return the active dict for a single-slot task kind."""
        if kind not in SINGLE_SLOT_KINDS:
            raise ValueError(f"{kind!r} is not a single-slot task kind")
        binding = self._single_slot_bindings.get(kind)
        if binding is not None:
            return binding.get()
        return self._owned_single_slots[kind]

    def multi_slot_map(self, kind: CharacterTaskKind) -> dict[str, set[asyncio.Task]]:
        """Return the active dict-of-sets for a multi-slot task kind."""
        if kind not in MULTI_SLOT_KINDS:
            raise ValueError(f"{kind!r} is not a multi-slot task kind")
        binding = self._multi_slot_bindings.get(kind)
        if binding is not None:
            return binding.get()
        return self._owned_multi_slots[kind]

    def correction_cancel_flags(self) -> dict[str, asyncio.Event]:
        """Return the active correction cancellation event map."""
        if self._correction_cancel_flags_binding is not None:
            return self._correction_cancel_flags_binding.get()
        return self._owned_correction_cancel_flags

    def compress_backup_generations(self) -> dict[str, tuple[str, int] | None]:
        """Return the active backup-compression admission generation map."""
        if self._compress_backup_generations_binding is not None:
            return self._compress_backup_generations_binding.get()
        return self._owned_compress_backup_generations

    def spawn_locks(self) -> dict[str, asyncio.Lock]:
        """Return the active per-character spawn lock map."""
        if self._spawn_locks_binding is not None:
            return self._spawn_locks_binding.get()
        return self._owned_spawn_locks

    def retired_names(self) -> set[str]:
        """Return the active set of retired character names."""
        if self._retired_names_binding is not None:
            return self._retired_names_binding.get()
        return self._owned_retired_names

    def publication_held_names(self) -> set[str]:
        """Return the active set of publication-held character names."""
        if self._publication_held_names_binding is not None:
            return self._publication_held_names_binding.get()
        return self._owned_publication_held_names

    def admission_claims(self) -> dict[str, dict[str, AdmissionClaim]]:
        """Return the active per-character lifecycle claim map."""
        if self._admission_claims_binding is not None:
            return self._admission_claims_binding.get()
        return self._owned_admission_claims

    def released_claim_tokens(self) -> OrderedDict[tuple[str, str], None]:
        """Return the active bounded LRU of already-released claim tokens."""
        if self._released_claim_tokens_binding is not None:
            return self._released_claim_tokens_binding.get()
        return self._owned_released_claim_tokens

    def _released_claim_token_limit(self) -> int:
        if self._released_claim_token_limit_binding is not None:
            return int(self._released_claim_token_limit_binding.get())
        return self._default_released_claim_token_limit

    def _capture_generation(self, character_name: str) -> int | None:
        if self._generation_capturer_binding is not None:
            capturer = self._generation_capturer_binding.get(None)
            if callable(capturer):
                return capturer(character_name)
        return None

    def _check_publication_held(self, character_name: str) -> bool:
        if self._publication_held_checker_binding is not None:
            checker = self._publication_held_checker_binding.get(None)
            if callable(checker):
                return bool(checker(character_name))
        return self.is_publication_held(character_name)

    def _check_periodic_write_admitted(self, character_name: str) -> bool:
        if self._periodic_write_admitted_binding is not None:
            checker = self._periodic_write_admitted_binding.get(None)
            if callable(checker):
                return bool(checker(character_name))
        return self.is_periodic_write_admitted(character_name)

    def _spawn_detached(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
        if self._spawner_binding is not None:
            spawner = self._spawner_binding.get()
            return spawner(coro)
        if self._lifecycle_gate is not None:
            return self._lifecycle_gate.spawn_detached_task(coro)
        ctx_var = (
            self._admitted_context_binding.get()
            if self._admitted_context_binding is not None
            else self._owned_admitted_context
        )
        tasks_getter = (
            self._background_tasks_binding.get
            if self._background_tasks_binding is not None
            else (lambda: self._owned_background_tasks)
        )
        return spawn_detached_task_with_context(
            coro,
            admitted_context=ctx_var,
            background_tasks=tasks_getter(),
            current_tasks_getter=tasks_getter,
        )

    # ── Spawn lock & task lookup ─────────────────────────────────────────

    def get_spawn_lock(self, name: str) -> asyncio.Lock:
        """Return or lazily construct the per-character spawn lock."""
        locks = self.spawn_locks()
        lock = locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            locks[name] = lock
        return lock

    def get_task(self, kind: CharacterTaskKind, name: str) -> asyncio.Task | None:
        """Return the current single-slot task for ``(kind, name)``, if any."""
        return self.slot_map(kind).get(name)

    def has_active(
        self,
        name: str,
        *,
        kinds: Iterable[CharacterTaskKind] | None = None,
    ) -> bool:
        """Return whether any tracked task for ``name`` in ``kinds`` is still running."""
        selected = tuple(kinds) if kinds is not None else ALL_TASK_KINDS
        for kind in selected:
            if kind in SINGLE_SLOT_KINDS:
                task = self.slot_map(kind).get(name)
                if task is not None and not task.done():
                    return True
            else:
                tasks = self.multi_slot_map(kind).get(name)
                if tasks and any(not task.done() for task in tasks):
                    return True
        return False

    # ── Registration, spawning, and identity-checked cleanup ─────────────

    def track_multi(
        self,
        kind: CharacterTaskKind,
        name: str,
        task: asyncio.Task,
    ) -> asyncio.Task:
        """Attach an existing task to a multi-slot per-character set."""
        container = self.multi_slot_map(kind)
        tasks = container.setdefault(name, set())
        tasks.add(task)

        def _discard(done_task: asyncio.Task) -> None:
            tasks.discard(done_task)
            current_container = self.multi_slot_map(kind)
            if not tasks and current_container.get(name) is tasks:
                current_container.pop(name, None)

        add_done_callback = getattr(task, "add_done_callback", None)
        if callable(add_done_callback):
            add_done_callback(_discard)
        return task

    def clear_if_same(
        self,
        kind: CharacterTaskKind,
        name: str,
        task: asyncio.Task | None,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> bool:
        """Remove a single-slot task entry only if it still refers to ``task``."""
        removed = False
        slot = self.slot_map(kind)
        if task is not None and slot.get(name) is task:
            slot.pop(name, None)
            removed = True
            if kind is CharacterTaskKind.COMPRESS_BACKUP:
                self.compress_backup_generations().pop(name, None)
        if kind is CharacterTaskKind.CORRECTION and cancel_event is not None:
            flags = self.correction_cancel_flags()
            if flags.get(name) is cancel_event:
                flags.pop(name, None)
        return removed

    def spawn_for_character(
        self,
        kind: CharacterTaskKind,
        name: str,
        coro: Coroutine[Any, Any, Any],
        *,
        auto_cleanup: bool = True,
        cancel_event: asyncio.Event | None = None,
        generation: Any = _UNSET,
        displace_to_draining: bool = False,
        spawner: Callable[[Coroutine[Any, Any, Any]], asyncio.Task] | None = None,
    ) -> asyncio.Task:
        """Spawn a detached character task (empty admission context) and register it.

        Background work never inherits the foreground request admission lease.
        Single-slot entries are automatically removed on task completion when
        ``auto_cleanup`` is enabled, using identity comparison so a concurrent
        replacement task is never evicted.
        """
        # The task inherits the character it works for, not the one its spawner was serving.
        with prompt_character(name):
            task = spawner(coro) if spawner is not None else self._spawn_detached(coro)
        if kind in MULTI_SLOT_KINDS:
            if task is not None:
                return self.track_multi(kind, name, task)
            return task

        slot = self.slot_map(kind)
        if displace_to_draining and kind is CharacterTaskKind.COMPRESS_BACKUP:
            previous = slot.get(name)
            if previous is not None and not previous.done():
                self.track_multi(CharacterTaskKind.DRAINING_BACKUP, name, previous)
        if kind is CharacterTaskKind.CORRECTION and cancel_event is not None:
            self.correction_cancel_flags()[name] = cancel_event
        if task is not None:
            slot[name] = task
        if kind is CharacterTaskKind.COMPRESS_BACKUP and generation is not _UNSET:
            self.compress_backup_generations()[name] = generation

        if auto_cleanup and task is not None:
            add_done_callback = getattr(task, "add_done_callback", None)
            if callable(add_done_callback):
                def _cleanup(done_task: asyncio.Task) -> None:
                    self.clear_if_same(
                        kind, name, done_task, cancel_event=cancel_event,
                    )

                add_done_callback(_cleanup)
        return task

    # ── Admission & lifecycle fencing queries ────────────────────────────

    def is_retired(self, character_name: str) -> bool:
        """Return whether ``character_name`` is currently retired from derived tasks."""
        return character_name in self.retired_names()

    def is_publication_held(self, character_name: str) -> bool:
        """Return whether a lifecycle transaction has fenced the old identity."""
        return character_name in self.publication_held_names()

    def is_periodic_write_admitted(self, character_name: str) -> bool:
        """Return whether a periodic memory loop may write to this identity now."""
        names = {character_name}
        try:
            names.add(validate_character_name_param(character_name))
        except HTTPException:
            # Raw roster keys may not pass strict route validation; still check the raw spelling.
            pass
        retired = self.retired_names()
        return not any(
            name in retired or self._check_publication_held(name)
            for name in names
        )

    async def ais_periodic_write_admitted(self, character_name: str) -> bool:
        """Check admission, verify presence in the character roster, and recheck."""
        if not self._check_periodic_write_admitted(character_name):
            return False
        if self._config_manager_binding is not None:
            config_manager = self._config_manager_binding.get(None)
            if config_manager is None:
                return False
            try:
                characters = await config_manager.aload_characters()
            except Exception as exc:
                logger.debug(
                    f"[PeriodicGate] {character_name}: 重新加载角色列表失败，本轮跳过: {exc}"
                )
                return False
            if character_name not in (characters.get("猫娘") or {}):
                return False
        return self._check_periodic_write_admitted(character_name)

    def is_claim_active(self, character_name: str, claim_token: str) -> bool:
        """Return whether one lifecycle operation still owns its admission claim."""
        claims = self.admission_claims().get(character_name)
        return bool(claims and claim_token in claims)

    def workshop_holds(self, name: str) -> dict[str, str]:
        """Snapshot only the explicit Workshop claims, keyed by their owner tokens."""
        return {
            token: claim.character_uid
            for token, claim in self.admission_claims().get(name, {}).items()
            if isinstance(claim, WorkshopPublicationHold)
        }

    def recompute_admission_unlocked(self, character_name: str) -> None:
        """Recompute retired and publication-held sets from active claims."""
        all_claims = self.admission_claims()
        retired = self.retired_names()
        held = self.publication_held_names()
        claims = all_claims.get(character_name)
        if claims:
            retired.add(character_name)
            if any(claim[0] for claim in claims.values()):
                held.add(character_name)
            else:
                held.discard(character_name)
            return
        all_claims.pop(character_name, None)
        held.discard(character_name)
        retired.discard(character_name)

    def remember_released_claim_token_unlocked(
        self, character_name: str, claim_token: str,
    ) -> None:
        """Record a released claim token in the bounded LRU to reject late arrivals."""
        tokens = self.released_claim_tokens()
        key = (character_name, claim_token)
        tokens[key] = None
        tokens.move_to_end(key)
        limit = self._released_claim_token_limit()
        while len(tokens) > limit:
            tokens.popitem(last=False)

    # ── Cancellation, draining, and claim lifecycle ──────────────────────

    async def cancel_and_drain(
        self,
        character_name: str,
        *,
        kinds: Iterable[CharacterTaskKind] | None = None,
    ) -> int:
        """Cancel and await tasks for ``character_name`` in ``kinds`` (all by default).

        When ``POST_TURN`` is included, clears directive-extraction recent lines
        via ``memory.directive_extraction.forget_recent_lines`` before cancelling
        tasks, preserving the post-turn drain side-effect contract.
        """
        selected = tuple(kinds) if kinds is not None else ALL_TASK_KINDS
        selected_set = set(selected)
        post_turn_only = selected_set == {CharacterTaskKind.POST_TURN}

        cancel_event: asyncio.Event | None = None
        if CharacterTaskKind.CORRECTION in selected_set:
            cancel_event = self.correction_cancel_flags().get(character_name)
            if cancel_event is not None:
                cancel_event.set()

        if CharacterTaskKind.POST_TURN in selected_set:
            _forget_directive_recent_lines(character_name)

        candidates: list[asyncio.Task] = []
        single_selected = [k for k in selected if k in SINGLE_SLOT_KINDS]
        for kind in single_selected:
            task = self.slot_map(kind).get(character_name)
            if task is not None and not task.done() and task not in candidates:
                candidates.append(task)
                task.cancel()

        if CharacterTaskKind.POST_TURN in selected_set:
            post_turn_tasks = self.multi_slot_map(CharacterTaskKind.POST_TURN).get(
                character_name, (),
            )
            for task in list(post_turn_tasks):
                if not task.done() and task not in candidates:
                    candidates.append(task)
                    task.cancel()

        if CharacterTaskKind.DRAINING_BACKUP in selected_set:
            # Displaced workers are already cancelling; drain their shielded
            # writes without cancelling a second time.
            draining_tasks = self.multi_slot_map(CharacterTaskKind.DRAINING_BACKUP).get(
                character_name, (),
            )
            for task in list(draining_tasks):
                if not task.done() and task not in candidates:
                    candidates.append(task)

        for task in candidates:
            try:
                await task
            except asyncio.CancelledError:
                # Expected while draining tasks that were just cancelled above.
                pass
            except Exception as exc:
                if post_turn_only:
                    logger.warning(
                        "取消角色 %s 的 post-turn 任务时出现异常: %s",
                        character_name,
                        exc,
                    )
                else:
                    logger.warning(
                        "取消角色 %s 的派生记忆任务时出现异常: %s",
                        character_name,
                        exc,
                    )

        for kind in single_selected:
            slot = self.slot_map(kind)
            task = slot.get(character_name)
            if task is None or task.done():
                slot.pop(character_name, None)

        if CharacterTaskKind.CORRECTION in selected_set:
            flags = self.correction_cancel_flags()
            if flags.get(character_name) is cancel_event:
                flags.pop(character_name, None)

        if CharacterTaskKind.COMPRESS_BACKUP in selected_set:
            if self.slot_map(CharacterTaskKind.COMPRESS_BACKUP).get(character_name) is None:
                self.compress_backup_generations().pop(character_name, None)

        return len(candidates)

    async def retire_and_cancel_derived(
        self,
        character_name: str,
        *,
        hold_until_publication: bool = False,
        claim_token: str | None = None,
        claim_generation: int | None = None,
        workshop_character_uid: str | None = None,
    ) -> int | None:
        """Retire derived-task admission under the spawn lock, then cancel and drain."""
        async with self.get_spawn_lock(character_name):
            if claim_token:
                released = self.released_claim_tokens()
                released_key = (character_name, claim_token)
                if released_key in released:
                    released.move_to_end(released_key)
                    return None
                claims = self.admission_claims().setdefault(character_name, {})
                previous = claims.get(claim_token)
                if workshop_character_uid is not None:
                    claim = WorkshopPublicationHold(True, claim_generation, workshop_character_uid)
                    if previous is not None and previous != claim:
                        return None
                    claims[claim_token] = claim
                elif not isinstance(previous, WorkshopPublicationHold):
                    generation = previous[1] if previous else claim_generation
                    if not previous and generation is None:
                        generation = self._capture_generation(character_name)
                    claims[claim_token] = (bool((previous and previous[0]) or hold_until_publication), generation)
            self.retired_names().add(character_name)
            if hold_until_publication:
                self.publication_held_names().add(character_name)
            return await self.cancel_and_drain(
                character_name,
                kinds=DERIVED_TASK_KINDS,
            )

    async def release_admission_claim(
        self,
        character_name: str,
        claim_token: str,
    ) -> None:
        """Release only the admission claim owned by one lifecycle operation."""
        async with self.get_spawn_lock(character_name):
            self.remember_released_claim_token_unlocked(character_name, claim_token)
            claims = self.admission_claims().get(character_name)
            if not claims or claim_token not in claims:
                return
            claims.pop(claim_token)
            self.recompute_admission_unlocked(character_name)

    def _resume_generation_unlocked(self, name: str, generation: int | None) -> None:
        # A restarted Main can reuse the same counter for a different UID
        # or reset it for the same UID. Only the roster check in /reload
        # can supersede a Workshop hold. Ordinary holds keep their contract.
        claims = self.admission_claims().get(name)
        if claims:
            for token, claim in list(claims.items()):
                if not isinstance(claim, WorkshopPublicationHold) and (
                    generation is None or claim[1] != generation
                ):
                    claims.pop(token, None)
        self.recompute_admission_unlocked(name)

    async def resume_admission(
        self,
        character_name: str,
        published_generation: int | None = None,
    ) -> None:
        """Open a published identity without clearing same-generation claims."""
        async with self.get_spawn_lock(character_name):
            generation = (
                published_generation
                if published_generation is not None
                else self._capture_generation(character_name)
            )
            self._resume_generation_unlocked(character_name, generation)

    async def reconcile_admission(
        self,
        active_names: set[str],
        *,
        resume_names: set[str] | None = None,
        resume_generations: dict[str, int] | None = None,
    ) -> None:
        """Re-enable retired names only after reload observes a published identity."""
        explicit_resume = resume_names or set()
        for name in sorted(self.retired_names().intersection(active_names)):
            async with self.get_spawn_lock(name):
                if name in explicit_resume:
                    generation = (resume_generations or {}).get(name)
                    if generation is None:
                        generation = self._capture_generation(name)
                    self._resume_generation_unlocked(name, generation)
                    continue
                if self.admission_claims().get(name):
                    continue
                if name in self.publication_held_names():
                    continue
                self.publication_held_names().discard(name)
                self.retired_names().discard(name)
