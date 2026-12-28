from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from tests.fake_clock import patch_module_asyncio

pytestmark = pytest.mark.runtime

from main_logic.voice_identity_service.prewire_gate.scheduler import (
    ControlledScoringScheduler,
    RawSampleRange,
    SchedulerCapacityError,
    SchedulerClosedError,
    SchedulerError,
    UnknownReceiptError,
    ScoreRequest,
    ScoreResultStatus,
    ScoringIdentity,
    ScoringWindowPlan,
)


def _identity(
    *,
    session: str = "session",
    ingress: int = 1,
    profile: str = "profile-2",
    model: str = "model-3",
    config: str = "config-4",
) -> ScoringIdentity:
    return ScoringIdentity(session, ingress, profile, model, config)


def _request(
    request_id: str,
    *,
    start: int = 0,
    samples: int = 4,
    identity: ScoringIdentity | None = None,
) -> ScoreRequest:
    return ScoreRequest(
        request_id,
        identity or _identity(),
        RawSampleRange(start, start + samples),
        b"\x01\x00" * samples,
        16_000,
    )


def _scheduler(backend, **changes) -> ControlledScoringScheduler:
    values = {
        "window_plan": ScoringWindowPlan((4, 6, 720, 8_000, 16_000)),
        "max_outstanding_jobs": 4,
        "max_buffered_pcm_bytes": 1_000_000,
        "deadline_seconds": 1.0,
        "close_timeout_seconds": 0.02,
    }
    values.update(changes)
    return ControlledScoringScheduler(backend, **values)


class _RecordingBackend:
    def __init__(self, *, score: float = 0.75, delay: float = 0.0) -> None:
        self.value = score
        self.delay = delay
        self.calls: list[tuple[int, int]] = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def score(self, pcm16: bytes, sample_rate_hz: int) -> float:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            self.calls.append((len(pcm16) // 2, sample_rate_hz))
            if self.delay:
                time.sleep(self.delay)
            return self.value
        finally:
            with self.lock:
                self.active -= 1


class _BlockedBackend:
    def __init__(self, *, hold_s: float = 2.0) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.hold_s = hold_s

    def score(self, pcm16: bytes, sample_rate_hz: int) -> float:
        self.started.set()
        self.release.wait(self.hold_s)
        return 0.5


class _AsyncRecordingBackend:
    def __init__(self, *, score: float = 0.8, delay: float = 0.0) -> None:
        self.value = score
        self.delay = delay
        self.calls: list[tuple[int, int]] = []
        self.active = 0
        self.max_active = 0

    async def score_async(self, pcm16: bytes, sample_rate_hz: int) -> float:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            self.calls.append((len(pcm16) // 2, sample_rate_hz))
            if self.delay:
                await asyncio.sleep(self.delay)
            return self.value
        finally:
            self.active -= 1


class _AsyncLateAfterCancellationBackend:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.returned = asyncio.Event()

    async def score_async(self, pcm16: bytes, sample_rate_hz: int) -> float:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await self.release.wait()
        self.returned.set()
        return 0.99


class _AsyncUncooperativeBackend:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.returned = asyncio.Event()
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def score_async(self, pcm16: bytes, sample_rate_hz: int) -> float:
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.started.set()
        try:
            while not self.release.is_set():
                try:
                    await self.release.wait()
                except asyncio.CancelledError:
                    self.cancelled.set()
        finally:
            self.active -= 1
            self.returned.set()
        return 0.91


@pytest.mark.asyncio
async def test_single_background_channel_does_not_block_submission() -> None:
    backend = _RecordingBackend(delay=0.02)
    scheduler = _scheduler(backend)
    first = scheduler.submit(_request("first"))
    second = scheduler.submit(_request("second", start=10))

    first_result, second_result = await asyncio.gather(
        scheduler.await_result(first), scheduler.await_result(second)
    )

    assert first_result.status is ScoreResultStatus.COMPLETED
    assert second_result.status is ScoreResultStatus.COMPLETED
    assert backend.calls == [(4, 16_000), (4, 16_000)]
    assert backend.max_active == 1
    await scheduler.close()


@pytest.mark.asyncio
async def test_async_backend_uses_one_serial_execution_channel() -> None:
    backend = _AsyncRecordingBackend(delay=0.01)
    scheduler = _scheduler(backend)
    receipts = [
        scheduler.submit(_request(f"async-{index}", start=index * 10))
        for index in range(3)
    ]

    results = await asyncio.gather(
        *(scheduler.await_result(receipt) for receipt in receipts)
    )

    assert [result.status for result in results] == [ScoreResultStatus.COMPLETED] * 3
    assert [result.score for result in results] == [0.8, 0.8, 0.8]
    assert backend.max_active == 1
    await scheduler.close()


@pytest.mark.asyncio
async def test_async_backend_is_preferred_when_sync_score_also_exists() -> None:
    class _DualBackend(_AsyncRecordingBackend):
        def score(self, pcm16: bytes, sample_rate_hz: int) -> float:
            raise AssertionError("sync score must not run on the event loop")

    backend = _DualBackend()
    scheduler = _scheduler(backend)
    receipt = scheduler.submit(_request("prefer-async"))

    result = await scheduler.await_result(receipt)

    assert result.status is ScoreResultStatus.COMPLETED
    assert backend.calls == [(4, 16_000)]
    await scheduler.close()


def test_request_binds_pcm_to_exact_raw_sample_range() -> None:
    with pytest.raises(ValueError, match="exactly match"):
        ScoreRequest(
            "bad", _identity(), RawSampleRange(10, 15), b"\x00\x00" * 4, 16_000
        )


@pytest.mark.asyncio
async def test_outstanding_and_pcm_capacity_are_bounded() -> None:
    backend = _RecordingBackend()
    scheduler = _scheduler(backend, max_outstanding_jobs=1)
    first = scheduler.submit(_request("first"))
    with pytest.raises(SchedulerCapacityError, match="outstanding"):
        scheduler.submit(_request("second", start=10))
    assert scheduler.cancel(first)
    await scheduler.await_result(first)
    await scheduler.close()

    scheduler = _scheduler(backend, max_buffered_pcm_bytes=7)
    with pytest.raises(SchedulerCapacityError, match="pcm_buffer"):
        scheduler.submit(_request("too-large"))
    await scheduler.close()


@pytest.mark.asyncio
async def test_reprioritize_never_renews_absolute_deadline() -> None:
    now = [10.0]
    backend = _RecordingBackend()
    scheduler = _scheduler(backend, deadline_seconds=2.0, clock=lambda: now[0])
    first = scheduler.submit(_request("first"))
    second = scheduler.submit(_request("second", start=10))
    original_deadline = second.absolute_deadline

    now[0] = 11.5
    assert scheduler.reprioritize(second)
    assert second.absolute_deadline == original_deadline == 12.0
    now[0] = 12.1
    second_result = await scheduler.await_result(second)
    first_result = await scheduler.await_result(first)

    assert second_result.status is ScoreResultStatus.TIMED_OUT
    assert first_result.status is ScoreResultStatus.TIMED_OUT
    assert backend.calls == []
    await scheduler.close()


class _FailingBackend:
    def score(self, pcm16: bytes, sample_rate_hz: int) -> float:
        raise RuntimeError("private backend detail")


class _LateFailOnceBackend:
    def __init__(self) -> None:
        self.calls = 0
        self.release = threading.Event()
        self.failing = threading.Event()

    def score(self, pcm16: bytes, sample_rate_hz: int) -> float:
        self.calls += 1
        if self.calls == 1:
            self.release.wait(30)
            self.failing.set()
            raise RuntimeError("late failure")
        return 0.6


@pytest.mark.asyncio
async def test_backend_exception_is_a_distinct_failed_result() -> None:
    scheduler = _scheduler(_FailingBackend())
    receipt = scheduler.submit(_request("failure"))
    result = await scheduler.await_result(receipt)
    assert result.status is ScoreResultStatus.FAILED
    assert result.error_code == "backend_exception"
    assert result.score is None
    await scheduler.close()


@pytest.mark.asyncio
async def test_queued_cancellation_is_distinct_and_never_scores() -> None:
    backend = _BlockedBackend()
    scheduler = _scheduler(backend)
    active = scheduler.submit(_request("active"))
    queued = scheduler.submit(_request("queued", start=10))
    await asyncio.to_thread(backend.started.wait, 1.0)

    assert scheduler.cancel(queued)
    assert scheduler.queued_jobs == 0
    cancelled = await scheduler.await_result(queued)
    assert cancelled.status is ScoreResultStatus.CANCELLED
    backend.release.set()
    assert (await scheduler.await_result(active)).status is ScoreResultStatus.COMPLETED
    await scheduler.close()


@pytest.mark.asyncio
async def test_execution_timeout_is_reported_before_late_score_finishes(monkeypatch) -> None:
    # Held until released below: with the clock injected, a score that came
    # back on its own while the loop was stalled would pass the deadline
    # re-check and be accepted.
    backend = _BlockedBackend(hold_s=60.0)
    # The deadline is read from the injected clock, so the queue part of it
    # can be spent without waiting: with a 10 ms deadline on the real clock, a
    # runner that is slow to start the worker expired the job in the queue
    # instead (deadline_expired_in_queue). The long nominal deadline keeps the
    # real-time queue timer out of the way; only 10 ms are left to execute.
    now = [0.0]
    scheduler = _scheduler(backend, deadline_seconds=30.0, clock=lambda: now[0])
    # Record the timeout the execution wait is given: what is left of the
    # injected deadline (10 ms), not the full nominal 30 s.
    from main_logic.voice_identity_service.prewire_gate import scheduler as scheduler_module

    waits = []
    real_wait = asyncio.wait

    def spy_wait(aws, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        waits.append(timeout)
        return real_wait(aws, timeout=timeout, return_when=return_when)

    try:
        receipt = scheduler.submit(_request("timeout"))
        now[0] = 30.0 - 0.01
        patch_module_asyncio(monkeypatch, scheduler_module, wait=spy_wait)

        result = await asyncio.wait_for(scheduler.await_result(receipt), 10)  # Hang guard.
        assert result.status is ScoreResultStatus.TIMED_OUT
        assert result.error_code == "execution_deadline_expired"
        assert waits and all(abs(timeout - 0.01) < 1e-6 for timeout in waits)
    finally:
        backend.release.set()
        await scheduler.close()


@pytest.mark.asyncio
async def test_async_timeout_cancels_and_isolates_late_result(monkeypatch) -> None:
    backend = _AsyncLateAfterCancellationBackend()
    # Keep the real-time queue timer out of the way (30 s nominal deadline)
    # and advance the injected clock so only 10 ms remain once execution
    # starts. On Windows (15.6 ms monotonic ticks), a 10 ms real deadline
    # could expire in the queue before score_async started, leaving
    # backend.started.wait() hung until the test runner killed the worker.
    now = [0.0]
    scheduler = _scheduler(
        backend,
        deadline_seconds=30.0,
        close_timeout_seconds=0.01,
        clock=lambda: now[0],
    )
    from main_logic.voice_identity_service.prewire_gate import (
        scheduler as scheduler_module,
    )

    execution_waits: list[float | None] = []
    real_wait = asyncio.wait

    def spy_wait(aws, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        if return_when == asyncio.FIRST_COMPLETED:
            execution_waits.append(timeout)
        return real_wait(aws, timeout=timeout, return_when=return_when)

    try:
        receipt = scheduler.submit(_request("async-timeout"))
        now[0] = 30.0 - 0.01
        patch_module_asyncio(monkeypatch, scheduler_module, wait=spy_wait)

        await asyncio.wait_for(backend.started.wait(), 5.0)
        result = await asyncio.wait_for(scheduler.await_result(receipt), 10.0)

        assert result.status is ScoreResultStatus.TIMED_OUT
        assert result.error_code == "execution_deadline_expired"
        assert execution_waits and all(
            timeout is not None and abs(timeout - 0.01) < 1e-6
            for timeout in execution_waits
        )
        await asyncio.wait_for(backend.cancelled.wait(), 5.0)
        backend.release.set()
        await asyncio.wait_for(backend.returned.wait(), 5.0)
        assert result.score is None
    finally:
        backend.release.set()
        try:
            if backend.started.is_set():
                await asyncio.wait_for(backend.returned.wait(), 5.0)
        finally:
            await scheduler.close()


@pytest.mark.asyncio
async def test_active_async_cancel_requests_cancellation_and_ignores_late_score() -> (
    None
):
    backend = _AsyncLateAfterCancellationBackend()
    scheduler = _scheduler(
        backend,
        deadline_seconds=30.0,
        close_timeout_seconds=0.01,
    )
    receipt = scheduler.submit(_request("async-cancel"))
    try:
        await asyncio.wait_for(backend.started.wait(), 5.0)

        assert scheduler.cancel(receipt)
        result = await asyncio.wait_for(scheduler.await_result(receipt), 10.0)

        assert result.status is ScoreResultStatus.CANCELLED
        assert result.error_code == "cancelled_by_caller"
        await asyncio.wait_for(backend.cancelled.wait(), 5.0)
        backend.release.set()
        await asyncio.wait_for(backend.returned.wait(), 5.0)
        assert result.score is None
    finally:
        backend.release.set()
        try:
            if backend.started.is_set():
                await asyncio.wait_for(backend.returned.wait(), 5.0)
        finally:
            await scheduler.close()


@pytest.mark.parametrize("trigger", ["timeout", "cancel"])
@pytest.mark.asyncio
async def test_uncooperative_async_backend_fences_scheduler_without_overlap(
    trigger: str,
) -> None:
    backend = _AsyncUncooperativeBackend()
    scheduler = _scheduler(
        backend,
        # The active job must start before its deadline; with 10ms a slow
        # Windows worker (15.6ms monotonic ticks) expired it in the queue and
        # ran the queued job instead.
        deadline_seconds=0.5 if trigger == "timeout" else 30.0,
        # Allow the queued deadline to pass during physical cancellation.
        close_timeout_seconds=0.01 if trigger == "cancel" else 0.12,
    )
    active = scheduler.submit(_request("uncooperative-active"))
    queued = scheduler.submit(_request("must-not-run", start=10))
    try:
        await asyncio.wait_for(backend.started.wait(), 5.0)
        if trigger == "cancel":
            assert scheduler.cancel(active)

        active_result = await asyncio.wait_for(scheduler.await_result(active), 10.0)
        queued_result = await asyncio.wait_for(scheduler.await_result(queued), 5.0)

        assert active_result.status is (
            ScoreResultStatus.TIMED_OUT
            if trigger == "timeout"
            else ScoreResultStatus.CANCELLED
        )
        if trigger == "timeout":
            # Its own queue deadline expires before physical cancellation
            # finishes. That result must not be rewritten by the later fence.
            assert queued_result.status is ScoreResultStatus.TIMED_OUT
            assert queued_result.error_code == "deadline_expired_in_queue"
        else:
            assert queued_result.status is ScoreResultStatus.CANCELLED
            assert queued_result.error_code == "scheduler_fenced"
        await asyncio.wait_for(asyncio.shield(scheduler._worker), 5.0)
        assert backend.calls == 1
        assert backend.max_active == 1
        with pytest.raises(SchedulerClosedError):
            scheduler.submit(_request("rejected-after-fence", start=20))
    finally:
        backend.release.set()
        try:
            if backend.started.is_set():
                await asyncio.wait_for(backend.returned.wait(), 5.0)
        finally:
            await scheduler.close()


@pytest.mark.asyncio
async def test_fence_preserves_elapsed_queue_deadline_before_timer_runs() -> None:
    now = [10.0]
    backend = _AsyncUncooperativeBackend()
    scheduler = _scheduler(backend, clock=lambda: now[0])
    active = scheduler.submit(_request("active"))
    expired = scheduler.submit(_request("expired", start=10))
    now[0] = 10.5
    pending = scheduler.submit(_request("pending", start=20))
    try:
        await asyncio.wait_for(backend.started.wait(), 2.0)
        assert scheduler.cancel(active)
        await asyncio.wait_for(backend.cancelled.wait(), 2.0)
        # Advance only the injected deadline clock. The real one-second queue
        # timers have not fired; cancellation retirement now triggers the fence.
        assert not scheduler._jobs[expired.job_id].future.done()
        now[0] = 11.1
        await asyncio.wait_for(asyncio.shield(scheduler._worker), 0.8)
        active_result = await scheduler.await_result(active)
        expired_result = await scheduler.await_result(expired)
        pending_result = await scheduler.await_result(pending)
        assert active_result.error_code == "cancelled_by_caller"
        assert expired_result.status is ScoreResultStatus.TIMED_OUT
        assert expired_result.error_code == "deadline_expired_in_queue"
        assert pending_result.status is ScoreResultStatus.CANCELLED
        assert pending_result.error_code == "scheduler_fenced"
        assert scheduler.queued_jobs == 0
        assert backend.calls == backend.max_active == 1
    finally:
        backend.release.set()
        await asyncio.wait_for(backend.returned.wait(), 2.0)
        await scheduler.close()


@pytest.mark.asyncio
async def test_late_backend_exception_after_timeout_does_not_kill_worker() -> None:
    backend = _LateFailOnceBackend()
    scheduler = _scheduler(backend, deadline_seconds=0.1)
    first = scheduler.submit(_request("late-failure"))
    try:
        assert (await scheduler.await_result(first)).status is ScoreResultStatus.TIMED_OUT
    finally:
        backend.release.set()
    assert await asyncio.to_thread(backend.failing.wait, 5)
    await asyncio.sleep(0.02)
    second = scheduler.submit(_request("next", start=10))
    assert (await scheduler.await_result(second)).status is ScoreResultStatus.COMPLETED
    assert backend.calls == 2
    await scheduler.close()


@pytest.mark.asyncio
async def test_identity_receipt_can_fence_stale_result_after_await() -> None:
    scheduler = _scheduler(_RecordingBackend())
    receipt = scheduler.submit(_request("identity"))
    result = await scheduler.await_result(receipt)

    current = result.validate_identity(_identity(ingress=2), receipt.sample_range)
    assert current.status is ScoreResultStatus.STALE
    assert current.score is None
    assert current.error_code == "identity_or_sample_range_changed"
    await scheduler.close()


@pytest.mark.parametrize(
    "changed",
    [
        _identity(session="other-session"),
        _identity(ingress=2),
        _identity(profile="other-profile"),
        _identity(model="other-model"),
        _identity(config="other-config"),
    ],
)
@pytest.mark.asyncio
async def test_every_identity_generation_participates_in_stale_fence(changed) -> None:
    scheduler = _scheduler(_RecordingBackend())
    receipt = scheduler.submit(_request("generation-fence"))
    result = await scheduler.await_result(receipt)
    fenced = result.validate_identity(changed, receipt.sample_range)
    assert fenced.status is ScoreResultStatus.STALE
    await scheduler.close()


@pytest.mark.parametrize(
    "values",
    [
        ("session", 0, "profile", "model", "config"),
        ("session", True, "profile", "model", "config"),
        ("session", 1, "", "model", "config"),
        ("session", 1, "profile", 3, "config"),
        ("session", 1, "profile", "model", ""),
    ],
)
def test_identity_contract_rejects_lossy_or_empty_generations(values) -> None:
    with pytest.raises(ValueError):
        ScoringIdentity(*values)


@pytest.mark.asyncio
async def test_same_request_id_with_different_ranges_is_never_reused() -> None:
    backend = _RecordingBackend()
    scheduler = _scheduler(backend)
    first = scheduler.submit(_request("same", start=0, samples=4))
    second = scheduler.submit(_request("same", start=4, samples=6))
    results = await asyncio.gather(
        scheduler.await_result(first), scheduler.await_result(second)
    )

    assert [result.score for result in results] == [0.75, 0.75]
    assert first.sample_range != second.sample_range
    assert backend.calls == [(4, 16_000), (6, 16_000)]
    await scheduler.close()


@pytest.mark.asyncio
async def test_receipt_from_another_scheduler_is_never_accepted() -> None:
    first_scheduler = _scheduler(_RecordingBackend())
    second_scheduler = _scheduler(_RecordingBackend())
    foreign = first_scheduler.submit(_request("same"))
    second_scheduler.submit(_request("same"))
    with pytest.raises(UnknownReceiptError):
        await second_scheduler.await_result(foreign)
    await first_scheduler.await_result(foreign)
    await first_scheduler.close()
    await second_scheduler.close()


@pytest.mark.asyncio
async def test_close_is_bounded_and_isolates_late_active_result() -> None:
    backend = _BlockedBackend()
    scheduler = _scheduler(backend, close_timeout_seconds=0.01)
    receipt = scheduler.submit(_request("late"))
    await asyncio.to_thread(backend.started.wait, 5.0)

    started = time.monotonic()
    await scheduler.close()
    elapsed = time.monotonic() - started
    result = await scheduler.await_result(receipt)

    assert elapsed < 1.5
    assert result.status is ScoreResultStatus.CANCELLED
    assert result.error_code == "scheduler_closed"
    backend.release.set()


def test_window_plan_is_injected_without_accuracy_defaults() -> None:
    plan = ScoringWindowPlan((720, 2_400, 8_000))
    scheduler = _scheduler(_RecordingBackend(), window_plan=plan)
    assert scheduler.window_plan is plan


@pytest.mark.asyncio
async def test_request_must_use_an_injected_window_size() -> None:
    scheduler = _scheduler(_RecordingBackend(), window_plan=ScoringWindowPlan((4, 720)))
    with pytest.raises(SchedulerError, match="sample_range_not_in_window_plan"):
        scheduler.submit(_request("unscheduled", samples=6))
    await scheduler.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("completed_at", [10.5, 11.0, 12.0])
async def test_completed_result_rechecks_absolute_deadline(asynchronous, completed_at):
    now = [10.0]

    def score(*args):
        now[0] = completed_at
        return 0.9

    async def score_async(*args):
        return score(*args)

    backend = SimpleNamespace(**{"score_async" if asynchronous else "score":
                                 score_async if asynchronous else score})
    scheduler = _scheduler(backend, clock=lambda: now[0])
    try:
        result = await scheduler.await_result(scheduler.submit(_request("deadline")))
        assert result.receipt.absolute_deadline == 11.0
        if completed_at < result.receipt.absolute_deadline:
            assert result.status is ScoreResultStatus.COMPLETED
            assert result.score == 0.9
        else:
            assert result.status is ScoreResultStatus.TIMED_OUT
            assert result.score is None
            assert result.error_code == "execution_deadline_expired"
        # A physically completed late call must not fence the next request.
        followup = await scheduler.await_result(scheduler.submit(_request("next")))
        assert followup.status is ScoreResultStatus.COMPLETED
    finally:
        await scheduler.close()


@pytest.mark.asyncio
async def test_loop_delay_cannot_publish_an_expired_score():
    entered, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def score_async(*args):
        entered.set()
        await release.wait()
        completed.set()
        return 0.9

    # Keep the real-time queue timer out of the way so a slow runner cannot
    # expire the job before score_async starts (which would hang entered.wait()).
    # Advancing the injected clock right after release makes completion and
    # expiry coincide on the same turn without wall-clock sleeps.
    now = [0.0]
    scheduler = _scheduler(
        SimpleNamespace(score_async=score_async),
        deadline_seconds=30.0,
        clock=lambda: now[0],
    )
    try:
        receipt = scheduler.submit(_request("delayed-loop"))
        await asyncio.wait_for(entered.wait(), 5.0)
        release.set()
        now[0] = 30.05
        result = await asyncio.wait_for(scheduler.await_result(receipt), 10.0)
        assert completed.is_set()
        assert result.status is ScoreResultStatus.TIMED_OUT
        assert result.error_code == "execution_deadline_expired"
        assert result.score is None
    finally:
        release.set()
        await scheduler.close()
