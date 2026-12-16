from __future__ import annotations

import asyncio
import inspect
import math
import threading
from collections import deque
from collections.abc import Iterable
from types import SimpleNamespace

import pytest

from main_logic.asr_client.endpointing.detector_runtime import (
    _AudioItem,
    _EvaluationResultItem,
    _VoiceTurnAdapter,
)
from main_logic.asr_client.endpointing.detector import DetectorIngressIdentity
from main_logic.asr_client.lifecycle import VoiceIngressToken
from main_logic.voice_turn.contracts import (
    EvaluationStatus,
    SpeechActivityEvent,
    TurnDecision,
    TurnEvaluation,
)
from main_logic.asr_client.endpointing.coordinator import CoordinatorState


async def _eventually(predicate, *, timeout: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition was not satisfied before timeout")
        await asyncio.sleep(0.001)


def _complete() -> TurnEvaluation:
    return TurnEvaluation(
        EvaluationStatus.OK,
        TurnDecision.COMPLETE,
        0.9,
        generation=0,
        activity_seq=1,
    )


def _incomplete() -> TurnEvaluation:
    return TurnEvaluation(
        EvaluationStatus.OK,
        TurnDecision.INCOMPLETE,
        0.1,
        generation=0,
        activity_seq=1,
    )


def _failed_evaluation(status: EvaluationStatus) -> TurnEvaluation:
    return TurnEvaluation(
        status,
        None,
        None,
        generation=0,
        activity_seq=1,
    )


class _FakeVad:
    def __init__(self, log: list[str] | None = None) -> None:
        self.load_calls = 0
        self.load_thread_ids: list[int] = []
        self.close_calls = 0
        self.log = log

    def load(self) -> bool:
        self.load_calls += 1
        self.load_thread_ids.append(threading.get_ident())
        if self.log is not None:
            self.log.append("vad-load")
        return True

    def close(self) -> None:
        self.close_calls += 1
        if self.log is not None:
            self.log.append("vad-close")


class _UnavailableVad(_FakeVad):
    def load(self) -> bool:
        super().load()
        return False


class _FakeGate:
    def __init__(
        self,
        outputs: Iterable[tuple[SpeechActivityEvent, ...]] = (),
        *,
        log: list[str] | None = None,
    ) -> None:
        self.outputs = deque(outputs)
        self.feed_calls: list[bytes] = []
        self.feed_thread_ids: list[int] = []
        self.reset_calls = 0
        self.log = log

    def feed(self, pcm16: bytes) -> tuple[SpeechActivityEvent, ...]:
        self.feed_calls.append(pcm16)
        self.feed_thread_ids.append(threading.get_ident())
        if self.log is not None:
            self.log.append(f"feed-{len(self.feed_calls) - 1}")
        if self.outputs:
            return self.outputs.popleft()
        return ()

    def reset(self) -> None:
        self.reset_calls += 1
        if self.log is not None:
            self.log.append("gate-reset")


class _BlockingGate(_FakeGate):
    def __init__(
        self,
        outputs: Iterable[tuple[SpeechActivityEvent, ...]] = (),
        *,
        blocked_indices: Iterable[int] = (0,),
        log: list[str] | None = None,
    ) -> None:
        super().__init__(outputs, log=log)
        self.started = {index: threading.Event() for index in blocked_indices}
        self.release = {index: threading.Event() for index in blocked_indices}

    def feed(self, pcm16: bytes) -> tuple[SpeechActivityEvent, ...]:
        index = len(self.feed_calls)
        self.feed_calls.append(pcm16)
        self.feed_thread_ids.append(threading.get_ident())
        if self.log is not None:
            self.log.append(f"feed-{index}-start")
        if index in self.started:
            self.started[index].set()
            assert self.release[index].wait(timeout=5)
        if self.log is not None:
            self.log.append(f"feed-{index}-end")
        if self.outputs:
            return self.outputs.popleft()
        return ()


class _FailingGate(_FakeGate):
    def feed(self, pcm16: bytes) -> tuple[SpeechActivityEvent, ...]:
        del pcm16
        raise RuntimeError("simulated VAD failure")


class _FakeCoordinator:
    def __init__(
        self,
        results: Iterable[TurnEvaluation] = (),
        *,
        block_evaluation: bool = False,
        log: list[str] | None = None,
    ) -> None:
        self.results = deque(results)
        self.pushed_audio: list[bytes] = []
        self.activity_events: list[SpeechActivityEvent] = []
        self.evaluate_calls = 0
        self.reset_calls = 0
        self.close_calls = 0
        self.unload_calls = 0
        self.state = CoordinatorState.IDLE
        self.evaluate_started = asyncio.Event()
        self.evaluate_release = asyncio.Event()
        if not block_evaluation:
            self.evaluate_release.set()
        self.log = log

    def push_audio(self, pcm16: bytes) -> None:
        self.pushed_audio.append(pcm16)

    async def on_activity_event(self, event: SpeechActivityEvent) -> None:
        self.activity_events.append(event)
        if event in (
            SpeechActivityEvent.SPEECH_STARTED,
            SpeechActivityEvent.SPEECH_RESUMED,
        ):
            self.state = CoordinatorState.SPEECH_ACTIVE
        elif event is SpeechActivityEvent.CANDIDATE_PAUSE:
            self.state = CoordinatorState.PAUSE_CANDIDATE

    async def evaluate_buffered(self) -> TurnEvaluation:
        self.evaluate_calls += 1
        self.state = CoordinatorState.EVALUATING
        self.evaluate_started.set()
        await self.evaluate_release.wait()
        result = self.results.popleft()
        self.state = (
            CoordinatorState.WAIT_CONTINUATION
            if result.status is EvaluationStatus.OK
            and result.decision is TurnDecision.INCOMPLETE
            else CoordinatorState.PAUSE_CANDIDATE
        )
        return result

    async def reset(self) -> None:
        self.reset_calls += 1
        self.state = CoordinatorState.IDLE
        if self.log is not None:
            self.log.append("coordinator-reset")

    async def close(self) -> None:
        self.close_calls += 1
        self.state = CoordinatorState.CLOSED
        if self.log is not None:
            self.log.append("coordinator-close")

    async def unload_predictor(self) -> None:
        self.unload_calls += 1


class _EvidenceSpy:
    def __init__(self) -> None:
        self.accepted: list[bytes] = []
        self.current: list[bytes] = []
        self.completed: list[tuple[bytes, ...]] = []
        self.completed_reasons: list[str] = []

    @property
    def enabled(self) -> bool:
        return True

    def accepted_audio(self, *, identity, pcm16: bytes) -> None:
        del identity
        self.accepted.append(pcm16)
        self.current.append(pcm16)

    def complete(self, *, identity, reason, probability, threshold) -> None:
        del identity, probability, threshold
        self.completed.append(tuple(self.current))
        self.completed_reasons.append(reason)
        self.current.clear()

    def discard(self) -> None:
        self.current.clear()

    async def close(self) -> None:
        return None


async def _noop_commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
    del generation, buffer_epoch, utterance_id


@pytest.mark.parametrize(
    ("argument", "value"),
    [
        ("candidate_complete_confirmation_seconds", math.nan),
        ("candidate_complete_confirmation_seconds", math.inf),
        ("strict_complete_confirmation_seconds", math.nan),
        ("strict_complete_confirmation_seconds", math.inf),
    ],
)
def test_confirmation_delays_must_be_finite(argument: str, value: float) -> None:
    with pytest.raises(ValueError, match="finite and non-negative"):
        _VoiceTurnAdapter(
            vad=_FakeVad(),
            gate=_FakeGate(),
            coordinator=_FakeCoordinator(),
            on_commit=_noop_commit,
            **{argument: value},
        )


async def test_first_audio_lazy_loads_vad_off_loop_once() -> None:
    loop_thread_id = threading.get_ident()
    vad = _FakeVad()
    gate = _FakeGate()
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=vad,
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
    )

    await adapter.start()
    assert vad.load_calls == 0

    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: len(gate.feed_calls) == 1)
    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x02\x00"
    )
    await _eventually(lambda: len(gate.feed_calls) == 2)

    assert vad.load_calls == 1
    assert vad.load_thread_ids[0] != loop_thread_id
    assert all(thread_id != loop_thread_id for thread_id in gate.feed_thread_ids)
    assert coordinator.pushed_audio == [b"\x01\x00", b"\x02\x00"]
    await adapter.close()


async def test_voice_turn_rejects_non_16khz_pcm() -> None:
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(),
        coordinator=_FakeCoordinator(),
        on_commit=_noop_commit,
    )

    with pytest.raises(ValueError, match="requires 16 kHz"):
        await adapter.push_audio(
            generation=0,
            buffer_epoch=0,
            utterance_id=1,
            pcm16=b"\x01\x00",
            sample_rate_hz=48_000,
        )

    await adapter.close()


async def test_silent_audio_does_not_extend_smart_turn_warm_ttl() -> None:
    coordinator = _FakeCoordinator()
    gate = _FakeGate()
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
        # TTL must greatly exceed the time to consume one audio frame: at 0.01s, unload often fires
        # before audio enters consumption, so assertions cannot prove that silent audio did not renew TTL.
        smart_turn_warm_seconds=0.2,
    )
    await adapter.start()

    await adapter.reset(generation=1, buffer_epoch=1, utterance_id=2)
    # TTL is now 0.2s; the default 1.0s deadline has only 5× margin, while CI is one or two orders
    # of magnitude slower than local runs, so explicitly allow 2.0s.
    await _eventually(lambda: coordinator.unload_calls == 1, timeout=2.0)

    await adapter.reset(generation=1, buffer_epoch=1, utterance_id=3)
    armed = adapter._smart_turn_unload_task  # This TTL unload was scheduled by reset()
    assert armed is not None
    await adapter.push_audio(
        generation=1,
        buffer_epoch=1,
        utterance_id=3,
        pcm16=b"\x01\x00",
    )
    await _eventually(lambda: len(gate.feed_calls) == 1)
    # wait_idle drains the queue, ensuring the silent audio frame is fully consumed; if consumption incorrectly
    # cancelled TTL unloading, that cancellation has happened already and the assertion below cannot pass vacuously.
    await adapter.wait_idle()
    # This test claims silent audio does not renew TTL; merely reaching 2 unload_calls cannot prove that:
    # renewal calls _cancel_smart_turn_unload + _schedule_smart_turn_unload and still reaches a count of
    # 2, just one TTL later. Assert that the **same** task scheduled by reset() remains pending and uncancelled.
    assert adapter._smart_turn_unload_task is armed, "静音音频重排了 TTL 卸载任务"
    assert not armed.cancelled()
    # Do not wait for TTL using a fixed sleep: with Windows event-loop clock granularity of 15.625ms,
    # sleep(0.03) may wait zero milliseconds, running the assertion early.
    await _eventually(lambda: coordinator.unload_calls == 2, timeout=2.0)

    assert coordinator.unload_calls == 2
    await adapter.close()


async def test_smart_turn_pin_prevents_unload_until_release() -> None:
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=_noop_commit,
        smart_turn_warm_seconds=0.01,
    )
    await adapter.start()
    adapter.pin_smart_turn()

    await adapter.reset(generation=1, buffer_epoch=1, utterance_id=2)
    await asyncio.sleep(0.03)
    assert coordinator.unload_calls == 0

    adapter.unpin_smart_turn()
    await _eventually(lambda: coordinator.unload_calls == 1)
    await adapter.close()


async def test_entire_gate_tuple_is_consumed_before_evaluation_decision() -> None:
    gate = _FakeGate(
        [
            (
                SpeechActivityEvent.CANDIDATE_PAUSE,
                SpeechActivityEvent.SPEECH_RESUMED,
            )
        ]
    )
    coordinator = _FakeCoordinator([_complete()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=3, buffer_epoch=4, utterance_id=5, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: len(coordinator.activity_events) == 2)
    await asyncio.sleep(0)

    assert coordinator.activity_events == [
        SpeechActivityEvent.CANDIDATE_PAUSE,
        SpeechActivityEvent.SPEECH_RESUMED,
    ]
    assert coordinator.evaluate_calls == 0
    await adapter.close()


async def test_activity_events_are_forwarded_to_runtime_in_order() -> None:
    observed: list[SpeechActivityEvent] = []

    async def on_activity(event: SpeechActivityEvent) -> None:
        observed.append(event)

    gate = _FakeGate(
        [
            (
                SpeechActivityEvent.SPEECH_STARTED,
                SpeechActivityEvent.SPEECH_RESUMED,
            )
        ]
    )
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=_FakeCoordinator(),
        on_commit=_noop_commit,
        on_activity=on_activity,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=3,
        buffer_epoch=4,
        utterance_id=5,
        pcm16=b"\x01\x00",
    )
    await _eventually(lambda: len(observed) == 2)

    assert observed == [
        SpeechActivityEvent.SPEECH_STARTED,
        SpeechActivityEvent.SPEECH_RESUMED,
    ]
    await adapter.close()


async def test_bounded_queue_reports_backpressure_without_blocking_producer() -> None:
    gate = _BlockingGate(blocked_indices=(0,))
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=_FakeCoordinator(),
        on_commit=_noop_commit,
        queue_maxsize=1,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x01\x00"
    )
    assert await asyncio.to_thread(gate.started[0].wait, 1)
    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x02\x00"
    )
    with pytest.raises(asyncio.QueueFull):
        await adapter.push_audio(
            generation=0,
            buffer_epoch=0,
            utterance_id=1,
            pcm16=b"\x03\x00",
        )

    gate.release[0].set()
    await _eventually(lambda: len(gate.feed_calls) == 2)
    assert gate.feed_calls == [b"\x01\x00", b"\x02\x00"]
    await adapter.close()


async def test_reset_and_close_are_serialized_after_inflight_gate_feed() -> None:
    log: list[str] = []
    vad = _FakeVad(log)
    gate = _BlockingGate(blocked_indices=(0, 1), log=log)
    coordinator = _FakeCoordinator(log=log)
    adapter = _VoiceTurnAdapter(
        vad=vad,
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x01\x00"
    )
    assert await asyncio.to_thread(gate.started[0].wait, 1)
    reset_task = asyncio.create_task(
        adapter.reset(generation=0, buffer_epoch=1, utterance_id=2)
    )
    await asyncio.sleep(0)
    assert reset_task.done() is False
    assert "gate-reset" not in log
    assert "coordinator-reset" not in log

    gate.release[0].set()
    await asyncio.wait_for(reset_task, 1)
    assert log.index("feed-0-end") < log.index("gate-reset")
    assert log.index("feed-0-end") < log.index("coordinator-reset")

    await adapter.push_audio(
        generation=0, buffer_epoch=1, utterance_id=2, pcm16=b"\x02\x00"
    )
    assert await asyncio.to_thread(gate.started[1].wait, 1)
    close_task = asyncio.create_task(adapter.close())
    await asyncio.sleep(0)
    assert close_task.done() is False
    assert "vad-close" not in log
    assert "coordinator-close" not in log

    gate.release[1].set()
    await asyncio.wait_for(close_task, 1)
    assert log.index("feed-1-end") < log.index("vad-close")
    assert log.index("feed-1-end") < log.index("coordinator-close")


async def test_concurrent_close_is_idempotent() -> None:
    vad = _FakeVad()
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=vad,
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=_noop_commit,
    )
    await adapter.start()

    await asyncio.wait_for(
        asyncio.gather(adapter.close(), adapter.close()),
        1,
    )

    assert (vad.close_calls, coordinator.close_calls) == (1, 1)


async def test_clear_rejects_late_complete_result_from_old_identity() -> None:
    commits: list[tuple[int, int, int]] = []
    current_identity = [7, 8, 9]
    operation_lock = asyncio.Lock()

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        identity = (generation, buffer_epoch, utterance_id)
        async with operation_lock:
            if identity == tuple(current_identity):
                commits.append(identity)

    gate = _FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)])
    coordinator = _FakeCoordinator([_complete()], block_evaluation=True)
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=commit,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=7, buffer_epoch=8, utterance_id=9, pcm16=b"\x01\x00"
    )
    await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
    await operation_lock.acquire()
    try:
        reset_task = asyncio.create_task(
            adapter.reset(generation=7, buffer_epoch=9, utterance_id=10)
        )
        await asyncio.wait_for(reset_task, 1)
        current_identity[:] = [7, 9, 10]
        coordinator.evaluate_release.set()
    finally:
        operation_lock.release()
    await asyncio.sleep(0)

    assert commits == []
    await adapter.close()


async def test_silero_keeps_consuming_while_smart_turn_is_blocked() -> None:
    gate = _FakeGate(
        [
            (SpeechActivityEvent.CANDIDATE_PAUSE,),
            (SpeechActivityEvent.SPEECH_RESUMED,),
        ]
    )
    coordinator = _FakeCoordinator(
        [_failed_evaluation(EvaluationStatus.STALE)], block_evaluation=True
    )
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
        smart_turn_required=True,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=1, buffer_epoch=1, utterance_id=1, pcm16=b"\x01\x00"
    )
    await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
    await adapter.push_audio(
        generation=1, buffer_epoch=1, utterance_id=1, pcm16=b"\x02\x00"
    )
    await _eventually(lambda: len(gate.feed_calls) == 2)

    assert coordinator.evaluate_calls == 1
    assert coordinator.evaluate_release.is_set() is False
    coordinator.evaluate_release.set()
    await adapter.wait_idle()
    await adapter.close()


async def test_evaluation_tail_overflow_uses_backpressure_without_failure() -> None:
    coordinator = _FakeCoordinator([_complete()], block_evaluation=True)
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(
            [
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
                (),
                (),
                (),
            ]
        ),
        coordinator=coordinator,
        on_commit=_noop_commit,
        queue_capacity_ms=20,
    )
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=b"\x01\x00" * 160,
        )
        await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)

        for value in (2, 3):
            await adapter.push_audio(
                generation=1,
                buffer_epoch=1,
                utterance_id=1,
                pcm16=bytes((value, 0)) * 160,
            )
            await _eventually(lambda: len(coordinator.pushed_audio) >= value)

        with pytest.raises(asyncio.QueueFull):
            await adapter.push_audio(
                generation=1,
                buffer_epoch=1,
                utterance_id=1,
                pcm16=b"\x04\x00" * 160,
            )

        assert adapter.failed is False
        assert coordinator.pushed_audio == [
            b"\x01\x00" * 160,
            b"\x02\x00" * 160,
            b"\x03\x00" * 160,
        ]
        coordinator.evaluate_release.set()
        await adapter.wait_idle()
        assert adapter.failed is False
    finally:
        coordinator.evaluate_release.set()
        await adapter.close()


async def test_confirmation_observes_evaluation_tail_without_refeeding_audio() -> None:
    first_pcm = b"\x01\x00" * 160
    tail_pcm = b"\x02\x00" * 160
    coordinator = _FakeCoordinator([_complete()], block_evaluation=True)
    gate = _FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,), ()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=first_pcm,
        )
        await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=tail_pcm,
        )
        await _eventually(lambda: len(gate.feed_calls) == 2)

        coordinator.evaluate_release.set()
        await adapter.wait_idle()

        assert coordinator.evaluate_calls == 1
        assert adapter.failed is False
        assert coordinator.pushed_audio == [first_pcm, tail_pcm]
        assert gate.feed_calls == [first_pcm, tail_pcm]
    finally:
        coordinator.evaluate_release.set()
        await adapter.close()


async def test_confirmation_preserves_unscoped_evaluation_tail_in_evidence() -> None:
    first_pcm = b"\x01\x00" * 160
    evaluation_tail_pcm = b"\x02\x00" * 160
    observed: list[bytes] = []
    coordinator = _FakeCoordinator([_complete()], block_evaluation=True)
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,), ()]),
        coordinator=coordinator,
        on_commit=_noop_commit,
        on_accepted_audio=lambda pcm16, *_args: observed.append(pcm16),
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    evidence = _EvidenceSpy()
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=first_pcm,
        )
        await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=evaluation_tail_pcm,
        )
        await _eventually(lambda: len(coordinator.pushed_audio) == 2)

        coordinator.evaluate_release.set()
        await adapter.wait_idle()
        pending = adapter._pending_complete_confirmation
        assert pending is not None
        assert observed == [first_pcm, evaluation_tail_pcm]
        assert evidence.accepted == [first_pcm, evaluation_tail_pcm]

        assert await adapter._publish_pending_complete_confirmation(pending)

        assert observed == [first_pcm, evaluation_tail_pcm]
        assert evidence.accepted == [first_pcm, evaluation_tail_pcm]
        assert evidence.completed == [(first_pcm, evaluation_tail_pcm)]
        assert coordinator.pushed_audio == [first_pcm, evaluation_tail_pcm]
    finally:
        coordinator.evaluate_release.set()
        await adapter.close()


async def test_confirmation_expiry_waits_for_inflight_continuation() -> None:
    commits: list[tuple[int, int, int]] = []
    first_pcm = b"\x01\x00"
    continuation_pcm = b"\x02\x00"
    observed: list[bytes] = []
    ingress = VoiceIngressToken(1, "socket", 1, 1, 1)

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    gate = _BlockingGate(
        [
            (SpeechActivityEvent.CANDIDATE_PAUSE,),
            (SpeechActivityEvent.SPEECH_RESUMED,),
        ],
        blocked_indices=(1,),
    )
    coordinator = _FakeCoordinator([_complete()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=commit,
        on_accepted_audio=lambda pcm16, *_args: observed.append(pcm16),
        candidate_complete_confirmation_seconds=0.05,
        smart_turn_required=True,
    )
    evidence = _EvidenceSpy()
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=first_pcm,
            detector_identity=DetectorIngressIdentity(ingress, 1, 1),
        )
        await adapter.wait_idle()
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=continuation_pcm,
            detector_identity=DetectorIngressIdentity(ingress, 1, 2),
        )
        assert await asyncio.to_thread(gate.started[1].wait, 1)

        await asyncio.sleep(0.1)
        assert commits == []
        assert observed == [first_pcm]
        assert evidence.accepted == [first_pcm]

        gate.release[1].set()
        await adapter.wait_idle()
        assert commits == []
        assert observed == [first_pcm, continuation_pcm]
        assert evidence.accepted == [first_pcm, continuation_pcm]
        assert evidence.completed == []
        assert evidence.current == [first_pcm, continuation_pcm]
    finally:
        gate.release[1].set()
        await adapter.close()


async def test_confirmation_replays_newer_pcm_once_for_successor() -> None:
    first_pcm = b"\x01\x00" * 160
    evaluation_tail_pcm = b"\x02\x00" * 160
    confirmation_pcm = b"\x03\x00" * 160
    ingress = VoiceIngressToken(1, "socket", 1, 1, 1)
    coordinator = _FakeCoordinator([_complete()], block_evaluation=True)
    gate = _FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,), (), (), (), ()])
    successor = (2, 1, 2)
    attribution_log: list[tuple[str, bytes | None]] = []

    def observe_audio(pcm16, _sample_rate_hz, _detector_identity) -> None:
        attribution_log.append(("audio", pcm16))

    def advance_fence(*_args):
        attribution_log.append(("fence", None))
        return successor

    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
        on_accepted_audio=observe_audio,
        on_completion_fence=advance_fence,
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    evidence = _EvidenceSpy()
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=first_pcm,
            detector_identity=DetectorIngressIdentity(ingress, 1, 1),
        )
        await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=evaluation_tail_pcm,
            detector_identity=DetectorIngressIdentity(ingress, 1, 2),
        )
        await _eventually(lambda: len(gate.feed_calls) == 2)
        coordinator.evaluate_release.set()
        await adapter.wait_idle()
        assert adapter._pending_complete_confirmation is not None
        assert attribution_log == [("audio", first_pcm)]
        assert evidence.accepted == [first_pcm]

        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=confirmation_pcm,
            detector_identity=DetectorIngressIdentity(ingress, 1, 3),
        )
        await adapter.wait_idle()
        pending = adapter._pending_complete_confirmation
        assert pending is not None
        assert attribution_log == [("audio", first_pcm)]
        assert evidence.accepted == [first_pcm]

        assert await adapter._publish_pending_complete_confirmation(pending)

        assert adapter._identity == successor
        assert attribution_log == [
            ("audio", first_pcm),
            ("fence", None),
            ("audio", evaluation_tail_pcm),
            ("audio", confirmation_pcm),
        ]
        assert evidence.accepted == [
            first_pcm,
            evaluation_tail_pcm,
            confirmation_pcm,
        ]
        assert evidence.completed == [(first_pcm,)]
        assert evidence.current == [evaluation_tail_pcm, confirmation_pcm]
        assert coordinator.pushed_audio == [
            first_pcm,
            evaluation_tail_pcm,
            confirmation_pcm,
            evaluation_tail_pcm,
            confirmation_pcm,
        ]
        assert gate.feed_calls == coordinator.pushed_audio
    finally:
        coordinator.evaluate_release.set()
        await adapter.close()


async def test_confirmation_does_not_refeed_pcm_without_identity_advance() -> None:
    first_pcm = b"\x01\x00" * 160
    continuation_pcm = b"\x02\x00" * 160
    ingress = VoiceIngressToken(1, "socket", 1, 1, 1)
    coordinator = _FakeCoordinator([_complete()])
    gate = _FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,), ()])
    observed: list[bytes] = []
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=_noop_commit,
        on_accepted_audio=lambda pcm16, *_args: observed.append(pcm16),
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    evidence = _EvidenceSpy()
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()
    try:
        for sequence_no, pcm16 in ((1, first_pcm), (2, continuation_pcm)):
            await adapter.push_audio(
                generation=1,
                buffer_epoch=1,
                utterance_id=1,
                pcm16=pcm16,
                detector_identity=DetectorIngressIdentity(ingress, 1, sequence_no),
            )
            await adapter.wait_idle()
        pending = adapter._pending_complete_confirmation
        assert pending is not None
        assert observed == [first_pcm]
        assert evidence.accepted == [first_pcm]

        assert await adapter._publish_pending_complete_confirmation(pending)

        assert observed == [first_pcm, continuation_pcm]
        assert evidence.accepted == [first_pcm, continuation_pcm]
        assert evidence.completed == [(first_pcm, continuation_pcm)]
        assert evidence.current == []
        assert coordinator.pushed_audio == [first_pcm, continuation_pcm]
        assert gate.feed_calls == [first_pcm, continuation_pcm]
    finally:
        await adapter.close()


async def test_confirmation_tail_overflow_uses_shared_backpressure_budget() -> None:
    ingress = VoiceIngressToken(1, "socket", 1, 1, 1)
    coordinator = _FakeCoordinator([_complete()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,), (), ()]),
        coordinator=coordinator,
        on_commit=_noop_commit,
        queue_capacity_ms=20,
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    await adapter.start()
    try:
        for sequence_no in (1, 2, 3):
            await adapter.push_audio(
                generation=1,
                buffer_epoch=1,
                utterance_id=1,
                pcm16=bytes((sequence_no, 0)) * 160,
                detector_identity=DetectorIngressIdentity(ingress, 1, sequence_no),
            )
            await adapter.wait_idle()

        with pytest.raises(asyncio.QueueFull):
            await adapter.push_audio(
                generation=1,
                buffer_epoch=1,
                utterance_id=1,
                pcm16=b"\x04\x00" * (10_030 * 16),
                detector_identity=DetectorIngressIdentity(ingress, 1, 4),
            )

        assert adapter.failed is False
        assert len(coordinator.pushed_audio) == 3
    finally:
        await adapter.close()


async def test_default_confirmation_window_fits_evaluation_and_confirmation_tail() -> (
    None
):
    frame = b"\x01\x00" * 1_600  # 100 ms of 16 kHz mono PCM16.
    ingress = VoiceIngressToken(1, "socket", 1, 1, 1)
    coordinator = _FakeCoordinator([_complete()], block_evaluation=True)
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)]),
        coordinator=coordinator,
        on_commit=_noop_commit,
        candidate_complete_confirmation_seconds=1.0,
        smart_turn_required=True,
    )
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=frame,
            detector_identity=DetectorIngressIdentity(ingress, 1, 1),
        )
        await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=frame,
            detector_identity=DetectorIngressIdentity(ingress, 1, 2),
        )
        await _eventually(lambda: len(coordinator.pushed_audio) == 2)
        coordinator.evaluate_release.set()
        await adapter.wait_idle()
        assert adapter._pending_complete_confirmation is not None

        for sequence_no in range(3, 13):
            await adapter.push_audio(
                generation=1,
                buffer_epoch=1,
                utterance_id=1,
                pcm16=frame,
                detector_identity=DetectorIngressIdentity(ingress, 1, sequence_no),
            )
            await adapter.wait_idle()

        assert adapter._pending_complete_confirmation is not None
        assert len(coordinator.pushed_audio) == 12
    finally:
        coordinator.evaluate_release.set()
        await adapter.close()


async def test_close_bounds_stalled_pending_completion_callback() -> None:
    scoped_started = asyncio.Event()
    never_release = asyncio.Event()
    ingress = VoiceIngressToken(1, "socket", 1, 1, 1)
    vad = _FakeVad()
    coordinator = _FakeCoordinator([_complete()])

    async def stalled_scoped_commit(*_args) -> None:
        scoped_started.set()
        await never_release.wait()

    adapter = _VoiceTurnAdapter(
        vad=vad,
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)]),
        coordinator=coordinator,
        on_commit=_noop_commit,
        on_scoped_commit=stalled_scoped_commit,
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    await adapter.start()
    await adapter.push_audio(
        generation=1,
        buffer_epoch=1,
        utterance_id=1,
        pcm16=b"\x01\x00" * 160,
        detector_identity=DetectorIngressIdentity(ingress, 1, 1),
    )
    await adapter.wait_idle()
    assert adapter._pending_complete_confirmation is not None

    await asyncio.wait_for(adapter.close(), 1.5)

    assert scoped_started.is_set()
    assert (vad.close_calls, coordinator.close_calls) == (1, 1)


async def test_close_processes_admitted_continuation_before_pending_complete() -> None:
    commits: list[tuple[int, int, int]] = []
    first_pcm = b"\x01\x00" * 160
    blocker_pcm = b"\x02\x00" * 160
    continuation_pcm = b"\x03\x00" * 160
    gate = _BlockingGate(
        [
            (SpeechActivityEvent.CANDIDATE_PAUSE,),
            (),
            (SpeechActivityEvent.SPEECH_RESUMED,),
        ],
        blocked_indices=(1,),
    )
    coordinator = _FakeCoordinator([_complete()])

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=commit,
        candidate_complete_confirmation_seconds=10.0,
        smart_turn_required=True,
    )
    await adapter.start()
    try:
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=first_pcm,
        )
        await adapter.wait_idle()
        assert adapter._pending_complete_confirmation is not None

        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=blocker_pcm,
        )
        await asyncio.to_thread(gate.started[1].wait, 1)
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=continuation_pcm,
        )
        close_task = asyncio.create_task(adapter.close())
        await _eventually(lambda: adapter._queue.qsize() == 2)
        gate.release[1].set()
        await asyncio.wait_for(close_task, 1)

        assert gate.feed_calls == [first_pcm, blocker_pcm, continuation_pcm]
        assert SpeechActivityEvent.SPEECH_RESUMED in coordinator.activity_events
        assert commits == []
    finally:
        gate.release[1].set()
        await adapter.close()


async def test_multiple_pauses_coalesce_to_one_followup_evaluation() -> None:
    coordinator = _FakeCoordinator(
        [_failed_evaluation(EvaluationStatus.STALE), _complete()],
        block_evaluation=True,
    )
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)] * 3),
        coordinator=coordinator,
        on_commit=_noop_commit,
        smart_turn_required=True,
    )
    await adapter.start()

    for value in (1, 2, 3):
        await adapter.push_audio(
            generation=1,
            buffer_epoch=1,
            utterance_id=1,
            pcm16=bytes((value, 0)),
        )
    await asyncio.wait_for(coordinator.evaluate_started.wait(), 1)
    await _eventually(lambda: len(coordinator.pushed_audio) == 3)
    coordinator.evaluate_release.set()
    await adapter.wait_idle()

    assert coordinator.evaluate_calls == 2
    await adapter.close()


async def test_complete_uses_original_identity_and_commit_callback_can_reenter() -> (
    None
):
    callback_finished = asyncio.Event()
    commits: list[tuple[int, int, int]] = []
    adapter: _VoiceTurnAdapter

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))
        await adapter.reset(
            generation=generation,
            buffer_epoch=buffer_epoch + 1,
            utterance_id=utterance_id + 1,
        )
        callback_finished.set()

    gate = _FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)])
    coordinator = _FakeCoordinator([_complete()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=commit,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=11, buffer_epoch=12, utterance_id=13, pcm16=b"\x01\x00"
    )
    await asyncio.wait_for(callback_finished.wait(), 1)

    assert commits == [(11, 12, 13)]
    assert coordinator.reset_calls == 1
    await adapter.close()


async def test_reset_invalidates_scoped_commit_before_core_callback() -> None:
    scoped_started = asyncio.Event()
    release_scoped = asyncio.Event()
    core_commits: list[tuple[int, int, int]] = []

    async def scoped_commit(*_args) -> None:
        scoped_started.set()
        try:
            await release_scoped.wait()
        except asyncio.CancelledError:
            # A defensive consumer may suppress cancellation. The identity
            # barrier must still stop it from reaching the Core callback.
            await release_scoped.wait()

    async def core_commit(*identity: int) -> None:
        core_commits.append(identity)

    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(),
        coordinator=_FakeCoordinator(),
        on_commit=core_commit,
        on_scoped_commit=scoped_commit,
    )
    await adapter.start()
    old_identity = (4, 5, 6)
    adapter._identity = old_identity
    adapter._dispatch_commit(
        old_identity,
        DetectorIngressIdentity(
            ingress_token=VoiceIngressToken(1, "socket", 1, 1, 1),
            detector_epoch=1,
            sequence_no=1,
        ),
    )
    await asyncio.wait_for(scoped_started.wait(), 1)

    reset_task = asyncio.create_task(
        adapter.reset(generation=4, buffer_epoch=7, utterance_id=8)
    )
    await asyncio.sleep(0)
    release_scoped.set()
    await asyncio.wait_for(reset_task, 1)

    assert core_commits == []
    await adapter.close()


async def test_stale_reset_cannot_regress_adapter_identity() -> None:
    gate = _FakeGate()
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=lambda *_args: None,
    )
    adapter._identity = (3, 4, 5)

    await adapter._process_reset((3, 4, 4))

    assert adapter._identity == (3, 4, 5)
    assert coordinator.reset_calls == 0
    assert gate.reset_calls == 0


async def test_incomplete_waits_for_continuation_and_resume_cancels_fallback() -> None:
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    gate = _FakeGate(
        [
            (SpeechActivityEvent.CANDIDATE_PAUSE,),
            (SpeechActivityEvent.SPEECH_RESUMED,),
            (SpeechActivityEvent.CANDIDATE_PAUSE,),
        ]
    )
    coordinator = _FakeCoordinator([_incomplete(), _complete()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=gate,
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=60.0,
        max_endpoint_wait_seconds=60.0,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=1, buffer_epoch=2, utterance_id=3, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: adapter._fallback_task is not None)
    fallback_task = adapter._fallback_task
    assert fallback_task is not None
    await adapter.push_audio(
        generation=1, buffer_epoch=2, utterance_id=3, pcm16=b"\x02\x00"
    )
    await _eventually(lambda: adapter._fallback_task is None)
    await _eventually(fallback_task.done)

    assert SpeechActivityEvent.SPEECH_RESUMED in coordinator.activity_events
    assert fallback_task.cancelled()
    assert commits == []

    await adapter.push_audio(
        generation=1, buffer_epoch=2, utterance_id=3, pcm16=b"\x03\x00"
    )
    await _eventually(lambda: commits == [(1, 2, 3)])
    await adapter.close()


async def test_required_incomplete_rechecks_and_only_complete_commits() -> None:
    assert (
        inspect.signature(_VoiceTurnAdapter)
        .parameters["continuation_timeout_seconds"]
        .default
        == 2.0
    )
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    coordinator = _FakeCoordinator([_incomplete(), _complete()])

    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)]),
        coordinator=coordinator,
        on_commit=commit,
        # Use a 0.5s recheck window (previously 0.02s): Windows clock granularity is 15.625ms, and too narrow a window
        # puts the 'not rechecked yet' assertion and recheck timer in the same ready tick, making callback order determine success.
        continuation_timeout_seconds=0.5,
        smart_turn_required=True,
        max_endpoint_wait_seconds=5.0,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=21, buffer_epoch=22, utterance_id=23, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: coordinator.evaluate_calls == 1)
    # wait_idle is a deterministic synchronization point: the queue is drained, evaluation and commit callbacks have completed,
    # so an incorrectly committed incomplete result guarantees nonempty commits here; the assertion cannot pass vacuously.
    await adapter.wait_idle()
    assert commits == []
    await _eventually(lambda: coordinator.evaluate_calls == 2, timeout=3.0)
    await _eventually(lambda: commits == [(21, 22, 23)], timeout=3.0)
    assert commits == [(21, 22, 23)]
    await adapter.close()


async def test_required_incomplete_seals_turn_after_max_endpoint_wait() -> None:
    committed = asyncio.Event()
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))
        committed.set()

    coordinator = _FakeCoordinator([_incomplete()] * 20)
    evidence = _EvidenceSpy()
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)]),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.03,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.15,
    )
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()

    await adapter.push_audio(
        generation=31, buffer_epoch=32, utterance_id=33, pcm16=b"\x01\x00"
    )
    await asyncio.wait_for(committed.wait(), 3.0)
    await asyncio.sleep(0.05)

    # A semantic "not finished yet" past the deadline is an answer, not an
    # endpointing failure: the turn is sealed once and the session survives.
    assert commits == [(31, 32, 33)]
    assert evidence.completed_reasons == ["semantic_timeout"]
    assert coordinator.evaluate_calls >= 2
    assert adapter._failed is False
    await adapter.close()


async def test_periodic_no_vad_incomplete_starts_strict_endpoint_wait() -> None:
    committed = asyncio.Event()
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))
        committed.set()

    coordinator = _FakeCoordinator([_incomplete()] * 20)
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.01,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.035,
        fallback_evaluation_interval_ms=10,
    )
    await adapter.start()

    frame = b"\x01\x00" * 160
    await adapter.push_audio(generation=34, buffer_epoch=35, utterance_id=36, pcm16=frame)
    await adapter.push_audio(generation=34, buffer_epoch=35, utterance_id=36, pcm16=frame)
    await _eventually(lambda: coordinator.evaluate_calls == 1)
    await _eventually(lambda: adapter._strict_endpoint_deadline is not None)
    await asyncio.wait_for(committed.wait(), 1)

    assert commits == [(34, 35, 36)]
    assert coordinator.evaluate_calls >= 2
    assert adapter._failed is False
    await adapter.close()


async def test_periodic_no_vad_does_not_restart_strict_wait() -> None:
    committed = asyncio.Event()

    async def commit(*_identity: int) -> None:
        committed.set()

    coordinator = _FakeCoordinator([_incomplete()])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.08,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.08,
    )
    await adapter.start()
    identity = (37, 38, 39)
    adapter._identity = identity
    adapter._coordinator.state = CoordinatorState.WAIT_CONTINUATION
    item = _EvaluationResultItem(
        identity=identity,
        coordinator_generation=0,
        activity_seq=0,
        reason="periodic_no_vad",
        result=_incomplete(),
    )

    await adapter._process_evaluation_result(item)
    first_fallback = adapter._fallback_task
    first_deadline = adapter._strict_endpoint_deadline
    assert first_fallback is not None
    assert first_deadline is not None
    # Submit the merged periodic result before yielding to the strict timer;
    # a wall-clock sleep here makes the test race under a loaded Windows CI.
    await adapter._process_evaluation_result(item)

    # A later periodic result keeps the original strict wait and its deadline.
    assert adapter._fallback_task is first_fallback
    assert adapter._strict_endpoint_deadline == first_deadline
    # Fast-forward the semantic deadline after checking it was preserved so
    # the test does not depend on wall-clock timer precision.
    adapter._strict_endpoint_deadline = asyncio.get_running_loop().time() - 1
    await asyncio.wait_for(committed.wait(), 1)
    assert adapter._failed is False
    await adapter.close()


@pytest.mark.parametrize("no_vad_activity", [True, False, None])
async def test_no_vad_audio_refreshes_strict_deadline_and_keeps_retry_asleep(
    no_vad_activity: bool | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    continuation_timeout = 10.0
    max_endpoint_wait = 60.0
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=_FakeCoordinator([_incomplete()]),
        on_commit=_noop_commit,
        continuation_timeout_seconds=continuation_timeout,
        smart_turn_required=True,
        max_endpoint_wait_seconds=max_endpoint_wait,
        fallback_evaluation_interval_ms=1_000,
    )
    await adapter.start()
    retry: asyncio.Task[None] | None = None
    real_sleep = asyncio.sleep
    sleep_calls = 0
    first_sleep_entered = asyncio.Event()
    release_first_sleep = asyncio.Event()
    second_sleep_entered = asyncio.Event()

    async def controlled_sleep(delay: float, result=None):
        nonlocal sleep_calls
        if asyncio.current_task() is not retry:
            return await real_sleep(delay, result=result)
        sleep_calls += 1
        if sleep_calls == 1:
            first_sleep_entered.set()
            await release_first_sleep.wait()
            return result
        if sleep_calls == 2:
            second_sleep_entered.set()
        return await real_sleep(delay, result=result)

    monkeypatch.setattr(asyncio, "sleep", controlled_sleep)
    try:
        identity = (39, 40, 41)
        adapter._identity = identity
        loop = asyncio.get_running_loop()
        # Leave generous headroom between the initial deadline and the bounded
        # no-VAD cap (`initial_deadline + max_endpoint_wait`): with only +0.001s,
        # a single 15.625ms Windows clock tick before the first call already
        # clamped `first_deadline` to the cap, making the second refresh a no-op.
        initial_deadline = loop.time() + max_endpoint_wait / 2
        adapter._strict_endpoint_deadline = initial_deadline

        await adapter._process_without_vad(
            _AudioItem(
                identity=identity,
                pcm16=b"\x40\x00",
                duration_us=1_000,
                no_vad_activity=no_vad_activity,
            )
        )
        first_deadline = adapter._strict_endpoint_deadline
        assert first_deadline is not None
        assert first_deadline > initial_deadline
        first_audio_at = adapter._last_no_vad_audio_at
        assert first_audio_at is not None
        adapter._coordinator.state = CoordinatorState.WAIT_CONTINUATION
        retry = asyncio.create_task(adapter._strict_incomplete_wait(identity))
        # Synchronize on the retry task actually entering its first sleep so
        # `wait_started_at` is recorded and scheduler jitter cannot fire the
        # first timeout before follow-up audio arrives.
        await asyncio.wait_for(first_sleep_entered.wait(), 1.0)
        wait_anchor = loop.time()
        # Advance past at least one Windows 15.6ms clock tick so the follow-up
        # audio has a strictly newer timestamp than both `first_audio_at` and
        # `wait_started_at`.
        while loop.time() <= max(first_audio_at, wait_anchor):
            await real_sleep(0.02)
        await adapter._process_without_vad(
            _AudioItem(
                identity=identity,
                pcm16=b"\x40\x00",
                duration_us=1_000,
                no_vad_activity=no_vad_activity,
            )
        )
        refreshed_deadline = adapter._strict_endpoint_deadline
        assert refreshed_deadline is not None
        assert refreshed_deadline > first_deadline
        if no_vad_activity is True:
            assert adapter._no_vad_deadline_cap is None
        else:
            assert adapter._no_vad_deadline_cap is not None
            assert refreshed_deadline <= adapter._no_vad_deadline_cap
        # Release the first sleep and wait explicitly for `_strict_incomplete_wait`
        # to loop back into its second sleep rather than inferring state from
        # elapsed wall-clock time.
        release_first_sleep.set()
        second_sleep_waiter = asyncio.create_task(second_sleep_entered.wait())
        try:
            await asyncio.wait(
                {retry, second_sleep_waiter},
                timeout=1.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            second_sleep_waiter.cancel()
            await asyncio.gather(second_sleep_waiter, return_exceptions=True)
        assert second_sleep_entered.is_set()
        assert sleep_calls == 2
        assert not retry.done()
        assert adapter._coordinator.evaluate_calls == 0
    finally:
        release_first_sleep.set()
        if retry is not None:
            retry.cancel()
            await asyncio.gather(retry, return_exceptions=True)
        await adapter.close()


async def test_strict_wait_exits_after_deadline_during_continuous_no_vad_activity() -> None:
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=_FakeCoordinator([_incomplete()] * 10),
        on_commit=_noop_commit,
        continuation_timeout_seconds=0.01,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.04,
        fallback_evaluation_interval_ms=1_000,
    )
    await adapter.start()
    identity = (42, 43, 44)
    adapter._identity = identity
    adapter._coordinator.state = CoordinatorState.WAIT_CONTINUATION
    adapter._strict_endpoint_deadline = (
        asyncio.get_running_loop().time() + 0.04
    )
    retry = asyncio.create_task(adapter._strict_incomplete_wait(identity))
    activity = _AudioItem(
        identity=identity,
        pcm16=b"\x40\x00" * 160,
        duration_us=10_000,
        no_vad_activity=False,
    )
    for _ in range(200):
        if retry.done():
            break
        await adapter._process_without_vad(activity)
        await asyncio.sleep(0.005)

    assert retry.done()
    await asyncio.wait_for(retry, 1)
    await adapter.close()


async def test_no_vad_silence_frames_eventually_seal_semantic_timeout() -> None:
    committed = asyncio.Event()
    evidence = _EvidenceSpy()

    async def commit(*_identity: int) -> None:
        committed.set()

    coordinator = _FakeCoordinator([_incomplete()] * 1000)
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.02,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.08,
        fallback_evaluation_interval_ms=10,
    )
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()
    silence = b"\x00\x00" * 160
    for _ in range(20):
        await adapter.push_audio(
            generation=44,
            buffer_epoch=45,
            utterance_id=46,
            pcm16=silence,
        )
        await asyncio.sleep(0.005)

    await asyncio.wait_for(committed.wait(), 1)
    assert evidence.completed_reasons == ["semantic_timeout"]
    assert adapter._failed is False
    await adapter.close()


@pytest.mark.parametrize("no_vad_activity", [False, None])
async def test_no_vad_above_floor_noise_cannot_starve_semantic_timeout(
    no_vad_activity: bool | None,
) -> None:
    committed = asyncio.Event()
    evidence = _EvidenceSpy()

    async def commit(*_identity: int) -> None:
        committed.set()

    class NoiseCoordinator(_FakeCoordinator):
        async def evaluate_buffered(self):
            # Keep inference asynchronous while PCM continues arriving.
            await asyncio.sleep(0.02)
            return await super().evaluate_buffered()

    coordinator = NoiseCoordinator([_incomplete()] * 1000)
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.04,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.08,
        fallback_evaluation_interval_ms=10,
    )
    adapter._smart_turn_audio_evidence = evidence
    await adapter.start()
    # This frame is above the quiet-speech floor and models steady microphone
    # noise. Repeated frames may extend the inactivity wait, but only up to
    # the bounded no-VAD cap.
    noise = b"\x40\x00" * 160

    async def feed_noise() -> None:
        while True:
            await adapter.push_audio(
                generation=47,
                buffer_epoch=48,
                utterance_id=49,
                pcm16=noise,
                no_vad_activity=no_vad_activity,
            )
            next_frame_at = asyncio.get_running_loop().time() + 0.01
            await _eventually(
                lambda: asyncio.get_running_loop().time() >= next_frame_at
            )

    feeder = asyncio.create_task(feed_noise())
    try:
        await asyncio.wait_for(committed.wait(), 1)
        assert not feeder.done()
        assert evidence.completed_reasons == ["semantic_timeout"]
        assert adapter._failed is False
    finally:
        feeder.cancel()
        await asyncio.gather(feeder, return_exceptions=True)
        await adapter.close()


async def test_no_vad_rnnoise_activity_preserves_long_speech_wait() -> None:
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=_FakeCoordinator([_incomplete()] * 20),
        on_commit=_noop_commit,
        continuation_timeout_seconds=0.01,
        smart_turn_required=True,
        max_endpoint_wait_seconds=0.04,
        fallback_evaluation_interval_ms=1_000,
    )
    await adapter.start()
    identity = (50, 51, 52)
    adapter._identity = identity
    adapter._strict_endpoint_deadline = asyncio.get_running_loop().time() - 1
    adapter._no_vad_deadline_cap = (
        adapter._strict_endpoint_deadline + adapter._max_endpoint_wait_seconds
    )

    old_cap = adapter._no_vad_deadline_cap
    for _ in range(4):
        await adapter._process_without_vad(
            _AudioItem(
                identity=identity,
                pcm16=b"\x40\x00" * 160,
                duration_us=10_000,
                no_vad_activity=True,
            )
        )

    assert adapter._strict_endpoint_deadline is not None
    assert adapter._strict_endpoint_deadline > old_cap
    await adapter.close()


@pytest.mark.parametrize("fallback_activity", [False, None])
async def test_rnnoise_speech_rebases_stale_rms_cap_before_fallback(fallback_activity):
    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(), gate=_FakeGate(),
        coordinator=_FakeCoordinator([_incomplete()] * 20),
        on_commit=_noop_commit, continuation_timeout_seconds=0.01,
        smart_turn_required=True, max_endpoint_wait_seconds=0.04,
        fallback_evaluation_interval_ms=1_000,
    )
    await adapter.start()
    identity = (53, 54, 55)
    adapter._identity = identity
    now = asyncio.get_running_loop().time()
    adapter._strict_endpoint_deadline = now - 1
    adapter._no_vad_deadline_cap = now - 0.5
    try:
        await adapter._process_without_vad(_AudioItem(
            identity=identity, pcm16=b"\x40\x00" * 160,
            duration_us=10_000, no_vad_activity=True,
        ))
        speech_deadline = adapter._strict_endpoint_deadline
        await adapter._process_without_vad(_AudioItem(
            identity=identity, pcm16=b"\x40\x00" * 160,
            duration_us=10_000, no_vad_activity=fallback_activity,
        ))
        assert adapter._strict_endpoint_deadline >= speech_deadline
        assert not adapter._strict_endpoint_wait_expired()
        cap = adapter._no_vad_deadline_cap
        assert cap is not None
        assert cap == speech_deadline + adapter._max_endpoint_wait_seconds
        assert adapter._strict_endpoint_deadline <= cap
    finally:
        await adapter.close()


async def test_expired_strict_retry_seals_despite_coalesced_periodic_request() -> None:
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    coordinator = _FakeCoordinator([_incomplete()] * 5)
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([]),
        coordinator=coordinator,
        on_commit=commit,
        smart_turn_required=True,
    )
    await adapter.start()
    identity = (41, 42, 43)
    adapter._identity = identity
    adapter._strict_endpoint_deadline = asyncio.get_running_loop().time() - 1
    # VAD-degraded audio merged a periodic request into the in-flight retry.
    adapter._reevaluation_requested = True
    adapter._reevaluation_reason = "periodic_no_vad"

    await adapter._process_evaluation_result(
        _EvaluationResultItem(
            identity=identity,
            coordinator_generation=0,
            activity_seq=0,
            reason="strict_retry",
            result=_incomplete(),
        )
    )
    await adapter.wait_idle()

    assert commits == [identity]
    assert coordinator.evaluate_calls == 0
    await adapter.close()


async def test_early_strict_incomplete_keeps_strict_wait_behind_periodic() -> None:
    coordinator = _FakeCoordinator([_incomplete()] * 5, block_evaluation=True)
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([]),
        coordinator=coordinator,
        on_commit=_noop_commit,
        smart_turn_required=True,
    )
    await adapter.start()
    identity = (61, 62, 63)
    adapter._identity = identity
    adapter._strict_endpoint_deadline = asyncio.get_running_loop().time() + 60
    adapter._reevaluation_requested = True
    adapter._reevaluation_reason = "periodic_no_vad"

    await adapter._process_evaluation_result(
        _EvaluationResultItem(
            identity=identity,
            coordinator_generation=0,
            activity_seq=0,
            reason="strict_retry",
            result=_incomplete(),
        )
    )

    # The periodic tick runs, and the strict wait still owns the next retry.
    assert adapter._evaluation_task is not None
    assert adapter._fallback_task is not None
    assert not adapter._fallback_task.done()
    coordinator.evaluate_release.set()
    await adapter.close()


async def test_strict_wait_coalesces_retry_behind_running_evaluation() -> None:
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([]),
        coordinator=coordinator,
        on_commit=_noop_commit,
        smart_turn_required=True,
        continuation_timeout_seconds=0.001,
    )
    identity = (71, 72, 73)
    adapter._identity = identity
    adapter._strict_endpoint_deadline = asyncio.get_running_loop().time() + 60
    coordinator.state = CoordinatorState.EVALUATING
    in_flight = asyncio.get_running_loop().create_future()
    adapter._evaluation_task = in_flight

    await adapter._strict_incomplete_wait(identity)

    assert adapter._reevaluation_requested is True
    assert adapter._reevaluation_reason == "strict_retry"
    assert adapter._failed is False
    adapter._evaluation_task = None
    in_flight.cancel()
    await adapter.close()


async def test_coalesced_periodic_request_keeps_pending_strict_retry() -> None:
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([]),
        coordinator=_FakeCoordinator(),
        on_commit=_noop_commit,
        smart_turn_required=True,
    )
    identity = (51, 52, 53)
    adapter._identity = identity
    in_flight = asyncio.get_running_loop().create_future()
    adapter._evaluation_task = in_flight

    adapter._request_evaluation(identity, "periodic_no_vad")
    adapter._request_evaluation(identity, "strict_retry")
    adapter._request_evaluation(identity, "periodic_no_vad")

    # Only a strict retry can seal the turn past the deadline, so a later
    # periodic tick must not overwrite it.
    assert adapter._reevaluation_reason == "strict_retry"
    adapter._evaluation_task = None
    in_flight.cancel()
    await adapter.close()


@pytest.mark.parametrize(
    "result",
    [
        _failed_evaluation(EvaluationStatus.UNAVAILABLE),
        _failed_evaluation(EvaluationStatus.ERROR),
        SimpleNamespace(status=EvaluationStatus.OK, decision=None),
    ],
)
async def test_semantic_failure_latches_silero_only_endpointing(result) -> None:
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    coordinator = _FakeCoordinator([result])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(
            [
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
            ]
        ),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.01,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=1, buffer_epoch=2, utterance_id=3, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: commits == [(1, 2, 3)])
    await adapter.reset(generation=1, buffer_epoch=3, utterance_id=4)
    await adapter.push_audio(
        generation=1, buffer_epoch=3, utterance_id=4, pcm16=b"\x02\x00"
    )
    await _eventually(lambda: commits == [(1, 2, 3), (1, 3, 4)])

    assert coordinator.evaluate_calls == 1
    await adapter.close()


async def test_semantic_degraded_fallback_is_cancelled_by_speech_resume() -> None:
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    coordinator = _FakeCoordinator([_failed_evaluation(EvaluationStatus.UNAVAILABLE)])
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(
            [
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
                (SpeechActivityEvent.SPEECH_RESUMED,),
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
            ]
        ),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.2,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=5, buffer_epoch=6, utterance_id=7, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: coordinator.evaluate_calls == 1)
    await adapter.push_audio(
        generation=5, buffer_epoch=6, utterance_id=7, pcm16=b"\x02\x00"
    )
    await asyncio.sleep(0.25)
    assert commits == []

    await adapter.push_audio(
        generation=5, buffer_epoch=6, utterance_id=7, pcm16=b"\x03\x00"
    )
    await _eventually(lambda: commits == [(5, 6, 7)])
    assert coordinator.evaluate_calls == 1
    await adapter.close()


async def test_required_smart_turn_failure_blocks_without_silero_commit() -> None:
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)]),
        coordinator=_FakeCoordinator(
            [_failed_evaluation(EvaluationStatus.UNAVAILABLE)]
        ),
        on_commit=commit,
        continuation_timeout_seconds=0.01,
        smart_turn_required=True,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=31,
        buffer_epoch=32,
        utterance_id=33,
        pcm16=b"\x01\x00",
    )
    failure = await asyncio.wait_for(adapter.wait_failure(), 1)
    await asyncio.sleep(0.03)

    assert commits == []
    assert (failure.kind, failure.stage) == ("unavailable", "smart_turn")
    with pytest.raises(RuntimeError, match="ASR_VOICE_TURN_FAILED"):
        await adapter.push_audio(
            generation=31,
            buffer_epoch=32,
            utterance_id=33,
            pcm16=b"\x02\x00",
        )
    await adapter.close()


async def test_stale_semantic_result_does_not_degrade_future_turns() -> None:
    committed = asyncio.Event()

    async def commit(*_identity: int) -> None:
        committed.set()

    coordinator = _FakeCoordinator(
        [_failed_evaluation(EvaluationStatus.STALE), _complete()]
    )
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(
            [
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
                (SpeechActivityEvent.CANDIDATE_PAUSE,),
            ]
        ),
        coordinator=coordinator,
        on_commit=commit,
        continuation_timeout_seconds=0.01,
    )
    await adapter.start()

    await adapter.push_audio(
        generation=8, buffer_epoch=9, utterance_id=10, pcm16=b"\x01\x00"
    )
    await _eventually(lambda: coordinator.evaluate_calls == 1)
    await adapter.reset(generation=8, buffer_epoch=10, utterance_id=11)
    await adapter.push_audio(
        generation=8, buffer_epoch=10, utterance_id=11, pcm16=b"\x02\x00"
    )
    await asyncio.wait_for(committed.wait(), 1)

    assert coordinator.evaluate_calls == 2
    await adapter.close()


async def test_vad_load_failure_is_terminal_and_rejects_future_input() -> None:
    vad = _UnavailableVad()
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=vad,
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=_noop_commit,
    )
    await adapter.start()
    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x00\x00"
    )

    failure = await asyncio.wait_for(adapter.wait_failure(), 1)

    assert (failure.kind, failure.stage) == ("unavailable", "vad_load")
    with pytest.raises(RuntimeError, match="ASR_VOICE_TURN_FAILED"):
        await adapter.push_audio(
            generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x00\x00"
        )
    with pytest.raises(RuntimeError, match="ASR_VOICE_TURN_FAILED"):
        await adapter.reset(generation=0, buffer_epoch=1, utterance_id=2)
    await adapter.close()
    assert (vad.close_calls, coordinator.close_calls) == (1, 1)


async def test_vad_feed_failure_reports_fixed_terminal_classification() -> None:
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FailingGate(),
        coordinator=_FakeCoordinator(),
        on_commit=_noop_commit,
    )
    await adapter.start()
    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x00\x00"
    )

    failure = await asyncio.wait_for(adapter.wait_failure(), 1)

    assert (failure.kind, failure.stage) == ("runtime_error", "vad_feed")
    await adapter.close()


async def test_unexpected_consumer_failure_is_terminal() -> None:
    coordinator = _FakeCoordinator()

    def fail_push(_pcm16: bytes) -> None:
        raise RuntimeError("unexpected coordinator failure")

    coordinator.push_audio = fail_push
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate(),
        coordinator=coordinator,
        on_commit=_noop_commit,
    )
    await adapter.start()
    await adapter.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x00\x00"
    )

    failure = await asyncio.wait_for(adapter.wait_failure(), 1)

    assert (failure.kind, failure.stage) == ("runtime_error", "consumer")
    await adapter.close()


async def test_commit_callback_failure_is_terminal_and_consumed() -> None:
    async def fail_commit(*_identity: int) -> None:
        raise RuntimeError("commit failed")

    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FakeGate([(SpeechActivityEvent.CANDIDATE_PAUSE,)]),
        coordinator=_FakeCoordinator([_complete()]),
        on_commit=fail_commit,
    )
    await adapter.start()
    await adapter.push_audio(
        generation=1,
        buffer_epoch=2,
        utterance_id=3,
        pcm16=b"\x00\x00",
    )

    failure = await asyncio.wait_for(adapter.wait_failure(), 1)

    assert (failure.kind, failure.stage) == ("runtime_error", "consumer")
    await adapter.close()


async def test_each_session_owns_independent_lazy_runtime_lifecycle() -> None:
    vad_a, vad_b = _FakeVad(), _FakeVad()
    gate_a, gate_b = _FakeGate(), _FakeGate()
    coordinator_a, coordinator_b = _FakeCoordinator(), _FakeCoordinator()
    adapter_a = _VoiceTurnAdapter(
        vad=vad_a,
        gate=gate_a,
        coordinator=coordinator_a,
        on_commit=_noop_commit,
    )
    adapter_b = _VoiceTurnAdapter(
        vad=vad_b,
        gate=gate_b,
        coordinator=coordinator_b,
        on_commit=_noop_commit,
    )
    await adapter_a.start()
    await adapter_b.start()

    await adapter_a.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x01\x00"
    )
    await adapter_b.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x02\x00"
    )
    await _eventually(lambda: len(gate_a.feed_calls) == 1)
    await _eventually(lambda: len(gate_b.feed_calls) == 1)
    assert (vad_a.load_calls, vad_b.load_calls) == (1, 1)

    await adapter_a.close()
    assert (vad_a.close_calls, coordinator_a.close_calls) == (1, 1)
    assert (vad_b.close_calls, coordinator_b.close_calls) == (0, 0)

    await adapter_b.push_audio(
        generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x03\x00"
    )
    await _eventually(lambda: len(gate_b.feed_calls) == 2)
    assert vad_b.load_calls == 1
    await adapter_b.close()
    assert (vad_b.close_calls, coordinator_b.close_calls) == (1, 1)


async def test_wait_idle_resolves_when_consumer_fails_with_queued_audio() -> None:
    adapter = _VoiceTurnAdapter(
        vad=_FakeVad(),
        gate=_FailingGate(),
        coordinator=_FakeCoordinator(),
        on_commit=_noop_commit,
    )
    await adapter.start()
    # Enqueue several frames before the consumer runs so the failure on the
    # first frame leaves items behind that must not deadlock join().
    for frame in (b"\x01\x00", b"\x02\x00", b"\x03\x00"):
        await adapter.push_audio(
            generation=0, buffer_epoch=0, utterance_id=1, pcm16=frame
        )

    await asyncio.wait_for(adapter.wait_idle(), 1)

    assert adapter.failed is True
    await adapter.close()


async def test_tiny_frames_advance_periodic_evaluation_without_vad() -> None:
    commits: list[tuple[int, int, int]] = []

    async def commit(generation: int, buffer_epoch: int, utterance_id: int) -> None:
        commits.append((generation, buffer_epoch, utterance_id))

    adapter = _VoiceTurnAdapter(
        vad=_UnavailableVad(),
        gate=_FakeGate(),
        coordinator=_FakeCoordinator([_complete()]),
        on_commit=commit,
        smart_turn_required=True,
        fallback_evaluation_interval_ms=1,
    )
    await adapter.start()
    # 16-byte frames are 0.5 ms each; a per-frame integer millisecond count
    # would floor to zero and never trigger the periodic evaluation.
    for _ in range(2):
        await adapter.push_audio(
            generation=0, buffer_epoch=0, utterance_id=1, pcm16=b"\x01\x00" * 8
        )
    await asyncio.wait_for(adapter.wait_idle(), 1)

    assert commits == [(0, 0, 1)]
    await adapter.close()


async def test_close_cleans_up_after_consumer_failure() -> None:
    vad = _FakeVad()
    coordinator = _FakeCoordinator()
    adapter = _VoiceTurnAdapter(
        vad=vad,
        gate=_FailingGate(),
        coordinator=coordinator,
        on_commit=_noop_commit,
    )
    await adapter.start()
    await adapter.push_audio(
        generation=0,
        buffer_epoch=0,
        utterance_id=1,
        pcm16=b"\x00\x00",
    )
    await _eventually(
        lambda: adapter._consumer_task is not None and adapter._consumer_task.done()
    )

    await asyncio.wait_for(adapter.close(), 1)
    assert (vad.close_calls, coordinator.close_calls) == (1, 1)
