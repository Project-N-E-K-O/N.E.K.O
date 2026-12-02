import asyncio
import base64
import io
import json
import queue
import threading
import wave
from types import SimpleNamespace

import numpy as np
import pytest
from websockets.protocol import State as WsState

from main_logic import tts_client
from main_logic.tts_client._infra import TTS_AUDIO_DONE_SENTINEL, TTS_SHUTDOWN_SENTINEL
from main_logic.tts_client.workers import openai_realtime as worker_module
from main_routers.characters_router.voice_preview import _synthesize_openai_native_voice_preview
from utils.tts.native_voice_registry import (
    get_native_tts_worker,
    get_native_voice_catalog_for_ui,
    get_provider,
)
from utils.tts.providers.openai import (
    OPENAI_LEGACY_VOICE_ALIASES,
    OPENAI_REALTIME_TTS_DEFAULT_MODEL,
    OPENAI_REALTIME_TTS_DEFAULT_URL,
    OPENAI_REALTIME_TTS_SAMPLE_RATE,
    OPENAI_TTS_VOICE_GENDERS,
    build_openai_realtime_tts_response_create,
    build_openai_realtime_tts_session_update,
    is_openai_tts_voice,
    normalize_openai_tts_voice,
    openai_realtime_tts_headers,
    openai_realtime_tts_ws_url,
)


class _FakeRealtimeWebSocket:
    """In-memory scriptable WebSocket double for OpenAI Realtime TTS tests."""

    def __init__(self, responses_by_turn, *, fail_on_send_turn=None):
        self.sent: list[dict] = []
        self.closed = False
        self.state = WsState.OPEN
        self._responses_by_turn = list(responses_by_turn)
        self._fail_on_send_turn = fail_on_send_turn
        self._turn_index = 0
        self._incoming: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    async def send(self, payload: str):
        event = json.loads(payload)
        self.sent.append(event)
        event_type = event.get("type")
        if event_type == "session.update":
            await self._incoming.put(json.dumps({"type": "session.created"}))
            await self._incoming.put(json.dumps({"type": "session.updated"}))
        elif event_type == "response.create":
            turn = self._turn_index
            self._turn_index += 1
            if self._fail_on_send_turn == turn:
                self.state = WsState.CLOSED
                raise ConnectionResetError("stale socket dropped")
            events = self._responses_by_turn[turn] if turn < len(self._responses_by_turn) else []
            for item in events:
                if item is None:
                    await self._incoming.put(None)
                else:
                    await self._incoming.put(json.dumps(item))

    async def close(self):
        self.closed = True
        self.state = WsState.CLOSED
        await self._incoming.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item


def _pcm16_b64(num_samples: int = 240) -> str:
    samples = (np.sin(np.linspace(0, 6.28, num_samples)) * 12000).astype("<i2")
    return base64.b64encode(samples.tobytes()).decode("ascii")


def _drain_queue(q: queue.Queue, timeout: float = 3.0, stop_predicate=None) -> list:
    items = []
    deadline = asyncio.get_event_loop().time() if False else None
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        remaining = max(0.02, end - time.monotonic())
        try:
            item = q.get(timeout=min(0.1, remaining))
        except queue.Empty:
            continue
        items.append(item)
        if stop_predicate and stop_predicate(item):
            break
    return items


# ─── Voice catalog & legacy mapping ───────────────────────────────────────────


def test_openai_native_voice_catalog_contains_only_10_realtime_ga_voices():
    expected = {
        "marin", "cedar", "alloy", "ash", "ballad",
        "coral", "echo", "sage", "shimmer", "verse",
    }
    assert set(OPENAI_TTS_VOICE_GENDERS.keys()) == expected
    ui_catalog = get_native_voice_catalog_for_ui("openai")
    assert ui_catalog is not None
    assert set(ui_catalog.keys()) == expected
    for retired in ("fable", "nova", "onyx"):
        assert retired not in ui_catalog


@pytest.mark.parametrize(
    ("raw_voice", "expected_canonical"),
    [
        ("fable", "ballad"),
        ("Fable", "ballad"),
        ("nova", "coral"),
        ("NOVA", "coral"),
        ("onyx", "ash"),
        ("Onyx", "ash"),
        ("marin", "marin"),
        ("CEDAR", "cedar"),
        ("female", "marin"),
        ("女声", "marin"),
        ("male", "cedar"),
        ("男声", "cedar"),
        ("default", "marin"),
    ],
)
def test_openai_voice_normalization_and_retired_voice_mapping(raw_voice, expected_canonical):
    canonical, recognized = normalize_openai_tts_voice(raw_voice)
    assert canonical == expected_canonical
    assert recognized is True
    assert is_openai_tts_voice(raw_voice) is True


def test_openai_voice_normalization_falls_back_for_unknown_or_empty():
    assert normalize_openai_tts_voice("") == ("marin", False)
    assert normalize_openai_tts_voice(None) == ("marin", False)
    assert normalize_openai_tts_voice("unknown_voice") == ("marin", False)
    assert is_openai_tts_voice("unknown_voice") is False


def test_openai_provider_is_auto_registered_in_native_voice_registry():
    provider = get_provider("openai")
    assert provider is not None
    assert provider.key == "openai"
    assert provider.default_voice == "marin"
    assert provider.default_male_voice == "cedar"
    for legacy, target in OPENAI_LEGACY_VOICE_ALIASES.items():
        assert provider.normalize(legacy) == (target, True)


# ─── URL & protocol payload builders ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw_base_url", "model", "expected"),
    [
        (
            None,
            None,
            f"{OPENAI_REALTIME_TTS_DEFAULT_URL}?model={OPENAI_REALTIME_TTS_DEFAULT_MODEL}",
        ),
        (
            "https://api.openai.com/v1",
            "gpt-realtime-2.1-mini",
            "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini",
        ),
        (
            "https://proxy.example.com/v1/audio/speech",
            "gpt-realtime-2.1-mini",
            "wss://proxy.example.com/v1/realtime?model=gpt-realtime-2.1-mini",
        ),
        (
            "http://127.0.0.1:8080/v1/realtime?tenant=demo&model=old-model",
            "gpt-realtime-2.1-mini",
            "ws://127.0.0.1:8080/v1/realtime?tenant=demo&model=gpt-realtime-2.1-mini",
        ),
    ],
)
def test_openai_realtime_tts_ws_url_normalization(raw_base_url, model, expected):
    assert openai_realtime_tts_ws_url(raw_base_url, model) == expected


@pytest.mark.parametrize("bad_url", ["ftp://api.openai.com/v1", "wss:///v1/realtime"])
def test_openai_realtime_tts_ws_url_rejects_invalid(bad_url):
    with pytest.raises(ValueError):
        openai_realtime_tts_ws_url(bad_url)


def test_openai_realtime_tts_headers():
    assert openai_realtime_tts_headers("sk-test") == {"Authorization": "Bearer sk-test"}
    assert openai_realtime_tts_headers("   ") == {}


def test_openai_realtime_tts_payloads_normalize_voice_and_omit_temperature():
    session_event = build_openai_realtime_tts_session_update("fable")
    assert session_event["type"] == "session.update"
    session = session_event["session"]
    assert session["type"] == "realtime"
    assert session["output_modalities"] == ["audio"]
    assert session["audio"]["input"]["turn_detection"] is None
    assert session["audio"]["output"]["voice"] == "ballad"
    assert session["audio"]["output"]["format"] == {
        "type": "audio/pcm",
        "rate": OPENAI_REALTIME_TTS_SAMPLE_RATE,
    }
    assert "temperature" not in session

    resp_event = build_openai_realtime_tts_response_create("Hello world", "nova")
    assert resp_event["type"] == "response.create"
    resp = resp_event["response"]
    assert resp["conversation"] == "none"
    assert resp["output_modalities"] == ["audio"]
    assert resp["audio"]["output"]["voice"] == "coral"
    assert resp["input"][0]["content"][0] == {"type": "input_text", "text": "Hello world"}
    assert "temperature" not in resp


# ─── Dispatch routing ─────────────────────────────────────────────────────────


def test_get_native_tts_worker_and_get_tts_worker_dispatch_openai_to_realtime(monkeypatch):
    class _StubCM:
        def get_core_config(self):
            return {
                "CORE_API_TYPE": "openai",
                "CORE_API_KEY": "sk-openai-core",
                "CORE_URL": "wss://api.openai.com/v1/realtime",
            }

        def get_model_api_config(self, tier):
            return {"api_type": "openai", "base_url": "wss://api.openai.com/v1/realtime", "api_key": "sk-openai-core"}

        def get_voices_for_current_api(self, for_listing=False):
            return {}

    cm = _StubCM()
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: cm)

    # Direct native resolver lookup (including retired voices)
    for voice in ("marin", "fable", "nova", "onyx"):
        resolved = get_native_tts_worker("openai", cm, voice)
        assert resolved == (worker_module.openai_realtime_tts_worker, "sk-openai-core", "openai")

    # Full get_tts_worker fallback for core_api_type='openai' with empty voice
    worker, key, provider_key = tts_client.get_tts_worker(
        "openai",
        has_custom_voice=False,
        voice_id="",
    )
    assert worker is worker_module.openai_realtime_tts_worker
    assert key == "sk-openai-core"
    assert provider_key == "openai"

    meta = tts_client.TTS_PROVIDER_REGISTRY["openai"]
    assert meta.category == "http_sentence"
    assert OPENAI_REALTIME_TTS_DEFAULT_MODEL in meta.notes


# ─── Realtime TTS worker end-to-end (mocked WebSocket) ────────────────────────


def test_openai_realtime_tts_worker_reuses_socket_maps_legacy_voice_and_aligns_pcm(monkeypatch):
    raw_pcm = (np.sin(np.linspace(0, 6.28, 300)) * 10000).astype("<i2").tobytes()
    # Deliberately split on an odd byte boundary to exercise pending-byte alignment.
    part1 = base64.b64encode(raw_pcm[:101]).decode("ascii")
    part2 = base64.b64encode(raw_pcm[101:]).decode("ascii")

    fake_ws = _FakeRealtimeWebSocket(
        responses_by_turn=[
            [
                {"type": "response.output_audio.delta", "delta": part1},
                {"type": "response.output_audio.delta", "delta": part2},
                {"type": "response.done", "response": {"status": "completed"}},
            ],
            [
                {"type": "response.output_audio.delta", "delta": _pcm16_b64(240)},
                {"type": "response.done", "response": {"status": "completed"}},
            ],
        ]
    )
    connect_calls = []

    async def fake_connect(url, **kwargs):
        connect_calls.append((url, kwargs))
        return fake_ws

    monkeypatch.setattr(worker_module.websockets, "connect", fake_connect)

    req_q: queue.Queue = queue.Queue()
    resp_q: queue.Queue = queue.Queue()
    t = threading.Thread(
        target=worker_module.openai_realtime_tts_worker,
        args=(req_q, resp_q, "sk-live-key", "onyx"),
        kwargs={"base_url": "wss://api.openai.com/v1/realtime"},
        daemon=True,
    )
    t.start()
    try:
        assert resp_q.get(timeout=3.0) == ("__ready__", True)
        req_q.put(("sid-1", "First sentence. Second sentence."))
        req_q.put((None, None))
        items = _drain_queue(
            resp_q,
            timeout=5.0,
            stop_predicate=lambda it: it == (TTS_AUDIO_DONE_SENTINEL, "sid-1"),
        )
    finally:
        req_q.put((TTS_SHUTDOWN_SENTINEL, None))
        t.join(timeout=3.0)

    assert len(connect_calls) == 1
    assert connect_calls[0][0] == "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini"
    assert connect_calls[0][1]["additional_headers"] == {"Authorization": "Bearer sk-live-key"}

    session_updates = [e for e in fake_ws.sent if e["type"] == "session.update"]
    response_creates = [e for e in fake_ws.sent if e["type"] == "response.create"]
    assert len(session_updates) == 1
    assert session_updates[0]["session"]["audio"]["output"]["voice"] == "ash"
    assert len(response_creates) == 2
    assert all(e["response"]["audio"]["output"]["voice"] == "ash" for e in response_creates)
    assert all(e["response"]["conversation"] == "none" for e in response_creates)

    pcm_chunks = [it for it in items if isinstance(it, bytes)]
    assert len(pcm_chunks) >= 2
    assert (TTS_AUDIO_DONE_SENTINEL, "sid-1") in items
    assert not any(isinstance(it, tuple) and it[0] == "__error__" for it in items)


def test_openai_realtime_tts_worker_retries_once_when_reused_socket_drops_before_audio(monkeypatch):
    ws1 = _FakeRealtimeWebSocket(
        responses_by_turn=[
            [
                {"type": "response.output_audio.delta", "delta": _pcm16_b64(240)},
                {"type": "response.done", "response": {"status": "completed"}},
            ],
        ],
        fail_on_send_turn=1,
    )
    ws2 = _FakeRealtimeWebSocket(
        responses_by_turn=[
            [
                {"type": "response.output_audio.delta", "delta": _pcm16_b64(240)},
                {"type": "response.done", "response": {"status": "completed"}},
            ],
        ]
    )
    sockets = iter([ws1, ws2])

    async def fake_connect(url, **kwargs):
        return next(sockets)

    monkeypatch.setattr(worker_module.websockets, "connect", fake_connect)

    req_q: queue.Queue = queue.Queue()
    resp_q: queue.Queue = queue.Queue()
    t = threading.Thread(
        target=worker_module.openai_realtime_tts_worker,
        args=(req_q, resp_q, "sk-live-key", "marin"),
        kwargs={"base_url": "wss://api.openai.com/v1/realtime"},
        daemon=True,
    )
    t.start()
    try:
        assert resp_q.get(timeout=3.0) == ("__ready__", True)
        req_q.put(("sid-retry", "Sentence one. Sentence two."))
        req_q.put((None, None))
        items = _drain_queue(
            resp_q,
            timeout=5.0,
            stop_predicate=lambda it: it == (TTS_AUDIO_DONE_SENTINEL, "sid-retry"),
        )
    finally:
        req_q.put((TTS_SHUTDOWN_SENTINEL, None))
        t.join(timeout=3.0)

    assert ws1.closed is True
    assert len([e for e in ws2.sent if e["type"] == "response.create"]) == 1
    assert (TTS_AUDIO_DONE_SENTINEL, "sid-retry") in items
    assert not any(isinstance(it, tuple) and it[0] == "__error__" for it in items)


@pytest.mark.parametrize(
    "turn_events",
    [
        [
            {"type": "error", "error": {"type": "invalid_request_error", "code": "invalid_voice", "message": "bad voice"}},
        ],
        [
            {
                "type": "response.done",
                "response": {
                    "status": "failed",
                    "status_details": {"error": {"code": "rate_limit_exceeded", "message": "slow down"}},
                },
            },
        ],
        [
            {"type": "response.done", "response": {"status": "completed"}},
        ],
        [
            {"type": "response.output_audio.delta", "delta": _pcm16_b64(120)},
            {
                "type": "response.done",
                "response": {
                    "status": "incomplete",
                    "status_details": {"reason": "content_filter"},
                },
            },
        ],
        [
            {"type": "response.output_audio.delta", "delta": _pcm16_b64(120)},
            {"type": "response.done", "response": {}},
        ],
    ],
)
def test_openai_realtime_tts_worker_reports_upstream_and_empty_errors(monkeypatch, turn_events):
    fake_ws = _FakeRealtimeWebSocket(responses_by_turn=[turn_events])

    async def fake_connect(url, **kwargs):
        return fake_ws

    monkeypatch.setattr(worker_module.websockets, "connect", fake_connect)

    req_q: queue.Queue = queue.Queue()
    resp_q: queue.Queue = queue.Queue()
    t = threading.Thread(
        target=worker_module.openai_realtime_tts_worker,
        args=(req_q, resp_q, "sk-live-key", "marin"),
        kwargs={"base_url": "wss://api.openai.com/v1/realtime"},
        daemon=True,
    )
    t.start()
    try:
        assert resp_q.get(timeout=3.0) == ("__ready__", True)
        req_q.put(("sid-err", "Hello."))
        req_q.put((None, None))
        items = _drain_queue(
            resp_q,
            timeout=5.0,
            stop_predicate=lambda it: it == (TTS_AUDIO_DONE_SENTINEL, "sid-err"),
        )
    finally:
        req_q.put((TTS_SHUTDOWN_SENTINEL, None))
        t.join(timeout=3.0)

    assert any(isinstance(it, tuple) and it[0] == "__tts_sentence_failed__" for it in items)
    assert any(isinstance(it, tuple) and it[0] == "__error__" for it in items)


# ─── Native voice preview ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_synthesize_openai_native_voice_preview_returns_24k_wav(monkeypatch):
    fake_ws = _FakeRealtimeWebSocket(
        responses_by_turn=[
            [
                {"type": "response.output_audio.delta", "delta": _pcm16_b64(480)},
                {"type": "response.done", "response": {"status": "completed"}},
            ]
        ]
    )

    def fake_connect(url, **kwargs):
        return fake_ws

    monkeypatch.setattr(worker_module.websockets, "connect", fake_connect)

    wav_bytes = await _synthesize_openai_native_voice_preview(
        voice_id="fable",
        preview_line="你好呀",
        audio_api_key="sk-preview-key",
        base_url="wss://api.openai.com/v1/realtime",
    )
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == OPENAI_REALTIME_TTS_SAMPLE_RATE
        assert wf.getnframes() == 480

    session_updates = [e for e in fake_ws.sent if e["type"] == "session.update"]
    assert session_updates[0]["session"]["audio"]["output"]["voice"] == "ballad"


@pytest.mark.asyncio
async def test_synthesize_openai_native_voice_preview_rejects_unknown_voice():
    with pytest.raises(ValueError):
        await _synthesize_openai_native_voice_preview(
            voice_id="not_an_openai_voice",
            preview_line="hello",
            audio_api_key="sk-preview-key",
        )
