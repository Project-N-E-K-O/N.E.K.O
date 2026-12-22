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

"""Symmetry, boundary, and static AST guards for TTS worker interrupt acks.

Every direct consumer of ``request_queue`` / ``"__interrupt__"`` under
``main_logic/tts_client/`` must emit ``("__interrupt_ack__", gen)`` whenever
``gen`` is a positive integer generation, stay silent for legacy ``None`` and
invalid payloads (booleans, non-positive integers, non-integers), and survive
response-queue delivery failures without breaking its main loop.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import builtins
import io
import json
import queue
import sys
import threading
import time
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from websockets.protocol import State

from main_logic.core.tts_records import TtsRuntimeRecord
from main_logic.tts_client import _preconnect
from main_logic.tts_client._infra import (
    TTS_AUDIO_DONE_SENTINEL,
    TTS_INTERRUPT_ACK_SENTINEL,
    TTS_PRECONNECT_SENTINEL,
    TTS_SHUTDOWN_SENTINEL,
    _AudioQueueProxy,
    _non_bistream_tts_main_loop,
    _run_sentence_tts_worker,
    emit_interrupt_ack,
)
from main_logic.tts_client.workers import (
    _step_protocol,
    cosyvoice as cosyvoice_mod,
    deepseek as deepseek_mod,
    dummy as dummy_mod,
    elevenlabs as elevenlabs_mod,
    free as free_mod,
    gptsovits as gptsovits_mod,
    grok as grok_mod,
    local_cosyvoice as local_cosyvoice_mod,
    openai as openai_mod,
    openai_realtime as openai_realtime_mod,
    qwen as qwen_mod,
    step as step_mod,
    vllm_omni as vllm_omni_mod,
)

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TTS_CLIENT_ROOT = _REPO_ROOT / "main_logic" / "tts_client"
_HANG_TIMEOUT = 5.0


# ── Queue helpers ────────────────────────────────────────────────────────────


def _wait_for_item(q: queue.Queue, predicate, timeout: float = _HANG_TIMEOUT):
    """Consume queue items until ``predicate(item)`` is true, returning ``(match, seen)``."""
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        remaining = max(0.01, deadline - time.monotonic())
        try:
            item = q.get(timeout=min(remaining, 0.1))
        except queue.Empty:
            continue
        seen.append(item)
        if predicate(item):
            return item, seen
    raise AssertionError(f"Timed out waiting for queue item; seen={seen!r}")


def _drain_nowait(q: queue.Queue) -> list:
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            return items


def _ack_items(items: list) -> list:
    return [
        item
        for item in items
        if isinstance(item, tuple)
        and len(item) == 2
        and item[0] == TTS_INTERRUPT_ACK_SENTINEL
    ]


class _FlakyAckQueue(queue.Queue):
    """Queue that fails once when the target interrupt ack generation is enqueued."""

    def __init__(self, *, fail_ack_gen: int):
        super().__init__()
        self._fail_ack_gen = fail_ack_gen
        self.failed_attempts = 0

    def put(self, item, block=True, timeout=None):
        if (
            isinstance(item, tuple)
            and len(item) == 2
            and item[0] == TTS_INTERRUPT_ACK_SENTINEL
            and item[1] == self._fail_ack_gen
            and self.failed_attempts == 0
        ):
            self.failed_attempts += 1
            raise queue.Full("simulated full queue on interrupt ack")
        super().put(item, block=block, timeout=timeout)


class _InterceptingAudioQueueProxy(_AudioQueueProxy):
    """Audio queue proxy that drops and records any interrupt ack routed through it."""

    def __init__(self, real_queue):
        super().__init__(real_queue)
        self.intercepted_acks: list = []

    def put(self, item):
        if (
            isinstance(item, tuple)
            and len(item) == 2
            and item[0] == TTS_INTERRUPT_ACK_SENTINEL
        ):
            self.intercepted_acks.append(item)
            return
        super().put(item)


# ── Minimal fake sockets & SDKs for driving real worker loops ────────────────


class _MinimalWebSocket:
    """Async-iterable WebSocket stand-in that replies to scripted handshake frames."""

    def __init__(self, *, greeting=(), on_send=None):
        self._events: queue.SimpleQueue = queue.SimpleQueue()
        for ev in greeting:
            self._events.put(ev if isinstance(ev, (str, bytes)) else json.dumps(ev))
        self._on_send = on_send
        self.closed = threading.Event()
        self.sent: list = []

    @property
    def state(self):
        return State.CLOSED if self.closed.is_set() else State.OPEN

    def __aiter__(self):
        return self

    async def __anext__(self):
        while self._events.empty():
            if self.closed.is_set():
                raise StopAsyncIteration
            await asyncio.sleep(0.005)
        return self._events.get()

    async def recv(self):
        while self._events.empty():
            if self.closed.is_set():
                raise RuntimeError("socket closed")
            await asyncio.sleep(0.005)
        return self._events.get()

    async def send(self, payload):
        self.sent.append(payload)
        if self._on_send is not None:
            for reply in self._on_send(payload):
                self._events.put(reply if isinstance(reply, (str, bytes)) else json.dumps(reply))

    async def close(self):
        self.closed.set()


class _SlowCloseWebSocket(_MinimalWebSocket):
    """WebSocket stand-in whose ``close()`` blocks until ``allow_close`` is set."""

    def __init__(
        self,
        *,
        greeting=(),
        on_send=None,
        close_entered: threading.Event,
        allow_close: threading.Event,
    ):
        super().__init__(greeting=greeting, on_send=on_send)
        self.close_entered = close_entered
        self.allow_close = allow_close
        self.close_calls = 0

    def push_event(self, event) -> None:
        self._events.put(event if isinstance(event, (str, bytes)) else json.dumps(event))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        await self.close()

    async def close(self):
        self.close_calls += 1
        self.close_entered.set()
        deadline = time.monotonic() + _HANG_TIMEOUT
        while not self.allow_close.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        self.closed.set()


class _FakeCosyVoiceAudioFormat:
    OGG_OPUS_48KHZ_MONO_64KBPS = "ogg-opus-48k"


class _FakeCosyVoiceResultCallback:
    """Stand-in base for dashscope.audio.tts_v2.ResultCallback."""


class _FakeCosyVoiceSynthesizer:
    """Fake DashScope SpeechSynthesizer with optional blocking ``close()`` gate."""

    instances: list[_FakeCosyVoiceSynthesizer] = []
    close_entered: threading.Event | None = None
    allow_close: threading.Event | None = None

    def __init__(self, **kwargs):
        self.callback = kwargs["callback"]
        self.close_calls = 0
        self.spoken: list[str] = []
        _FakeCosyVoiceSynthesizer.instances.append(self)
        self.callback.on_open()

    def streaming_call(self, text: str):
        self.spoken.append(text)
        # Deliver enough bytes to clear the 1024-byte bootstrap aggregation threshold.
        self.callback.on_data(b"\x01" * 2048)

    def close(self):
        self.close_calls += 1
        if _FakeCosyVoiceSynthesizer.close_entered is not None:
            _FakeCosyVoiceSynthesizer.close_entered.set()
        if _FakeCosyVoiceSynthesizer.allow_close is not None:
            _FakeCosyVoiceSynthesizer.allow_close.wait(timeout=_HANG_TIMEOUT)


def _install_fake_dashscope(
    monkeypatch,
    *,
    close_entered: threading.Event | None = None,
    allow_close: threading.Event | None = None,
) -> None:
    root = types.ModuleType("dashscope")
    root.api_key = None
    audio = types.ModuleType("dashscope.audio")
    tts_v2 = types.ModuleType("dashscope.audio.tts_v2")
    tts_v2.ResultCallback = _FakeCosyVoiceResultCallback
    tts_v2.SpeechSynthesizer = _FakeCosyVoiceSynthesizer
    tts_v2.AudioFormat = _FakeCosyVoiceAudioFormat
    audio.tts_v2 = tts_v2
    root.audio = audio
    monkeypatch.setitem(sys.modules, "dashscope", root)
    monkeypatch.setitem(sys.modules, "dashscope.audio", audio)
    monkeypatch.setitem(sys.modules, "dashscope.audio.tts_v2", tts_v2)
    _FakeCosyVoiceSynthesizer.instances = []
    _FakeCosyVoiceSynthesizer.close_entered = close_entered
    _FakeCosyVoiceSynthesizer.allow_close = allow_close


# ── Worker launch table covering all 12 direct-consumer production files ─────


def _start_infra_sentence_worker(monkeypatch, request_queue, response_queue):
    async def setup(queue_proxy):
        async def synthesize(text, _speech_id):
            queue_proxy.put(b"pcm-" + text.encode("utf-8"))

        return synthesize, None

    thread = threading.Thread(
        target=_run_sentence_tts_worker,
        args=(request_queue, response_queue, setup),
        kwargs={"label": "Mock Sentence TTS"},
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_step_protocol_worker(monkeypatch, request_queue, response_queue, *, provider_mode: str):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket(
            greeting=[
                {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
                {"type": "tts.response.created"},
            ]
        )

    monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)
    monkeypatch.setattr(_step_protocol, "_record_tts_telemetry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        _step_protocol,
        "get_config_manager",
        lambda: SimpleNamespace(
            get_core_config=lambda: {"FREE_TTS_URL": "wss://free.test/tts"},
            get_character_data=lambda: ({}, {}, "zh-CN", None),
        ),
    )
    target = (
        free_mod.free_realtime_tts_worker
        if provider_mode == "free"
        else step_mod.step_realtime_tts_worker
    )
    thread = threading.Thread(
        target=target,
        args=(request_queue, response_queue, "step-key", "qingchunshaonv"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_cosyvoice_worker(monkeypatch, request_queue, response_queue):
    _install_fake_dashscope(monkeypatch)
    monkeypatch.setattr(cosyvoice_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=cosyvoice_mod.cosyvoice_vc_tts_worker,
        args=(request_queue, response_queue, "sk-cosyvoice", "voice-test"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_deepseek_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket()

    monkeypatch.setattr(deepseek_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(deepseek_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=deepseek_mod.deepseek_tts_worker,
        args=(request_queue, response_queue, "ds-key", "stella"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_dummy_worker(monkeypatch, request_queue, response_queue):
    monkeypatch.setattr(dummy_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=dummy_mod.dummy_tts_worker,
        args=(request_queue, response_queue, "", ""),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_elevenlabs_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket()

    monkeypatch.setattr(elevenlabs_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(elevenlabs_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=elevenlabs_mod.elevenlabs_tts_worker,
        args=(request_queue, response_queue, "xi-key", "21m00Tcm4TlvDq8ikWAM"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_gptsovits_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket(greeting=[{"type": "ready"}])

    monkeypatch.setattr(
        gptsovits_mod,
        "resolve_worker_gsv_api_url",
        lambda _cm: "http://127.0.0.1:9881",
    )
    monkeypatch.setattr(gptsovits_mod, "get_config_manager", object)
    monkeypatch.setattr(gptsovits_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(gptsovits_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=gptsovits_mod.gptsovits_tts_worker,
        args=(request_queue, response_queue, "", "gsv:test_voice"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_grok_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket()

    monkeypatch.setattr(grok_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(grok_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=grok_mod.grok_streaming_tts_worker,
        args=(request_queue, response_queue, "xai-key", "eve"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_local_cosyvoice_main_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket()

    monkeypatch.setattr(
        local_cosyvoice_mod,
        "get_config_manager",
        lambda: SimpleNamespace(
            get_model_api_config=lambda _name: {"base_url": "ws://127.0.0.1:8091"}
        ),
    )
    monkeypatch.setattr(local_cosyvoice_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(local_cosyvoice_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=local_cosyvoice_mod.local_cosyvoice_worker,
        args=(request_queue, response_queue, "", "中文女"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_local_cosyvoice_degraded_worker(monkeypatch, request_queue, response_queue):
    monkeypatch.setattr(
        local_cosyvoice_mod,
        "get_config_manager",
        lambda: SimpleNamespace(get_model_api_config=lambda _name: {"base_url": ""}),
    )
    thread = threading.Thread(
        target=local_cosyvoice_mod.local_cosyvoice_worker,
        args=(request_queue, response_queue, "", "中文女"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_openai_degraded_worker(monkeypatch, request_queue, response_queue):
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "openai" or name.startswith("openai."):
            raise ImportError("simulated missing openai package")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    thread = threading.Thread(
        target=openai_mod.openai_tts_worker,
        args=(request_queue, response_queue, "sk-openai", "alloy"),
        daemon=True,
    )
    thread.start()
    return thread, False


def _start_qwen_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        def _reply(payload):
            data = json.loads(payload)
            if data.get("type") == "session.update":
                return [{"type": "session.updated"}]
            return []

        return _MinimalWebSocket(on_send=_reply)

    monkeypatch.setattr(qwen_mod, "_resolve_qwen_realtime_tts_url", lambda: "wss://dashscope.test/realtime")
    monkeypatch.setattr(qwen_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(qwen_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=qwen_mod.qwen_realtime_tts_worker,
        args=(request_queue, response_queue, "sk-qwen", "Momo"),
        daemon=True,
    )
    thread.start()
    return thread, True


def _start_vllm_omni_worker(monkeypatch, request_queue, response_queue):
    async def fake_connect(*_args, **_kwargs):
        return _MinimalWebSocket()

    monkeypatch.setattr(vllm_omni_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(vllm_omni_mod, "_record_tts_telemetry", lambda *_a, **_k: None)
    thread = threading.Thread(
        target=vllm_omni_mod.vllm_omni_tts_worker,
        args=(request_queue, response_queue, "", "default"),
        kwargs={"base_url": "ws://127.0.0.1:8091"},
        daemon=True,
    )
    thread.start()
    return thread, True


_ALL_WORKER_STARTERS = [
    pytest.param(_start_infra_sentence_worker, id="infra_sentence_worker"),
    pytest.param(
        lambda mp, rq, rsp: _start_step_protocol_worker(mp, rq, rsp, provider_mode="step"),
        id="step_protocol_step",
    ),
    pytest.param(
        lambda mp, rq, rsp: _start_step_protocol_worker(mp, rq, rsp, provider_mode="free"),
        id="step_protocol_free",
    ),
    pytest.param(_start_cosyvoice_worker, id="cosyvoice"),
    pytest.param(_start_deepseek_worker, id="deepseek"),
    pytest.param(_start_dummy_worker, id="dummy"),
    pytest.param(_start_elevenlabs_worker, id="elevenlabs"),
    pytest.param(_start_gptsovits_worker, id="gptsovits"),
    pytest.param(_start_grok_worker, id="grok"),
    pytest.param(_start_local_cosyvoice_main_worker, id="local_cosyvoice_main"),
    pytest.param(_start_local_cosyvoice_degraded_worker, id="local_cosyvoice_degraded"),
    pytest.param(_start_openai_degraded_worker, id="openai_degraded"),
    pytest.param(_start_qwen_worker, id="qwen"),
    pytest.param(_start_vllm_omni_worker, id="vllm_omni"),
]


# ── 1. Helper contract tests ─────────────────────────────────────────────────


@pytest.mark.parametrize("invalid_gen", [None, False, True, 0, -1, -99, "1", 1.5, object()])
def test_emit_interrupt_ack_ignores_legacy_none_and_invalid_generations(invalid_gen):
    q: queue.Queue = queue.Queue()
    assert emit_interrupt_ack(q, invalid_gen) is False
    assert _drain_nowait(q) == []


def test_emit_interrupt_ack_emits_positive_int_and_swallows_queue_errors():
    q: queue.Queue = queue.Queue()
    assert emit_interrupt_ack(q, 1) is True
    assert emit_interrupt_ack(q, 42) is True
    assert _drain_nowait(q) == [
        (TTS_INTERRUPT_ACK_SENTINEL, 1),
        (TTS_INTERRUPT_ACK_SENTINEL, 42),
    ]

    broken = _FlakyAckQueue(fail_ack_gen=5)
    assert emit_interrupt_ack(broken, 5) is False
    assert broken.failed_attempts == 1
    assert _drain_nowait(broken) == []


def test_interrupt_ack_wire_contract_resolves_tts_runtime_record_waiter():
    """Verify worker-emitted ack tuples satisfy 1C1-PR3a TtsRuntimeRecord waiters."""
    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=dummy_mod.dummy_tts_worker,
        args=(request_queue, response_queue, "", ""),
        daemon=True,
    )
    record = TtsRuntimeRecord(
        thread=thread,
        request_queue=request_queue,
        response_queue=response_queue,
    )
    thread.start()
    try:
        _wait_for_item(record.response_queue, lambda item: item == ("__ready__", True))
        gen = record.next_interrupt_generation()
        waiter = record.register_interrupt_ack_waiter(gen)
        assert not waiter.is_set()

        record.request_queue.put(("__interrupt__", gen))
        ack_item, _ = _wait_for_item(
            record.response_queue,
            lambda item: isinstance(item, tuple)
            and len(item) == 2
            and item[0] == TTS_INTERRUPT_ACK_SENTINEL,
        )
        assert record.resolve_interrupt_ack(ack_item[1]) is True
        assert waiter.is_set()
        assert record.acked_interrupt_generation == gen
    finally:
        record.request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()


# ── 2. Parameterized full-worker symmetry tests ──────────────────────────────


@pytest.mark.parametrize("starter", _ALL_WORKER_STARTERS)
def test_all_workers_emit_interrupt_ack_symmetrically_and_keep_legacy_none_silent(
    monkeypatch,
    starter,
):
    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread, expected_ready = starter(monkeypatch, request_queue, response_queue)
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", expected_ready))

        # Legacy None + invalid payloads must stay completely silent, followed by valid positive ints.
        for payload in (None, False, True, 0, -5, "7", 1, 2):
            request_queue.put(("__interrupt__", payload))

        ack_1, seen_1 = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 1),
        )
        ack_2, seen_2 = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 2),
        )
        assert ack_1 == (TTS_INTERRUPT_ACK_SENTINEL, 1)
        assert ack_2 == (TTS_INTERRUPT_ACK_SENTINEL, 2)
    finally:
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    all_acks = _ack_items(seen_1 + seen_2 + _drain_nowait(response_queue))
    assert all_acks == [
        (TTS_INTERRUPT_ACK_SENTINEL, 1),
        (TTS_INTERRUPT_ACK_SENTINEL, 2),
    ]


@pytest.mark.parametrize("starter", _ALL_WORKER_STARTERS)
def test_all_workers_survive_interrupt_ack_queue_failure_without_breaking_loop(
    monkeypatch,
    starter,
):
    request_queue: queue.Queue = queue.Queue()
    response_queue = _FlakyAckQueue(fail_ack_gen=1)
    thread, expected_ready = starter(monkeypatch, request_queue, response_queue)
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", expected_ready))

        # First interrupt hits simulated queue.Full; worker loop must keep running and ack gen=2.
        request_queue.put(("__interrupt__", 1))
        request_queue.put(("__interrupt__", 2))

        ack_2, _ = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 2),
        )
        assert ack_2 == (TTS_INTERRUPT_ACK_SENTINEL, 2)
        assert response_queue.failed_attempts == 1
    finally:
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()


# ── 3. Critical invariant tests (proxy bypass & CosyVoice close ordering) ────


def test_infra_interrupt_ack_bypasses_audio_queue_proxy_and_drops_inflight_audio():
    real_queue: queue.Queue = queue.Queue()
    proxy = _InterceptingAudioQueueProxy(real_queue)
    request_queue: queue.Queue = queue.Queue()
    synth_started = threading.Event()
    synth_gate = threading.Event()

    async def synthesize(text: str, _speech_id: str):
        synth_started.set()
        while not synth_gate.is_set():
            await asyncio.sleep(0.01)
        proxy.put(("__audio__", _speech_id, b"stale-" + text.encode("utf-8")))

    def runner():
        asyncio.run(
            _non_bistream_tts_main_loop(
                request_queue,
                proxy,
                synthesize,
                label="ProxyBypassTest",
            )
        )

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    try:
        # Feed a full sentence so synthesis task starts and blocks on synth_gate.
        request_queue.put(("speech-old", "Hello world."))
        assert synth_started.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 7))
        ack, seen = _wait_for_item(
            real_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 7),
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 7)
        assert proxy.intercepted_acks == []

        # Release gate after ack; cancelled task must never emit stale audio or audio_done.
        synth_gate.set()
        request_queue.put(("__interrupt__", None))
    finally:
        synth_gate.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    trailing = seen + _drain_nowait(real_queue)
    assert _ack_items(trailing) == [(TTS_INTERRUPT_ACK_SENTINEL, 7)]
    assert not any(
        isinstance(item, tuple)
        and item
        and item[0] in ("__audio__", TTS_AUDIO_DONE_SENTINEL)
        for item in trailing
    )


def test_cosyvoice_emits_ack_after_mute_and_before_blocking_close_without_duplicates(
    monkeypatch,
):
    close_entered = threading.Event()
    allow_close = threading.Event()
    _install_fake_dashscope(
        monkeypatch,
        close_entered=close_entered,
        allow_close=allow_close,
    )
    monkeypatch.setattr(cosyvoice_mod, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=cosyvoice_mod.cosyvoice_vc_tts_worker,
        args=(request_queue, response_queue, "sk-cosyvoice", "voice-test"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))

        # Trigger real synthesizer creation (exceeds TTS_LANG_DETECT_MIN_CHARS).
        request_queue.put(("speech-1", "这是一段足够长的文本用于立即创建语音合成器。" * 2))
        _wait_for_item(
            response_queue,
            lambda item: isinstance(item, tuple) and len(item) == 3 and item[0] == "__audio__",
        )
        assert len(_FakeCosyVoiceSynthesizer.instances) == 1
        synth = _FakeCosyVoiceSynthesizer.instances[0]

        # Interrupt while synthesizer.close() will block until allow_close is set.
        request_queue.put(("__interrupt__", 9))

        # Core must observe the ack BEFORE close() unblocks.
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 9),
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 9)
        assert close_entered.wait(timeout=_HANG_TIMEOUT)
        assert not allow_close.is_set()

        # Late SDK callbacks firing while close() is still blocked must be muted/dropped,
        # even if a racing on_open() attempts to unmute the shared Callback.
        synth.callback.on_data(b"\x02" * 4096)
        synth.callback.on_complete()
        synth.callback.on_open()
        synth.callback.on_data(b"\x03" * 4096)
        synth.callback.on_complete()

        # Unblock close() and shut down cleanly; verify no duplicate ack and no post-ack audio.
        allow_close.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert synth.close_calls == 1
    post_ack_items = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack_items) == [(TTS_INTERRUPT_ACK_SENTINEL, 9)]
    assert not any(
        isinstance(item, tuple)
        and item
        and item[0] in ("__audio__", TTS_AUDIO_DONE_SENTINEL)
        for item in post_ack_items
    )


# ── 3b. Active-streaming slow-close nonblocking interrupt-ack symmetry ───────


def _assert_no_post_ack_audio_or_done(items: list) -> None:
    """Assert no audio chunk, raw bytes, or audio_done sentinel appears in ``items``."""
    for item in items:
        assert not isinstance(item, bytes), f"unexpected raw audio bytes after ack: {item!r}"
        if isinstance(item, tuple) and item:
            assert item[0] not in ("__audio__", TTS_AUDIO_DONE_SENTINEL), (
                f"unexpected post-ack audio/done item: {item!r}"
            )


def _make_pcm_wav_bytes(*, sample_rate: int = 24000, num_samples: int = 2400) -> bytes:
    """Build a valid mono 16-bit PCM WAV payload that Step/Free receivers accept.

    Uses >=2400 samples (100 ms at 24 kHz) so ``soxr.ResampleStream`` emits
    non-empty output on the very first chunk instead of buffering inside its
    filter startup delay.
    """
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x01\x02" * num_samples)
    return buf.getvalue()


def test_elevenlabs_active_interrupt_acks_before_blocking_close_without_stale_audio(
    monkeypatch,
):
    close_entered = threading.Event()
    allow_close = threading.Event()
    text_sent = threading.Event()

    def on_send(payload):
        if "Hello from elevenlabs" in payload:
            text_sent.set()
        return ()

    active_ws = _SlowCloseWebSocket(
        on_send=on_send,
        close_entered=close_entered,
        allow_close=allow_close,
    )

    async def fake_connect(*_args, **_kwargs):
        return active_ws

    monkeypatch.setenv("NEKO_TTS_JITTER_INITIAL_MS", "0")
    monkeypatch.setenv("NEKO_TTS_JITTER_STEADY_MS", "0")
    monkeypatch.setattr(elevenlabs_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(elevenlabs_mod, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=elevenlabs_mod.elevenlabs_tts_worker,
        args=(request_queue, response_queue, "el-key", "voice-el"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Hello from elevenlabs active stream."))
        assert text_sent.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 11))
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 11),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 11)
        assert close_entered.wait(timeout=1.0)
        assert not allow_close.is_set()
        assert not active_ws.closed.is_set()

        # Late frames arriving while close() is still blocked must not leak post-ack audio/done.
        active_ws.push_event({
            "audio": base64.b64encode(b"\x01\x02" * 2400).decode("ascii"),
            "isFinal": True,
        })
        time.sleep(0.05)
        allow_close.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert active_ws.closed.is_set()
    assert active_ws.close_calls == 1
    post_ack = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 11)]
    _assert_no_post_ack_audio_or_done(post_ack)


@pytest.mark.parametrize("provider_key", ["step", "free"])
def test_step_protocol_active_interrupt_acks_before_blocking_close(
    monkeypatch,
    provider_key: str,
):
    close_entered = threading.Event()
    allow_close = threading.Event()
    text_sent = threading.Event()
    text_done_sent = threading.Event()
    connect_kwargs: list[dict] = []

    warmup_ws = _MinimalWebSocket(
        greeting=[
            {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
            {"type": "tts.response.created"},
        ]
    )

    def on_send(payload):
        data = json.loads(payload)
        msg_type = data.get("type")
        if msg_type == "tts.create":
            return [{"type": "tts.response.created"}]
        if msg_type == "tts.text.delta":
            text_sent.set()
        elif msg_type == "tts.text.done":
            text_done_sent.set()
        return ()

    active_ws = _SlowCloseWebSocket(
        greeting=[{"type": "tts.connection.done", "data": {"session_id": "active-sid"}}],
        on_send=on_send,
        close_entered=close_entered,
        allow_close=allow_close,
    )
    sockets = iter([warmup_ws, active_ws])

    async def fake_connect(*_args, **kwargs):
        connect_kwargs.append(dict(kwargs))
        return next(sockets)

    monkeypatch.setenv("NEKO_TTS_JITTER_INITIAL_MS", "0")
    monkeypatch.setenv("NEKO_TTS_JITTER_STEADY_MS", "0")
    monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)
    monkeypatch.setattr(_step_protocol, "_record_tts_telemetry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        _step_protocol,
        "get_config_manager",
        lambda: SimpleNamespace(
            get_core_config=lambda: {"FREE_TTS_URL": "wss://free.test/tts"},
            get_character_data=lambda: ({}, {}, "zh-CN", None),
        ),
    )

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    target = (
        step_mod.step_realtime_tts_worker
        if provider_key == "step"
        else free_mod.free_realtime_tts_worker
    )
    thread = threading.Thread(
        target=target,
        args=(request_queue, response_queue, "key-step", "voice-step"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        # Exceed language-detection buffer threshold and send tts.text.done so a
        # leaked receiver task would emit both decoded WAV audio and __audio_done__.
        request_queue.put(("speech-1", "Hello from active step protocol stream!" * 2))
        assert text_sent.wait(timeout=_HANG_TIMEOUT)
        request_queue.put((None, None))
        assert text_done_sent.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 12))
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 12),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 12)
        assert close_entered.wait(timeout=1.0)
        assert not allow_close.is_set()
        assert not active_ws.closed.is_set()

        # Push valid 24kHz WAV + completion while close() is blocked and yield
        # briefly so an uncancelled receiver task would deterministically leak.
        active_ws.push_event({
            "type": "tts.response.audio.delta",
            "data": {"audio": base64.b64encode(_make_pcm_wav_bytes()).decode("ascii")},
        })
        active_ws.push_event({"type": "tts.response.audio.done"})
        time.sleep(0.05)
        allow_close.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert active_ws.closed.is_set()
    assert active_ws.close_calls == 1
    assert len(connect_kwargs) == 2
    assert (
        0
        < connect_kwargs[1].get("close_timeout", 10.0)
        <= _preconnect.SPARE_CLOSE_TIMEOUT_SECONDS
    )
    post_ack = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 12)]
    _assert_no_post_ack_audio_or_done(post_ack)


@pytest.mark.parametrize("provider_key", ["step", "free"])
def test_step_protocol_preconnect_during_interrupt_slow_close_is_retained(
    monkeypatch,
    provider_key: str,
):
    """A preconnect arriving while an interrupted socket closes must start once cleanup finishes."""
    close_entered = threading.Event()
    allow_close = threading.Event()
    text_sent = threading.Event()
    spare_connected = threading.Event()
    second_done_sent = threading.Event()
    connect_kwargs: list[dict] = []
    connects: list = []
    active_closed_before_spare = False

    warmup_ws = _MinimalWebSocket(
        greeting=[
            {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
            {"type": "tts.response.created"},
        ]
    )

    def on_send_active(payload):
        data = json.loads(payload)
        msg_type = data.get("type")
        if msg_type == "tts.create":
            return [{"type": "tts.response.created"}]
        if msg_type == "tts.text.delta":
            text_sent.set()
        return ()

    active_ws = _SlowCloseWebSocket(
        greeting=[{"type": "tts.connection.done", "data": {"session_id": "active-sid"}}],
        on_send=on_send_active,
        close_entered=close_entered,
        allow_close=allow_close,
    )

    def on_send_spare(payload):
        data = json.loads(payload)
        msg_type = data.get("type")
        if msg_type == "tts.create":
            return [{"type": "tts.response.created"}]
        if msg_type == "tts.text.done":
            second_done_sent.set()
            return [{"type": "tts.response.audio.done"}]
        return ()

    spare_ws = _MinimalWebSocket(
        greeting=[{"type": "tts.connection.done", "data": {"session_id": "spare-sid"}}],
        on_send=on_send_spare,
    )
    remaining = [warmup_ws, active_ws, spare_ws]

    async def fake_connect(*_args, **kwargs):
        nonlocal active_closed_before_spare
        connect_kwargs.append(dict(kwargs))
        sock = remaining.pop(0)
        if sock is spare_ws:
            active_closed_before_spare = active_ws.closed.is_set()
            spare_connected.set()
        connects.append(sock)
        return sock

    monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)
    monkeypatch.setattr(_step_protocol, "_record_tts_telemetry", lambda *_a, **_k: None)
    preconnect_started = threading.Event()
    orig_spare_start = _step_protocol.SpareSocket.start

    def tracked_spare_start(self, *args, **kwargs):
        result = orig_spare_start(self, *args, **kwargs)
        preconnect_started.set()
        return result

    monkeypatch.setattr(_step_protocol.SpareSocket, "start", tracked_spare_start)
    monkeypatch.setattr(
        _step_protocol,
        "get_config_manager",
        lambda: SimpleNamespace(
            get_core_config=lambda: {"FREE_TTS_URL": "wss://free.test/tts"},
            get_character_data=lambda: ({}, {}, "zh-CN", None),
        ),
    )

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    target = (
        step_mod.step_realtime_tts_worker
        if provider_key == "step"
        else free_mod.free_realtime_tts_worker
    )
    thread = threading.Thread(
        target=target,
        args=(request_queue, response_queue, "key-step", "voice-step"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Hello before preconnect interrupt!" * 2))
        assert text_sent.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 18))
        ack, _ = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 18),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 18)
        assert close_entered.wait(timeout=1.0)
        assert not active_ws.closed.is_set()

        # Core starts the next reply while the interrupted socket is still closing.
        request_queue.put((TTS_PRECONNECT_SENTINEL, None))
        assert preconnect_started.wait(timeout=2.0), "worker never handled TTS_PRECONNECT_SENTINEL"
        assert not active_ws.closed.is_set()
        assert not spare_connected.is_set(), "spare must not overlap the closing socket"
        assert len(connects) == 2

        # Once cleanup finishes, the retained preconnect opens automatically before any speech text.
        allow_close.set()
        assert spare_connected.wait(timeout=2.0), "deferred preconnect was dropped during interrupt close"
        assert active_closed_before_spare is True

        # Follow-up speech adopts the preconnected spare without a 4th connect.
        request_queue.put(("speech-2", "Follow-up adopting deferred spare!" * 2))
        request_queue.put((None, None))
        assert second_done_sent.wait(timeout=_HANG_TIMEOUT)
        done, _ = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_AUDIO_DONE_SENTINEL, "speech-2"),
        )
        assert done == (TTS_AUDIO_DONE_SENTINEL, "speech-2")

        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert connects == [warmup_ws, active_ws, spare_ws]
    for idx, kw in enumerate(connect_kwargs):
        assert 0 < kw.get("close_timeout", 10.0) <= _preconnect.SPARE_CLOSE_TIMEOUT_SECONDS, idx


@pytest.mark.parametrize("provider_key", ["step", "free"])
@pytest.mark.parametrize(
    "handshake_outcome",
    ["success", "timeout", "missing_session", "exception"],
)
def test_step_protocol_candidate_handshake_interrupt_acks_before_blocking_close(
    monkeypatch,
    provider_key: str,
    handshake_outcome: str,
):
    """An interrupt preempting a candidate handshake must ack before a slow peer close completes."""
    handshake_entered = threading.Event()
    interrupt_queued = threading.Event()
    close_entered = threading.Event()
    allow_close = threading.Event()
    arm_cleanup_watch = threading.Event()
    await_cleanup_entered = threading.Event()
    next_connected = threading.Event()
    second_done_sent = threading.Event()
    connects: list = []
    candidate_closed_before_next = False

    warmup_ws = _MinimalWebSocket(
        greeting=[
            {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
            {"type": "tts.response.created"},
        ]
    )
    candidate_ws = _SlowCloseWebSocket(
        greeting=(),
        close_entered=close_entered,
        allow_close=allow_close,
    )

    def on_send_next(payload):
        data = json.loads(payload)
        msg_type = data.get("type")
        if msg_type == "tts.create":
            return [{"type": "tts.response.created"}]
        if msg_type == "tts.text.done":
            second_done_sent.set()
            return [{"type": "tts.response.audio.done"}]
        return ()

    next_ws = _MinimalWebSocket(
        greeting=[{"type": "tts.connection.done", "data": {"session_id": "next-sid"}}],
        on_send=on_send_next,
    )
    remaining = [warmup_ws, candidate_ws, next_ws]

    async def fake_connect(*_args, **_kwargs):
        nonlocal candidate_closed_before_next
        sock = remaining.pop(0)
        connects.append(sock)
        if sock is candidate_ws:
            handshake_entered.set()
        elif sock is next_ws:
            candidate_closed_before_next = candidate_ws.closed.is_set()
            next_connected.set()
        return sock

    if handshake_outcome in {"timeout", "exception"}:
        real_wait_for = _step_protocol.asyncio.wait_for
        injected_candidate_failure = False

        async def controlled_wait_for(awaitable, timeout):
            nonlocal injected_candidate_failure
            if (
                not injected_candidate_failure
                and len(connects) == 2
                and getattr(getattr(awaitable, "cr_code", None), "co_name", "") == "wait_conn"
            ):
                injected_candidate_failure = True
                deadline = time.monotonic() + _HANG_TIMEOUT
                while not interrupt_queued.is_set() and time.monotonic() < deadline:
                    await asyncio.sleep(0.005)
                awaitable.close()
                if handshake_outcome == "timeout":
                    raise asyncio.TimeoutError
                raise RuntimeError("injected candidate handshake failure")
            return await real_wait_for(awaitable, timeout)

        monkeypatch.setattr(_step_protocol.asyncio, "wait_for", controlled_wait_for)

    orig_await_cleanup = _step_protocol.SpareSocket.await_cleanup

    async def tracked_await_cleanup(self):
        if arm_cleanup_watch.is_set():
            await_cleanup_entered.set()
        return await orig_await_cleanup(self)

    monkeypatch.setattr(_step_protocol.SpareSocket, "await_cleanup", tracked_await_cleanup)
    monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)
    monkeypatch.setattr(_step_protocol, "_record_tts_telemetry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        _step_protocol,
        "get_config_manager",
        lambda: SimpleNamespace(
            get_core_config=lambda: {"FREE_TTS_URL": "wss://free.test/tts"},
            get_character_data=lambda: ({}, {}, "zh-CN", None),
        ),
    )

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    target = (
        step_mod.step_realtime_tts_worker
        if provider_key == "step"
        else free_mod.free_realtime_tts_worker
    )
    thread = threading.Thread(
        target=target,
        args=(request_queue, response_queue, "key-step", "voice-step"),
        daemon=True,
    )
    thread.start()
    seen_all: list = []
    try:
        _, seen_ready = _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        seen_all.extend(seen_ready)

        request_queue.put(("speech-1", "Stale speech interrupted mid-handshake!" * 2))
        assert handshake_entered.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 19))
        interrupt_queued.set()
        if handshake_outcome == "success":
            candidate_ws.push_event({
                "type": "tts.connection.done",
                "data": {"session_id": "cand-sid"},
            })
        elif handshake_outcome == "missing_session":
            candidate_ws.push_event({
                "type": "tts.connection.done",
                "data": {"session_id": None},
            })

        ack, seen_ack = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 19),
            timeout=0.5,
        )
        seen_all.extend(seen_ack)
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 19)
        assert close_entered.wait(timeout=1.0)
        assert not candidate_ws.closed.is_set()
        assert candidate_ws.sent == []

        # Follow-up speech must wait for the background candidate close before connecting.
        arm_cleanup_watch.set()
        request_queue.put(("speech-2", "Next speech after preempted candidate!" * 2))
        request_queue.put((None, None))
        assert await_cleanup_entered.wait(timeout=2.0)
        assert not candidate_ws.closed.is_set()
        assert not next_connected.is_set(), "next connect must not overlap closing candidate"
        assert len(connects) == 2

        allow_close.set()
        assert next_connected.wait(timeout=2.0)
        assert candidate_closed_before_next is True
        assert second_done_sent.wait(timeout=_HANG_TIMEOUT)
        done, seen_done = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_AUDIO_DONE_SENTINEL, "speech-2"),
        )
        seen_all.extend(seen_done)
        assert done == (TTS_AUDIO_DONE_SENTINEL, "speech-2")

        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        interrupt_queued.set()
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    seen_all.extend(_drain_nowait(response_queue))
    assert not thread.is_alive()
    assert candidate_ws.closed.is_set()
    assert candidate_ws.close_calls == 1
    assert connects == [warmup_ws, candidate_ws, next_ws]
    assert _ack_items(seen_all) == [(TTS_INTERRUPT_ACK_SENTINEL, 19)]
    assert ("__reconnecting__", "TTS_RECONNECTING") not in seen_all


def test_step_protocol_buffered_delta_reconnect_uses_bounded_close_timeout(monkeypatch):
    """Sockets opened by buffered-delta reconnect must also bound close_timeout under drain(2.5)."""
    connect_kwargs: list[dict] = []
    replayed_done = threading.Event()

    warmup_ws = _MinimalWebSocket(
        greeting=[
            {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
            {"type": "tts.response.created"},
        ]
    )

    class _FailOnDeltaSocket(_MinimalWebSocket):
        async def send(self, payload):
            data = json.loads(payload)
            if data.get("type") == "tts.text.delta":
                raise RuntimeError("simulated delta disconnect")
            await super().send(payload)

    failing_ws = _FailOnDeltaSocket(
        greeting=[{"type": "tts.connection.done", "data": {"session_id": "first-sid"}}],
        on_send=lambda payload: (
            [{"type": "tts.response.created"}]
            if json.loads(payload).get("type") == "tts.create"
            else ()
        ),
    )

    def on_send_recovered(payload):
        msg_type = json.loads(payload).get("type")
        if msg_type == "tts.create":
            return [{"type": "tts.response.created"}]
        if msg_type == "tts.text.done":
            replayed_done.set()
            return [{"type": "tts.response.audio.done"}]
        return ()

    recovered_ws = _MinimalWebSocket(
        greeting=[{"type": "tts.connection.done", "data": {"session_id": "recovered-sid"}}],
        on_send=on_send_recovered,
    )
    remaining = [warmup_ws, failing_ws, recovered_ws]

    async def fake_connect(*_args, **kwargs):
        connect_kwargs.append(dict(kwargs))
        return remaining.pop(0)

    monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)
    monkeypatch.setattr(_step_protocol, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=step_mod.step_realtime_tts_worker,
        args=(request_queue, response_queue, "key-step", "voice-step"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Hello buffered delta reconnect!" * 2))
        request_queue.put((None, None))
        assert replayed_done.wait(timeout=_HANG_TIMEOUT)
        done, _ = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_AUDIO_DONE_SENTINEL, "speech-1"),
        )
        assert done == (TTS_AUDIO_DONE_SENTINEL, "speech-1")
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert len(connect_kwargs) == 3
    for idx, kw in enumerate(connect_kwargs):
        assert 0 < kw.get("close_timeout", 10.0) <= _preconnect.SPARE_CLOSE_TIMEOUT_SECONDS, idx


def test_local_cosyvoice_active_interrupt_acks_before_blocking_close(monkeypatch):
    close_entered = threading.Event()
    allow_close = threading.Event()
    text_sent = threading.Event()

    initial_ws = _MinimalWebSocket()

    def on_send(payload):
        data = json.loads(payload)
        if data.get("text"):
            text_sent.set()
        return ()

    active_ws = _SlowCloseWebSocket(
        on_send=on_send,
        close_entered=close_entered,
        allow_close=allow_close,
    )
    sockets = iter([initial_ws, active_ws])

    async def fake_connect(*_args, **_kwargs):
        return next(sockets)

    monkeypatch.setattr(
        local_cosyvoice_mod,
        "get_config_manager",
        lambda: SimpleNamespace(
            get_model_api_config=lambda _name: {"base_url": "ws://127.0.0.1:8091"}
        ),
    )
    monkeypatch.setattr(local_cosyvoice_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(local_cosyvoice_mod, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=local_cosyvoice_mod.local_cosyvoice_worker,
        args=(request_queue, response_queue, "", "voice-local"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Active local cosyvoice synthesis text."))
        assert text_sent.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 13))
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 13),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 13)
        assert close_entered.wait(timeout=1.0)
        assert not allow_close.is_set()
        assert not active_ws.closed.is_set()

        active_ws.push_event(b"\x01\x02" * 240)
        allow_close.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert active_ws.closed.is_set()
    assert active_ws.close_calls == 1
    post_ack = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 13)]
    _assert_no_post_ack_audio_or_done(post_ack)


def test_vllm_omni_active_interrupt_acks_before_blocking_close(monkeypatch):
    close_entered = threading.Event()
    allow_close = threading.Event()
    text_sent = threading.Event()

    def on_send(payload):
        data = json.loads(payload)
        if data.get("type") == "input.text":
            text_sent.set()
        return ()

    active_ws = _SlowCloseWebSocket(
        greeting=[{"type": "session.created"}],
        on_send=on_send,
        close_entered=close_entered,
        allow_close=allow_close,
    )

    async def fake_connect(*_args, **_kwargs):
        return active_ws

    monkeypatch.setattr(vllm_omni_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(vllm_omni_mod, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=vllm_omni_mod.vllm_omni_tts_worker,
        args=(request_queue, response_queue, "vllm-key", "default"),
        kwargs={"base_url": "http://127.0.0.1:8091", "model": "vllm-tts", "voice": "default"},
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Active vllm omni synthesis text."))
        assert text_sent.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 14))
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 14),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 14)
        assert close_entered.wait(timeout=1.0)
        assert not allow_close.is_set()
        assert not active_ws.closed.is_set()

        active_ws.push_event(b"\x01\x02" * 240)
        active_ws.push_event({"type": "session.done"})
        allow_close.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert active_ws.closed.is_set()
    assert active_ws.close_calls == 1
    post_ack = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 14)]
    _assert_no_post_ack_audio_or_done(post_ack)


def test_deepseek_active_interrupt_acks_before_blocking_close_and_preserves_cleanup(
    monkeypatch,
):
    close_entered = threading.Event()
    allow_close = threading.Event()
    text_sent = threading.Event()
    first_closed_before_second_connect = False

    def on_send_first(payload):
        data = json.loads(payload)
        if data.get("event") == "text":
            text_sent.set()
        return ()

    first_ws = _SlowCloseWebSocket(
        on_send=on_send_first,
        close_entered=close_entered,
        allow_close=allow_close,
    )

    def on_send_second(payload):
        data = json.loads(payload)
        if data.get("event") == "finish_text":
            return [{"event": "finish", "code": "success"}]
        return ()

    second_ws = _SlowCloseWebSocket(
        on_send=on_send_second,
        close_entered=threading.Event(),
        allow_close=threading.Event(),
    )
    second_ws.allow_close.set()
    connect_calls = 0

    def fake_connect(*_args, **_kwargs):
        nonlocal connect_calls, first_closed_before_second_connect
        connect_calls += 1
        if connect_calls == 1:
            return first_ws
        first_closed_before_second_connect = first_ws.closed.is_set()
        return second_ws

    monkeypatch.setattr(deepseek_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(deepseek_mod, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=deepseek_mod.deepseek_tts_worker,
        args=(request_queue, response_queue, "ds-key", "男"),
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Active deepseek streaming line."))
        assert text_sent.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 15))
        ack, seen_until_ack = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 15),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 15)
        assert close_entered.wait(timeout=1.0)
        assert not allow_close.is_set()
        assert not first_ws.closed.is_set()

        # Late data arriving while __aexit__ is blocked must not leak post-ack audio/done.
        first_ws.push_event(b"\x01\x02" * 240)
        first_ws.push_event({"event": "finish", "code": "success"})

        # Release close and run a normal follow-up speech: old socket must close before next connect,
        # and normal finish + shutdown must not emit any spurious interrupt ack.
        allow_close.set()
        request_queue.put(("speech-2", "Follow-up line."))
        request_queue.put((None, None))
        done_item, seen_after_ack = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_AUDIO_DONE_SENTINEL, "speech-2"),
        )
        assert done_item == (TTS_AUDIO_DONE_SENTINEL, "speech-2")

        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert first_ws.closed.is_set()
    assert first_ws.close_calls == 1
    assert first_closed_before_second_connect is True
    trailing = _drain_nowait(response_queue)
    all_after_ack = seen_after_ack + trailing
    assert _ack_items(seen_until_ack + all_after_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 15)]
    assert not any(
        isinstance(item, tuple)
        and len(item) >= 2
        and item[0] in ("__audio__", TTS_AUDIO_DONE_SENTINEL)
        and item[1] == "speech-1"
        for item in all_after_ack
    )


def test_infra_sentence_worker_active_interrupt_acks_before_blocking_cancel_cleanup():
    synth_entered = threading.Event()
    cleanup_entered = threading.Event()
    cleanup_finished = threading.Event()
    allow_cleanup = threading.Event()

    async def setup(queue_proxy):
        async def synthesize(_text: str, _speech_id: str) -> None:
            synth_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleanup_entered.set()
                deadline = time.monotonic() + _HANG_TIMEOUT
                while not allow_cleanup.is_set() and time.monotonic() < deadline:
                    await asyncio.sleep(0.005)
                # Stale writes through queue_proxy during cancellation teardown must be dropped.
                queue_proxy.put(b"stale-during-cancel")
                cleanup_finished.set()
                raise

        return synthesize, None

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=_run_sentence_tts_worker,
        args=(request_queue, response_queue, setup),
        kwargs={"label": "SlowCleanupTestTTS"},
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Hello world."))
        assert synth_entered.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 16))
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 16),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 16)
        assert cleanup_entered.wait(timeout=1.0)
        assert not allow_cleanup.is_set()
        assert not cleanup_finished.is_set()

        allow_cleanup.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_cleanup.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    post_ack = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 16)]
    _assert_no_post_ack_audio_or_done(post_ack)


def test_openai_realtime_active_interrupt_acks_before_blocking_close(monkeypatch):
    close_entered = threading.Event()
    allow_close = threading.Event()
    response_started = threading.Event()

    def on_send(payload):
        data = json.loads(payload)
        msg_type = data.get("type")
        if msg_type == "session.update":
            return [{"type": "session.updated"}]
        if msg_type == "response.create":
            response_started.set()
        return ()

    active_ws = _SlowCloseWebSocket(
        on_send=on_send,
        close_entered=close_entered,
        allow_close=allow_close,
    )

    async def fake_connect(*_args, **_kwargs):
        return active_ws

    monkeypatch.setattr(openai_realtime_mod.websockets, "connect", fake_connect)
    monkeypatch.setattr(openai_realtime_mod, "_record_tts_telemetry", lambda *_a, **_k: None)

    request_queue: queue.Queue = queue.Queue()
    response_queue: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=openai_realtime_mod.openai_realtime_tts_worker,
        args=(request_queue, response_queue, "sk-openai", "marin"),
        kwargs={"base_url": "https://api.openai.com/v1"},
        daemon=True,
    )
    thread.start()
    try:
        _wait_for_item(response_queue, lambda item: item == ("__ready__", True))
        request_queue.put(("speech-1", "Hello from OpenAI realtime TTS."))
        assert response_started.wait(timeout=_HANG_TIMEOUT)

        request_queue.put(("__interrupt__", 17))
        ack, seen = _wait_for_item(
            response_queue,
            lambda item: item == (TTS_INTERRUPT_ACK_SENTINEL, 17),
            timeout=0.5,
        )
        assert ack == (TTS_INTERRUPT_ACK_SENTINEL, 17)
        assert close_entered.wait(timeout=1.0)
        assert not allow_close.is_set()
        assert not active_ws.closed.is_set()

        active_ws.push_event({
            "type": "response.output_audio.delta",
            "delta": base64.b64encode(b"\x01\x02" * 240).decode("ascii"),
        })
        active_ws.push_event({
            "type": "response.done",
            "response": {"status": "completed"},
        })
        allow_close.set()
        request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
        thread.join(timeout=_HANG_TIMEOUT)
    finally:
        allow_close.set()
        if thread.is_alive():
            request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            thread.join(timeout=_HANG_TIMEOUT)

    assert not thread.is_alive()
    assert active_ws.closed.is_set()
    assert active_ws.close_calls == 1
    post_ack = _drain_nowait(response_queue)
    assert _ack_items(seen + post_ack) == [(TTS_INTERRUPT_ACK_SENTINEL, 17)]
    _assert_no_post_ack_audio_or_done(post_ack)


# ── 4. Static AST guard across main_logic/tts_client/ ────────────────────────


def _is_request_queue_get_call(node: ast.AST) -> bool:
    """Return True when ``node`` calls ``request_queue.get`` directly or via executor/to_thread."""
    if not isinstance(node, ast.Call):
        return False
    # Direct form: request_queue.get(...)
    if (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "request_queue"
    ):
        return True
    # Indirect form: loop.run_in_executor(None, request_queue.get) or asyncio.to_thread(request_queue.get, ...)
    for arg in node.args:
        if (
            isinstance(arg, ast.Attribute)
            and arg.attr == "get"
            and isinstance(arg.value, ast.Name)
            and arg.value.id == "request_queue"
        ):
            return True
    return False


def _iter_own_loop_nodes(loop_node: ast.While):
    """Yield AST nodes belonging directly to ``loop_node``, skipping nested loops/defs."""
    stack = list(ast.iter_child_nodes(loop_node))
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.While, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield current
        stack.extend(ast.iter_child_nodes(current))


def _loop_direct_get_calls(loop_node: ast.While) -> list[ast.Call]:
    """Return all ``request_queue.get`` calls owned directly by ``loop_node``."""
    return [
        node
        for node in _iter_own_loop_nodes(loop_node)
        if _is_request_queue_get_call(node)
    ]


def _is_interrupt_equality_check(test: ast.AST) -> bool:
    """Return True if ``test`` checks equality against ``"__interrupt__"``."""
    for node in ast.walk(test):
        if isinstance(node, ast.Compare):
            if any(isinstance(op, ast.Eq) for op in node.ops):
                operands = [node.left, *node.comparators]
                if any(
                    isinstance(op, ast.Constant) and op.value == "__interrupt__"
                    for op in operands
                ):
                    return True
    return False


def _emits_interrupt_ack(stmt_list: list[ast.stmt]) -> list[ast.Call]:
    """Return all ``emit_interrupt_ack(...)`` calls inside ``stmt_list``."""
    calls: list[ast.Call] = []
    for stmt in stmt_list:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "emit_interrupt_ack":
                    calls.append(node)
                elif isinstance(func, ast.Attribute) and func.attr == "emit_interrupt_ack":
                    calls.append(node)
    return calls


def test_static_ast_guard_every_request_queue_consumer_emits_interrupt_ack():
    """Guard against any TTS worker or degraded drain loop omitting interrupt ack."""
    expected_consumer_loop_counts = {
        "_infra.py": 1,
        "workers/_step_protocol.py": 1,
        "workers/cosyvoice.py": 1,
        "workers/deepseek.py": 1,
        "workers/dummy.py": 1,
        "workers/elevenlabs.py": 1,
        "workers/gptsovits.py": 1,
        "workers/grok.py": 1,
        "workers/local_cosyvoice.py": 2,  # degraded drain loop + normal async loop
        "workers/openai.py": 1,           # ImportError degraded drain loop
        "workers/qwen.py": 1,
        "workers/vllm_omni.py": 1,
    }

    observed_consumer_loop_counts: dict[str, int] = {}
    violations: list[str] = []

    for py_path in sorted(_TTS_CLIENT_ROOT.rglob("*.py")):
        rel = py_path.relative_to(_TTS_CLIENT_ROOT).as_posix()
        tree = ast.parse(py_path.read_bytes(), filename=str(py_path))

        all_get_calls = {
            node for node in ast.walk(tree) if _is_request_queue_get_call(node)
        }
        covered_get_calls: set[ast.AST] = set()

        for node in ast.walk(tree):
            if not isinstance(node, ast.While):
                continue
            loop_gets = _loop_direct_get_calls(node)
            if not loop_gets:
                continue

            covered_get_calls.update(loop_gets)
            observed_consumer_loop_counts[rel] = observed_consumer_loop_counts.get(rel, 0) + 1

            interrupt_branches = [
                sub
                for sub in _iter_own_loop_nodes(node)
                if isinstance(sub, ast.If) and _is_interrupt_equality_check(sub.test)
            ]
            if not interrupt_branches:
                violations.append(
                    f"{rel}:{node.lineno}: request_queue.get() loop has no '__interrupt__' branch"
                )
                continue

            ack_calls = [
                call
                for branch in interrupt_branches
                for call in _emits_interrupt_ack(branch.body)
            ]
            if not ack_calls:
                violations.append(
                    f"{rel}:{node.lineno}: '__interrupt__' branch does not call emit_interrupt_ack()"
                )
                continue

            if rel == "_infra.py":
                for call in ack_calls:
                    first_arg = call.args[0] if call.args else None
                    if not (isinstance(first_arg, ast.Name) and first_arg.id == "real_queue"):
                        violations.append(
                            f"{rel}:{call.lineno}: _infra.py must emit interrupt ack to real_queue "
                            "(bypassing _AudioQueueProxy)"
                        )

        uncovered = sorted(all_get_calls - covered_get_calls, key=lambda n: n.lineno)
        for call in uncovered:
            violations.append(
                f"{rel}:{call.lineno}: request_queue.get() call outside a verified while-loop consumer"
            )

    assert not violations, "TTS interrupt-ack AST guard violations:\n" + "\n".join(violations)
    assert observed_consumer_loop_counts == expected_consumer_loop_counts
