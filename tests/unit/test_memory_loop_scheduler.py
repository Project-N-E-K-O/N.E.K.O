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

"""Unit and integration tests for ``app.memory_server.loop_scheduler``."""

import asyncio
import gc
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import warnings
import weakref

import pytest

from app.memory_server.loop_scheduler import (
    BackoffPolicy,
    BackgroundLoopScheduler,
    PollingLoopSpec,
    default_loop_scheduler,
    get_default_scheduler,
)


def test_backoff_policy_exponential_growth_and_cap():
    """BackoffPolicy grows exponentially with failures and clamps at max_seconds."""
    policy = BackoffPolicy(base_seconds=5.0, factor=2.0, max_seconds=25.0)

    assert policy.compute_delay(0, default_interval=60.0) == 60.0
    assert policy.compute_delay(1, default_interval=60.0) == 5.0
    assert policy.compute_delay(2, default_interval=60.0) == 10.0
    assert policy.compute_delay(3, default_interval=60.0) == 20.0
    assert policy.compute_delay(4, default_interval=60.0) == 25.0
    assert policy.compute_delay(10_000, default_interval=60.0) == 25.0

    # When base_seconds is omitted, default_interval acts as the base.
    from_default = BackoffPolicy(base_seconds=None, factor=3.0, max_seconds=50.0)
    assert from_default.compute_delay(1, default_interval=10.0) == 10.0
    assert from_default.compute_delay(2, default_interval=10.0) == 30.0
    assert from_default.compute_delay(3, default_interval=10.0) == 50.0


def test_backoff_policy_rejects_invalid_parameters():
    """BackoffPolicy validates factor, bounds, bools, and failure counts."""
    with pytest.raises(ValueError):
        BackoffPolicy(factor=0.5)
    with pytest.raises(ValueError):
        BackoffPolicy(base_seconds=-1.0)
    with pytest.raises(ValueError):
        BackoffPolicy(base_seconds=10.0, max_seconds=5.0)
    with pytest.raises(TypeError):
        BackoffPolicy(base_seconds=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        BackoffPolicy(base_seconds=float("nan"))

    policy = BackoffPolicy(base_seconds=2.0, factor=2.0, max_seconds=20.0)
    with pytest.raises(ValueError):
        policy.compute_delay(-1, default_interval=10.0)


@pytest.mark.asyncio
async def test_register_duplicate_replace_and_unregister_guard():
    """Duplicate names require replace=True and running loops cannot be unregistered."""
    scheduler = BackgroundLoopScheduler()
    gate = asyncio.Event()

    async def _tick() -> None:
        await gate.wait()

    spec_v1 = PollingLoopSpec(name="alpha", tick=_tick, interval=1.0)
    spec_v2 = PollingLoopSpec(name="alpha", tick=_tick, interval=2.0)

    scheduler.register(spec_v1)
    assert scheduler.registered_names() == ("alpha",)

    with pytest.raises(ValueError):
        scheduler.register(spec_v2)

    scheduler.register(spec_v2, replace=True)
    assert scheduler.get_spec("alpha") is spec_v2

    with pytest.raises(ValueError):
        PollingLoopSpec(name="  ", tick=_tick, interval=1.0)
    with pytest.raises(ValueError):
        PollingLoopSpec(name="bad_interval", tick=_tick, interval=-5.0)
    with pytest.raises(TypeError):
        PollingLoopSpec(name="bool_delay", tick=_tick, interval=True)  # type: ignore[arg-type]

    task = scheduler.start_loop("alpha")
    assert task is not None
    await asyncio.sleep(0)

    with pytest.raises(RuntimeError):
        scheduler.unregister("alpha")

    await scheduler.stop_loop("alpha", timeout=1.0)
    scheduler.unregister("alpha")
    assert scheduler.registered_names() == ()


@pytest.mark.asyncio
async def test_start_loop_and_start_all_idempotency_disabled_and_spawner_failure():
    """start_loop is idempotent, skips disabled loops, and closes leaked coroutines on error."""
    scheduler = BackgroundLoopScheduler()
    gate = asyncio.Event()
    disabled_hits: list[str] = []

    async def _tick() -> None:
        await gate.wait()

    scheduler.register(PollingLoopSpec(name="enabled_loop", tick=_tick, interval=10.0))
    scheduler.register(
        PollingLoopSpec(
            name="disabled_loop",
            tick=_tick,
            interval=10.0,
            enabled=lambda: False,
            on_disabled=lambda: disabled_hits.append("disabled"),
        )
    )

    started = scheduler.start_all()
    assert list(started.keys()) == ["enabled_loop"]
    assert disabled_hits == ["disabled"]

    same_task = scheduler.start_loop("enabled_loop")
    assert same_task is started["enabled_loop"]

    await scheduler.stop_all(timeout=1.0)

    def _broken_spawner(_coro):
        raise RuntimeError("spawner failed")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        with pytest.raises(RuntimeError, match="spawner failed"):
            scheduler.start_loop("enabled_loop", spawn_fn=_broken_spawner)
        gc.collect()
    assert not any("was never awaited" in str(w.message) for w in caught)


@pytest.mark.asyncio
async def test_scheduler_holds_strong_reference_preventing_gc_until_stop():
    """Strong task reference prevents GC mid-flight and is released once stopped."""
    scheduler = BackgroundLoopScheduler()
    release_tick = asyncio.Event()
    tick_done = asyncio.Event()

    async def _tick() -> None:
        await release_tick.wait()
        tick_done.set()

    scheduler.register(PollingLoopSpec(name="gc_guarded", tick=_tick, interval=60.0))

    def _spawn_and_drop_caller_ref() -> weakref.ReferenceType[asyncio.Task]:
        task = scheduler.start_loop("gc_guarded")
        assert task is not None
        return weakref.ref(task)

    task_ref = _spawn_and_drop_caller_ref()
    await asyncio.sleep(0)

    for _ in range(3):
        gc.collect()
    assert task_ref() is not None
    assert scheduler.active_tasks().get("gc_guarded") is task_ref()

    release_tick.set()
    await asyncio.wait_for(tick_done.wait(), timeout=1.0)
    stats = scheduler.get_stats("gc_guarded")
    assert stats is not None and stats.ticks_succeeded == 1

    stopped = await scheduler.stop_loop("gc_guarded", timeout=1.0)
    assert stopped is True
    assert scheduler.active_tasks() == {}
    # Allow the event loop to drain scheduled done callbacks holding the task handle.
    await asyncio.sleep(0)
    for _ in range(3):
        gc.collect()
    assert task_ref() is None


@pytest.mark.asyncio
async def test_track_task_tolerates_none_and_guards_identity_on_replacement():
    """track_task tolerates None and an older task's completion cannot evict its replacement."""
    scheduler = BackgroundLoopScheduler()
    assert scheduler.track_task("noop", None) is None

    old_gate = asyncio.Event()
    new_gate = asyncio.Event()
    entered_old = asyncio.Event()
    entered_new = asyncio.Event()

    async def _wait_old() -> None:
        entered_old.set()
        await old_gate.wait()

    async def _wait_new() -> None:
        entered_new.set()
        await new_gate.wait()

    scheduler.register(PollingLoopSpec(name="slot", tick=_wait_old, interval=10.0))
    old_task = asyncio.create_task(scheduler.run_loop("slot"))
    scheduler.track_task("slot", old_task)
    await entered_old.wait()

    new_task = asyncio.create_task(scheduler.run_loop("slot", tick_override=_wait_new))
    scheduler.track_task("slot", new_task)
    await entered_new.wait()

    await asyncio.gather(old_task, return_exceptions=True)
    await asyncio.sleep(0)

    assert old_task.cancelled()
    assert scheduler.active_tasks().get("slot") is new_task
    slot_stats = scheduler.get_stats("slot")
    assert slot_stats is not None and slot_stats.running is True and slot_stats.cancelled is False

    await scheduler.stop_loop("slot", timeout=1.0)
    assert scheduler.active_tasks().get("slot") is None
    slot_stats = scheduler.get_stats("slot")
    assert slot_stats is not None and slot_stats.running is False and slot_stats.cancelled is True


@pytest.mark.asyncio
async def test_cancelled_error_inside_tick_propagates_and_marks_snapshot():
    """Cancellation inside tick propagates cleanly without counting as a tick failure."""
    scheduler = BackgroundLoopScheduler()
    entered_tick = asyncio.Event()
    on_error_calls: list[tuple] = []

    async def _blocking_tick() -> None:
        entered_tick.set()
        await asyncio.Event().wait()

    scheduler.register(
        PollingLoopSpec(
            name="cancel_in_tick",
            tick=_blocking_tick,
            interval=5.0,
            on_error=lambda *args: on_error_calls.append(args),
        )
    )

    task = asyncio.create_task(scheduler.run_loop("cancel_in_tick"))
    await entered_tick.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(1.0):
            await task

    snap = scheduler.get_stats("cancel_in_tick")
    assert snap is not None
    assert snap.cancelled is True
    assert snap.running is False
    assert snap.ticks_failed == 0
    assert on_error_calls == []


@pytest.mark.asyncio
async def test_cancelled_error_inside_sleep_propagates_and_marks_snapshot():
    """Cancellation while awaiting sleep propagates cleanly and marks snapshot cancelled."""
    scheduler = BackgroundLoopScheduler()
    entered_sleep = asyncio.Event()
    ticks = 0

    async def _fast_tick() -> None:
        nonlocal ticks
        ticks += 1

    async def _blocking_sleep(_delay: float) -> None:
        entered_sleep.set()
        await asyncio.Event().wait()

    scheduler.register(
        PollingLoopSpec(
            name="cancel_in_sleep",
            tick=_fast_tick,
            interval=30.0,
            sleep_fn=_blocking_sleep,
        )
    )

    task = asyncio.create_task(scheduler.run_loop("cancel_in_sleep"))
    await entered_sleep.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(1.0):
            await task

    snap = scheduler.get_stats("cancel_in_sleep")
    assert snap is not None
    assert ticks == 1
    assert snap.ticks_succeeded == 1
    assert snap.cancelled is True
    assert snap.running is False


@pytest.mark.asyncio
async def test_stop_all_cancels_concurrently_respects_timeout_and_propagates_caller_cancel():
    """stop_all drains tasks concurrently, bounds stuck tasks, and never swallows caller cancel."""
    scheduler = BackgroundLoopScheduler()
    started_a = asyncio.Event()
    started_b = asyncio.Event()

    async def _wait_a() -> None:
        started_a.set()
        await asyncio.Event().wait()

    async def _wait_b() -> None:
        started_b.set()
        await asyncio.Event().wait()

    scheduler.register(PollingLoopSpec(name="a", tick=_wait_a, interval=10.0))
    scheduler.register(PollingLoopSpec(name="b", tick=_wait_b, interval=10.0))
    scheduler.start_all()
    await asyncio.gather(started_a.wait(), started_b.wait())

    count = await scheduler.stop_all(timeout=1.0)
    assert count == 2
    assert scheduler.active_tasks() == {}
    all_snaps = scheduler.snapshot()
    assert all_snaps["a"].cancelled is True
    assert all_snaps["b"].cancelled is True
    # Subsequent stop_all is a fast no-op.
    assert await scheduler.stop_all(timeout=1.0) == 0

    # Timeout bounding on a task that delays cleanup after cancel.
    entered_stubborn = asyncio.Event()
    allow_exit = asyncio.Event()

    async def _stubborn_coro() -> None:
        entered_stubborn.set()
        while not allow_exit.is_set():
            try:
                await allow_exit.wait()
            except asyncio.CancelledError:
                if allow_exit.is_set():
                    raise

    stubborn_task = asyncio.create_task(_stubborn_coro())
    scheduler.track_task("stubborn", stubborn_task)
    await entered_stubborn.wait()

    timed_out_count = await scheduler.stop_all(timeout=0.05)
    assert timed_out_count == 1
    assert not stubborn_task.done()

    # Caller cancellation during stop_all must propagate to the caller.
    stopper = asyncio.create_task(scheduler.stop_all(timeout=5.0))
    await asyncio.sleep(0.02)
    stopper.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopper

    # Release stubborn task cleanly so no pending task warning occurs.
    allow_exit.set()
    await asyncio.gather(stubborn_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_tick_exception_isolated_with_exponential_backoff_and_reset_on_success():
    """Backoff escalates exponentially on consecutive failures, caps, and resets on success."""

    class _Stop(Exception):
        pass

    scheduler = BackgroundLoopScheduler()
    outcomes = [
        RuntimeError("err-1"),
        RuntimeError("err-2"),
        RuntimeError("err-3"),
        "ok",
        ValueError("err-4"),
    ]
    call_idx = 0
    sleeps: list[float] = []
    error_events: list[tuple[str, str, int, float]] = []

    async def _flaky_tick() -> str:
        nonlocal call_idx
        item = outcomes[call_idx]
        call_idx += 1
        if isinstance(item, Exception):
            raise item
        return item

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) >= len(outcomes) + 1:
            raise _Stop()

    def _on_error(name: str, exc: Exception, streak: int, next_delay: float) -> None:
        error_events.append((name, type(exc).__name__, streak, next_delay))
        if streak == 2:
            raise RuntimeError("callback bug must not crash loop")

    scheduler.register(
        PollingLoopSpec(
            name="flaky",
            tick=_flaky_tick,
            interval=60.0,
            initial_delay=3.0,
            backoff=BackoffPolicy(base_seconds=5.0, factor=2.0, max_seconds=15.0),
            on_error=_on_error,
            sleep_fn=_fake_sleep,
        )
    )

    with pytest.raises(_Stop):
        await scheduler.run_loop("flaky")

    # Initial delay=3, then fail(5), fail(10), fail(15 cap), ok(60 reset), fail(5 reset).
    assert sleeps == [3.0, 5.0, 10.0, 15.0, 60.0, 5.0]
    assert error_events == [
        ("flaky", "RuntimeError", 1, 5.0),
        ("flaky", "RuntimeError", 2, 10.0),
        ("flaky", "RuntimeError", 3, 15.0),
        ("flaky", "ValueError", 1, 5.0),
    ]

    snap = scheduler.get_stats("flaky")
    assert snap is not None
    assert snap.ticks_total == 5
    assert snap.ticks_succeeded == 1
    assert snap.ticks_failed == 4
    assert snap.consecutive_failures == 1
    assert snap.last_error_type == "ValueError"
    assert snap.last_error_message == "err-4"
    assert snap.next_backoff_seconds == 5.0
    assert snap.last_delay_seconds == 5.0


@pytest.mark.asyncio
async def test_backoff_without_reset_on_success_retains_failure_streak():
    """reset_on_success=False preserves consecutive_failures across a passing tick."""
    scheduler = BackgroundLoopScheduler()
    outcomes: list[object] = [RuntimeError("f1"), "ok", RuntimeError("f2")]
    idx = 0

    async def _tick() -> object:
        nonlocal idx
        val = outcomes[idx]
        idx += 1
        if isinstance(val, Exception):
            raise val
        return val

    scheduler.register(
        PollingLoopSpec(
            name="sticky_backoff",
            tick=_tick,
            interval=60.0,
            backoff=BackoffPolicy(
                base_seconds=2.0,
                factor=3.0,
                max_seconds=30.0,
                reset_on_success=False,
            ),
        )
    )

    await scheduler.run_tick("sticky_backoff")
    snap = scheduler.get_stats("sticky_backoff")
    assert snap is not None and snap.next_backoff_seconds == 2.0

    assert await scheduler.run_tick("sticky_backoff") == "ok"
    snap = scheduler.get_stats("sticky_backoff")
    assert snap is not None and snap.consecutive_failures == 1

    await scheduler.run_tick("sticky_backoff")
    snap = scheduler.get_stats("sticky_backoff")
    assert snap is not None
    assert snap.consecutive_failures == 2
    assert snap.next_backoff_seconds == 6.0


@pytest.mark.asyncio
async def test_sleep_first_mode_respects_initial_delay_and_backoff():
    """sleep_first=True sleeps before every tick and applies backoff before retry ticks."""

    class _Stop(Exception):
        pass

    scheduler = BackgroundLoopScheduler()
    sleeps: list[float] = []
    attempts = 0

    async def _tick() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("boom")

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) >= 3:
            raise _Stop()

    scheduler.register(
        PollingLoopSpec(
            name="sleep_first_loop",
            tick=_tick,
            interval=30.0,
            initial_delay=None,
            sleep_first=True,
            backoff=BackoffPolicy(base_seconds=4.0, factor=2.0, max_seconds=20.0),
            sleep_fn=_fake_sleep,
        )
    )

    with pytest.raises(_Stop):
        await scheduler.run_loop("sleep_first_loop")

    # Sleep 1 (before tick 1): 30.0; tick 1 fails -> backoff 4.0;
    # Sleep 2 (before tick 2): 4.0; tick 2 succeeds -> interval 30.0;
    # Sleep 3 (before tick 3): 30.0 -> _Stop.
    assert sleeps == [30.0, 4.0, 30.0]


@pytest.mark.asyncio
async def test_run_tick_executes_without_sleeping_and_never_swallows_cancel():
    """run_tick triggers one tick deterministically without touching sleep_fn."""
    scheduler = BackgroundLoopScheduler()
    sleep_called = False

    async def _forbidden_sleep(_delay: float) -> None:
        nonlocal sleep_called
        sleep_called = True

    mode = "ok"

    async def _tick() -> str:
        if mode == "fail":
            raise RuntimeError("tick error")
        if mode == "cancel":
            raise asyncio.CancelledError()
        return "done"

    scheduler.register(
        PollingLoopSpec(
            name="single_tick",
            tick=_tick,
            interval=15.0,
            sleep_fn=_forbidden_sleep,
        )
    )

    assert await scheduler.run_tick("single_tick") == "done"
    assert sleep_called is False
    snap = scheduler.get_stats("single_tick")
    assert snap is not None and snap.ticks_succeeded == 1

    mode = "fail"
    assert await scheduler.run_tick("single_tick", reraise=False) is None
    snap = scheduler.get_stats("single_tick")
    assert snap is not None and snap.ticks_failed == 1
    with pytest.raises(RuntimeError, match="tick error"):
        await scheduler.run_tick("single_tick", reraise=True)

    mode = "cancel"
    with pytest.raises(asyncio.CancelledError):
        await scheduler.run_tick("single_tick", reraise=False)
    snap = scheduler.get_stats("single_tick")
    assert snap is not None and snap.cancelled is True
    assert sleep_called is False


def test_all_16_memory_server_periodic_loops_registered_and_facade_identical():
    """All 16 process-scoped periodic loops register on default_loop_scheduler and keep facade identity."""
    import app.memory_server as memory_server
    from app.memory_server import (
        evidence_loops,
        habitual_phrase_loop,
        long_term_sync,
        received_extraction,
        refine_loops,
        routes,
        runtime,
        signal_extraction,
    )

    assert get_default_scheduler() is default_loop_scheduler
    assert memory_server.default_loop_scheduler is default_loop_scheduler
    assert runtime.loop_scheduler is default_loop_scheduler

    expected_loops = {
        "rebuttal",
        "auto_promote",
        "idle_maintenance",
        "slow_memory_recheck",
        "archive_sweep",
        "event_log_compact",
        "habitual_phrases",
        "persona_refine",
        "reflection_refine",
        "scoped_refine",
        "introspection",
        "reflection_synthesis",
        "organizer",
        "signal_extraction",
        "received_extraction",
        "new_dialog_qps_log",
    }
    registered = set(default_loop_scheduler.registered_names())
    assert expected_loops.issubset(registered), f"missing loops: {expected_loops - registered}"

    # Verify package facade identity for every re-exported periodic loop.
    facade_pairs = [
        (memory_server._periodic_rebuttal_loop, evidence_loops._periodic_rebuttal_loop),
        (memory_server._periodic_auto_promote_loop, evidence_loops._periodic_auto_promote_loop),
        (memory_server._periodic_idle_maintenance_loop, evidence_loops._periodic_idle_maintenance_loop),
        (memory_server._periodic_slow_memory_recheck_loop, evidence_loops._periodic_slow_memory_recheck_loop),
        (memory_server._periodic_archive_sweep_loop, evidence_loops._periodic_archive_sweep_loop),
        (memory_server._periodic_event_log_compact_loop, evidence_loops._periodic_event_log_compact_loop),
        (memory_server._periodic_habitual_phrase_loop, habitual_phrase_loop._periodic_habitual_phrase_loop),
        (memory_server._periodic_persona_refine_loop, refine_loops._periodic_persona_refine_loop),
        (memory_server._periodic_reflection_refine_loop, refine_loops._periodic_reflection_refine_loop),
        (memory_server._periodic_introspection_loop, refine_loops._periodic_introspection_loop),
        (memory_server._periodic_reflection_synthesis_loop, refine_loops._periodic_reflection_synthesis_loop),
        (memory_server._periodic_signal_extraction_loop, signal_extraction._periodic_signal_extraction_loop),
        (memory_server._periodic_new_dialog_qps_log_loop, routes._periodic_new_dialog_qps_log_loop),
    ]
    for facade_fn, submodule_fn in facade_pairs:
        assert facade_fn is submodule_fn

    # Verify every registered loop spec exposes a callable late-bound loop_factory.
    for loop_name in expected_loops:
        spec = default_loop_scheduler.get_spec(loop_name)
        assert spec is not None
        assert callable(spec.tick)
        assert callable(spec.loop_factory)
    assert callable(refine_loops._periodic_scoped_refine_loop)
    assert callable(long_term_sync._periodic_organizer_loop)
    assert callable(received_extraction._periodic_received_extraction_loop)


@pytest.mark.asyncio
async def test_run_tick_works_on_registered_memory_server_loop(monkeypatch):
    """default_loop_scheduler.run_tick dispatches late-bound into registered memory_server loops."""
    from app.memory_server import evidence_loops

    compact_mock = AsyncMock()
    monkeypatch.setattr(evidence_loops, "_acompact_event_logs_once", compact_mock)

    await default_loop_scheduler.run_tick("event_log_compact")
    compact_mock.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_runtime_shutdown_event_handler_cancels_scheduler_loops_and_resets_flag(monkeypatch):
    """runtime.shutdown_event_handler cancels and drains active scheduler loops and resets startup flag."""
    from app.memory_server import knowledge_routes, runtime
    from utils.token_tracker import TokenTracker

    scheduler = BackgroundLoopScheduler()
    entered_a = asyncio.Event()
    entered_b = asyncio.Event()

    async def _loop_a() -> None:
        entered_a.set()
        await asyncio.Event().wait()

    async def _loop_b() -> None:
        entered_b.set()
        await asyncio.Event().wait()

    scheduler.register(PollingLoopSpec(name="test_loop_a", tick=_loop_a, interval=60.0))
    scheduler.register(PollingLoopSpec(name="test_loop_b", tick=_loop_b, interval=60.0))
    task_a = scheduler.start_loop("test_loop_a")
    task_b = scheduler.start_loop("test_loop_b")
    assert task_a is not None and task_b is not None
    await asyncio.gather(entered_a.wait(), entered_b.wait())

    call_order: list[str] = []

    monkeypatch.setattr(runtime, "loop_scheduler", scheduler)
    monkeypatch.setattr(runtime, "_memory_background_tasks_started", True)
    monkeypatch.setattr(
        TokenTracker,
        "get_instance",
        classmethod(
            lambda cls: SimpleNamespace(
                submit_save=lambda report_timeout=1.0: call_order.append("submit_save")
            )
        ),
    )

    async def _fake_close_long_term_sync() -> None:
        call_order.append("close_long_term_sync")

    monkeypatch.setattr(
        "app.memory_server.long_term_sync.close",
        _fake_close_long_term_sync,
    )
    monkeypatch.setattr(
        knowledge_routes,
        "stop_knowledge_runtime",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(runtime, "embedding_warmup_worker", None)
    monkeypatch.setattr(
        "memory.embeddings.release_embedding_service",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "utils.http.pool_utils.is_loop_pool_cleanup_deferred",
        lambda: True,
    )

    orig_stop_all = scheduler.stop_all

    async def _recording_stop_all(*, timeout=5.0):
        call_order.append("stop_all")
        return await orig_stop_all(timeout=timeout)

    monkeypatch.setattr(scheduler, "stop_all", _recording_stop_all)

    await runtime.shutdown_event_handler()

    assert task_a.cancelled()
    assert task_b.cancelled()
    assert scheduler.active_tasks() == {}
    assert runtime._memory_background_tasks_started is False
    # Token save and long_term_sync close still happen before scheduler stop_all.
    assert call_order[:3] == ["submit_save", "close_long_term_sync", "stop_all"]


def test_cross_event_loop_zombie_tasks_pruned_without_crashing_stop_all_or_start_loop():
    """Tasks left behind on a closed event loop must never crash stop_all or block start_loop."""
    scheduler = BackgroundLoopScheduler()
    ticks_on_loop2 = 0

    async def _tick() -> None:
        nonlocal ticks_on_loop2
        ticks_on_loop2 += 1

    scheduler.register(
        PollingLoopSpec(name="cross_loop_slot", tick=_tick, interval=30.0)
    )

    loop1 = asyncio.new_event_loop()
    try:
        stale_task = loop1.create_task(asyncio.sleep(60.0))
        scheduler.track_task("cross_loop_slot", stale_task)
        assert not stale_task.done()
    finally:
        loop1.close()

    assert stale_task.get_loop().is_closed()

    async def _verify_on_loop2() -> None:
        assert scheduler.is_running("cross_loop_slot") is False
        assert scheduler.active_tasks() == {}
        assert await scheduler.stop_all(timeout=0.5) == 0
        new_task = scheduler.start_loop("cross_loop_slot")
        assert new_task is not None
        assert new_task is not stale_task
        assert not new_task.get_loop().is_closed()
        await asyncio.sleep(0.02)
        assert ticks_on_loop2 >= 1
        assert await scheduler.stop_all(timeout=1.0) == 1

    asyncio.run(_verify_on_loop2())


@pytest.mark.asyncio
async def test_reset_stats_in_place_keeps_running_loop_telemetry_attached():
    """reset_stats() must mutate _LoopStats in place so active loops keep reporting ticks."""
    scheduler = BackgroundLoopScheduler()
    tick_gate = asyncio.Event()
    tick_count = 0

    async def _tick() -> None:
        nonlocal tick_count
        tick_count += 1
        if tick_count == 1:
            tick_gate.set()

    async def _fast_sleep(_delay: float) -> None:
        await asyncio.sleep(0.005)

    scheduler.register(
        PollingLoopSpec(
            name="live_metrics",
            tick=_tick,
            interval=1.0,
            sleep_fn=_fast_sleep,
        )
    )
    task = scheduler.start_loop("live_metrics")
    assert task is not None
    await asyncio.wait_for(tick_gate.wait(), timeout=2.0)
    before = scheduler.get_stats("live_metrics")
    assert before is not None and before.ticks_total >= 1

    scheduler.reset_stats("live_metrics")
    await asyncio.sleep(0.04)
    after = scheduler.get_stats("live_metrics")
    await scheduler.stop_loop("live_metrics", timeout=1.0)

    assert after is not None
    assert after.running is True
    assert after.ticks_total >= 1
    assert after.ticks_succeeded >= 1


@pytest.mark.asyncio
async def test_evicted_task_cleanup_does_not_clobber_replacement_stats():
    """An evicted old task finishing after its clean replacement must not flip cancelled=True."""
    scheduler = BackgroundLoopScheduler()
    old_release = asyncio.Event()
    old_started = asyncio.Event()

    async def _slow_cancel_old() -> None:
        old_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await old_release.wait()
            raise

    async def _clean_replacement() -> None:
        await asyncio.sleep(0.005)

    old_task = asyncio.create_task(_slow_cancel_old())
    scheduler.track_task("slot_replace", old_task)
    await old_started.wait()

    new_task = asyncio.create_task(_clean_replacement())
    scheduler.track_task("slot_replace", new_task)
    await new_task

    mid_snap = scheduler.get_stats("slot_replace")
    assert mid_snap is not None
    assert mid_snap.running is False
    assert mid_snap.cancelled is False

    old_release.set()
    with pytest.raises(asyncio.CancelledError):
        await old_task
    await asyncio.sleep(0)

    final_snap = scheduler.get_stats("slot_replace")
    assert final_snap is not None
    assert final_snap.running is False
    assert final_snap.cancelled is False


def test_nekobox_sim_loop_attributes_memory_server_loops_through_scheduler():
    """SimEventLoop must attribute wakes to _periodic_*_loop rather than loop_scheduler/_sleep."""
    from pathlib import Path
    from app.memory_server import evidence_loops, refine_loops
    from tests.nekobox.clock.sim_clock import SimClock
    from tests.nekobox.clock.sim_loop import SimEventLoop

    repo_root = str(Path(__file__).resolve().parents[2])
    sim_loop = SimEventLoop(SimClock(), repo_root=repo_root)
    try:
        async def _probe() -> list[str]:
            t1 = asyncio.create_task(evidence_loops._periodic_idle_maintenance_loop())
            t2 = asyncio.create_task(refine_loops._periodic_persona_refine_loop())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            origins = [row["origin"] for row in sim_loop.nb_pending_timers()]
            t1.cancel()
            t2.cancel()
            await asyncio.gather(t1, t2, return_exceptions=True)
            return origins

        origins = sim_loop.run_until_complete(_probe())
    finally:
        sim_loop.close()

    assert any(o.endswith("evidence_loops.py:_periodic_idle_maintenance_loop") for o in origins), origins
    assert any(o.endswith("refine_loops.py:_periodic_persona_refine_loop") for o in origins), origins
    assert not any("loop_scheduler.py" in o or o.endswith(":_sleep") for o in origins), origins


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_mode", ["stop_all", "stop_loop"])
async def test_stop_all_and_stop_loop_await_retiring_evicted_tasks(stop_mode: str):
    """Evicted tasks already inside async cancel cleanup must be drained without a second cancel."""
    scheduler = BackgroundLoopScheduler()
    old_started = asyncio.Event()
    old_in_cleanup = asyncio.Event()
    old_cleanup_done = False
    cancelling_counts: list[int] = []

    async def _slow_cleanup_old() -> None:
        nonlocal old_cleanup_done
        old_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            old_in_cleanup.set()
            await asyncio.sleep(0.03)
            task_self = asyncio.current_task()
            assert task_self is not None
            cancelling_counts.append(task_self.cancelling())
            old_cleanup_done = True
            raise

    async def _fast_replacement() -> None:
        await asyncio.Event().wait()

    old_task = asyncio.create_task(_slow_cleanup_old())
    scheduler.track_task("drain_slot", old_task)
    await old_started.wait()

    new_task = asyncio.create_task(_fast_replacement())
    scheduler.track_task("drain_slot", new_task)
    # Wait until the evicted task has ACTUALLY entered async cleanup before stop_all().
    await old_in_cleanup.wait()

    if stop_mode == "stop_all":
        stopped = await scheduler.stop_all(timeout=2.0)
        assert stopped == 2
    else:
        stopped_one = await scheduler.stop_loop("drain_slot", timeout=2.0)
        assert stopped_one is True
    assert old_task.done()
    assert new_task.done()
    assert old_cleanup_done is True
    assert cancelling_counts == [1]
    assert scheduler.active_tasks() == {}


@pytest.mark.asyncio
async def test_r3_review_edge_cases_backoff_zero_prune_cancel_reset_standalone_and_interval_error():
    """Cover zero-base backoff overflow, prune cancel retention, standalone reset_stats, and interval error isolation."""
    # 1. Zero backoff base returns 0.0 even at >= 1025 consecutive failures (no OverflowError fallback to 86400s).
    policy = BackoffPolicy(base_seconds=0.0, factor=2.0, max_seconds=None)
    assert policy.compute_delay(1025, default_interval=5.0) == 0.0
    assert BackoffPolicy(base_seconds=None, factor=2.0, max_seconds=None).compute_delay(2000, default_interval=0.0) == 0.0

    # 2. Pruning an already-cancelled done task via get_stats() before track_task's callback runs preserves cancelled=True.
    scheduler = BackgroundLoopScheduler()
    t = asyncio.create_task(asyncio.Event().wait())
    early_snaps: list[LoopSnapshot | None] = []
    t.add_done_callback(lambda _fut: early_snaps.append(scheduler.get_stats("cancel_prune")))
    scheduler.track_task("cancel_prune", t)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert len(early_snaps) == 1
    snap = early_snaps[0]
    assert snap is not None and snap.running is False and snap.cancelled is True

    # 3. reset_stats() preserves running=True for standalone untracked run_loop().
    tick_started = asyncio.Event()
    release_tick = asyncio.Event()

    async def _standalone_tick() -> None:
        tick_started.set()
        await release_tick.wait()

    scheduler.register(PollingLoopSpec(name="standalone", tick=_standalone_tick, interval=10.0))
    standalone_task = asyncio.create_task(scheduler.run_loop("standalone"))
    await tick_started.wait()
    scheduler.reset_stats("standalone")
    mid_snap = scheduler.get_stats("standalone")
    assert mid_snap is not None and mid_snap.running is True
    standalone_task.cancel()
    release_tick.set()
    with pytest.raises(asyncio.CancelledError):
        await standalone_task

    # 4. Dynamic interval resolution error does NOT mask the original tick error when reraise=True.
    errors_seen: list[Exception] = []

    async def _boom_tick() -> None:
        raise ValueError("original tick failure")

    def _bad_interval() -> float:
        raise RuntimeError("broken dynamic interval")

    scheduler.register(
        PollingLoopSpec(
            name="bad_interval_slot",
            tick=_boom_tick,
            interval=_bad_interval,
            on_error=lambda _n, exc, _c, _d: errors_seen.append(exc),
        )
    )
    with pytest.raises(ValueError, match="original tick failure"):
        await scheduler.run_tick("bad_interval_slot", reraise=True)
    assert len(errors_seen) == 1 and isinstance(errors_seen[0], ValueError)

    # 5. Evicted run_loop() task raising an ordinary Exception after replacement must not clobber replacement stats.
    old_tick_entered = asyncio.Event()
    release_old_err = asyncio.Event()
    calls = 0

    async def _err_on_evict() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            old_tick_entered.set()
            try:
                await release_old_err.wait()
            except asyncio.CancelledError:
                raise RuntimeError("evicted cleanup error")

    async def _stop_after_one(_delay: float) -> None:
        raise StopAsyncIteration

    scheduler.register(
        PollingLoopSpec(
            name="evict_err",
            tick=_err_on_evict,
            interval=0.01,
            sleep_fn=_stop_after_one,
        )
    )
    old_err_task = asyncio.create_task(scheduler.run_loop("evict_err"))
    scheduler.track_task("evict_err", old_err_task)
    await old_tick_entered.wait()
    replacement = asyncio.create_task(asyncio.sleep(0.01))
    scheduler.track_task("evict_err", replacement)
    await replacement
    await asyncio.gather(old_err_task, return_exceptions=True)
    err_snap = scheduler.get_stats("evict_err")
    assert err_snap is not None
    assert err_snap.ticks_failed == 0
    assert err_snap.consecutive_failures == 0
    assert err_snap.cancelled is False


@pytest.mark.asyncio
async def test_evicted_run_loop_tick_cleanup_does_not_clobber_replacement_stats():
    """An evicted run_loop() task cancelling inside _execute_tick must not flip replacement cancelled=True."""
    scheduler = BackgroundLoopScheduler()
    old_in_tick = asyncio.Event()
    release_old_tick = asyncio.Event()
    run_counter = 0

    async def _tick() -> None:
        nonlocal run_counter
        run_counter += 1
        if run_counter == 1:
            old_in_tick.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release_old_tick.wait()
                raise

    scheduler.register(
        PollingLoopSpec(
            name="run_loop_replace",
            tick=_tick,
            interval=10.0,
            sleep_first=False,
        )
    )

    old_task = asyncio.create_task(scheduler.run_loop("run_loop_replace"))
    scheduler.track_task("run_loop_replace", old_task)
    await old_in_tick.wait()

    async def _clean_replacement() -> None:
        await asyncio.sleep(0.005)

    new_task = asyncio.create_task(_clean_replacement())
    scheduler.track_task("run_loop_replace", new_task)
    await new_task

    mid = scheduler.get_stats("run_loop_replace")
    assert mid is not None
    assert mid.running is False
    assert mid.cancelled is False

    release_old_tick.set()
    with pytest.raises(asyncio.CancelledError):
        await old_task
    await asyncio.sleep(0)

    final = scheduler.get_stats("run_loop_replace")
    assert final is not None
    assert final.running is False
    assert final.cancelled is False


@pytest.mark.asyncio
async def test_r4_review_standalone_stop_cross_loop_dedupe_and_stale_generation_exit():
    """Cover stop_loop preserving standalone running, cross-loop cancel deduplication, and stale generation exit."""
    # 1. stop_loop() with no tracked task returns False without clearing standalone run_loop() running=True.
    scheduler = BackgroundLoopScheduler()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _standalone_tick() -> None:
        entered.set()
        await release.wait()

    scheduler.register(PollingLoopSpec(name="standalone_keep", tick=_standalone_tick, interval=10.0))
    standalone = asyncio.create_task(scheduler.run_loop("standalone_keep"))
    await entered.wait()
    assert await scheduler.stop_loop("standalone_keep") is False
    mid = scheduler.get_stats("standalone_keep")
    assert mid is not None and mid.running is True
    standalone.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await standalone

    # 2. Cross-loop repeated stop calls while target loop is paused only deliver one cancel (cancelling() == 1).
    foreign_loop = asyncio.new_event_loop()
    cancelling_seen: list[int] = []
    try:
        async def _foreign_body() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cur = asyncio.current_task()
                assert cur is not None
                cancelling_seen.append(cur.cancelling())
                raise

        foreign_task = foreign_loop.create_task(_foreign_body())
        # Step once so _foreign_body enters await Event().wait(), then leave foreign_loop paused.
        foreign_loop.run_until_complete(asyncio.sleep(0))
        scheduler.track_task("foreign_dedupe", foreign_task)
        enqueue_count = 0
        orig_call_soon = foreign_loop.call_soon_threadsafe

        def _counting_call_soon(callback, *args, **kwargs):
            nonlocal enqueue_count
            enqueue_count += 1
            return orig_call_soon(callback, *args, **kwargs)

        foreign_loop.call_soon_threadsafe = _counting_call_soon  # type: ignore[method-assign]
        assert await scheduler.stop_loop("foreign_dedupe", timeout=0.1) is True
        assert await scheduler.stop_loop("foreign_dedupe", timeout=0.1) is True
        assert enqueue_count == 1
        with pytest.raises(asyncio.CancelledError):
            foreign_loop.run_until_complete(foreign_task)
        assert cancelling_seen == [1]
    finally:
        foreign_loop.close()

    # 3. Stale generation whose tick converts CancelledError to a normal Exception exits immediately
    #    without overwriting shared last_delay_seconds or dispatching another tick.
    evict_entered = asyncio.Event()
    tick_calls = 0

    async def _swallow_cancel_tick() -> None:
        nonlocal tick_calls
        tick_calls += 1
        if tick_calls == 1:
            evict_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("converted cancel")

    async def _normal_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    scheduler.register(
        PollingLoopSpec(
            name="stale_exit_slot",
            tick=_swallow_cancel_tick,
            interval=7.5,
            sleep_first=False,
            sleep_fn=_normal_sleep,
        )
    )
    old_task = asyncio.create_task(scheduler.run_loop("stale_exit_slot"))
    scheduler.track_task("stale_exit_slot", old_task)
    await evict_entered.wait()

    replacement = asyncio.create_task(asyncio.sleep(0.005))
    scheduler.track_task("stale_exit_slot", replacement)
    await replacement
    await asyncio.wait_for(old_task, timeout=2.0)

    assert tick_calls == 1
    stale_snap = scheduler.get_stats("stale_exit_slot")
    assert stale_snap is not None
    assert stale_snap.last_delay_seconds is None
    assert stale_snap.ticks_failed == 0


@pytest.mark.asyncio
async def test_r5_review_idempotent_track_task_and_unstarted_evicted_task_isolation():
    """Re-tracking the same task, adopting an active standalone task, and unstarted cross-loop eviction preserve generation."""
    scheduler = BackgroundLoopScheduler()
    # 1. Re-tracking the same running task and adopting a running standalone task must NOT invalidate its generation.
    tick_count = 0
    tick1_entered = asyncio.Event()
    tick1_release = asyncio.Event()
    tick2_seen = asyncio.Event()

    async def _multi_tick() -> None:
        nonlocal tick_count
        tick_count += 1
        if tick_count == 1:
            tick1_entered.set()
            await tick1_release.wait()
        elif tick_count >= 2:
            tick2_seen.set()

    async def _fast_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    scheduler.register(
        PollingLoopSpec(name="idemp_slot", tick=_multi_tick, interval=0.01, sleep_first=False, sleep_fn=_fast_sleep)
    )
    t = asyncio.create_task(scheduler.run_loop("idemp_slot"))
    await tick1_entered.wait()
    # Adopt already-running standalone task, then re-track the exact same task again.
    scheduler.track_task("idemp_slot", t)
    scheduler.track_task("idemp_slot", t)
    tick1_release.set()
    await asyncio.wait_for(tick2_seen.wait(), timeout=2.0)
    assert await scheduler.stop_loop("idemp_slot", timeout=2.0) is True
    assert tick_count >= 2

    # 2. An evicted task that hasn't executed its first step yet must NOT bump generation or kill replacement B.
    b_ticks = 0
    b_first_entered = asyncio.Event()
    b_first_release = asyncio.Event()
    b_second_seen = asyncio.Event()

    async def _b_tick() -> None:
        nonlocal b_ticks
        b_ticks += 1
        if b_ticks == 1:
            b_first_entered.set()
            await b_first_release.wait()
        elif b_ticks >= 2:
            b_second_seen.set()

    scheduler.register(
        PollingLoopSpec(name="evict_unstarted", tick=_b_tick, interval=0.01, sleep_first=False, sleep_fn=_fast_sleep)
    )
    paused_loop = asyncio.new_event_loop()
    try:
        unstarted_a = paused_loop.create_task(scheduler.run_loop("evict_unstarted"))
        scheduler.track_task("evict_unstarted", unstarted_a)
        # Replace A with B on current loop before paused_loop steps A's first frame.
        task_b = asyncio.create_task(scheduler.run_loop("evict_unstarted"))
        scheduler.track_task("evict_unstarted", task_b)
        await b_first_entered.wait()
        # Resume paused_loop: A runs its first step before cancel delivery, must exit cleanly (None) without invalidating B!
        a_results = paused_loop.run_until_complete(asyncio.gather(unstarted_a, return_exceptions=True))
        assert a_results == [None]
        b_first_release.set()
        await asyncio.wait_for(b_second_seen.wait(), timeout=2.0)
        assert await scheduler.stop_loop("evict_unstarted", timeout=2.0) is True
        assert b_ticks >= 2
    finally:
        paused_loop.close()

    # 3. Stale undrained closed-loop task still occupying _tasks must be pruned before
    #    run_loop() checks slot ownership, and re-tracking a retiring task must not evict
    #    the active replacement.
    closed_loop = asyncio.new_event_loop()

    class _UndrainedClosedLoopTaskStub:
        def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
            self._loop = loop
            self._callbacks: list[object] = []

        def done(self) -> bool:
            return False

        def cancelled(self) -> bool:
            return False

        def get_loop(self) -> asyncio.AbstractEventLoop:
            return self._loop

        def add_done_callback(self, cb: object) -> None:
            self._callbacks.append(cb)

        def cancel(self) -> bool:
            return False

    stale_task = _UndrainedClosedLoopTaskStub(closed_loop)
    try:
        scheduler.track_task("stale_prune_run", stale_task)  # type: ignore[arg-type]
    finally:
        closed_loop.close()

    assert scheduler._tasks.get("stale_prune_run") is stale_task

    ran_after_stale = False

    async def _after_stale_tick() -> None:
        nonlocal ran_after_stale
        ran_after_stale = True
        raise asyncio.CancelledError

    scheduler.register(PollingLoopSpec(name="stale_prune_run", tick=_after_stale_tick, interval=1.0, sleep_first=False))
    with pytest.raises(asyncio.CancelledError):
        await scheduler.run_loop("stale_prune_run")
    assert ran_after_stale is True
    assert scheduler._tasks.get("stale_prune_run") is None

    # Re-tracking a retiring task must NOT cancel or replace the active slot owner.
    t_old_entered = asyncio.Event()
    t_old_release = asyncio.Event()

    async def _retiring_body() -> None:
        t_old_entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await t_old_release.wait()
            raise

    t_old = asyncio.create_task(_retiring_body())
    scheduler.track_task("no_revive_retiring", t_old)
    await t_old_entered.wait()
    t_active = asyncio.create_task(asyncio.Event().wait())
    scheduler.track_task("no_revive_retiring", t_active)
    assert scheduler.track_task("no_revive_retiring", t_old) is t_old
    assert scheduler.active_tasks().get("no_revive_retiring") is t_active
    assert not t_active.cancelling()
    t_old_release.set()
    await scheduler.stop_loop("no_revive_retiring", timeout=2.0)


@pytest.mark.asyncio
async def test_slice2_scheduler_owned_cancel_sync_evict_retiring_retention_and_exit_logs(
    monkeypatch: pytest.MonkeyPatch,
):
    """Cover Slice 2 hardening: timeout-same-tick shutdown cancel, sync unstarted eviction,
    retiring retention across stop timeouts, and early-exit observability logs."""
    loop_scheduler_mod = sys.modules[BackgroundLoopScheduler.__module__]

    scheduler = BackgroundLoopScheduler()

    # 1. Local & cross-loop shutdown cancel must NOT be swallowed when an inner asyncio.timeout
    #    leaves task.cancelling() == 1 before uncancel().
    inner_cancel_observed = asyncio.Event()
    release_inner_cancel = asyncio.Event()
    local_cancelled_cleanly = False
    converted_to_timeout_error = False

    async def _inner_timeout_tick() -> None:
        nonlocal local_cancelled_cleanly, converted_to_timeout_error
        try:
            async with asyncio.timeout(0.02):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    # Inner asyncio.timeout has cancelled this task (cancelling() == 1) and
                    # __aexit__ has not called uncancel() yet.
                    inner_cancel_observed.set()
                    await release_inner_cancel.wait()
                    raise
        except TimeoutError:
            converted_to_timeout_error = True
        except asyncio.CancelledError:
            local_cancelled_cleanly = True
            raise

    scheduler.register(
        PollingLoopSpec(name="timeout_overlap", tick=_inner_timeout_tick, interval=10.0, sleep_first=False)
    )
    overlap_task = scheduler.start_loop("timeout_overlap")
    assert overlap_task is not None
    await asyncio.wait_for(inner_cancel_observed.wait(), timeout=2.0)
    assert overlap_task.cancelling() == 1
    stop_overlap = asyncio.create_task(scheduler.stop_loop("timeout_overlap", timeout=2.0))
    await asyncio.sleep(0)
    release_inner_cancel.set()
    assert await stop_overlap is True
    assert overlap_task.cancelled() is True
    assert local_cancelled_cleanly is True
    assert converted_to_timeout_error is False

    # Cross-loop delivery also ignores external cancelling() > 0 while still deduping via
    # scheduler_cancelled_tasks.
    foreign_loop = asyncio.new_event_loop()
    try:
        async def _foreign_inner_timeout() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cur = asyncio.current_task()
                assert cur is not None
                # Yield once while cancelling() == 1 so _deliver_cross_loop_cancel runs before uncancel().
                await asyncio.sleep(0)
                if cur.uncancel() == 0:
                    return
                raise

        foreign_task = foreign_loop.create_task(_foreign_inner_timeout())
        foreign_loop.run_until_complete(asyncio.sleep(0))
        # Pre-cancel once (simulating an inner timeout firing before cross-loop delivery runs).
        foreign_task.cancel()
        assert foreign_task.cancelling() == 1
        scheduler.track_task("foreign_timeout_overlap", foreign_task)
        assert await scheduler.stop_loop("foreign_timeout_overlap", timeout=0.1) is True
        with pytest.raises(asyncio.CancelledError):
            foreign_loop.run_until_complete(foreign_task)
    finally:
        foreign_loop.close()

    # 2. Synchronous caller (no running loop) replacing an unstarted task on a non-running loop
    #    cancels it directly before its first coroutine step executes.
    sync_scheduler = BackgroundLoopScheduler()
    idle_loop = asyncio.new_event_loop()
    step1_entered = False
    try:
        async def _unstarted_sync_coro() -> None:
            nonlocal step1_entered
            step1_entered = True
            await asyncio.sleep(10.0)

        old_sync_task = idle_loop.create_task(_unstarted_sync_coro())
        new_sync_task = idle_loop.create_task(asyncio.sleep(0))
        # Invoke track_task on a worker thread where asyncio.get_running_loop() raises RuntimeError.
        def _sync_replace() -> None:
            sync_scheduler.track_task("sync_evict", old_sync_task)
            sync_scheduler.track_task("sync_evict", new_sync_task)

        await asyncio.to_thread(_sync_replace)
        assert old_sync_task.cancelling() == 1
        with pytest.raises(asyncio.CancelledError):
            idle_loop.run_until_complete(old_sync_task)
        assert step1_entered is False
        idle_loop.run_until_complete(new_sync_task)
    finally:
        idle_loop.close()

    # 3. Retiring task exceeding stop_loop/stop_all timeout stays strongly referenced in
    #    _retiring_tasks (read-only snapshot) and is drained on a subsequent stop call.
    for stop_via_all in (False, True):
        slot = f"retiring_retain_{'all' if stop_via_all else 'one'}"
        cleanup_entered = asyncio.Event()
        release_cleanup = asyncio.Event()

        async def _slow_cleanup_body(
            entered: asyncio.Event = cleanup_entered,
            release: asyncio.Event = release_cleanup,
        ) -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                entered.set()
                await release.wait()
                raise

        t_retiring = asyncio.create_task(_slow_cleanup_body())
        scheduler.track_task(slot, t_retiring)
        await asyncio.sleep(0)
        t_replacement = asyncio.create_task(asyncio.sleep(0))
        scheduler.track_task(slot, t_replacement)
        await t_replacement
        await asyncio.wait_for(cleanup_entered.wait(), timeout=2.0)

        if stop_via_all:
            assert await scheduler.stop_all(timeout=0.01) >= 1
        else:
            assert await scheduler.stop_loop(slot, timeout=0.01) is True
        # Retiring task timed out but MUST remain retained in _retiring_tasks until done.
        assert t_retiring in scheduler._retiring_tasks.get(slot, set())

        release_cleanup.set()
        if stop_via_all:
            assert await scheduler.stop_all(timeout=2.0) >= 1
        else:
            assert await scheduler.stop_loop(slot, timeout=2.0) is True
        assert t_retiring.done()
        assert slot not in scheduler._retiring_tasks

    # 4. run_loop() emits observable logs when exiting due to occupied slot, retiring status,
    #    or superseded generation.
    debug_msgs: list[str] = []
    warn_msgs: list[str] = []
    orig_logger = loop_scheduler_mod.logger

    class _SpyLogger:
        def debug(self, msg: str, *args: object) -> None:
            debug_msgs.append(msg % args if args else msg)
            orig_logger.debug(msg, *args)

        def warning(self, msg: str, *args: object) -> None:
            warn_msgs.append(msg % args if args else msg)
            orig_logger.warning(msg, *args)

        def __getattr__(self, item: str) -> object:
            return getattr(orig_logger, item)

    monkeypatch.setattr(loop_scheduler_mod, "logger", _SpyLogger())

    scheduler.register(
        PollingLoopSpec(name="log_exit_slot", tick=lambda: asyncio.sleep(0), interval=10.0, sleep_first=False)
    )
    owner_task = asyncio.create_task(asyncio.Event().wait())
    scheduler.track_task("log_exit_slot", owner_task)
    # Concurrent untracked run_loop hits slot-occupied WARNING and exits immediately.
    await scheduler.run_loop("log_exit_slot")
    assert any("slot is already owned by another active task" in m for m in warn_msgs), warn_msgs
    await scheduler.stop_loop("log_exit_slot", timeout=2.0)

    # Superseded standalone generation emits DEBUG log when exiting after tick.
    gen_entered = asyncio.Event()
    gen_release = asyncio.Event()

    async def _gen_tick() -> None:
        gen_entered.set()
        await gen_release.wait()

    scheduler.register(
        PollingLoopSpec(name="log_stale_gen", tick=_gen_tick, interval=10.0, sleep_first=False)
    )
    stale_runner = asyncio.create_task(scheduler.run_loop("log_stale_gen"))
    await asyncio.wait_for(gen_entered.wait(), timeout=2.0)
    # Tracking a new task bumps the slot generation while stale_runner is mid-tick.
    new_owner = asyncio.create_task(asyncio.Event().wait())
    scheduler.track_task("log_stale_gen", new_owner)
    gen_release.set()
    await asyncio.wait_for(stale_runner, timeout=2.0)
    assert any("exiting after tick" in m and "superseded" in m for m in debug_msgs), debug_msgs
    await scheduler.stop_loop("log_stale_gen", timeout=2.0)

    # 5. If a previously scheduler-cancelled task swallows CancelledError and uncancel()s back to
    #    cancelling() == 0, a subsequent stop_loop() evicts it from _scheduler_cancelled_tasks
    #    and delivers a fresh cancel instead of hanging until timeout.
    swallowed_once = asyncio.Event()
    cancel_count = 0

    async def _swallow_first_cancel_body() -> None:
        nonlocal cancel_count
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancel_count += 1
                cur = asyncio.current_task()
                assert cur is not None
                if cancel_count == 1:
                    cur.uncancel()
                    swallowed_once.set()
                    continue
                raise

    t_swallow = asyncio.create_task(_swallow_first_cancel_body())
    scheduler.track_task("uncancel_retry", t_swallow)
    await asyncio.sleep(0)
    assert await scheduler.stop_loop("uncancel_retry", timeout=0.05) is True
    await asyncio.wait_for(swallowed_once.wait(), timeout=2.0)
    assert t_swallow.cancelling() == 0
    assert await scheduler.stop_loop("uncancel_retry", timeout=2.0) is True
    assert t_swallow.cancelled() is True
    assert cancel_count == 2
