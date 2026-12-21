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

"""Commission-in-manager lifecycle table, symmetric fence helpers, and cleanup scopes.

This module is the single source of truth for the volatile, in-memory half of
``TaskAgentManager``'s commission lifecycle. It intentionally imports nothing from
``manager.py``, any mixin, or ``ledger.py`` so every submodule can depend on it
without circular imports.

Two-layer boundary (durable vs. volatile)
-----------------------------------------
* **Durable layer (``Ledger`` / SQLite)**: authoritative commission statuses
  (``queued``, ``working`` with optional ``resting_since``, ``waiting_user``,
  ``done``, ``blocked``, ``failed``, ``cancelled``). On host restart,
  ``Ledger._reconcile()`` moves every active, non-resting, non-deferred commission
  from a previous host instance to ``failed`` in one ``BEGIN IMMEDIATE``
  transaction. In-memory fences MUST NOT be duplicated to disk unless the owner
  explicitly designs a resume-across-restart contract (as with ``resting_since``
  and ``wind_up_left``).
* **Volatile layer (``TaskAgentManager``)**: runtime slots (``_sessions``),
  session ownership holds (``_held_by``), waiting queue (``_queue``), per-slot /
  per-round transient state, and in-flight concurrency fences ("while X is in
  progress, disallow Y").

Commission placement transitions in ``TaskAgentManager``::

    M0  (absent)            -> settling_for_queue  ``submit`` settles model before queueing
                                                   (``_settling_for_queue``; ``abort`` marks
                                                   ``_stopped_while_settling``)
    M1  (absent | settling) -> queued              placed in ``_queue`` waiting for a slot or
                                                   session hold (optionally under ``_asking_beside``);
                                                   one that was handed over, before those of its
                                                   session filed after it (``_queue_as_filed``)
    M2  (absent | queued)   -> in_slot             ``_take_place`` (ZERO-await check + claim):
                                                   populates ``_sessions[cid]`` and ``_held_by[sid]``
    M3  in_slot             -> held_without_slot   runtime closed while ``waiting_user`` or waiting
                                                   on children; ``_held_by[sid]`` stays until
                                                   ``_settle_hold``
    M4  held | ended        -> taking_up |         ``_take_up_again`` / ``_answer_closed`` /
                               requeueing          ``_answer_untaken`` / ``_wake_working`` claiming
                                                   a slot or requeueing to ``M1``/``M2``
    M5  in_slot             -> requeue_release     ``_release`` when ``cid in _queue`` or
                                                   ``cid in _requeueing``: clears ``SLOT_EPHEMERAL``
                                                   while preserving ``ROUND_EPHEMERAL`` for the next
                                                   attempt
    M6  in_slot             -> discarded           ``_discard``: clears ``SLOT_EPHEMERAL`` and
                                                   ``ROUND_EPHEMERAL``, revokes gateway, spawns
                                                   ``_settle_hold``
    M7  any                 -> ended / terminal    ``_on_commission_change``: drops ``_side_said``
                                                   and settles usage on ``ENDED_STATUSES``; drops
                                                   ``COMMISSION_TERMINAL`` and prunes ``_session_of``
                                                   on terminal ``done`` / ``cancelled``
    M8  any                 -> shutdown            ``shutdown`` cancels timers and waits up to
                                                   bounded timeouts on ``_starting`` / ``_merges`` /
                                                   ``_fork_records`` / ``_usage_writes`` (via
                                                   ``_settle_usage``); work still unfinished past
                                                   timeout may keep running briefly or drop
                                                   unpersisted usage on exit. On next host open,
                                                   ``Ledger._reconcile()`` reconciles persisted
                                                   commission/session rows only (never unpersisted
                                                   usage).

Concurrency fence taxonomy (in-memory only; never persisted)
------------------------------------------------------------
* **Active-set fences** (``set[K]``):
  - Wrapped with ``ActiveSetFence``: ``_settling_for_queue``, ``_requeueing``,
    ``_handing_claims``, ``_made_for_hand_over``. Cross-task exclusive claims
    (``_requeueing``) use ``claim()`` so a queued ``done_callback`` cannot clear
    a later caller's claim after the owning invocation has already released its own.
  - Semantically equivalent manual sets (not yet migrated): ``_taking_up``,
    ``_merging``, ``_telling_of_copies``, ``_copies_on_the_way``,
    ``_registering_forks``, ``_side_ask_dirs``, ``_staff_proposing``.
* **Reference-counted fences** (``dict[K, int]``):
  - Wrapped with ``RefCountFence``: ``_answering_closed_refs`` (maintains
    ``_answering_closed`` via ``on_zero`` discard so overlapping closed-answer
    handoffs never drop an accepted answer or lose their fence early),
    ``_noting``, ``_handing_back_to`` (scoped carry-on / hand-back paths;
    ``_beside``'s cross-method hold stays manual), ``_taint_persisting``,
    ``_usage_writes_for``. Wrapped entries are always deleted when their count
    reaches zero (never left as ``0``).
  - Semantically equivalent manual ref-count dicts (not yet migrated):
    ``_copying_from``, ``_staff_asking``.
* **Scalar counters** (``int``, not dict-keyed — do not pass to ``RefCountFence``):
  ``_usage_reading``, ``_trees_making``, ``_trees_looking``.
* **Keyed locks & event holds**:
  ``_settle_locks``, ``_usage_asks``, ``_usage_locks`` (with ``_usage_lock_refs``),
  ``_landing_locks`` (with ``_landing_lock_refs``), ``_held``, ``_clearing``,
  ``_clearing_workdirs``, ``_asking_beside``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum
from typing import Any, Generic, Literal, TypeVar

K = TypeVar("K")


class ActiveSetFence(Generic[K]):
    """Symmetric, one-shot ownership wrapper around an existing ``set[K]`` fence.

    Wraps the manager's live ``set`` container in place (preserving attribute
    identity for callers and tests that inspect the backing set directly).
    """

    __slots__ = ("_backing",)

    def __init__(self, backing: set[K]) -> None:
        self._backing = backing

    @property
    def backing(self) -> set[K]:
        """Return the wrapped ``set`` container."""
        return self._backing

    def claim(self, key: K) -> Callable[[Any], None]:
        """Exclusively claim ``key`` and return a one-shot release callback ``release(_done=None)``.

        Raises ``RuntimeError`` if ``key`` is already present in the backing set:
        overlapping claims on the same key are rejected so a nested release can
        never clear another active holder's fence (use ``try_claim()`` when
        callers race to acquire exclusivity, or ``RefCountFence`` when overlapping
        holds on the same key are intended).

        Because claims for a key never overlap and the returned release callback
        is one-shot, it can be shared safely between a coroutine's ``finally``
        block and ``task.add_done_callback(release)``: pre-start cancellation
        still cleans up, while a queued callback firing after normal release
        never wipes a subsequent caller's claim on the same key.
        """
        if key in self._backing:
            raise RuntimeError(
                f"ActiveSetFence key {key!r} is already held; "
                "use try_claim() for exclusive checks or RefCountFence for overlapping holds"
            )
        self._backing.add(key)
        owned = [True]

        def _release(_done: Any = None) -> None:
            if owned[0]:
                owned[0] = False
                self._backing.discard(key)

        return _release

    def try_claim(self, key: K) -> Callable[[Any], None] | None:
        """Atomically claim ``key`` if absent; return ``None`` if already held."""
        if key in self._backing:
            return None
        return self.claim(key)

    @contextlib.contextmanager
    def hold(self, key: K) -> Iterator[None]:
        """Exclusively hold ``key`` in the backing set for the duration of a ``with`` block.

        Raises ``RuntimeError`` if ``key`` is already held; callers that permit
        overlapping holds on the same key must use ``RefCountFence`` instead.
        """
        release = self.claim(key)
        try:
            yield
        finally:
            release()


class RefCountFence(Generic[K]):
    """Symmetric, one-shot reference-counted wrapper around an existing ``dict[K, int]``.

    Guarantees counts never leak zero-valued entries and that each acquired
    handle decrements at most once.
    """

    __slots__ = ("_backing",)

    def __init__(self, backing: dict[K, int]) -> None:
        self._backing = backing

    @property
    def backing(self) -> dict[K, int]:
        """Return the wrapped ``dict[K, int]`` container."""
        return self._backing

    def acquire(
        self,
        key: K,
        *,
        on_zero: Callable[[], None] | None = None,
    ) -> Callable[[Any], None]:
        """Increment ``key`` and return a one-shot release callback ``release(_done=None)``.

        When the count drops to zero, ``key`` is removed from the backing dict
        and ``on_zero`` (if given) is invoked.
        """
        self._backing[key] = self._backing.get(key, 0) + 1
        owned = [True]

        def _release(_done: Any = None) -> None:
            if not owned[0]:
                return
            owned[0] = False
            left = self._backing.get(key, 0) - 1
            if left > 0:
                self._backing[key] = left
            else:
                self._backing.pop(key, None)
                if on_zero is not None:
                    on_zero()

        return _release

    @contextlib.contextmanager
    def hold(
        self,
        key: K,
        *,
        on_zero: Callable[[], None] | None = None,
    ) -> Iterator[None]:
        """Hold one reference count on ``key`` for the duration of a ``with`` block."""
        release = self.acquire(key, on_zero=on_zero)
        try:
            yield
        finally:
            release()


class CleanupScope(str, Enum):
    """Lifecycle boundary at which per-commission volatile state is dropped."""

    SLOT_EPHEMERAL = "slot_ephemeral"
    ROUND_EPHEMERAL = "round_ephemeral"
    COMMISSION_TERMINAL = "commission_terminal"


@dataclass(frozen=True)
class CleanupSpec:
    """Declarative specification for one commission-keyed in-memory container."""

    attr: str
    kind: Literal["dict", "set"]
    scopes: frozenset[CleanupScope]
    reason: str


# Authoritative cleanup table shared by ``_release`` (requeue path -> SLOT_EPHEMERAL),
# ``_discard`` (full slot release -> SLOT_EPHEMERAL + ROUND_EPHEMERAL), and
# ``_on_commission_change`` (done/cancelled -> COMMISSION_TERMINAL).
#
# Attributes with side-effecting teardown stay explicit in the caller:
# ``_sessions`` (needs session object), ``_search_rulings`` (``_drop_search_ruling``
# releases permission grant), ``_notes`` (returns unconsumed wakes), ``_side_said``
# (cleared on all ``ENDED_STATUSES``), ``_session_of`` (pruned only once unheld and
# out of hand), and ``plugin_desk`` (``checks=False`` vs full ``forget``).
COMMISSION_CLEANUP_SPECS: tuple[CleanupSpec, ...] = (
    # -- Slot-ephemeral: always dropped when a commission leaves a runtime slot --
    CleanupSpec(
        attr="_starting_workdirs",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL}),
        reason="workdir claim held only while starting/occupying a runtime slot",
    ),
    CleanupSpec(
        attr="_pending_space_fp",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL}),
        reason="staged space-brief fingerprint awaiting runtime prompt acceptance",
    ),
    CleanupSpec(
        attr="_pending_prefetched",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL}),
        reason="staged prefetched space keys awaiting runtime prompt acceptance",
    ),
    CleanupSpec(
        attr="_pending_compaction_fp",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="staged post-compaction space marks awaiting ack_token",
    ),
    CleanupSpec(
        attr="_pending_input_taint",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="staged answer taint indexed by input number for the current run",
    ),
    CleanupSpec(
        attr="_pending_external_calls",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="in-flight external tool calls belonging to the current run",
    ),
    CleanupSpec(
        attr="_pending_space_reads",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="in-flight space read calls belonging to the current run",
    ),
    CleanupSpec(
        attr="_authorized_space_reads",
        kind="dict",
        scopes=frozenset({CleanupScope.SLOT_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="authorized space read paths awaiting tool_end in the current run",
    ),
    # -- Round-ephemeral: dropped on full ``_discard``, preserved across ``_release`` requeue --
    CleanupSpec(
        attr="_candidates",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="candidate plugins preserved when requeued for the next attempt",
    ),
    CleanupSpec(
        attr="_excerpts",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="pre-dispatch conversation excerpts preserved across requeue",
    ),
    CleanupSpec(
        attr="_forks_said",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="opening-message copy notices kept until the round leaves the queue",
    ),
    CleanupSpec(
        attr="_handed_said",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="opening-message hand-over notices kept until the round leaves the queue",
    ),
    CleanupSpec(
        attr="_merged_said",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="opening-message merge notices kept until the round leaves the queue",
    ),
    CleanupSpec(
        attr="_merged_ids",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="merge event ids read for the round's opening",
    ),
    CleanupSpec(
        attr="_open_rulings",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="pre-call leader open rulings for the current round",
    ),
    CleanupSpec(
        attr="_staff_rulings",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="pre-call staff change rulings for the current round",
    ),
    CleanupSpec(
        attr="_cron_rulings",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="pre-call cron rulings for the current round",
    ),
    CleanupSpec(
        attr="_session_workdirs",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="active working directory cache for relative path resolution",
    ),
    CleanupSpec(
        attr="_filed",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL, CleanupScope.COMMISSION_TERMINAL}),
        reason="filing number that places later arrivals of the same session while the commission stays queued",
    ),
    CleanupSpec(
        attr="_queued_wanted",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="queue liveness predicate retained while the commission stays queued",
    ),
    CleanupSpec(
        attr="_queued_ready",
        kind="dict",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="queue readiness predicate retained while the commission stays queued",
    ),
    CleanupSpec(
        attr="_deferred_queued",
        kind="set",
        scopes=frozenset({CleanupScope.ROUND_EPHEMERAL}),
        reason="deferred-queue marker retained while requeued (checked by ``_release``)",
    ),
    # -- Terminal-only: kept across failed/blocked discards because the commission may resume --
    CleanupSpec(
        attr="_tainted_commissions",
        kind="set",
        scopes=frozenset({CleanupScope.COMMISSION_TERMINAL}),
        reason="commission-level external taint preserved across slot discards and hand-back",
    ),
    CleanupSpec(
        attr="_ask_dialogue_fork_max_requests",
        kind="dict",
        scopes=frozenset({CleanupScope.COMMISSION_TERMINAL}),
        reason="governed ask-fork ceiling kept until done/cancelled so failed/blocked can resume",
    ),
    CleanupSpec(
        attr="_voice_dispatched",
        kind="set",
        scopes=frozenset({CleanupScope.COMMISSION_TERMINAL}),
        reason="ASR-origin flag kept across transient failed starts retried via tell",
    ),
    CleanupSpec(
        attr="_also_new_context",
        kind="dict",
        scopes=frozenset({CleanupScope.COMMISSION_TERMINAL}),
        reason="small-model split verdict and verbatim turn reference kept across transient failed starts retried via tell",
    ),
)


def cleanup_commission_state(target: Any, commission_id: str, *scopes: CleanupScope) -> None:
    """Drop ``commission_id`` from every container in ``COMMISSION_CLEANUP_SPECS`` matching ``scopes``."""
    scope_set = frozenset(scopes)
    if not scope_set:
        return
    for spec in COMMISSION_CLEANUP_SPECS:
        if not (spec.scopes & scope_set):
            continue
        container = getattr(target, spec.attr, None)
        if container is None:
            continue
        if spec.kind == "dict":
            container.pop(commission_id, None)
        else:
            container.discard(commission_id)
