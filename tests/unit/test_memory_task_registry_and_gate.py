# -*- coding: utf-8 -*-
"""Unit and contract tests for CharacterTaskRegistry and CharacterLifecycleGate.

Covers:
  - Late-binding SlotBinding coherence across all 16+ review/post_turn/runtime
    module-level containers when tests rebind them via monkeypatch.setattr.
  - Zero cached references to production module containers inside the default
    registry and lifecycle gate instances.
  - Preservation of memory.directive_extraction.forget_recent_lines before
    cancelling POST_TURN tasks in cancel_and_drain.
  - Race-free wait_for_foreground_requests without event.clear(), atomic
    pop+set on 1->0, stale already-set event replacement, cross-loop safety,
    and Python 3.11 asyncio.timeout_at cancellation semantics.
  - Zero foreground admission lease inheritance in spawn_for_character and
    identity-checked auto-cleanup on task completion.
  - CharacterLifecyclePhase derivation and standalone instance isolation.
"""

from __future__ import annotations

import ast
import asyncio
from collections import OrderedDict
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app import memory_server
from app.memory_server import post_turn, review, runtime
from app.memory_server.lifecycle_gate import (
    CharacterLifecycleGate,
    CharacterLifecyclePhase,
)
from app.memory_server.task_registry import (
    CharacterTaskKind,
    CharacterTaskRegistry,
    SINGLE_SLOT_ATTR_NAMES,
    SINGLE_SLOT_KINDS,
)

pytestmark = pytest.mark.unit


# ── 1. Zero cached production container references ───────────────────────────


def test_production_registry_and_gate_do_not_cache_module_containers():
    """Production instances must resolve containers dynamically, never cache them."""
    module_containers = [
        review.correction_tasks,
        review.correction_cancel_flags,
        review.compress_backup_tasks,
        review.compress_backup_task_generations,
        review.introspection_tasks,
        review.pinned_review_tasks,
        review.persona_refine_tasks,
        review.reflection_refine_tasks,
        review.scoped_refine_tasks,
        review._draining_backups,
        review._review_spawn_locks,
        review._retired_derived_task_names,
        review._publication_held_derived_task_names,
        review._derived_task_admission_claims,
        review._released_derived_task_claim_tokens,
        post_turn._character_post_turn_tasks,
        runtime._active_character_requests,
        runtime._active_character_request_events,
        runtime._deferred_time_managers,
        runtime._BACKGROUND_TASKS,
    ]
    container_ids = {id(obj) for obj in module_containers}

    def _collect_nested_ids(obj, seen: set[int]) -> set[int]:
        if id(obj) in seen:
            return set()
        seen.add(id(obj))
        found = {id(obj)}
        if isinstance(obj, dict):
            for k, v in obj.items():
                found |= _collect_nested_ids(k, seen)
                found |= _collect_nested_ids(v, seen)
        elif isinstance(obj, (list, tuple, set, frozenset)):
            for item in obj:
                found |= _collect_nested_ids(item, seen)
        elif hasattr(obj, "__dict__") and not isinstance(obj, type):
            # Do not walk into module objects themselves; bindings hold modules,
            # not the mutable containers stored on those modules.
            if type(obj).__name__ != "module":
                found |= _collect_nested_ids(vars(obj), seen)
        return found

    registry_ids = _collect_nested_ids(review.task_registry, set())
    gate_ids = _collect_nested_ids(runtime.lifecycle_gate, set())
    assert registry_ids.isdisjoint(container_ids)
    assert gate_ids.isdisjoint(container_ids)


# ── 2. Late-binding SlotBinding tests across ALL 16+ containers ──────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", SINGLE_SLOT_KINDS, ids=lambda k: k.value)
async def test_registry_single_slot_rebind_via_monkeypatch(monkeypatch, kind):
    """Rebinding any of the 7 single-slot task dicts must redirect registry I/O."""
    attr_name = SINGLE_SLOT_ATTR_NAMES[kind]
    original_dict = getattr(review, attr_name)
    # Prime slot_map before monkeypatching so lazy first-access caching is also caught.
    assert review.task_registry.slot_map(kind) is original_dict
    rebound_dict: dict[str, asyncio.Task] = {}
    monkeypatch.setattr(review, attr_name, rebound_dict)

    name = f"rebind-{kind.value}"
    gate = asyncio.Event()

    async def _hold():
        await gate.wait()

    task = review.task_registry.spawn_for_character(kind, name, _hold())
    try:
        assert review.task_registry.slot_map(kind) is rebound_dict
        assert rebound_dict.get(name) is task
        assert name not in original_dict
        assert review.task_registry.has_active(name, kinds=(kind,))

        drained = await review.task_registry.cancel_and_drain(name, kinds=(kind,))
        assert drained == 1
        assert task.cancelled()
        assert name not in rebound_dict
        assert name not in original_dict
    finally:
        gate.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_registry_companion_metadata_rebind_cancel_flags_and_generations(
    monkeypatch,
):
    """Rebinding correction_cancel_flags and compress_backup_task_generations works."""
    orig_flags = review.correction_cancel_flags
    orig_gens = review.compress_backup_task_generations
    rebound_tasks: dict[str, asyncio.Task] = {}
    rebound_backup: dict[str, asyncio.Task] = {}
    rebound_flags: dict[str, asyncio.Event] = {}
    rebound_gens: dict[str, tuple[str, int] | None] = {}

    monkeypatch.setattr(review, "correction_tasks", rebound_tasks)
    monkeypatch.setattr(review, "compress_backup_tasks", rebound_backup)
    monkeypatch.setattr(review, "correction_cancel_flags", rebound_flags)
    monkeypatch.setattr(review, "compress_backup_task_generations", rebound_gens)

    name = "companion-rebind-char"
    cancel_ev = asyncio.Event()
    blocker = asyncio.Event()

    async def _wait():
        await blocker.wait()

    corr_task = review.task_registry.spawn_for_character(
        CharacterTaskKind.CORRECTION, name, _wait(), cancel_event=cancel_ev,
    )
    backup_task = review.task_registry.spawn_for_character(
        CharacterTaskKind.COMPRESS_BACKUP,
        name,
        _wait(),
        generation=("recent.json", 7),
    )
    try:
        assert rebound_flags[name] is cancel_ev
        assert rebound_gens[name] == ("recent.json", 7)
        assert name not in orig_flags
        assert name not in orig_gens

        drained = await review.task_registry.cancel_and_drain(
            name,
            kinds=(CharacterTaskKind.CORRECTION, CharacterTaskKind.COMPRESS_BACKUP),
        )
        assert drained == 2
        assert cancel_ev.is_set()
        assert name not in rebound_flags
        assert name not in rebound_gens
        assert name not in rebound_tasks
        assert name not in rebound_backup
    finally:
        blocker.set()
        await asyncio.gather(corr_task, backup_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_registry_multi_slot_rebind_post_turn_and_draining_backups(monkeypatch):
    """Rebinding post_turn._character_post_turn_tasks and review._draining_backups works."""
    orig_post_turn = post_turn._character_post_turn_tasks
    orig_draining = review._draining_backups
    rebound_post_turn: dict[str, set[asyncio.Task]] = {}
    rebound_draining: dict[str, set[asyncio.Task]] = {}

    monkeypatch.setattr(post_turn, "_character_post_turn_tasks", rebound_post_turn)
    monkeypatch.setattr(review, "_draining_backups", rebound_draining)

    name = "multi-slot-rebind"
    release_draining = asyncio.Event()
    draining_cancelled = False
    draining_completed = False

    async def _draining_worker():
        nonlocal draining_cancelled, draining_completed
        try:
            await release_draining.wait()
            draining_completed = True
            return "drained"
        except asyncio.CancelledError:
            draining_cancelled = True
            raise

    async def _post_turn_worker():
        await asyncio.Future()

    pt_task = post_turn._track_character_post_turn_task(
        name, runtime._spawn_background_task(_post_turn_worker()),
    )
    dr_task = asyncio.create_task(_draining_worker())
    review._track_draining_backup(name, dr_task)
    try:
        assert pt_task in rebound_post_turn[name]
        assert dr_task in rebound_draining[name]
        assert name not in orig_post_turn
        assert name not in orig_draining

        # Draining backups are awaited without being cancelled a second time.
        async def _finish_draining():
            await asyncio.sleep(0.01)
            release_draining.set()

        finisher = asyncio.create_task(_finish_draining())
        try:
            count = await review.task_registry.cancel_and_drain(name)
        finally:
            await finisher

        assert count == 2
        assert pt_task.cancelled()
        assert not draining_cancelled
        assert draining_completed
        assert dr_task.done() and not dr_task.cancelled()
        assert dr_task.result() == "drained"
        assert name not in rebound_post_turn
        assert name not in rebound_draining
    finally:
        if not pt_task.done():
            pt_task.cancel()
        release_draining.set()
        await asyncio.gather(pt_task, dr_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_registry_admission_and_lock_containers_rebind(monkeypatch):
    """Rebinding all 5 admission/lock containers stays coherent across claim lifecycle."""
    orig_locks = review._review_spawn_locks
    orig_retired = review._retired_derived_task_names
    orig_held = review._publication_held_derived_task_names
    orig_claims = review._derived_task_admission_claims
    orig_released = review._released_derived_task_claim_tokens

    rebound_locks: dict[str, asyncio.Lock] = {}
    rebound_retired: set[str] = set()
    rebound_held: set[str] = set()
    rebound_claims: dict[str, dict[str, tuple[bool, int | None]]] = {}
    rebound_released: OrderedDict[tuple[str, str], None] = OrderedDict()

    monkeypatch.setattr(review, "_review_spawn_locks", rebound_locks)
    monkeypatch.setattr(review, "_retired_derived_task_names", rebound_retired)
    monkeypatch.setattr(review, "_publication_held_derived_task_names", rebound_held)
    monkeypatch.setattr(review, "_derived_task_admission_claims", rebound_claims)
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", rebound_released)

    name = "admission-rebind-char"
    drained = await review.cancel_character_derived_tasks(
        name,
        hold_until_publication=True,
        claim_token="tok-1",
        claim_generation=5,
    )
    assert drained == 0
    assert name in rebound_locks
    assert name in rebound_retired
    assert name in rebound_held
    assert "tok-1" in rebound_claims[name]
    assert name not in orig_locks
    assert name not in orig_retired
    assert name not in orig_held
    assert name not in orig_claims

    await review.release_character_derived_task_admission_claim(name, "tok-1")
    assert (name, "tok-1") in rebound_released
    assert (name, "tok-1") not in orig_released
    assert name not in rebound_retired
    assert name not in rebound_held

    # Late duplicate claim with already-released token is rejected.
    late = await review.cancel_character_derived_tasks(
        name,
        hold_until_publication=True,
        claim_token="tok-1",
        claim_generation=5,
    )
    assert late is None


@pytest.mark.asyncio
async def test_lifecycle_gate_rebinds_runtime_containers_dynamically(monkeypatch):
    """Rebinding runtime's active requests, events, timeout, and deferred managers works."""
    rebound_active: dict[str, int] = {}
    rebound_events: dict[str, asyncio.Event] = {}
    rebound_deferred: list[MagicMock] = []

    monkeypatch.setattr(runtime, "_active_character_requests", rebound_active)
    monkeypatch.setattr(runtime, "_active_character_request_events", rebound_events)
    monkeypatch.setattr(runtime, "_deferred_time_managers", rebound_deferred)
    monkeypatch.setattr(runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())

    name = "gate-rebind-char"
    old_mgr = MagicMock()
    old_mgr.dispose_engine.return_value = True
    cur_mgr = MagicMock()
    cur_mgr.dispose_engine.return_value = False
    monkeypatch.setattr(runtime, "time_manager", cur_mgr)

    runtime._defer_time_manager_cleanup(old_mgr)
    assert rebound_deferred == [old_mgr]
    scanned, released = runtime._dispose_character_engines_across_generations(name)
    assert (scanned, released) == (2, 1)
    old_mgr.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    cur_mgr.dispose_engine.assert_called_once_with(name, retain_on_failure=True)

    token = runtime._begin_character_request(name)
    assert token is not None
    assert rebound_active[name] == 1
    try:
        # Uses monkeypatched 0.05s drain timeout when deadline is omitted.
        assert await runtime._wait_for_character_requests(name) is False
        assert name in rebound_events
    finally:
        runtime._end_character_request(name, token)

    assert name not in rebound_active
    assert name not in rebound_events
    assert await runtime._wait_for_character_requests(name) is True


# ── 3. Post-turn drain preserves forget_recent_lines ─────────────────────────


@pytest.mark.asyncio
async def test_cancel_and_drain_post_turn_calls_forget_recent_lines_before_cancel(
    monkeypatch,
):
    """POST_TURN drain must call forget_recent_lines(name) before cancelling tasks."""
    import memory.directive_extraction as dx

    order: list[str] = []
    monkeypatch.setattr(post_turn, "_character_post_turn_tasks", {})

    def _spy_forget(name: str) -> None:
        order.append(f"forget:{name}")

    monkeypatch.setattr(dx, "forget_recent_lines", _spy_forget)

    name = "directive-forget-char"
    started = asyncio.Event()

    async def _worker():
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            order.append(f"cancelled:{name}")
            raise

    task = post_turn._track_character_post_turn_task(
        name, runtime._spawn_background_task(_worker()),
    )
    await started.wait()

    count = await post_turn.cancel_character_post_turn_tasks(name)
    assert count == 1
    assert task.done() and task.cancelled()
    assert order == [f"forget:{name}", f"cancelled:{name}"]

    # Even with zero running tasks, forget_recent_lines must still fire.
    order.clear()
    count_empty = await review.task_registry.cancel_and_drain(
        name, kinds=(CharacterTaskKind.POST_TURN,),
    )
    assert count_empty == 0
    assert order == [f"forget:{name}"]


# ── 4. Race-free wait_for_foreground_requests & acquire_within_deadline ──────


@pytest.mark.asyncio
async def test_wait_for_foreground_requests_never_calls_clear_and_wakes_all_waiters():
    """Concurrent waiters must share an Event without clear() and all wake on 1->0."""
    gate = CharacterLifecycleGate(default_drain_timeout_seconds=1.0)
    name = "multi-waiter-char"

    class _NoClearEvent(asyncio.Event):
        def clear(self) -> None:
            raise AssertionError("wait_for_foreground_requests must never call event.clear()")

    with gate.admit_foreground_write(name) as admitted:
        assert admitted
        sentinel = _NoClearEvent()
        gate._request_events()[name] = sentinel

        w1 = asyncio.create_task(gate.wait_for_foreground_requests(name))
        w2 = asyncio.create_task(gate.wait_for_foreground_requests(name))
        await asyncio.sleep(0)
        assert not w1.done() and not w2.done()
        # Both waiters reused the unset sentinel without calling clear().
        assert gate._request_events().get(name) is sentinel

    results = await asyncio.wait_for(asyncio.gather(w1, w2), timeout=1.0)
    assert results == [True, True]
    assert sentinel.is_set()
    assert name not in gate._request_events()
    assert name not in gate._active_requests()


@pytest.mark.asyncio
async def test_wait_for_foreground_requests_replaces_pre_set_and_foreign_loop_events():
    """Pre-set or foreign-loop events must be replaced instead of spinning or raising."""
    gate = CharacterLifecycleGate(default_drain_timeout_seconds=0.5)
    name = "stale-event-char"

    # Case A: pre-populated already-set Event must be replaced (no tight spin).
    stale_set = asyncio.Event()
    stale_set.set()
    token = gate.begin_foreground_request(name)
    assert token is not None
    gate._request_events()[name] = stale_set

    waiter = asyncio.create_task(gate.wait_for_foreground_requests(name))
    await asyncio.sleep(0.01)
    assert not waiter.done()
    active_event = gate._request_events().get(name)
    assert active_event is not None and active_event is not stale_set
    assert not active_event.is_set()

    gate.end_foreground_request(name, token)
    assert await asyncio.wait_for(waiter, timeout=1.0) is True
    assert name not in gate._request_events()

    # Case B: Event bound to another (closed) loop must be safely replaced.
    foreign_loop = asyncio.new_event_loop()
    try:
        foreign_event = asyncio.Event()
        # Force Python 3.11 _LoopBoundMixin to bind _loop to foreign_loop.
        async def _bind_on_foreign():
            t = asyncio.create_task(foreign_event.wait())
            await asyncio.sleep(0)
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

        foreign_loop.run_until_complete(_bind_on_foreign())
    finally:
        foreign_loop.close()

    token2 = gate.begin_foreground_request(name)
    assert token2 is not None
    gate._request_events()[name] = foreign_event
    waiter2 = asyncio.create_task(gate.wait_for_foreground_requests(name))
    await asyncio.sleep(0.01)
    assert not waiter2.done()
    assert gate._request_events().get(name) is not foreign_event

    gate.end_foreground_request(name, token2)
    assert await asyncio.wait_for(waiter2, timeout=1.0) is True


@pytest.mark.asyncio
async def test_wait_for_foreground_requests_propagates_outer_cancellation():
    """Python 3.11 timeout_at must not swallow outer task cancellation."""
    gate = CharacterLifecycleGate(default_drain_timeout_seconds=2.0)
    name = "cancel-propagation-char"
    token = gate.begin_foreground_request(name)
    assert token is not None
    try:
        waiter = asyncio.create_task(gate.wait_for_foreground_requests(name))
        await asyncio.sleep(0)
        # Cancel waiter and signal completion on the same event-loop turn.
        waiter.cancel()
        gate.end_foreground_request(name, token)
        token = None
        with pytest.raises(asyncio.CancelledError):
            await waiter
    finally:
        if token is not None:
            gate.end_foreground_request(name, token)


@pytest.mark.asyncio
async def test_acquire_within_deadline_semantics():
    """acquire_within_deadline respects deadlines and propagates cancellation."""
    gate = CharacterLifecycleGate()
    lock = asyncio.Lock()
    loop = asyncio.get_running_loop()

    # Immediate acquire when unlocked and deadline is in the future.
    assert await gate.acquire_within_deadline(lock, loop.time() + 1.0) is True
    assert lock.locked()

    # Times out cleanly while held.
    assert await gate.acquire_within_deadline(lock, loop.time() + 0.02) is False
    # Past deadline fails immediately even if unlocked.
    lock.release()
    assert await gate.acquire_within_deadline(lock, loop.time() - 0.1) is False
    assert not lock.locked()


@pytest.mark.asyncio
async def test_acquire_within_deadline_releases_lock_when_clock_passes_deadline_on_wakeup(
    monkeypatch,
):
    """If the event loop stalls past deadline as the lock frees, release and return False."""
    gate = CharacterLifecycleGate()
    lock = asyncio.Lock()
    loop = asyncio.get_running_loop()
    orig_time = loop.time
    offset = [0.0]
    monkeypatch.setattr(loop, "time", lambda: orig_time() + offset[0])

    await lock.acquire()
    deadline = loop.time() + 10.0
    waiter = asyncio.create_task(gate.acquire_within_deadline(lock, deadline))
    await asyncio.sleep(0)
    assert not waiter.done()

    # Simulate one callback releasing the lock and blocking the loop past deadline
    # before the waiter's acquire() resumption runs.
    lock.release()
    offset[0] = 20.0

    assert await waiter is False
    assert not lock.locked()


def test_lifecycle_gate_source_has_no_event_clear_or_wait_for():
    """AST guard: lifecycle_gate.py never calls .clear() or asyncio.wait_for."""
    source_path = (
        Path(memory_server.__file__).parent / "lifecycle_gate.py"
    )
    tree = ast.parse(source_path.read_bytes())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr != "clear", (
                f"lifecycle_gate.py:{node.lineno} must not call .clear()"
            )
            assert node.func.attr != "wait_for", (
                f"lifecycle_gate.py:{node.lineno} must use asyncio.timeout_at, not wait_for"
            )


# ── 5. Zero lease inheritance & identity-checked cleanup ─────────────────────


@pytest.mark.asyncio
async def test_spawn_for_character_never_inherits_admission_lease(monkeypatch):
    """Both production and standalone spawn_for_character clear admission context."""
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "correction_tasks", {})
    monkeypatch.setattr(review, "correction_cancel_flags", {})

    name = "no-lease-inherit"
    observed: dict[str, bool] = {}

    async def _probe_prod():
        observed["prod"] = runtime.lifecycle_gate.is_in_admitted_context(name)

    with runtime.lifecycle_gate.admit_foreground_write(name) as admitted:
        assert admitted
        assert runtime.lifecycle_gate.is_in_admitted_context(name) is True
        task = review.task_registry.spawn_for_character(
            CharacterTaskKind.CORRECTION, name, _probe_prod(),
        )
        await task

    assert observed["prod"] is False
    assert name not in review.correction_tasks

    # Standalone isolated instance pair.
    gate = CharacterLifecycleGate()
    registry = CharacterTaskRegistry(lifecycle_gate=gate)

    async def _probe_standalone():
        observed["standalone"] = gate.is_in_admitted_context(name)

    with gate.admit_foreground_write(name) as admitted:
        assert admitted
        assert gate.is_in_admitted_context(name) is True
        task2 = registry.spawn_for_character(
            CharacterTaskKind.INTROSPECTION, name, _probe_standalone(),
        )
        await task2

    assert observed["standalone"] is False
    assert registry.get_task(CharacterTaskKind.INTROSPECTION, name) is None


@pytest.mark.asyncio
async def test_single_slot_auto_cleanup_does_not_evict_replacement_task():
    """Completing an older task must not pop a replacement stored in the same slot."""
    registry = CharacterTaskRegistry()
    name = "replace-race-char"
    ev1 = asyncio.Event()
    ev2 = asyncio.Event()

    async def _wait(ev: asyncio.Event):
        await ev.wait()

    t1 = registry.spawn_for_character(
        CharacterTaskKind.COMPRESS_BACKUP,
        name,
        _wait(ev1),
        generation=("recent.json", 1),
    )
    t2 = registry.spawn_for_character(
        CharacterTaskKind.COMPRESS_BACKUP,
        name,
        _wait(ev2),
        generation=("recent.json", 2),
        displace_to_draining=True,
    )
    try:
        assert registry.get_task(CharacterTaskKind.COMPRESS_BACKUP, name) is t2
        assert t1 in registry.multi_slot_map(CharacterTaskKind.DRAINING_BACKUP)[name]

        ev1.set()
        await t1
        # t1 finishing must leave t2 and generation 2 intact.
        assert registry.get_task(CharacterTaskKind.COMPRESS_BACKUP, name) is t2
        assert registry.compress_backup_generations()[name] == ("recent.json", 2)
        assert name not in registry.multi_slot_map(CharacterTaskKind.DRAINING_BACKUP)

        ev2.set()
        await t2
        assert registry.get_task(CharacterTaskKind.COMPRESS_BACKUP, name) is None
        assert name not in registry.compress_backup_generations()
    finally:
        ev1.set()
        ev2.set()
        await asyncio.gather(t1, t2, return_exceptions=True)


# ── 6. CharacterLifecyclePhase derivation ────────────────────────────────────


@pytest.mark.asyncio
async def test_lifecycle_phase_transitions():
    """Phase derives cleanly from live gate/registry state without dual truth."""
    gate = CharacterLifecycleGate()
    registry = gate._get_task_registry()
    name = "phase-char"

    assert gate.phase_of(name) is CharacterLifecyclePhase.LIVE
    assert gate.is_publication_admitted(name) is True

    await registry.retire_and_cancel_derived(
        name, hold_until_publication=True, claim_token="c1", claim_generation=1,
    )
    assert gate.phase_of(name) is CharacterLifecyclePhase.PUBLICATION_HELD
    assert gate.is_publication_admitted(name) is False

    with gate.releasing_character(name):
        assert gate.phase_of(name) is CharacterLifecyclePhase.RELEASING

    assert gate.phase_of(name) is CharacterLifecyclePhase.PUBLICATION_HELD

    await registry.release_admission_claim(name, "c1")
    assert gate.phase_of(name) is CharacterLifecyclePhase.LIVE

    await registry.retire_and_cancel_derived(
        name, hold_until_publication=False, claim_token="c2", claim_generation=1,
    )
    assert gate.phase_of(name) is CharacterLifecyclePhase.RETIRED
    assert gate.is_publication_admitted(name) is True

    await registry.release_admission_claim(name, "c2")
    assert gate.phase_of(name) is CharacterLifecyclePhase.LIVE


@pytest.mark.asyncio
async def test_ais_periodic_write_admitted_follows_review_runtime_rebind(monkeypatch):
    """Patching review.runtime must redirect roster checks and fail closed when unset."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    fake_cm = SimpleNamespace(
        aload_characters=AsyncMock(return_value={"猫娘": {"StubNeko": {}}}),
    )
    stub_runtime = SimpleNamespace(_config_manager=fake_cm)
    monkeypatch.setattr(review, "runtime", stub_runtime)

    assert await review.ais_character_periodic_write_admitted("StubNeko") is True
    assert await review.ais_character_periodic_write_admitted("OtherNeko") is False
    assert fake_cm.aload_characters.await_count == 2

    # Partial review.runtime stub without _spawn_background_task still spawns cleanly.
    ran = asyncio.Event()

    async def _tiny():
        ran.set()

    task = review.task_registry.spawn_for_character(
        CharacterTaskKind.INTROSPECTION, "StubNeko", _tiny(),
    )
    await task
    assert ran.is_set()

    # A stub runtime with missing or None _config_manager must fail closed.
    monkeypatch.setattr(review, "runtime", SimpleNamespace())
    assert await review.ais_character_periodic_write_admitted("StubNeko") is False

    monkeypatch.setattr(review, "runtime", SimpleNamespace(_config_manager=None))
    assert await review.ais_character_periodic_write_admitted("StubNeko") is False

