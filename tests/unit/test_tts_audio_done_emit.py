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

"""Behavioural guards for the per-speech audio_done sentinel.

The frontend finalizes lip-sync the moment the signal arrives, so the sentinel
must trail every audio chunk of its own round, must never carry another round's
speech_id, and must stay silent for an interrupted or under-drained round.
These tests drive the real ``_run_sentence_tts_worker`` skeleton (the family
behind cogtts / doubao / gemini / mimo / minimax / openai) with a fake queue
pair, so they observe the queue as ``tts_response_handler`` would.
"""

import asyncio
import queue
import threading
import time

import pytest

from main_logic import tts_client
from main_logic.tts_client._infra import AudioDoneEmitter, TTS_AUDIO_DONE_SENTINEL

from tests.support.loop_waits import WaitBudget


def _echo_setup():
    """Build a setup() whose synthesize emits one deterministic chunk per sentence."""

    async def setup(queue_proxy):
        async def synthesize(text, _speech_id):
            queue_proxy.put(b"audio-" + text.encode())

        return synthesize, None

    return setup


def _gated_setup(gate, started, gated_text):
    """Like ``_echo_setup`` but ``gated_text`` stalls until the test releases it.

    The stall keeps one sentence in flight while the worker is already handling
    the round's terminal marker, which is the window an early signal would slip
    through.
    """

    async def setup(queue_proxy):
        async def synthesize(text, _speech_id):
            if text == gated_text:
                started.set()
                while not gate.is_set():
                    await asyncio.sleep(0.01)
            queue_proxy.put(b"audio-" + text.encode())

        return synthesize, None

    return setup


def _start_worker(setup, label="Mock TTS", response_queue=None, request_queue=None):
    request_queue = request_queue if request_queue is not None else queue.Queue()
    response_queue = response_queue if response_queue is not None else queue.Queue()
    thread = threading.Thread(
        target=tts_client._run_sentence_tts_worker,
        args=(request_queue, response_queue, setup),
        kwargs={"label": label},
        daemon=True,
    )
    thread.start()
    assert _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
    return request_queue, response_queue, thread


def _wait_for_item(q, predicate, timeout=5.0):
    budget = WaitBudget(timeout)
    while not budget.spent():
        try:
            item = q.get(timeout=0.1)
        except queue.Empty:
            continue
        if predicate(item):
            return item
    raise AssertionError("等待的队列消息未出现")


def _shutdown(request_queue, thread, timeout=10):
    request_queue.put((tts_client.TTS_SHUTDOWN_SENTINEL, None))
    thread.join(timeout=timeout)
    assert not thread.is_alive()


def _drain(q):
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            return items


def _audio_done_items(items):
    return [
        item
        for item in items
        if isinstance(item, tuple) and item and item[0] == TTS_AUDIO_DONE_SENTINEL
    ]


class _StuckSlotQueue(queue.Queue):
    """Queue that kills the drain loop right before it frees a sentence slot.

    Audio still lands, but the slot never clears and delivery remains unfinished.
    """

    def put(self, item, *args, **kwargs):
        if isinstance(item, tuple) and item and item[0] == "__tts_sentence_done__":
            raise RuntimeError("sentence boundary put exploded")
        return super().put(item, *args, **kwargs)


def test_audio_done_trails_every_audio_chunk_of_the_round():
    gate = threading.Event()
    started = threading.Event()
    request_queue, response_queue, thread = _start_worker(
        _gated_setup(gate, started, "Second.")
    )

    request_queue.put(("speech-1", "First.Second."))
    request_queue.put((None, None))
    # Stall synthesis of the second sentence to expose the window where text has ended but audio is not fully submitted:
    # an early-signal implementation inserts the sentinel before the trailing audio in this window.
    assert started.wait(5)
    time.sleep(0.3)
    gate.set()
    _shutdown(request_queue, thread)

    assert _drain(response_queue) == [
        b"audio-First.",
        ("__tts_sentence_done__", "speech-1", "First."),
        b"audio-Second.",
        ("__tts_sentence_done__", "speech-1", "Second."),
        (TTS_AUDIO_DONE_SENTINEL, "speech-1"),
    ]


def test_repeated_terminal_marker_does_not_repeat_the_signal():
    request_queue, response_queue, thread = _start_worker(_echo_setup())

    request_queue.put(("speech-1", "Only one."))
    request_queue.put((None, None))
    request_queue.put((None, None))
    _shutdown(request_queue, thread)

    assert _audio_done_items(_drain(response_queue)) == [
        (TTS_AUDIO_DONE_SENTINEL, "speech-1")
    ]


def test_each_round_reports_its_own_speech_id_after_its_own_audio():
    request_queue, response_queue, thread = _start_worker(_echo_setup())

    request_queue.put(("speech-1", "One."))
    request_queue.put((None, None))
    request_queue.put(("speech-2", "Two."))
    request_queue.put((None, None))
    _shutdown(request_queue, thread)

    assert _drain(response_queue) == [
        b"audio-One.",
        ("__tts_sentence_done__", "speech-1", "One."),
        (TTS_AUDIO_DONE_SENTINEL, "speech-1"),
        b"audio-Two.",
        ("__tts_sentence_done__", "speech-2", "Two."),
        (TTS_AUDIO_DONE_SENTINEL, "speech-2"),
    ]


def test_interrupted_round_never_reports_its_audio_stream_closed():
    request_queue, response_queue, thread = _start_worker(_echo_setup())

    request_queue.put(("speech-1", "First."))
    _wait_for_item(response_queue, lambda item: item == b"audio-First.")
    request_queue.put(("__interrupt__", None))
    request_queue.put((None, None))
    _shutdown(request_queue, thread)

    assert _audio_done_items(_drain(response_queue)) == []


def test_round_after_an_interrupt_still_reports_closure_with_the_new_speech_id():
    request_queue, response_queue, thread = _start_worker(_echo_setup())

    request_queue.put(("speech-1", "First."))
    _wait_for_item(response_queue, lambda item: item == b"audio-First.")
    request_queue.put(("__interrupt__", None))
    request_queue.put(("speech-2", "Second."))
    request_queue.put((None, None))
    _shutdown(request_queue, thread)

    assert _audio_done_items(_drain(response_queue)) == [
        (TTS_AUDIO_DONE_SENTINEL, "speech-2")
    ]


@pytest.mark.parametrize("queued", [False, True])
def test_late_audio_before_the_next_noninterrupting_speech(queued):
    gate, started, read_again = threading.Event(), threading.Event(), threading.Event()

    class Requests(queue.Queue):
        def get(self):
            if getattr(self, "ended", False):
                read_again.set()
            item = super().get()
            self.ended = item == (None, None)
            return item

    requests, responses, thread = _start_worker(
        _gated_setup(gate, started, "Slow."), request_queue=Requests(),
    )
    try:
        requests.put(("one", "Slow."))
        requests.put((None, None))
        assert started.wait(5)
        # Only release the first synthesis once the worker is reading again.
        assert read_again.wait(5)
        assert responses.empty()
        if queued:
            requests.put(("two", "Next."))
            requests.put((None, None))
        gate.set()
        expected = [b"audio-Slow.", ("__tts_sentence_done__", "one", "Slow."),
                    (TTS_AUDIO_DONE_SENTINEL, "one")]
        if queued:
            expected.extend([b"audio-Next.", ("__tts_sentence_done__", "two", "Next."),
                             (TTS_AUDIO_DONE_SENTINEL, "two")])
        assert [responses.get(timeout=5) for _ in expected] == expected
    finally:
        gate.set()
        _shutdown(requests, thread)


async def test_direct_queue_waits_for_sentence_boundaries_without_polling(monkeypatch):
    """A serial writer must let the drain publish each boundary before its next chunk."""
    requests, responses = queue.Queue(), queue.Queue()
    requests.put(("one", "First.Second.Third."))
    requests.put((None, None))
    requests.put((tts_client.TTS_SHUTDOWN_SENTINEL, None))
    sleeps = []
    sleep = asyncio.sleep

    async def record_sleep(delay, *args, **kwargs):
        sleeps.append(delay)
        return await sleep(delay, *args, **kwargs)

    async def synthesize(text, _sid):
        responses.put(text.encode())

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    async with asyncio.timeout(5):
        await tts_client._non_bistream_tts_main_loop(requests, responses, synthesize, label="Test")

    assert _drain(responses) == [
        b"First.", ("__tts_sentence_done__", "one", "First."),
        b"Second.", ("__tts_sentence_done__", "one", "Second."),
        b"Third.", ("__tts_sentence_done__", "one", "Third."),
        (TTS_AUDIO_DONE_SENTINEL, "one"),
    ]
    assert not [delay for delay in sleeps if delay > 0]


def test_stalled_synthesis_after_terminal_marker_cannot_block_the_next_turn():
    gate = threading.Event()
    started = threading.Event()
    request_queue, response_queue, thread = _start_worker(
        _gated_setup(gate, started, "Stuck.")
    )
    try:
        request_queue.put(("speech-1", "Stuck."))
        request_queue.put((None, None))
        assert started.wait(5)
        request_queue.put(("__interrupt__", None))
        request_queue.put(("speech-2", "Next."))
        request_queue.put((None, None))
        _shutdown(request_queue, thread, timeout=6)
        delivered = _drain(response_queue)
        assert b"audio-Next." in delivered
        assert b"audio-Stuck." not in delivered
        assert _audio_done_items(delivered) == [(TTS_AUDIO_DONE_SENTINEL, "speech-2")]
    finally:
        gate.set()
        thread.join(timeout=5)


def test_shutdown_bounds_stalled_synthesis_without_premature_audio_done():
    gate, started = threading.Event(), threading.Event()
    requests, responses, thread = _start_worker(_gated_setup(gate, started, "Stuck."))
    try:
        requests.put(("one", "Stuck."))
        requests.put((None, None))
        assert started.wait(5)
        _shutdown(requests, thread, timeout=6)
        assert responses.empty()
    finally:
        gate.set()
        thread.join(timeout=5)


def test_undrained_round_stays_silent_instead_of_closing_early():
    request_queue, response_queue, thread = _start_worker(
        _echo_setup(), response_queue=_StuckSlotQueue()
    )

    request_queue.put(("speech-1", "Stuck."))
    request_queue.put((None, None))
    _shutdown(request_queue, thread, timeout=20)

    delivered = _drain(response_queue)
    assert b"audio-Stuck." in delivered
    assert _audio_done_items(delivered) == []


def test_emitter_enqueues_one_signal_per_speech_id():
    q = queue.Queue()
    emitter = AudioDoneEmitter(q)

    emitter.emit("speech-1")
    emitter.emit("speech-1")

    assert _drain(q) == [(TTS_AUDIO_DONE_SENTINEL, "speech-1")]


def test_emitter_rearms_after_reset():
    q = queue.Queue()
    emitter = AudioDoneEmitter(q)

    emitter.emit("speech-1")
    emitter.reset()
    emitter.emit("speech-1")

    assert _drain(q) == [
        (TTS_AUDIO_DONE_SENTINEL, "speech-1"),
        (TTS_AUDIO_DONE_SENTINEL, "speech-1"),
    ]


def test_emitter_stays_silent_during_interrupt_teardown():
    q = queue.Queue()
    emitter = AudioDoneEmitter(q)

    emitter.begin_interrupt()
    emitter.emit("speech-1")
    assert _drain(q) == []

    emitter.end_interrupt()
    emitter.emit("speech-1")
    assert _drain(q) == [(TTS_AUDIO_DONE_SENTINEL, "speech-1")]


def test_emitter_rejects_ownerless_and_interrupt_speech_ids():
    q = queue.Queue()
    emitter = AudioDoneEmitter(q)

    for sid in (None, "", "__interrupt__"):
        emitter.emit(sid)

    assert _drain(q) == []
    # A guarded sid must not occupy a deduplication slot; the real sid must still be emitted.
    emitter.emit("speech-1")
    assert _drain(q) == [(TTS_AUDIO_DONE_SENTINEL, "speech-1")]


def test_emitter_swallows_queue_failures():
    class _DeadQueue:
        def put(self, item):
            raise RuntimeError("queue is gone")

    # Missing delivery is an acceptable fallback; delivery failure must not break worker cleanup.
    AudioDoneEmitter(_DeadQueue()).emit("speech-1")
