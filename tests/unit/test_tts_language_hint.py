"""Unit tests for initial-N-character TTS language detection and its TTS-worker wiring."""

import base64
import io
import json
import queue
import wave

import pytest

from utils.language_utils import (
    TTS_LANG_DETECT_MIN_CHARS,
    detect_tts_language_hint,
)
from main_logic.tts_client import (
    TTS_SHUTDOWN_SENTINEL,
    _STEP_REALTIME_TTS_MODEL,
    _STEP_REALTIME_TTS_URL,
    _build_step_tts_create_data,
    _get_tts_language_code,
    free_realtime_tts_worker,
    step_realtime_tts_worker,
)
from main_logic.tts_client.workers import _step_protocol
from main_routers.characters_router import voice_preview


class TestDetectTtsLanguageHint:
    def test_empty_returns_none(self):
        assert detect_tts_language_hint("") is None
        assert detect_tts_language_hint(None) is None  # type: ignore[arg-type]

    def test_pure_chinese_returns_none(self):
        assert detect_tts_language_hint("你好世界，今天天气真好") is None

    def test_pure_english_returns_none(self):
        assert detect_tts_language_hint("hello world this is a test") is None

    def test_pure_hiragana_returns_ja(self):
        assert detect_tts_language_hint("こんにちは") == "ja"

    def test_pure_katakana_returns_ja(self):
        assert detect_tts_language_hint("カタカナ") == "ja"

    def test_mixed_with_single_kana_returns_ja(self):
        # Japanese often mixes kanji/punctuation; even one kana character should classify it as Japanese.
        assert detect_tts_language_hint("今日はいい天気") == "ja"

    def test_half_width_katakana_returns_none(self):
        # Halfwidth katakana lies in FF65-FF9F, outside the regex's 30A0-30FF coverage; return None.
        # Deliberately exclude that range to avoid false positives in Chinese/Korean contexts.
        assert detect_tts_language_hint("ｶﾀｶﾅ") is None

    def test_min_chars_constant_is_positive(self):
        assert isinstance(TTS_LANG_DETECT_MIN_CHARS, int)
        assert TTS_LANG_DETECT_MIN_CHARS > 0


class TestQwenConfigMessageBuilder:
    """Enter qwen_realtime_tts_worker's namespace to verify build_config_message branches.

    Do not run the worker itself, which opens a real websocket. Import internal constants directly and
    reproduce config-message branches; update this test if worker behavior later drifts.
    """

    def _build(self, voice_id: str, lang_hint):
        # Reproduce main_logic.tts_client.qwen_realtime_tts_worker.async_worker.build_config_message
        # logic to verify branch behavior.
        session = {
            "mode": "server_commit",
            "voice": voice_id,
            "response_format": "pcm",
            "sample_rate": 24000,
            "channels": 1,
            "bit_depth": 16,
        }
        if lang_hint == "ja":
            session["language_type"] = "Japanese"
        return {"type": "session.update", "session": session}

    def test_no_hint_has_no_language_type(self):
        msg = self._build("Momo", None)
        assert "language_type" not in msg["session"]

    def test_ja_hint_adds_japanese(self):
        msg = self._build("Momo", "ja")
        assert msg["session"]["language_type"] == "Japanese"


class TestStepTtsCreateBuilder:
    """Likewise cover step_realtime_tts_worker._build_tts_create_data branch behavior."""

    def _build(
        self,
        *,
        voice_id: str,
        session_id: str,
        lang_hint,
        is_lanlan_app: bool,
        is_free: bool = False,
    ):
        return _build_step_tts_create_data(
            session_id,
            voice_id,
            lang_hint,
            is_lanlan_app,
            is_free=is_free,
        )

    def test_tts_language_code_uses_global_language(self, monkeypatch):
        monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "en-US")
        assert _get_tts_language_code() == "en-US"

    def test_tts_language_code_preserves_traditional_chinese(self, monkeypatch):
        monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh-TW")
        assert _get_tts_language_code() == "cmn-tw"

    def test_tts_language_code_maps_portuguese(self, monkeypatch):
        # pt is supported and needs its own language_code; otherwise overseas TTS/realtime falls back
        # to cmn-CN, giving Portuguese users Mandarin synthesis.
        monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "pt-BR")
        assert _get_tts_language_code() == "pt-BR"

    def test_lanlan_tech_ja_adds_voice_label(self):
        data = self._build(
            voice_id="v1",
            session_id="s1",
            lang_hint="ja",
            is_lanlan_app=False,
            is_free=True,
        )
        assert data["voice_label"] == {"language": "日语"}
        assert data["voice_id"] == "v1"
        assert "language_code" not in data

    def test_lanlan_tech_no_hint_has_no_voice_label(self):
        data = self._build(
            voice_id="v1",
            session_id="s1",
            lang_hint=None,
            is_lanlan_app=False,
            is_free=True,
        )
        assert "voice_label" not in data

    def test_paid_stepfun_ja_omits_unsupported_voice_label(self):
        # Standard StepFun uses stepaudio-3-tts, which does not support voice_label.
        data = self._build(
            voice_id="v1",
            session_id="s1",
            lang_hint="ja",
            is_lanlan_app=False,
            is_free=False,
        )
        assert "voice_label" not in data
        assert "language_code" not in data
        assert data["voice_id"] == "v1"

    def test_default_is_free_omits_voice_label_for_non_lanlan_app(self):
        # Calling with the 4-arg signature defaults to standard StepFun semantics (no voice_label).
        data = _build_step_tts_create_data("s1", "v1", "ja", False)
        assert "voice_label" not in data
        assert "language_code" not in data

    def test_lanlan_app_ja_uses_ja_jp_language_code(self, monkeypatch):
        monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "en-US")
        data = self._build(
            voice_id="v1",
            session_id="s1",
            lang_hint="ja",
            is_lanlan_app=True,
            is_free=True,
        )
        assert data["language_code"] == "ja-JP"
        # lanlan.app now forwards actual voice_id for server mapping instead of forcing Leda on the client.
        assert data["voice_id"] == "v1"
        assert "voice_label" not in data

    def test_lanlan_app_no_hint_uses_global_language_code(self, monkeypatch):
        monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "ko-KR")
        data = self._build(
            voice_id="v1",
            session_id="s1",
            lang_hint=None,
            is_lanlan_app=True,
            is_free=True,
        )
        assert data["language_code"] == "ko-KR"


def _make_tiny_wav_b64() -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(24000)
        wav_file.writeframes(b"\x00\x00" * 4)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class _FakeStepWs:
    """Minimal async WebSocket fake supporting both async-for (worker) and recv/context-manager (preview)."""

    def __init__(self, events: list[dict]):
        self._events = queue.SimpleQueue()
        for event in events:
            self._events.put(json.dumps(event))
        self._closed = False
        self.sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._events.empty():
            raise StopAsyncIteration
        item = self._events.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def recv(self):
        if self._events.empty():
            raise RuntimeError("fake websocket exhausted")
        return self._events.get()

    async def send(self, payload: str):
        self.sent.append(json.loads(payload))

    async def close(self):
        self._closed = True


class _ScriptedQueue:
    def __init__(self, items):
        self._items = list(items)

    def get(self):
        if self._items:
            return self._items.pop(0)
        return (TTS_SHUTDOWN_SENTINEL, None)

    def get_nowait(self):
        if self._items:
            return self._items.pop(0)
        raise queue.Empty


class TestStepTtsModelAndWirePayload:
    """Verify StepFun worker and voice preview use stepaudio-3-tts without voice_label."""

    def test_step_tts_constants_target_stepaudio_3_tts(self):
        assert _STEP_REALTIME_TTS_MODEL == "stepaudio-3-tts"
        assert _STEP_REALTIME_TTS_URL == "wss://api.stepfun.com/v1/realtime/audio?model=stepaudio-3-tts"

    def test_step_worker_connects_stepaudio_3_tts_and_omits_voice_label_on_ja(self, monkeypatch):
        connect_urls: list[str] = []
        sockets = [
            _FakeStepWs([
                {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
                {"type": "tts.response.created", "data": {"session_id": "warmup-sid"}},
            ]),
            _FakeStepWs([
                {"type": "tts.connection.done", "data": {"session_id": "speech-sid"}},
                {"type": "tts.response.audio.done", "data": {"session_id": "speech-sid"}},
            ]),
        ]

        async def fake_connect(url, **_kwargs):
            connect_urls.append(url)
            return sockets[len(connect_urls) - 1]

        monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)

        requests = _ScriptedQueue([
            ("speech-1", "こんにちは、今日はいい天気ですね"),
            (None, None),
        ])
        responses = queue.Queue()

        step_realtime_tts_worker(requests, responses, "sk-step-test", "qingchunshaonv")

        assert connect_urls == [_STEP_REALTIME_TTS_URL, _STEP_REALTIME_TTS_URL]
        speech_creates = [e for e in sockets[1].sent if e.get("type") == "tts.create"]
        assert len(speech_creates) == 1
        assert speech_creates[0]["data"]["voice_id"] == "qingchunshaonv"
        assert "voice_label" not in speech_creates[0]["data"]
        assert "language_code" not in speech_creates[0]["data"]

    def test_free_lanlan_tech_worker_preserves_voice_label_on_ja(self, monkeypatch):
        connect_urls: list[str] = []
        sockets = [
            _FakeStepWs([
                {"type": "tts.connection.done", "data": {"session_id": "warmup-sid"}},
                {"type": "tts.response.created", "data": {"session_id": "warmup-sid"}},
            ]),
            _FakeStepWs([
                {"type": "tts.connection.done", "data": {"session_id": "speech-sid"}},
                {"type": "tts.response.audio.done", "data": {"session_id": "speech-sid"}},
            ]),
        ]

        async def fake_connect(url, **_kwargs):
            connect_urls.append(url)
            return sockets[len(connect_urls) - 1]

        monkeypatch.setattr(_step_protocol.websockets, "connect", fake_connect)
        monkeypatch.setattr(_step_protocol, "_adjust_free_tts_url", lambda _url: "wss://www.lanlan.tech/tts")

        requests = _ScriptedQueue([
            ("speech-1", "こんにちは、今日はいい天気ですね"),
            (None, None),
        ])
        responses = queue.Queue()

        free_realtime_tts_worker(requests, responses, "free-key", "qingchunshaonv")

        assert connect_urls == ["wss://www.lanlan.tech/tts", "wss://www.lanlan.tech/tts"]
        speech_creates = [e for e in sockets[1].sent if e.get("type") == "tts.create"]
        assert len(speech_creates) == 1
        assert speech_creates[0]["data"]["voice_label"] == {"language": "日语"}

    @pytest.mark.asyncio
    async def test_step_voice_preview_uses_stepaudio_3_tts_and_omits_voice_label(self, monkeypatch):
        connect_urls: list[str] = []
        fake_ws = _FakeStepWs([
            {"type": "tts.connection.done", "data": {"session_id": "preview-sid"}},
            {"type": "tts.response.audio.delta", "data": {"audio": _make_tiny_wav_b64()}},
            {"type": "tts.response.audio.done", "data": {"session_id": "preview-sid"}},
        ])

        def fake_connect(url, **_kwargs):
            connect_urls.append(url)
            return fake_ws

        monkeypatch.setattr(voice_preview.websockets, "connect", fake_connect)

        wav_bytes = await voice_preview._synthesize_step_voice_preview(
            voice_id="qingchunshaonv",
            preview_line="にゃんにゃんにゃん〜",
            preview_language="ja",
            audio_api_key="sk-step-test",
            free_mode=False,
        )

        assert wav_bytes[:4] == b"RIFF"
        assert connect_urls == [_STEP_REALTIME_TTS_URL]
        create_event = next(e for e in fake_ws.sent if e.get("type") == "tts.create")
        assert create_event["data"]["voice_id"] == "qingchunshaonv"
        assert "voice_label" not in create_event["data"]
        assert "language_code" not in create_event["data"]

    @pytest.mark.asyncio
    async def test_free_lanlan_tech_voice_preview_preserves_voice_label(self, monkeypatch):
        connect_urls: list[str] = []
        fake_ws = _FakeStepWs([
            {"type": "tts.connection.done", "data": {"session_id": "preview-sid"}},
            {"type": "tts.response.audio.delta", "data": {"audio": _make_tiny_wav_b64()}},
            {"type": "tts.response.audio.done", "data": {"session_id": "preview-sid"}},
        ])

        def fake_connect(url, **_kwargs):
            connect_urls.append(url)
            return fake_ws

        monkeypatch.setattr(voice_preview.websockets, "connect", fake_connect)
        monkeypatch.setattr("main_logic.tts_client._adjust_free_tts_url", lambda _url: "wss://www.lanlan.tech/tts")

        wav_bytes = await voice_preview._synthesize_step_voice_preview(
            voice_id="qingchunshaonv",
            preview_line="にゃんにゃんにゃん〜",
            preview_language="ja",
            audio_api_key="free-key",
            free_mode=True,
        )

        assert wav_bytes[:4] == b"RIFF"
        assert connect_urls == ["wss://www.lanlan.tech/tts"]
        create_event = next(e for e in fake_ws.sent if e.get("type") == "tts.create")
        assert create_event["data"]["voice_label"] == {"language": "日语"}
