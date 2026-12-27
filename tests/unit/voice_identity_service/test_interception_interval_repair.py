from __future__ import annotations

import asyncio
from dataclasses import replace
import time

import pytest

from main_logic.voice_identity_service import interception_runtime
from main_logic.voice_identity_service.interception_runtime import PrewireInterceptionFactory
from main_logic.voice_identity_service.prewire_gate.contracts import PrewireDecisionState
from main_logic.voice_identity_service.prewire_gate.decision import CalibratedIdentityEvidence, CalibratedIdentityOutcome
from main_logic.voice_identity_service.prewire_gate.gate import PrewireEndEvent
from main_logic.voice_identity_service.prewire_gate.ledger import PrewireIntervalLedger, PrewireTransitionError
from main_logic.voice_identity_service.prewire_gate.scheduler import ScorerCapabilities
from main_logic.voice_input.interception import InterceptionDecision
from main_logic.voice_input.interception_events import InterceptionOutputKind
from tests.fake_clock import patch_module_asyncio, patch_module_clock
from tests.unit.voice_identity_service.test_interception_runtime import _config, _Scorer, _Tse, _Classifier
from tests.unit.voice_identity_service.prewire_gate.test_ledger import _spec, _stream

pytestmark = pytest.mark.unit_fast


def test_unsupported_model_length_rejected_before_allocation():
    capabilities = ScorerCapabilities(16000, 24000, (24000,), "model")
    config = replace(_config(), window_samples=14400, scorer_capabilities=capabilities)
    with pytest.raises(ValueError, match="declared model support"):
        PrewireInterceptionFactory(config, score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: _Tse()).create(None, ingress_token=None)


def test_owner_confirmation_capacity_is_checked_before_model_start():
    config = replace(_config(), max_held_pcm_bytes=3200)
    with pytest.raises(ValueError, match="owner confirmation"):
        PrewireInterceptionFactory(config, score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: _Tse()).create(None, ingress_token=None)


def test_explicit_uncertain_gap_is_immutable_without_fake_endpoint():
    ledger = PrewireIntervalLedger()
    ledger.open_stream(_stream(), original_cursor=0)
    spec = _spec(1, 0, 1600, event_ended=False, boundary_trusted=False, independent_event=False)
    ledger.add(spec)
    ledger.record_score(spec.identity, score=0.4, scoring_parameters_digest="a" * 64)
    ledger.decide(spec.identity, PrewireDecisionState.UNCERTAIN, reason="uncertain")
    assert not ledger.plan_contiguous(_stream()).gaps
    record = ledger.finalize_uncertain(spec.identity)
    assert not record.spec.event_ended
    assert record.decision is PrewireDecisionState.UNCERTAIN
    plan = ledger.plan_contiguous(_stream())
    assert len(plan.gaps) == 1 and not plan.releases
    with pytest.raises(PrewireTransitionError, match="immutable"):
        ledger.record_score(spec.identity, score=0.9, scoring_parameters_digest="a" * 64)
    with pytest.raises(PrewireTransitionError, match="immutable"):
        ledger.decide(spec.identity, PrewireDecisionState.KEEP, reason="late_owner")
    ledger.claim_gaps(plan)
    assert ledger.release_cursor(_stream()) == 1600
    assert ledger.asr_cursor(_stream()) == 0


class _FirstUncertain:
    def __init__(self):
        self.calls = 0

    def classify(self, observation):
        self.calls += 1
        return CalibratedIdentityEvidence(
            CalibratedIdentityOutcome.UNCERTAIN if self.calls == 1 else CalibratedIdentityOutcome.OWNER,
            "research_first_uncertain",
        )


async def _feed(runtime, count):
    return await runtime.process(b"\x02\x00" * count, sample_rate_hz=16000, generation=None, ingress_token=None, captured_at=None)


@pytest.mark.asyncio
async def test_completed_uncertain_gap_does_not_block_later_owner():
    runtime = PrewireInterceptionFactory(_config(), score_backend=_Scorer(), classifier=_FirstUncertain(), tse_factory=lambda _: _Tse()).create(None, ingress_token=None)
    try:
        first = await _feed(runtime, 1600)
        assert first.pcm16 == b""
        assert [event.kind for event in first.events] == [InterceptionOutputKind.GAP]
        assert await _feed(runtime, 400)
        third = await _feed(runtime, 400)
        assert third.decision is InterceptionDecision.KEEP and third.pcm16
        assert all(event.start_sample >= first.events[0].end_sample for event in third.events)
        assert runtime._gate.held_pcm_bytes < 4800
    finally:
        await runtime.close()


class _FailFirst(_Scorer):
    def score(self, pcm16, sample_rate_hz):
        raise RuntimeError("research_backend_failure")


@pytest.mark.asyncio
async def test_first_scoring_failure_is_not_hidden_until_capacity():
    runtime = PrewireInterceptionFactory(_config(), score_backend=_FailFirst(), classifier=_Classifier(), tse_factory=lambda _: _Tse()).create(None, ingress_token=None)
    result = await _feed(runtime, 1600)
    assert result.decision is InterceptionDecision.UNAVAILABLE
    assert result.reason == "scoring_failed:backend_exception"
    assert result.pcm16 == b"" and not result.events
    assert runtime._gate.held_pcm_bytes == 0
    assert runtime.retirement_confirmed
    assert (await _feed(runtime, 400)).decision is InterceptionDecision.STALE


@pytest.mark.asyncio
async def test_finish_settles_real_plan_when_continuous_gap_finalization_is_disabled(monkeypatch):
    # Counterfactual: retain the former held-uncertain policy to exercise the
    # independent Plan -> claim -> End repair through the actual gate.
    runtime = PrewireInterceptionFactory(_config(), score_backend=_Scorer(), classifier=_FirstUncertain(), tse_factory=lambda _: _Tse()).create(None, ingress_token=None)
    monkeypatch.setattr(runtime._gate, "finalize_uncertain", lambda submission: None)
    try:
        assert (await _feed(runtime, 1600)).decision is InterceptionDecision.PENDING
        await _feed(runtime, 400)
        result = await runtime.finish()
        assert result.decision is InterceptionDecision.DROP
        assert result.events and result.events[-1].kind is InterceptionOutputKind.END
        assert any(event.kind is InterceptionOutputKind.GAP for event in result.events)
        assert not result.pcm16
        assert runtime.retirement_confirmed
    finally:
        await runtime.close()


class _BlockedFlush(_Tse):
    def __init__(self):
        super().__init__()
        self.entered = asyncio.Event()
        self.released = asyncio.Event()

    async def flush(self):
        self.entered.set()
        await self.released.wait()
        return []


_FINISH_TIMEOUT_S = 30.0


def _finish_deadline_rig(monkeypatch, worker, *, stall):
    """Build a runtime whose clocks only the test moves past the finish deadline.

    ``stall`` reproduces the event loop thread being frozen inside finish(),
    after it computed its remaining time and before it armed its timer. That
    timer is then late by ``stall``, while the finish task still sees the
    original deadline. Every other bound is far beyond the finish deadline.
    """
    loop, real_loop_time, offset = asyncio.get_running_loop(), asyncio.get_running_loop().time, [0.0]

    def jump(seconds):
        offset[0] += seconds

    monkeypatch.setattr(loop, "time", lambda: real_loop_time() + offset[0])
    patch_module_clock(monkeypatch, interception_runtime, monotonic=lambda: time.monotonic() + offset[0])
    config = replace(_config(), finish_timeout_seconds=_FINISH_TIMEOUT_S, prefix_deadline_seconds=3000.0, scoring_deadline_seconds=3000.0)
    runtime = PrewireInterceptionFactory(config, score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: worker).create(None, ingress_token=None)
    armed, stalls = asyncio.Event(), [stall]

    def stalled_wait(fs, **kwargs):
        # Only the first wait of the module is finish()'s own timer; later ones
        # belong to component retirement.
        if stalls:
            jump(stalls.pop())
            armed.set()
        return asyncio.wait(fs, **kwargs)

    patch_module_asyncio(monkeypatch, interception_runtime, wait=stalled_wait)
    return runtime, jump, armed


@pytest.mark.asyncio
@pytest.mark.parametrize("stall", [0.0, 1.0])
@pytest.mark.usefixtures("wall_clock_timeouts")  # jump() runs the deadline out.
async def test_finish_deadline_includes_flush_and_fences_late_output(monkeypatch, stall):
    worker = _BlockedFlush()
    runtime, jump, _ = _finish_deadline_rig(monkeypatch, worker, stall=stall)
    task = None
    try:
        await _feed(runtime, 2000)
        task = asyncio.create_task(runtime.finish())
        # The waits below are hang guards; only jump() moves the deadline.
        await asyncio.wait_for(worker.entered.wait(), timeout=10)
        # With a stall this is past the deadline but before finish()'s late
        # timer: anything else that expires here would decide the reason first.
        jump(_FINISH_TIMEOUT_S - 0.5)
        for _ in range(50):
            await asyncio.sleep(0)
        jump(stall + 1.0)
        result = await asyncio.wait_for(task, timeout=10)
        assert result.decision is InterceptionDecision.UNAVAILABLE
        assert result.reason == "finish_deadline_expired"
        worker.released.set()
        assert (await _feed(runtime, 400)).decision is InterceptionDecision.STALE
    finally:
        worker.released.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("wall_clock_timeouts")  # jump() runs the deadline out.
async def test_finish_reports_a_deadline_that_expired_before_the_flush(monkeypatch):
    # The finish task gets its turn after the deadline but before finish()'s
    # late timer, so its own budget check is what notices the expiry.
    worker = _BlockedFlush()
    runtime, jump, armed = _finish_deadline_rig(monkeypatch, worker, stall=1.0)
    await _feed(runtime, 2000)
    await runtime._lock.acquire()
    task = asyncio.create_task(runtime.finish())
    try:
        await asyncio.wait_for(armed.wait(), timeout=10)
        jump(_FINISH_TIMEOUT_S - 0.5)
        runtime._lock.release()
        result = await asyncio.wait_for(task, timeout=10)
        assert result.decision is InterceptionDecision.UNAVAILABLE
        assert result.reason == "finish_deadline_expired"
        assert not worker.entered.is_set()
    finally:
        worker.released.set()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


class _ExtractsOnFlush(_Tse):
    """Hold every chunk until flush, so finish() is what releases the audio."""

    def __init__(self):
        super().__init__()
        self.held = []

    async def push(self, pcm, *, start_sample):
        self.held.extend(await super().push(pcm, start_sample=start_sample))
        return []

    async def flush(self):
        return self.held


@pytest.mark.asyncio
@pytest.mark.usefixtures("wall_clock_timeouts")  # jump() runs the deadline out.
async def test_finish_withholds_audio_when_the_last_settlement_ends_after_the_deadline(monkeypatch):
    # The settlement starts in time and ends after the deadline, but before
    # finish()'s late timer. Nothing awaits after it except retirement.
    runtime, jump, _ = _finish_deadline_rig(monkeypatch, _ExtractsOnFlush(), stall=1.0)
    settle, ended = runtime._gate.finish_stream, []

    async def settle_late(stream):
        end = await settle(stream)
        if isinstance(end, PrewireEndEvent):
            ended.append(end)
            jump(_FINISH_TIMEOUT_S - 0.5)
            for _ in range(50):
                await asyncio.sleep(0)
        return end

    monkeypatch.setattr(runtime._gate, "finish_stream", settle_late)
    try:
        assert not (await _feed(runtime, 2000)).pcm16
        result = await asyncio.wait_for(runtime.finish(), timeout=60)
        assert ended
        assert result.decision is InterceptionDecision.UNAVAILABLE
        assert result.reason == "finish_deadline_expired"
        assert not result.pcm16 and not result.events
    finally:
        await runtime.close()


class _FailingFlush(_BlockedFlush):
    async def flush(self):
        await super().flush()
        raise RuntimeError("flush_failed")


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked, reason", [(False, "flush_failed"), (True, "runtime_output_revoked")])
async def test_finish_names_its_own_failure_but_not_the_echo_of_a_revocation(revoked, reason):
    worker = _FailingFlush()
    runtime = PrewireInterceptionFactory(replace(_config(), finish_timeout_seconds=30.0, prefix_deadline_seconds=30.0, scoring_deadline_seconds=30.0), score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: worker).create(None, ingress_token=None)
    task = None
    try:
        await _feed(runtime, 2000)
        task = asyncio.create_task(runtime.finish())
        await asyncio.wait_for(worker.entered.wait(), timeout=10)
        if revoked:
            await runtime.close("profile_revoked")
        worker.released.set()
        result = await asyncio.wait_for(task, timeout=10)
        assert result.decision is InterceptionDecision.UNAVAILABLE
        assert result.reason == reason
    finally:
        worker.released.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_finish_deadline_includes_lock_wait():
    runtime = PrewireInterceptionFactory(replace(_config(), finish_timeout_seconds=0.03), score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: _Tse()).create(None, ingress_token=None)
    await runtime._lock.acquire()
    try:
        result = await asyncio.wait_for(runtime.finish(), timeout=2.0)
        assert result.decision is InterceptionDecision.UNAVAILABLE
        assert result.reason == "finish_deadline_expired"
        assert runtime._closed
    finally:
        runtime._lock.release()
        await runtime.close()


@pytest.mark.asyncio
async def test_finish_cancellation_retires_and_preserves_no_new_audio():
    worker = _BlockedFlush()
    runtime = PrewireInterceptionFactory(_config(), score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: worker).create(None, ingress_token=None)
    try:
        await _feed(runtime, 2000)
        task = asyncio.create_task(runtime.finish())
        await worker.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert runtime._closed
        assert (await _feed(runtime, 400)).decision is InterceptionDecision.STALE
    finally:
        worker.released.set()
        await runtime.close()


class _BlockedPush(_Tse):
    def __init__(self):
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def push(self, pcm, *, start_sample):
        self.entered.set()
        await self.release.wait()
        return await super().push(pcm, start_sample=start_sample)


@pytest.mark.asyncio
async def test_close_fences_a_model_wait_without_waiting_for_process_lock():
    worker = _BlockedPush()
    runtime = PrewireInterceptionFactory(_config(), score_backend=_Scorer(), classifier=_Classifier(), tse_factory=lambda _: worker).create(None, ingress_token=None)
    task = asyncio.create_task(_feed(runtime, 2000))
    try:
        await worker.entered.wait()
        await asyncio.wait_for(runtime.close(), timeout=2.0)
        assert runtime._closed
        worker.release.set()
        result = await task
        assert result.pcm16 == b"" and not result.events
        assert result.decision is InterceptionDecision.UNAVAILABLE
    finally:
        worker.release.set()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()
