from __future__ import annotations

import asyncio
import json
import re
import struct
from unittest.mock import AsyncMock
from pathlib import Path

import pytest

import main_routers.websocket_router as websocket_router
from utils import external_route_registry
from main_routers.websocket_router import _decode_binary_audio_frame
from tests.fake_clock import patch_module_clock
from main_routers import terminal_control


@pytest.fixture(autouse=True)
def _reset_terminal_roster():
    terminal_control.reset_for_tests()
    yield
    terminal_control.reset_for_tests()


def _same_page(*sockets) -> None:
    """Mark sockets as reconnects of one page (same ``pid`` in the WS URL).

    A reconnect of the same page takes over at once, exactly as before the
    multi-terminal change; a socket from another page becomes read-only.
    """
    for socket in sockets:
        socket.query_params = {"tid": "test-terminal", "pid": "test-page"}


class _ProtocolManager:
    def __init__(
        self,
        *,
        authorization_result: bool = True,
        control_result: bool = True,
    ) -> None:
        self.pending_agent_callbacks = []
        self.websocket = None
        self.active_session_is_idle = True
        # Mirrors the real manager: set in start_session's first prepare phase,
        # ahead of both the session install and the ASR route resolution.
        self.input_mode = "audio"
        self.session = object()
        self._starting_session_count = 0
        self.authorization_result = authorization_result
        self.control_result = control_result
        self.calls: list[tuple[str, object]] = []
        self.statuses: list[dict] = []
        self.cleanup_calls = 0
        # Mirrors the real MicLease mixin: the currently claimed voice
        # connection identity, moved on every engagement claim.
        self._voice_lease_connection_id = ""

    def _begin_voice_input_connection(self, connection_id: str) -> None:
        self.calls.append(("begin", connection_id))
        self._voice_lease_connection_id = connection_id

    async def _revoke_voice_input_connection(self, connection_id: str) -> bool:
        # Mirrors the real mixin: only the current holder may revoke.
        if connection_id != self._voice_lease_connection_id:
            self.calls.append(("revoke_rejected", connection_id))
            return False
        self.calls.append(("revoke", connection_id))
        self._voice_lease_connection_id = ""
        return True

    async def _ensure_voice_input_session_authorized(
        self,
        connection_id: str,
    ) -> bool:
        self.calls.append(("authorize", connection_id))
        return self.authorization_result

    async def _handle_voice_input_control(self, event: str, generation, **kwargs) -> bool:
        self.calls.append(
            (
                "control",
                {
                    "event": event,
                    "generation": generation,
                    **kwargs,
                },
            )
        )
        return self.control_result

    def set_goodbye_silent(self, active: bool, reason: str) -> None:
        self.calls.append(("goodbye", (active, reason)))

    def reset_session_start_circuit(self) -> None:
        self.calls.append(("reset_start_circuit", None))

    def set_independent_asr_handshake(self, value) -> None:
        self.calls.append(("asr_handshake", value))

    def set_voice_input_resource_optimization_handshake(self, value) -> None:
        self.calls.append(("resource_optimization_handshake", value))

    def start_session(self, *_args, **_kwargs):
        self.calls.append(("start_session", _kwargs))

        async def _complete() -> None:
            return None

        return _complete()

    async def stream_data(self, message: dict) -> None:
        self.calls.append(("stream_data", message))

    async def end_session(self, *_args, **_kwargs) -> None:
        self.calls.append(("end_session", None))

    def request_end_session(self, **kwargs):
        return asyncio.create_task(self.end_session(**kwargs))

    async def send_status(self, payload: str) -> None:
        self.statuses.append(json.loads(payload))

    async def cleanup(self, *, expected_websocket) -> None:
        assert expected_websocket is self.websocket
        self.cleanup_calls += 1


class _EventWebSocket:
    client = "test-client"

    def __init__(self, messages: list[dict]) -> None:
        self.events = [
            {
                "type": "websocket.receive",
                "text": json.dumps(message),
            }
            for message in messages
        ]
        self.events.append({"type": "websocket.disconnect", "code": 1000})
        self.sent_text: list[str] = []
        self.closed = False

    async def accept(self) -> None:
        return None

    async def receive(self) -> dict:
        await asyncio.sleep(0)
        return self.events.pop(0)

    async def send_text(self, payload: str) -> None:
        self.sent_text.append(payload)

    async def send_json(self, payload: dict) -> None:
        self.sent_text.append(json.dumps(payload))

    async def close(self) -> None:
        self.closed = True


class _DeferredHandshakeManager(_ProtocolManager):
    """Model the real async start task reading manager fallback state late."""

    def __init__(self) -> None:
        super().__init__()
        self.asr_override = None
        self.optimization_override = None
        self.started_overrides: list[tuple[object, object]] = []

    def set_independent_asr_handshake(self, value) -> None:
        super().set_independent_asr_handshake(value)
        self.asr_override = value if isinstance(value, bool) else None

    def set_voice_input_resource_optimization_handshake(self, value) -> None:
        super().set_voice_input_resource_optimization_handshake(value)
        self.optimization_override = value if isinstance(value, bool) else None

    async def start_session(self, *_args, **kwargs) -> None:
        self.started_overrides.append(
            (
                kwargs.get("handshake_override", self.asr_override),
                kwargs.get(
                    "resource_optimization_override",
                    self.optimization_override,
                ),
            )
        )


def _install_protocol_endpoint(
    monkeypatch,
    *,
    manager: _ProtocolManager,
    websocket: _EventWebSocket,
    game_active: bool = False,
):
    session_ids: dict[str, object] = {}
    route_external_calls: list[dict] = []

    async def _route_external(_name: str, message: dict):
        route_external_calls.append(message)
        return False

    monkeypatch.setattr(websocket_router, "get_config_manager", lambda: object())
    monkeypatch.setattr(
        websocket_router,
        "get_session_manager",
        lambda: {"Lan": manager},
    )
    monkeypatch.setattr(
        websocket_router,
        "get_session_id",
        lambda: session_ids,
    )
    # Replace the real ``game`` kind; the autouse registry fixture in
    # conftest restores the import-time registration afterwards.
    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="game",
            is_active=lambda _name: game_active,
            route_stream_message=_route_external,
            on_start_session=None,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "test-instance",
            audio_passthrough=True,
        )
    )
    return session_ids, route_external_calls


async def _finalize_none(_name: str) -> int:
    return 0


@pytest.mark.asyncio
async def test_reviewed_input_is_echoed_without_starting_or_streaming_a_session(monkeypatch):
    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    now = 1_000_000
    patch_module_clock(monkeypatch, websocket_router, time=lambda: now / 1000)
    socket = _EventWebSocket([
        {"action": "reviewed_input_activity", "lanlan_name": "Lan", "timestamp": now},
        {"action": "reviewed_input_activity", "lanlan_name": "Lan", "timestamp": now},
        {"action": "reviewed_input_activity", "lanlan_name": "Other", "timestamp": now},
    ])
    _, routed = _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    await websocket_router.websocket_endpoint(socket, "Lan")
    events = [json.loads(raw) for raw in socket.sent_text]
    assert [e for e in events if e.get("type") == "reviewed_input_activity"] == [
        {"type": "reviewed_input_activity", "lanlan_name": "Lan", "timestamp": now}]
    assert not any(kind in {"start_session", "stream_data"} for kind, _ in manager.calls)
    assert not routed


@pytest.mark.asyncio
@pytest.mark.parametrize("timestamp", [None, True, "1000000", float("nan"), float("inf"), 10**400, -(10**400), 994999, 1000001])
async def test_reviewed_input_rejects_invalid_or_expired_timestamps(monkeypatch, timestamp):
    from types import SimpleNamespace
    socket = _EventWebSocket([])
    manager = SimpleNamespace(websocket=socket, websocket_lock=asyncio.Lock())
    patch_module_clock(monkeypatch, websocket_router, time=lambda: 1000)
    await websocket_router._relay_reviewed_input_activity(socket, manager,
        {"lanlan_name": "Lan", "timestamp": timestamp}, "Lan", {})
    assert not socket.sent_text


@pytest.mark.asyncio
async def test_reviewed_input_rechecks_connection_and_limits_echo_rate(monkeypatch):
    from types import SimpleNamespace
    socket = _EventWebSocket([])
    manager = SimpleNamespace(websocket=socket, websocket_lock=asyncio.Lock())
    clock = [1000.0]
    patch_module_clock(monkeypatch, websocket_router, time=lambda: clock[0], monotonic=lambda: clock[0])
    previous = {}
    async def relay(timestamp):
        await websocket_router._relay_reviewed_input_activity(socket, manager,
            {"lanlan_name": "Lan", "timestamp": timestamp}, "Lan", previous)
    await relay(1000000)
    clock[0] += .1
    await relay(1000100)
    assert len(socket.sent_text) == 1
    clock[0] += 1
    await relay(1001100)
    assert len(socket.sent_text) == 2
    manager.websocket = object()
    clock[0] += 1
    await relay(1002100)
    assert len(socket.sent_text) == 2


def test_binary_audio_frame_decodes_pcm_and_sample_rate() -> None:
    payload = struct.pack("<4sI3h", b"NEKO", 48_000, 1, -2, 3)

    message = _decode_binary_audio_frame(payload)

    assert message == {
        "action": "stream_data",
        "input_type": "audio",
        "sample_rate_hz": 48_000,
        "data": [1, -2, 3],
    }


def test_binary_audio_frame_decodes_extreme_sample_values() -> None:
    samples = [-32_768, 32_767, 0, -1, 1]
    payload = struct.pack("<4sI5h", b"NEKO", 16_000, *samples)

    assert _decode_binary_audio_frame(payload)["data"] == samples


@pytest.mark.asyncio
async def test_live_visual_validation_is_tracked_before_background_processing(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {
                "action": "stream_data",
                "input_type": "screen",
                "data": "raw-frame",
            }
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )
    ordering = []

    async def stream_data(message: dict) -> None:
        ordering.append(("stream", message))

    def track_validation(task: asyncio.Task, *, captured_at: object) -> bool:
        assert not task.done()
        ordering.append(("track", captured_at))
        return True

    manager.stream_data = stream_data
    manager._track_independent_visual_validation_task = track_validation

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert [kind for kind, _value in ordering] == ["track", "stream"]
    assert isinstance(ordering[0][1], float)


@pytest.mark.parametrize(
    "payload",
    [
        b"bad",
        struct.pack("<4sIh", b"FAIL", 16_000, 1),
        struct.pack("<4sIh", b"NEKO", 44_100, 1),
        struct.pack("<4sI", b"NEKO", 16_000) + b"\x00",
    ],
)
def test_binary_audio_frame_rejects_invalid_contract(payload: bytes) -> None:
    with pytest.raises(ValueError, match="VOICE_BINARY_FRAME_INVALID"):
        _decode_binary_audio_frame(payload)


@pytest.mark.parametrize(
    "sample_rate_hz, samples",
    [(16_000, 1_921), (48_000, 5_761)],
)
def test_binary_audio_frame_rejects_an_oversized_frame_before_pcm_unpack(
    sample_rate_hz: int,
    samples: int,
) -> None:
    # Literal bounds on purpose: deriving them from the constant would make the
    # test pass against any value of it. The real worklet frame is 512 samples
    # at 16 kHz / 480 at 48 kHz, so these are already 4-12x oversized.
    payload = struct.pack("<4sI", b"NEKO", sample_rate_hz) + (b"\x00\x00" * samples)

    with pytest.raises(ValueError, match="VOICE_BINARY_FRAME_INVALID: frame is too large"):
        _decode_binary_audio_frame(payload)


@pytest.mark.parametrize(
    "sample_rate_hz, samples",
    [(16_000, 512), (48_000, 480), (16_000, 1_920), (48_000, 5_760)],
)
def test_binary_audio_frame_accepts_real_and_boundary_frame_sizes(
    sample_rate_hz: int,
    samples: int,
) -> None:
    payload = struct.pack("<4sI", b"NEKO", sample_rate_hz) + (b"\x01\x00" * samples)

    message = _decode_binary_audio_frame(payload)

    assert len(message["data"]) == samples
    assert message["sample_rate_hz"] == sample_rate_hz


@pytest.mark.parametrize(
    "relative_path",
    (
        "docs/api/websocket/audio-streaming.md",
        "docs/api/websocket/message-types.md",
    ),
)
def test_public_audio_docs_match_the_120_ms_frame_limit(relative_path: str) -> None:
    project_root = Path(__file__).resolve().parents[2]
    text = (project_root / relative_path).read_text(encoding="utf-8")
    normalized = " ".join(text.split())

    assert re.search(
        r"\b(?:at most|no longer than) 120 ms\b",
        normalized,
        re.IGNORECASE,
    )
    assert re.search(r"\b10\s*[-–]\s*32 ms\b", normalized)
    assert not re.search(
        r"\b(?:at most|no longer than)\s+(?:one|1)\s*(?:s|secs?|seconds?)\b",
        normalized,
        re.IGNORECASE,
    )


@pytest.mark.parametrize(
    "relative_path",
    (
        "docs/api/websocket/audio-streaming.md",
        "docs/api/websocket/message-types.md",
        "docs/api/websocket/protocol.md",
    ),
)
def test_public_lease_docs_explain_engaged_claim_semantics(
    relative_path: str,
) -> None:
    project_root = Path(__file__).resolve().parents[2]
    text = (project_root / relative_path).read_text(encoding="utf-8")
    rows: dict[str, str] = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[0] in {"`true`", "`false`", "omitted"}:
            rows[cells[0]] = " ".join(cells[1:]).lower()

    assert "active recording" in rows["`true`"]
    assert "reconnecting" in rows["`true`"]
    assert "claims" in rows["`true`"]
    assert "does not claim" not in rows["`true`"]

    assert "passive" in rows["`false`"]
    assert "does not claim" in rows["`false`"]

    assert "legacy" in rows["omitted"]
    assert "claims" in rows["omitted"]
    assert "does not claim" not in rows["omitted"]

    normalized = " ".join(text.split()).lower()
    assert "only the literal json value `false` suppresses the claim" in normalized


@pytest.mark.asyncio
async def test_websocket_drops_bad_binary_frame_and_processes_next_message(
    monkeypatch,
) -> None:
    class _Manager:
        def __init__(self) -> None:
            self.pending_agent_callbacks = []
            self.websocket = None
            self.cleanup_calls = 0

        def _begin_voice_input_connection(self, _connection_id: str) -> None:
            return None

        async def cleanup(self, *, expected_websocket) -> None:
            assert expected_websocket is websocket
            self.cleanup_calls += 1

    class _WebSocket:
        client = "test-client"

        def __init__(self) -> None:
            self.events = [
                {"type": "websocket.receive", "bytes": b"bad"},
                {
                    "type": "websocket.receive",
                    "text": json.dumps({"action": "ping"}),
                },
                {"type": "websocket.disconnect", "code": 1000},
            ]
            self.sent_text: list[str] = []

        async def accept(self) -> None:
            return None

        async def receive(self) -> dict:
            return self.events.pop(0)

        async def send_text(self, payload: str) -> None:
            self.sent_text.append(payload)

    manager = _Manager()
    websocket = _WebSocket()
    session_ids: dict[str, object] = {}
    monkeypatch.setattr(websocket_router, "get_config_manager", lambda: object())
    monkeypatch.setattr(
        websocket_router,
        "get_session_manager",
        lambda: {"Lan": manager},
    )
    monkeypatch.setattr(
        websocket_router,
        "get_session_id",
        lambda: session_ids,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert [json.loads(payload) for payload in websocket.sent_text] == [
        {"type": "pong"}
    ]
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
async def test_documented_legacy_audio_flow_authorizes_before_session_and_pcm(
    monkeypatch,
) -> None:
    pcm_message = {
        "action": "stream_data",
        "input_type": "audio",
        "sample_rate_hz": 16_000,
        "data": [1, -1],
    }
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {"action": "start_session", "input_type": "audio"},
            pcm_message,
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    call_names = [name for name, _payload in manager.calls]
    # An audio-mode start_session is a voice engagement: the connection
    # identity claim must land before the legacy authorization check.
    assert call_names.index("begin") < call_names.index("authorize")
    assert call_names.index("authorize") < call_names.index("start_session")
    assert call_names.index("start_session") < call_names.index("stream_data")
    assert [
        payload for name, payload in manager.calls if name == "stream_data"
    ] == [pcm_message]
    assert manager.statuses == []
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
async def test_same_socket_reclaims_voice_after_text_route_revokes_lease(
    monkeypatch,
) -> None:
    class _TextRouteRevokesLeaseManager(_ProtocolManager):
        def __init__(self) -> None:
            super().__init__()
            self.audio_authorization_count = 0
            self.allow_text_revoke = asyncio.Event()
            self.text_revoke_complete = asyncio.Event()

        async def _ensure_voice_input_session_authorized(
            self,
            connection_id: str,
        ) -> bool:
            self.calls.append(("authorize", connection_id))
            authorized = connection_id == self._voice_lease_connection_id
            self.audio_authorization_count += 1
            if self.audio_authorization_count == 2:
                # The second audio request has already passed the router claim
                # while the fire-and-forget text start still owns the lease.
                # Let the delayed text task revoke only after that ordering is
                # established, matching the production cross-mode race.
                self.allow_text_revoke.set()
            return authorized

        async def start_session(self, *_args, **_kwargs) -> None:
            input_mode = _args[2]
            self.calls.append(("start_session", input_mode))
            if input_mode == "text":
                # Mirrors _start_independent_asr_if_enabled: a text session
                # fail-closes the microphone route and vacates the lease while
                # the browser WebSocket itself remains connected.
                await self.allow_text_revoke.wait()
                await self._revoke_voice_input_connection(
                    self._voice_lease_connection_id
                )
                self.text_revoke_complete.set()
            elif self.audio_authorization_count == 2:
                # lifecycle._start_session_handle_inflight waits for the text
                # start (including its revoke) before restarting audio. The
                # frontend then sends its engaged lease_sync after receiving
                # session_started(audio), which is the next gated WS message.
                await self.text_revoke_complete.wait()

    class _LeaseSyncAfterTextRevokeWebSocket(_EventWebSocket):
        async def receive(self) -> dict:
            next_event = self.events[0]
            raw_message = next_event.get("text")
            if isinstance(raw_message, str):
                message = json.loads(raw_message)
                if message.get("action") == "voice_input_control":
                    await manager.text_revoke_complete.wait()
            return await super().receive()

    manager = _TextRouteRevokesLeaseManager()
    websocket = _LeaseSyncAfterTextRevokeWebSocket(
        [
            {"action": "start_session", "input_type": "audio"},
            {"action": "start_session", "input_type": "text"},
            {"action": "start_session", "input_type": "audio"},
            {
                "action": "voice_input_control",
                "event": "lease_sync",
                "lease_generation": 1,
                "owner": "core",
                "hard_muted": False,
                "focus_suppressed": False,
                "engaged": True,
            },
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert [
        payload for name, payload in manager.calls if name == "start_session"
    ] == ["audio", "text", "audio"]
    begin_calls = [payload for name, payload in manager.calls if name == "begin"]
    authorize_calls = [
        payload for name, payload in manager.calls if name == "authorize"
    ]
    assert len(begin_calls) == 2
    assert authorize_calls == begin_calls
    call_names = [name for name, _payload in manager.calls]
    authorize_indexes = [
        index for index, name in enumerate(call_names) if name == "authorize"
    ]
    begin_indexes = [
        index for index, name in enumerate(call_names) if name == "begin"
    ]
    text_revoke_index = call_names.index("revoke")
    control_index = call_names.index("control")
    assert authorize_indexes[1] < text_revoke_index
    assert text_revoke_index < begin_indexes[1] < control_index
    assert manager.statuses == []


@pytest.mark.asyncio
async def test_start_session_forwards_independent_asr_handshake_before_dispatch(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {
                "action": "start_session",
                "input_type": "audio",
                "independent_asr_enabled": True,
                "voice_input_resource_optimization_enabled": False,
            },
            {"action": "start_session", "input_type": "audio"},
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    # The raw field is forwarded on every start_session; an absent field is
    # forwarded as None so a stale override from a previous session clears
    # (the manager-side setter owns the strict bool validation).
    assert [
        payload for name, payload in manager.calls if name == "asr_handshake"
    ] == [True, None]
    assert [
        payload
        for name, payload in manager.calls
        if name == "resource_optimization_handshake"
    ] == [False, None]
    call_names = [name for name, _payload in manager.calls]
    start_indices = [
        index for index, name in enumerate(call_names) if name == "start_session"
    ]
    asr_indices = [
        index for index, name in enumerate(call_names) if name == "asr_handshake"
    ]
    optimization_indices = [
        index
        for index, name in enumerate(call_names)
        if name == "resource_optimization_handshake"
    ]
    assert len(start_indices) == len(asr_indices) == len(optimization_indices) == 2
    assert all(
        asr_handshake < start
        for asr_handshake, start in zip(asr_indices, start_indices, strict=True)
    )
    assert all(
        optimization_handshake < start
        for optimization_handshake, start in zip(
            optimization_indices,
            start_indices,
            strict=True,
        )
    )


@pytest.mark.asyncio
async def test_start_session_forwards_the_request_id_it_was_given(
    monkeypatch,
) -> None:
    # #2539 / Codex P2. The ack has to name the start it answers, or a window
    # with its own start pending settles on the first same-mode ack that reaches
    # it -- and the lease fan-out routinely delivers one start's ack to the
    # window that claimed the microphone mid-start.
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {"action": "start_session", "input_type": "audio", "request_id": "w1-4"},
            {"action": "start_session", "input_type": "text"},
            # Not a string, and an empty one: both mean "no request", not a
            # crash and not an id the frontend could never match.
            {"action": "start_session", "input_type": "audio", "request_id": 17},
            {"action": "start_session", "input_type": "audio", "request_id": "   "},
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert [
        kwargs.get("request_id")
        for name, kwargs in manager.calls
        if name == "start_session"
    ] == ["w1-4", None, None, None]


@pytest.mark.asyncio
async def test_start_session_bounds_the_request_id_length(monkeypatch) -> None:
    # The id is echoed back on every ack for the session's whole start, and it
    # arrives from the client. Bound it rather than mirror an arbitrary payload.
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {
                "action": "start_session",
                "input_type": "audio",
                "request_id": "x" * 500,
            },
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    forwarded = next(
        kwargs["request_id"]
        for name, kwargs in manager.calls
        if name == "start_session"
    )
    assert forwarded == "x" * 128


@pytest.mark.asyncio
async def test_explicit_voice_control_stays_on_authoritative_path(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {
                "action": "voice_input_control",
                "event": "lease_sync",
                "lease_generation": 1,
                "owner": "core",
                "hard_muted": False,
                "focus_suppressed": False,
            },
            {"action": "start_session", "input_type": "audio"},
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert [name for name, _payload in manager.calls].count("control") == 1
    assert [name for name, _payload in manager.calls].count("authorize") == 1
    assert [name for name, _payload in manager.calls].count("start_session") == 1
    assert manager.statuses == []


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_mode", [None, "0", "1"], ids=["default", "off", "on"])
async def test_voice_input_control_noops_for_manager_without_mixin_hook(
    monkeypatch, runtime_mode,
) -> None:
    from uuid import UUID

    from config.session_settings import role_runtime_enabled

    if runtime_mode is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
        expect_grant = role_runtime_enabled()
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", runtime_mode)
        expect_grant = runtime_mode == "1"

    class _ObservedSocket(_EventWebSocket):
        async def send_text(self, payload: str) -> None:
            if json.loads(payload) == {"type": "pong"}:
                self.scope_at_pong = getattr(self, "_neko_action_scope", None)
            await super().send_text(payload)

    class _MixinlessManager:
        def __init__(self) -> None:
            self.pending_agent_callbacks = []
            self.websocket = None
            self.statuses: list[dict] = []
            self.cleanup_calls = 0

        async def send_status(self, payload: str) -> None:
            self.statuses.append(json.loads(payload))

        async def cleanup(self, *, expected_websocket) -> None:
            assert expected_websocket is websocket
            self.cleanup_calls += 1

    manager = _MixinlessManager()
    websocket = _ObservedSocket(
        [
            {
                "action": "voice_input_control",
                "event": "lease_sync",
                "lease_generation": 1,
            },
            {"action": "ping"},
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    # Without the getattr guard the missing hook raises AttributeError, the
    # loop dies with SERVER_ERROR and the trailing ping never gets its pong.
    frames = [json.loads(payload) for payload in websocket.sent_text]
    if expect_grant:
        scope = websocket.scope_at_pong
        grant = UUID(scope)
        assert grant.version == 4 and grant.hex == scope
        assert frames == [
            {"type": "terminal_control", "event": "action_scope", "action_scope": scope},
            {"type": "pong"},
        ]
        assert websocket._neko_action_scope == ""
    else:
        assert frames == [{"type": "pong"}]
        assert websocket.scope_at_pong is None
    assert manager.statuses == []
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
async def test_rejected_control_and_unauthorized_start_report_fixed_statuses(
    monkeypatch,
) -> None:
    manager = _ProtocolManager(
        authorization_result=False,
        control_result=False,
    )
    websocket = _EventWebSocket(
        [
            {
                "action": "voice_input_control",
                "event": "invalid",
                "lease_generation": 0,
            },
            {"action": "start_session", "input_type": "audio"},
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert "start_session" not in [name for name, _payload in manager.calls]
    assert manager.statuses == [
        {
            "code": "VOICE_INPUT_CONTROL_REJECTED",
            "details": {"reason": "invalid_or_stale_control"},
        },
        {
            "code": "VOICE_INPUT_LEASE_REQUIRED",
            "details": {"reason": "voice_input_control_required"},
        },
    ]


@pytest.mark.asyncio
async def test_game_audio_route_never_claims_legacy_core_lease(
    monkeypatch,
) -> None:
    pcm_message = {
        "action": "stream_data",
        "input_type": "audio",
        "data": [1, -1],
    }
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [
            {"action": "start_session", "input_type": "audio"},
            pcm_message,
        ]
    )
    _session_ids, route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
        game_active=True,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert "authorize" not in [name for name, _payload in manager.calls]
    # Game voice still engages the connection identity exactly once even
    # though it never claims the legacy core lease.
    assert [name for name, _payload in manager.calls].count("begin") == 1
    assert route_external_calls == [
        {"input_type": "audio", "stt_provider": "realtime"},
        {"input_type": "audio", "stt_provider": "realtime"},
    ]


@pytest.mark.asyncio
async def test_deferred_stt_announcement_skips_a_route_that_ended_before_it_ran(
    monkeypatch,
) -> None:
    """The default audio start announces STT in a background task; it goes
    through the registry, so a route that ended meanwhile is not notified.

    Mutation: calling the captured route's handler directly turns this red.
    """
    manager = _ProtocolManager()
    websocket = _EventWebSocket([{"action": "start_session", "input_type": "audio"}])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)
    active = {"value": True}
    announcements = []

    async def _announce(_name: str, message: dict) -> bool:
        announcements.append(message)
        return True

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="game",
            is_active=lambda _name: active["value"],
            route_stream_message=_announce,
            on_start_session=None,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "game-1",
            audio_passthrough=True,
        )
    )
    reset_circuit = manager.reset_session_start_circuit

    def _route_ends_before_background_tasks_run() -> None:
        # Runs synchronously right before the announcement task is created.
        active["value"] = False
        reset_circuit()

    manager.reset_session_start_circuit = _route_ends_before_background_tasks_run

    await websocket_router.websocket_endpoint(websocket, "Lan")
    await asyncio.gather(*list(websocket_router._ws_bg_tasks))

    assert "reset_start_circuit" in [name for name, _payload in manager.calls]
    assert announcements == []



_LEASE_SYNC_MESSAGE = {
    "action": "voice_input_control",
    "event": "lease_sync",
    "lease_generation": 1,
    "owner": "core",
    "hard_muted": False,
    "focus_suppressed": False,
}
_PCM_MESSAGE = {
    "action": "stream_data",
    "input_type": "audio",
    "sample_rate_hz": 16_000,
    "data": [1, -1],
}
# The production wire order of a user-initiated stop: refreshMicLease() emits
# the owner:"none"/engaged:false snapshot first, then the notify gate sends the
# pause. Both halves leave the SAME socket back to back.
_LEASE_RELEASE_MESSAGE = {
    "action": "voice_input_control",
    "event": "lease_sync",
    "lease_generation": 2,
    "owner": "none",
    "hard_muted": False,
    "focus_suppressed": False,
    "engaged": False,
}
_PAUSE_SESSION_MESSAGE = {"action": "pause_session"}


_SWITCHING_TERMINAL_STATUS = {
    "code": "CHARACTER_SWITCHING_TERMINAL",
    "details": {"name": "Lan"},
}


def _statuses_sent_to(socket) -> list:
    """Decode the status payloads a fake socket received directly."""
    statuses = []
    for payload in socket.sent_text:
        frame = json.loads(payload)
        if frame.get("type") == "status":
            statuses.append(json.loads(frame["message"]))
    return statuses


class _TwoPhaseWebSocket(_EventWebSocket):
    """Socket that delivers a first burst, then holds until released.

    Models a still-open recording socket: the first-phase messages flow
    immediately, everything after (including the disconnect) waits for the
    test to set ``release``.
    """

    def __init__(self, first: list[dict], second: list[dict]) -> None:
        super().__init__(first + second)
        self.release = asyncio.Event()
        self._gate_after = len(first)
        self._delivered = 0

    async def receive(self) -> dict:
        if self._delivered == self._gate_after:
            await self.release.wait()
        self._delivered += 1
        return await super().receive()


async def _drain_until(predicate, *, attempts: int = 500) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached while draining event loop")


@pytest.fixture
def visual_manager():
    from main_logic.core.streaming import StreamingMixin
    from main_logic.omni_offline_client import OmniOfflineClient

    class VisualManager(_ProtocolManager, StreamingMixin):
        # Exercise the production attachment policy, without a running provider.
        def note_stream_input_ingress(self, message):
            return False

    manager = VisualManager()
    manager.session = object.__new__(OmniOfflineClient)
    manager.input_mode = "text"
    manager._asr_route_mode = "blocked"
    return manager


@pytest.mark.asyncio
@pytest.mark.parametrize("standalone", [False, True])
async def test_manual_visual_attachments_finish_before_text(monkeypatch, visual_manager, standalone):
    image = {"action": "stream_data", "request_id": "photos", "data": "synthetic"}
    if standalone:
        image["input_kind"] = "image_only"
    text_id = "next" if standalone else "photos"
    socket = _EventWebSocket([
        {**image, "input_type": "screen"},
        {**image, "input_type": "camera"},
        {"action": "stream_data", "input_type": "text", "request_id": text_id, "data": "look"},
    ])
    _install_protocol_endpoint(monkeypatch, manager=visual_manager, websocket=socket)
    completed = []

    async def stream_data(message):
        if message["input_type"] != "text":
            # Let the socket offer both following frames while validation is busy.
            # The fixture yields once per receive. No wall-clock delay is needed.
            for _ in range(4):
                await asyncio.sleep(0)
        completed.append((message["input_type"], message["request_id"]))

    visual_manager.stream_data = stream_data
    await websocket_router.websocket_endpoint(socket, "Lan")
    await _drain_until(lambda: len(completed) == 3)
    assert completed == [("screen", "photos"), ("camera", "photos"), ("text", text_id)]


@pytest.mark.asyncio
@pytest.mark.parametrize("input_type", ["screen", "camera"])
@pytest.mark.parametrize("standalone", [False, True])
async def test_manual_photo_delays_only_its_text_without_holding_the_socket(
    monkeypatch, visual_manager, input_type, standalone,
):
    image = {"action": "stream_data", "input_type": input_type, "request_id": "A", "data": "synthetic"}
    text = {"action": "stream_data", "input_type": "text", "request_id": "B", "data": "next"}
    if standalone:
        image["input_kind"] = "image_only"
    # An uncaptioned image belongs to the next text. A paired one waits for A only.
    messages = [image, text]
    if not standalone:
        messages.append(dict(text, request_id="A", data="caption"))
    socket = _TwoPhaseWebSocket([*messages, {"action": "ping"}], [])
    _install_protocol_endpoint(monkeypatch, manager=visual_manager, websocket=socket)
    validating, release = asyncio.Event(), asyncio.Event()
    completed = []

    async def stream_data(message):
        if message["input_type"] == input_type:
            validating.set()
            await release.wait()
        completed.append((message["input_type"], message["request_id"]))

    visual_manager.stream_data = stream_data
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await _drain_until(validating.is_set)
        await _drain_until(lambda: any(json.loads(frame)["type"] == "pong" for frame in socket.sent_text))
        before = [] if standalone else [("text", "B")]
        if not standalone:
            await _drain_until(lambda: bool(completed))
        assert completed == before

        # Disconnect must finish even though the already accepted pair is still waiting.
        socket.release.set()
        await _drain_until(endpoint.done)
        assert visual_manager.cleanup_calls == 1
        assert completed == before
    finally:
        release.set()
        socket.release.set()
        await endpoint

    await _drain_until(lambda: len(completed) == len(messages))
    assert completed == [*before, (input_type, "A"), ("text", "B" if standalone else "A")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("input_type", "swap_at"), [
    (kind, when)
    for kind in ("user_image", "avatar_drop_image", "screen", "camera")
    for when in ("validation", "staged", "staged_before_new_photo")
] + [("screen", "scheduled"), ("camera", "scheduled")] + [
    (kind, when)
    for kind in ("user_image", "avatar_drop_image")
    for when in ("queued", "queue_drained")
])
async def test_caption_cannot_outlive_its_photo_client(monkeypatch, input_type, swap_at):
    from unittest.mock import Mock

    from starlette.websockets import WebSocketState

    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _bind_like_lifecycle, _client, _text, _wire_text_path
    from tests.unit.test_terminal_control import _LiveSocket, _close, _connect, _install, _until

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", Mock())
    old, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager.cleanup = AsyncMock()
    new = _client()
    _bind_like_lifecycle(manager, new)
    new.script = [[_text("ok"), _text("", "stop")]]
    release = asyncio.Event()
    validations = []

    async def pause():
        validations.append(asyncio.current_task())
        await release.wait()

    async def validate(data):
        # Only the first upload is slow. A fresh submission on the new
        # session must be able to finish before we release the old upload.
        if swap_at != "scheduled" and not validations:
            await pause()
        return data

    if swap_at == "scheduled":
        upload = manager.stream_after_attachments

        async def delayed_start(*args, **kwargs):
            # The router registered the upload but Core has not started it yet.
            await pause()
            return await upload(*args, **kwargs)

        manager.stream_after_attachments = delayed_start

    monkeypatch.setattr(core, "process_screen_data", validate)
    _install(monkeypatch, manager)
    socket = _LiveSocket("chat", "page")
    socket.client_state = WebSocketState.CONNECTED
    endpoint = _connect(socket)

    def send(kind, request, data):
        socket.push({"action": "stream_data", "input_type": kind, "request_id": request, "data": data})

    def notices():
        return [(m["data"], m.get("request_id")) for m in socket.frames() if m["type"] == "system"]

    try:
        await _until(lambda: manager.websocket is socket)
        queued = swap_at in ("queued", "queue_drained")
        if queued:
            # The first photo delays A before A's own validation can bind a client.
            socket.push({
                "action": "stream_data", "input_type": "screen", "input_kind": "image_only",
                "request_id": "standalone", "data": _png_b64(12, 12),
            })
            await _until(lambda: bool(validations))
        send(input_type, "A", _png_b64(16, 16))
        if queued:
            await _until(lambda: len(manager._pending_visual_uploads) == 2)
        else:
            await _until(lambda: bool(validations))
        if swap_at in ("staged", "staged_before_new_photo"):
            release.set()
            await _until(lambda: old._pending_images and not getattr(manager, "_pending_visual_uploads", None))

        manager.session = new
        if input_type in {"screen", "camera"} or swap_at == "queue_drained":
            # Even a finished upload must retain its submitting client until the caption arrives.
            release.set()
            await _until(validations[0].done)
            await _until(lambda: not getattr(manager, "_pending_visual_uploads", None))
        fresh = _png_b64(24, 24)
        if swap_at == "staged_before_new_photo":
            # A newer upload prunes the manager's old reservations before A's caption.
            send("user_image", "B", fresh)
            await _until(lambda: bool(new._pending_images))
        send("text", "A", "old caption")
        if swap_at != "queued":
            release.set()
        await _until(lambda: notices() or new.requests)
        assert not old.requests and not new.requests
        assert notices() == [("turn abandoned", "A")]
        assert not old._pending_images and not getattr(old, "_request_staged_images", None)
        # A new submission can reuse the old wire ID even before the old queue drains.
        fresh_id = "A" if queued else "B"
        if swap_at == "staged_before_new_photo":
            assert new._pending_images == [fresh]
        else:
            assert not new._pending_images
            send(input_type, fresh_id, fresh)
        send("text", fresh_id, "fresh caption")
        await _until(lambda: ("turn end", fresh_id) in notices())
        if queued:
            release.set()
            await _until(lambda: not manager._pending_visual_uploads)
        assert notices() == [("turn abandoned", "A"), ("turn end", fresh_id)]
        assert len(new.requests) == 1
        assert [_decode(image).width for image in _attached_b64(new.requests)] == [24]
        assert [p["text"] for p in new.requests[0][-1].content if p["type"] == "text"] == ["fresh caption"]
        assert not manager._request_staged_images and not new._pending_images
    finally:
        release.set()
        await _close((socket, endpoint))


@pytest.fixture
def startup_photos(monkeypatch):
    import base64
    from io import BytesIO
    from unittest.mock import Mock

    from PIL import Image

    from tests.unit.test_offline_reply_ownership import _bind_like_lifecycle, _client, _text, _wire_text_path

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", Mock())
    old, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager.session_ready = False
    manager._starting_session_count = 1
    new = _client()
    _bind_like_lifecycle(manager, new)
    new.script = [[_text("ok"), _text("", "stop")]]
    waiting = {}

    async def send(kind, data, **fields):
        if kind != "text":
            with Image.new("RGB", (data, data), "blue") as image, BytesIO() as output:
                image.save(output, "JPEG")
                data = "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")
        message = {
            "input_type": kind, "data": data, "request_id": "A",
            "_attachment_request_id": "socket:A", **fields,
        }
        if not await websocket_router._queue_visual_input(manager, message, waiting=waiting):
            await manager.stream_data(message)

    def replace_session():
        manager.session = new
        manager._starting_session_count = 0
        manager.session_ready = True

    return old, new, manager, send, replace_session


@pytest.mark.asyncio
@pytest.mark.parametrize("internal", [False, True])
@pytest.mark.parametrize(("kind", "outcome"), [
    ("user_image", "failed"), ("avatar_drop_image", "cancelled"),
    ("user_image", "shutdown"), ("user_image", "cooldown"), ("avatar_drop_image", "breaker"),
    ("screen", "failed"), ("camera", "breaker"), ("camera", "silent"),
    ("user_image", "fatal"), ("user_image", "error"),
])
async def test_dropped_photo_cannot_restart_on_caption(startup_photos, kind, outcome, internal, monkeypatch):
    from main_logic import core
    from tests.unit.test_offline_reply_ownership import _system

    old, new, manager, send, replace_session = startup_photos
    manager.session = None
    manager._starting_session_count = 0
    manager.start_session = AsyncMock()
    if outcome == "fatal":
        manager.session = object.__new__(core.OmniRealtimeClient)
        manager.session._fatal_error_occurred = True
        manager.session_ready = True
    elif outcome == "silent":
        manager.goodbye_silent = True
    elif outcome == "breaker":
        manager._session_start_circuit_open = True
    elif outcome == "cooldown":
        manager._emit_cooldown_turn_end_if_needed.return_value = True
    elif outcome == "cancelled":
        manager.start_session.side_effect = asyncio.CancelledError("session start operation retired")

    with monkeypatch.context() as patch:
        if internal:
            # A previously paired frame can also enter directly at dispatch.
            patch.setattr(manager, "stream_data", manager._process_stream_data_internal)
        if outcome in ("shutdown", "error"):
            error = asyncio.CancelledError if outcome == "shutdown" else RuntimeError
            manager.start_session.side_effect = error(outcome)
            with pytest.raises(error, match=outcome):
                await send(kind, 16)
        else:
            await send(kind, 16)
    assert manager.start_session.await_count == int(outcome in {"failed", "cancelled", "shutdown", "error"})

    manager.goodbye_silent = manager._session_start_circuit_open = False
    manager._emit_cooldown_turn_end_if_needed.return_value = False
    manager.session = None
    manager.session_ready = False
    manager.start_session = AsyncMock(side_effect=lambda *args, **kwargs: replace_session())
    await send("text", "old caption")
    manager.start_session.assert_not_awaited()
    assert not old.requests and not new.requests
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A")]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["user_image", "avatar_drop_image", "screen", "camera"])
async def test_first_photo_auto_starts_once_with_its_caption(startup_photos, kind):
    """The idle reset closes the session without telling the page, so a manual
    screenshot is the first thing to arrive and must reach the model too."""
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode

    old, new, manager, send, replace_session = startup_photos
    manager.session = None
    manager._starting_session_count = 0
    manager.start_session = AsyncMock(side_effect=lambda *args, **kwargs: replace_session())
    await send(kind, 16)
    await send("text", "caption")
    manager.start_session.assert_awaited_once()
    assert manager.start_session.await_args.kwargs["input_mode"] == "text"
    assert not old.requests and len(new.requests) == 1
    assert [_decode(image).width for image in _attached_b64(new.requests)] == [16]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["screen", "camera"])
async def test_caption_cannot_overtake_the_screenshot_that_restarts_the_session(
    startup_photos, monkeypatch, kind,
):
    """Through the socket loop: the caption arrives while the start and the decode are pending."""
    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64

    old, new, manager, _send, replace_session = startup_photos
    manager.session = None
    manager._starting_session_count = 0
    manager.cleanup = AsyncMock()

    async def start(*args, **kwargs):
        manager._starting_session_count = 1
        for _ in range(5):
            await asyncio.sleep(0)
        replace_session()
        # Startup schedules the replay of whatever was buffered meanwhile.
        manager._fire_task(manager._flush_pending_input_data())

    async def decode(data):
        # Longer than the caption needs to reach the model on its own.
        for _ in range(300):
            await asyncio.sleep(0)
        return data

    manager.start_session = AsyncMock(side_effect=start)
    monkeypatch.setattr(core, "process_screen_data", decode)
    frame = {"action": "stream_data", "request_id": "A"}
    socket = _TwoPhaseWebSocket([
        {**frame, "input_type": kind, "data": _png_b64(16, 16)},
        {**frame, "input_type": "text", "data": "caption"},
    ], [])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await _drain_until(lambda: bool(new.requests), attempts=5000)
    finally:
        socket.release.set()
        await endpoint
    manager.start_session.assert_awaited_once()
    assert not old.requests and len(new.requests) == 1
    assert [_decode(image).width for image in _attached_b64(new.requests)] == [16]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["screen", "camera"])
@pytest.mark.parametrize("live", [True, False])
async def test_unattached_frame_never_starts_a_session(startup_photos, kind, live):
    """A share frame, or a frame no message claims, still leaves her idle."""
    from tests.unit.test_offline_provider_frame_publish import _png_b64

    _old, _new, manager, _send, _ = startup_photos
    manager.session = None
    manager._starting_session_count = 0
    manager.start_session = AsyncMock()
    frame = {"input_type": kind, "data": _png_b64(16, 16)}
    if live:
        frame.update(live_share=True, request_id="A")
    await manager.stream_data(frame)
    manager.start_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_caption_waiting_for_input_lock_cannot_restart_after_screen_drop(startup_photos):
    from tests.unit.test_offline_reply_ownership import _system

    old, new, manager, send, _ = startup_photos
    manager.session = None
    manager._starting_session_count = 0
    manager.start_session = AsyncMock()
    async with asyncio.TaskGroup() as tasks:
        async with manager.input_cache_lock:
            tasks.create_task(send("screen", 16))
            tasks.create_task(send("text", "caption"))
            await asyncio.sleep(0)  # Both frames have paired before the screen is dropped.
    # Only the screenshot tried to start; its caption must not try again.
    manager.start_session.assert_awaited_once()
    assert not old.requests and not new.requests
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A")]


@pytest.mark.asyncio
async def test_cancelled_auto_start_does_not_retire_replayable_photo(startup_photos):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode

    old, new, manager, send, replace_session = startup_photos
    await send("user_image", 16)
    manager.session = None
    manager._starting_session_count = 0
    manager.start_session = AsyncMock(side_effect=asyncio.CancelledError("shutdown"))
    with pytest.raises(asyncio.CancelledError, match="shutdown"):
        await manager._process_stream_data_internal(
            manager.pending_input_data[0], on_dispatch_attempted=lambda: pytest.fail("not dispatched"),
        )
    replace_session()
    await manager._flush_pending_input_data()
    await send("text", "caption")
    assert not old.requests and len(new.requests) == 1
    assert [_decode(image).width for image in _attached_b64(new.requests)] == [16]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["screen", "camera", "user_image", "avatar_drop_image", "multi"])
@pytest.mark.parametrize("drain_first", [False, True])
async def test_starting_session_cannot_lose_a_scheduled_photo(startup_photos, kind, drain_first):
    from tests.unit.test_offline_reply_ownership import _system
    from tests.unit.test_terminal_control import _until

    old, new, manager, send, replace_session = startup_photos
    release = asyncio.Event()
    dispatch = manager.stream_after_attachments

    async def delayed(message, *args, **kwargs):
        # Only the first sibling reaches the startup buffer before replacement.
        if not (kind == "multi" and message["input_type"] == "screen"):
            await release.wait()
        await dispatch(message, *args, **kwargs)

    manager.stream_after_attachments = delayed
    try:
        if kind == "multi":
            await send("screen", 12)
            await send("user_image", 16)
            await _until(lambda: len(manager.pending_input_data) == 1)
        else:
            if kind in ("user_image", "avatar_drop_image"):
                await send("screen", 12, input_kind="image_only")
            await send(kind, 16)

        replace_session()
        if drain_first:
            release.set()
            await _until(lambda: not manager._pending_visual_uploads)
        await send("text", "old caption")
        assert not old.requests and not new.requests
        assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A")]
    finally:
        release.set()
        await asyncio.gather(*manager._pending_visual_uploads)
    await manager._flush_pending_input_data()
    assert not new._pending_images


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["screen", "camera", "user_image", "avatar_drop_image"])
@pytest.mark.parametrize("handoff", ["replaced", "starting", "aborted"])
async def test_photo_skipped_during_handoff_withdraws_its_caption(startup_photos, kind, handoff):
    from tests.unit.test_offline_reply_ownership import _system, _text
    from tests.unit.test_terminal_control import _until

    old, new, manager, send, replace_session = startup_photos
    # A new start has been claimed, but the previous client is still ready.
    manager.session_ready = True
    old.script = [[_text("ok"), _text("", "stop")]]
    await send(kind, 16)
    await _until(lambda: not getattr(manager, "_pending_visual_uploads", None))
    assert not manager.pending_input_data and not old._pending_images

    if handoff == "aborted":
        manager._starting_session_count = 0
    elif handoff == "starting":
        manager.session = new
        manager.session_ready = False
    else:
        replace_session()
    await send("text", "old caption")
    if handoff == "starting":
        replace_session()
        await manager._flush_pending_input_data()

    assert not old.requests and not new.requests
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A")]


@pytest.mark.asyncio
async def test_caption_skipped_during_handoff_releases_its_staged_photo(startup_photos):
    from tests.unit.test_offline_reply_ownership import _system

    old, new, manager, send, _ = startup_photos
    manager.session_ready = True
    manager._starting_session_count = 0
    await send("user_image", 16)
    assert len(old._pending_images) == 1

    manager._starting_session_count = 1
    await send("text", "old caption")
    assert not old.requests and not new.requests
    assert not old._pending_images and not manager._request_staged_images
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn abandoned", "A")]


@pytest.mark.asyncio
async def test_fully_buffered_photos_replay_together_after_startup_replacement(startup_photos):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode
    from tests.unit.test_offline_reply_ownership import _system
    from tests.unit.test_terminal_control import _until

    old, new, manager, send, replace_session = startup_photos
    await send("screen", 12)
    await send("user_image", 16)
    await send("text", "caption")
    await _until(lambda: len(manager.pending_input_data) == 3)
    # A replay deferred by another start must leave the whole request intact.
    manager.session_ready = True
    await manager._flush_pending_input_data()
    assert len(manager.pending_input_data) == 3
    replace_session()
    await manager._flush_pending_input_data()

    assert not old.requests and len(new.requests) == 1
    assert [_decode(image).width for image in _attached_b64(new.requests)] == [12, 16]
    assert [(m["data"], m["request_id"]) for m in _system(manager)] == [("turn end", "A")]
    assert not new._pending_images and not manager.pending_input_data


@pytest.mark.asyncio
@pytest.mark.parametrize("new_id", ["B", "A"])
@pytest.mark.parametrize("standalone", [False, True])
async def test_delayed_caption_releases_only_its_original_socket(monkeypatch, new_id, standalone):
    from unittest.mock import Mock

    from starlette.websockets import WebSocketState

    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_terminal_control import _LiveSocket, _close, _connect, _install, _until

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", Mock())
    session, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager.cleanup = AsyncMock()
    _install(monkeypatch, manager)
    old, new = _LiveSocket("chat", "page"), _LiveSocket("chat", "page")
    old.client_state = new.client_state = WebSocketState.CONNECTED
    slow, fresh, spare = (_png_b64(size, size) for size in (16, 24, 32))
    release, replying, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    focusing, resume = asyncio.Event(), asyncio.Event()
    pending_caption = []
    dispatch = manager.stream_after_attachments

    async def observe(message, *args, **kwargs):
        if message["input_type"] == "text":
            pending_caption.append(asyncio.current_task())
        return await dispatch(message, *args, **kwargs)

    async def validate(data):
        if data == slow:
            await release.wait()
        return data

    async def focus(text):
        if text == "old caption":
            focusing.set()
            await resume.wait()
        return False

    async def pause_reply():
        replying.set()
        await finish.wait()

    def send(socket, kind, request_id, data, **fields):
        socket.push({"action": "stream_data", "input_type": kind, "request_id": request_id, "data": data, **fields})

    def notices(socket):
        return [(m["data"], m.get("request_id")) for m in socket.frames() if m["type"] == "system"]

    manager.stream_after_attachments = observe
    monkeypatch.setattr(core, "process_screen_data", validate)
    session.script = [[_text("first "), pause_reply, _text("last"), _text("", "stop")], [_text("ok"), _text("", "stop")]]
    sockets = [(old, _connect(old))]
    try:
        await _until(lambda: manager.websocket is old)
        if standalone:
            manager._focus_inline_decision = focus
            send(old, "screen", "photo", slow, input_kind="image_only")
        else:
            send(old, "screen", "A", slow)
        send(old, "text", "A", "old caption")
        await _until(lambda: bool(pending_caption))

        # A reconnect replaces only the socket. Its active request may reuse A's wire ID.
        sockets.append((new, _connect(new)))
        await _until(lambda: manager.websocket is new)
        if standalone:
            # Every consumer waits for a standalone photo. Let it finish, then
            # hold the old text before submission so the new text can take over.
            release.set()
            await _until(focusing.is_set)
            assert session._pending_images == [slow]
        send(new, "user_image", "other", spare)
        send(new, "user_image", new_id, fresh)
        send(new, "text", new_id, "new caption")
        await _until(replying.is_set)
        release.set()
        resume.set()
        await asyncio.wait_for(pending_caption[0], 2)
        assert manager.session is session and manager._active_text_request_id == new_id
        assert session._pending_images == [spare]
        finish.set()
        await _until(lambda: ("turn end", new_id) in notices(new))
        assert len(session.requests) == 1
        expected = [16, 24] if standalone else [24]
        assert [_decode(image).width for image in _attached_b64(session.requests)] == expected

        send(new, "text", "other", "later")
        await _until(lambda: ("turn end", "other") in notices(new))
        assert [_decode(image).width for image in _attached_b64(session.requests[-1:])] == [32]
        assert not session._pending_images and not manager._request_staged_images
        assert (notices(old), notices(new)) == (
            [("turn abandoned", "A")], [("turn end", new_id), ("turn end", "other")],
        )
    finally:
        release.set()
        resume.set()
        finish.set()
        await _close(*sockets)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["theater", "CLAIMED", "UNSETTLED", "readonly", "handover", "visit"])
async def test_diverted_caption_retires_only_its_staged_and_validating_photos(monkeypatch, route):
    from unittest.mock import Mock

    from starlette.websockets import WebSocketState

    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_terminal_control import _LiveSocket, _close, _connect, _install, _until

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", Mock())
    session, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager.cleanup = AsyncMock()
    session.script = [[_text("ok"), _text("", "stop")] for _ in range(2)]
    staged, slow, other, standalone = (_png_b64(size, size) for size in (16, 20, 24, 32))
    validating, release = asyncio.Event(), asyncio.Event()

    async def validate(data):
        if data == slow:
            validating.set()
            await release.wait()
        return data

    monkeypatch.setattr(core, "process_screen_data", validate)
    ids = _install(monkeypatch, manager)
    socket = _LiveSocket("chat", "page")
    socket.client_state = WebSocketState.CONNECTED
    endpoint = _connect(socket)

    def send(kind, request_id, data, **fields):
        socket.push({"action": "stream_data", "input_type": kind, "request_id": request_id, "data": data, **fields})

    try:
        await _until(lambda: manager.websocket is socket)
        send("user_image", "B", other)
        send("user_image", "photo", standalone, input_kind="image_only")
        send("screen", "A", staged)
        send("camera", "A", slow)
        await _until(validating.is_set)
        assert session._pending_images == [other, standalone, staged]

        with monkeypatch.context() as patch:
            if route == "theater":
                patch.setattr(websocket_router, "_is_theater_blocking", lambda _name: True)
            elif route == "readonly":
                patch.setattr(websocket_router._terminals, "is_readonly", lambda _terminal: True)
            elif route == "handover":
                patch.setattr(websocket_router._terminals, "input_blocked", lambda _terminal, _frame: True)
            elif route == "visit":
                from main_routers.visit_router import display_socket
                patch.setattr(websocket_router, "_visit_owns_input", lambda _name: True)
                patch.setattr(display_socket, "refuse", AsyncMock())
            else:
                claim = external_route_registry.RouteClaim[route]
                patch.setattr(websocket_router, "route_external_stream_message", AsyncMock(return_value=claim))
            send("text", "A", "diverted")
            socket.push({"action": "ping"})
            await _until(lambda: {"type": "pong"} in socket.frames())

        # Cleanup must finish before disconnect and survive the late validation.
        before = [_decode(image).width for image in session._pending_images]
        release.set()
        await _until(lambda: not manager._pending_visual_uploads)
        after = [_decode(image).width for image in session._pending_images]
        assert (before, after) == ([24, 32], [24, 32])
        assert list(manager._request_staged_images) == [(f"{ids['Lan']}:B", other)]
        assert not session.requests

        for request_id, width in (("C", 32), ("B", 24)):
            send("text", request_id, "look")
            await _until(lambda rid=request_id: any(
                m.get("data") == "turn end" and m.get("request_id") == rid for m in socket.frames()
            ))
            assert [_decode(image).width for image in _attached_b64(session.requests[-1:])] == [width]
        assert not session._pending_images and not manager._request_staged_images
    finally:
        release.set()
        await _close((socket, endpoint))


@pytest.mark.asyncio
async def test_disconnect_retires_a_manual_photo_still_awaiting_its_caption(monkeypatch, visual_manager):
    socket = _TwoPhaseWebSocket([
        {"action": "stream_data", "input_type": "screen", "request_id": "A", "data": "synthetic"},
    ], [])
    sessions, _ = _install_protocol_endpoint(monkeypatch, manager=visual_manager, websocket=socket)
    release = asyncio.Event()
    validating, retired = [], []

    async def stream_data(message):
        validating.append(asyncio.current_task())
        await release.wait()

    visual_manager.stream_data = stream_data
    visual_manager.discard_text_attachments = retired.append
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await _drain_until(lambda: bool(validating))
        owner = f"{sessions['Lan']}:A"
        socket.release.set()
        await _drain_until(endpoint.done)
        assert visual_manager.cleanup_calls == 1
        assert retired == [owner]
    finally:
        release.set()
        socket.release.set()
        await endpoint
        await asyncio.gather(*validating, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("input_type", ["screen", "camera"])
@pytest.mark.parametrize("source", ["live", "tagged-live", "independent"])
async def test_background_visual_validation_does_not_hold_audio(
    monkeypatch, visual_manager, input_type, source,
):
    image = {"action": "stream_data", "input_type": input_type, "data": "synthetic"}
    if source == "independent":
        # A screenshot can carry a request ID in an offline voice session too.
        visual_manager.input_mode = "audio"
        visual_manager._asr_route_mode = "independent"
        image["request_id"] = "voice-shot"
    else:
        image["live_share"] = True
        if source == "tagged-live":
            # An explicit live_share marker wins over a correlation ID.
            image["request_id"] = "frame"
    socket = _TwoPhaseWebSocket([image, dict(_PCM_MESSAGE)], [])
    _install_protocol_endpoint(monkeypatch, manager=visual_manager, websocket=socket)
    release = asyncio.Event()
    tracked, processing = [], []
    audio_received = asyncio.Event()

    def track(task, *, captured_at):
        tracked.append((task, captured_at))
        return source == "independent"

    async def stream_data(message):
        if message["input_type"] == "audio":
            audio_received.set()
            return
        processing.append((asyncio.current_task(), message["_visual_input_ingress_time"]))
        await release.wait()

    visual_manager._track_independent_visual_validation_task = track
    visual_manager.stream_data = stream_data
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await _drain_until(audio_received.is_set)
        assert len(tracked) == 1 and tracked == processing
        assert not tracked[0][0].done()
    finally:
        release.set()
        socket.release.set()
        await endpoint
        await asyncio.gather(*(task for task, _ in tracked))


@pytest.mark.asyncio
async def test_second_non_voice_socket_does_not_reset_voice_connection(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [],
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )
    begins_mid_recording = [
        payload for name, payload in manager.calls if name == "begin"
    ]
    assert len(begins_mid_recording) == 1

    # A second window for the same character opens mid-recording and only
    # ever uses text chat: it must not claim the voice connection, so the
    # recording socket's lease/PCM state stays untouched.
    chat_socket = _EventWebSocket(
        [
            {"action": "start_session", "input_type": "text"},
            {"action": "ping"},
        ]
    )
    _same_page(chat_socket)
    await websocket_router.websocket_endpoint(chat_socket, "Lan")

    # Negative validation: no additional identity reset happened at accept
    # or on any non-voice message of the second socket.
    assert [
        payload for name, payload in manager.calls if name == "begin"
    ] == begins_mid_recording
    assert "authorize" not in [name for name, _payload in manager.calls]
    assert json.loads(chat_socket.sent_text[-1]) == {"type": "pong"}

    recording_socket.release.set()
    await recording_task


@pytest.mark.asyncio
async def test_reconnect_socket_claims_voice_connection_on_first_lease_sync(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    first_socket = _EventWebSocket([_LEASE_SYNC_MESSAGE, _PCM_MESSAGE])
    _same_page(first_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=first_socket,
    )

    await websocket_router.websocket_endpoint(first_socket, "Lan")
    # Reconnect: the frontend force-sends lease_sync on open, which is the
    # engagement that claims the new connection identity.
    reconnect_socket = _EventWebSocket([_LEASE_SYNC_MESSAGE])
    _same_page(reconnect_socket)
    await websocket_router.websocket_endpoint(reconnect_socket, "Lan")

    assert [name for name, _payload in manager.calls] == [
        "begin",
        "control",
        "stream_data",
        "begin",
        "control",
    ]
    begins = [payload for name, payload in manager.calls if name == "begin"]
    assert begins[0] != begins[1]


_IDLE_LEASE_SYNC_MESSAGE = {
    "action": "voice_input_control",
    "event": "lease_sync",
    "lease_generation": 1,
    "owner": "none",
    "hard_muted": False,
    "focus_suppressed": False,
    "engaged": False,
}
_ENGAGED_LEASE_SYNC_MESSAGE = {
    **_LEASE_SYNC_MESSAGE,
    "lease_generation": 2,
    "engaged": True,
}


@pytest.mark.asyncio
async def test_idle_auxiliary_socket_lease_sync_does_not_reset_recording(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PCM_MESSAGE],
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # A second /chat_full window opens mid-recording: its onopen handler
    # force-sends the passive snapshot (owner none, engaged false).
    auxiliary_socket = _EventWebSocket([_IDLE_LEASE_SYNC_MESSAGE])
    _same_page(auxiliary_socket)
    await websocket_router.websocket_endpoint(auxiliary_socket, "Lan")

    # Negative validation: the idle snapshot neither claims the voice
    # connection (no identity reset) nor is applied to the lease scope.
    call_names = [name for name, _payload in manager.calls]
    assert call_names.count("begin") == 1
    assert call_names.count("control") == 1
    assert manager.statuses == []

    # The recording socket keeps streaming PCM undisturbed.
    recording_socket.release.set()
    await recording_task
    call_names = [name for name, _payload in manager.calls]
    assert call_names.count("begin") == 1
    assert call_names.count("stream_data") == 2


@pytest.mark.asyncio
async def test_engaged_reconnect_lease_sync_still_claims_immediately(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    first_socket = _EventWebSocket([_ENGAGED_LEASE_SYNC_MESSAGE, _PCM_MESSAGE])
    _same_page(first_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=first_socket,
    )

    await websocket_router.websocket_endpoint(first_socket, "Lan")
    # Mid-recording reconnect: the replacement socket's first lease_sync is
    # stamped engaged: true (the window is still recording) and must claim
    # the new connection identity immediately, exactly as before.
    reconnect_socket = _EventWebSocket([_ENGAGED_LEASE_SYNC_MESSAGE])
    _same_page(reconnect_socket)
    await websocket_router.websocket_endpoint(reconnect_socket, "Lan")

    assert [name for name, _payload in manager.calls] == [
        "begin",
        "control",
        "stream_data",
        "begin",
        "control",
    ]
    begins = [payload for name, payload in manager.calls if name == "begin"]
    assert begins[0] != begins[1]


@pytest.mark.asyncio
async def test_second_terminal_starting_to_record_cannot_take_recording_over(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [],
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # Multi-terminal rule (2026-12-01): a window of another page is a
    # read-only terminal. Its idle snapshot and its engaged sync are both
    # dropped, so it can neither claim the identity nor take the recording
    # over; it has to ask for control first.
    takeover_socket = _TwoPhaseWebSocket(
        [_IDLE_LEASE_SYNC_MESSAGE, _ENGAGED_LEASE_SYNC_MESSAGE],
        [],
    )
    takeover_task = asyncio.create_task(
        websocket_router.websocket_endpoint(takeover_socket, "Lan")
    )
    await _drain_until(lambda: takeover_socket._delivered == 2)
    for _ in range(20):
        await asyncio.sleep(0)

    recording_socket.release.set()
    await recording_task
    takeover_socket.release.set()
    await takeover_task

    controls = [payload for name, payload in manager.calls if name == "control"]
    # Only the recording socket's own sync was dispatched.
    assert len(controls) == 1
    assert [name for name, _payload in manager.calls].count("begin") == 1
    assert recording_socket.closed is False


@pytest.mark.asyncio
async def test_idle_socket_that_starts_recording_claims_and_takes_over(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [],
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    # Both sockets belong to one page, so the second one takes over as before
    # the multi-terminal change; the read-only case is the test above.
    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # The auxiliary window opens idle (passive snapshot: no claim), then the
    # user starts recording there: refreshMicLease sends an engaged owner
    # sync, which claims the identity and takes the recording over.
    takeover_socket = _TwoPhaseWebSocket(
        [_IDLE_LEASE_SYNC_MESSAGE, _ENGAGED_LEASE_SYNC_MESSAGE],
        [],
    )
    _same_page(takeover_socket)
    takeover_task = asyncio.create_task(
        websocket_router.websocket_endpoint(takeover_socket, "Lan")
    )
    await _drain_until(
        lambda: [name for name, _payload in manager.calls].count("begin") == 2
    )

    recording_socket.release.set()
    await recording_task
    takeover_socket.release.set()
    await takeover_task

    controls = [payload for name, payload in manager.calls if name == "control"]
    # The idle snapshot was dropped: only the recording socket's sync and
    # the takeover socket's engaged sync were dispatched.
    assert len(controls) == 2
    assert controls[1]["generation"] == 2


@pytest.mark.asyncio
async def test_legacy_lease_sync_without_engaged_field_keeps_claiming(
    monkeypatch,
) -> None:
    # Older frontends never send `engaged`; even an owner-none snapshot must
    # keep the historical claim-on-first-control behavior (the gate is the
    # explicit engaged: false stamp, not the snapshot content).
    legacy_idle_sync = {
        "action": "voice_input_control",
        "event": "lease_sync",
        "lease_generation": 1,
        "owner": "none",
        "hard_muted": False,
        "focus_suppressed": False,
    }
    manager = _ProtocolManager()
    websocket = _EventWebSocket([legacy_idle_sync])
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert [name for name, _payload in manager.calls] == ["begin", "control"]


@pytest.mark.asyncio
async def test_stale_socket_after_voice_takeover_is_closed_without_reclaim(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    stale_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PCM_MESSAGE],
    )
    _same_page(stale_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=stale_socket,
    )

    stale_task = asyncio.create_task(
        websocket_router.websocket_endpoint(stale_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # A newer, still-open socket engages voice: takeover semantics stay as
    # today (newest engaging connection wins).
    takeover_socket = _TwoPhaseWebSocket([_LEASE_SYNC_MESSAGE], [])
    _same_page(takeover_socket)
    takeover_task = asyncio.create_task(
        websocket_router.websocket_endpoint(takeover_socket, "Lan")
    )
    await _drain_until(
        lambda: [name for name, _payload in manager.calls].count("begin") == 2
    )

    # The superseded socket's next message is stale-closed before dispatch:
    # its PCM never reaches the manager and it cannot re-claim the identity.
    stale_socket.release.set()
    await stale_task
    takeover_socket.release.set()
    await takeover_task

    assert stale_socket.closed is True
    call_names = [name for name, _payload in manager.calls]
    assert call_names.count("begin") == 2
    assert call_names.count("stream_data") == 1
    # The kick notice goes to the socket being closed, never to the window
    # that now owns the character.
    assert _SWITCHING_TERMINAL_STATUS in _statuses_sent_to(stale_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(takeover_socket)
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses


@pytest.mark.asyncio
async def test_binary_pcm_frame_claims_voice_connection_before_dispatch(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    websocket = _EventWebSocket([])
    websocket.events.insert(
        0,
        {
            "type": "websocket.receive",
            "bytes": struct.pack("<4sI2h", b"NEKO", 16_000, 1, -1),
        },
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    call_names = [name for name, _payload in manager.calls]
    assert call_names.index("begin") < call_names.index("stream_data")
    assert [
        payload for name, payload in manager.calls if name == "stream_data"
    ] == [
        {
            "action": "stream_data",
            "input_type": "audio",
            "sample_rate_hz": 16_000,
            "data": [1, -1],
        }
    ]


@pytest.mark.asyncio
async def test_recording_survives_readonly_text_socket_and_its_dropped_text(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    superseded_pcm = {
        "action": "stream_data",
        "input_type": "audio",
        "sample_rate_hz": 16_000,
        "data": [2, -2],
        "avatar_position": {"x": 1},
    }
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [superseded_pcm, _LEASE_SYNC_MESSAGE],
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # A chat window of another page opens mid-recording and tries to use it:
    # text session start plus a text message. Multi-terminal rule
    # (2026-12-01): that window is read-only, so both are dropped and the
    # recording socket stays the controller.
    chat_socket = _TwoPhaseWebSocket(
        [
            {"action": "start_session", "input_type": "text"},
            {
                "action": "stream_data",
                "input_type": "text",
                "data": "hello",
            },
            {"action": "ping"},
        ],
        [],
    )
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(
        lambda: any(
            json.loads(payload) == {"type": "pong"}
            for payload in chat_socket.sent_text
        )
    )

    recording_socket.release.set()
    await recording_task

    # The recording socket kept streaming through the ordinary dispatch (it
    # was never superseded): its later PCM and lease control both
    # dispatched, it was never stale-closed, and its disconnect tore the
    # session down at once.
    assert recording_socket.closed is False
    stream_payloads = [
        payload for name, payload in manager.calls if name == "stream_data"
    ]
    assert any(payload.get("data") == superseded_pcm["data"] for payload in stream_payloads)
    assert [name for name, _payload in manager.calls].count("control") == 2
    assert manager._avatar_position == {"x": 1}
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(recording_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(chat_socket)
    assert manager.cleanup_calls == 1

    # The read-only chat window's text never reached the manager.
    assert "start_session" not in [name for name, _payload in manager.calls]
    assert not any(
        payload.get("input_type") == "text" for payload in stream_payloads
    )
    assert [name for name, _payload in manager.calls].count("begin") == 1

    chat_socket.release.set()
    await chat_task
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
async def test_recording_survives_second_text_socket_and_its_text_message(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    superseded_pcm = {
        "action": "stream_data",
        "input_type": "audio",
        "sample_rate_hz": 16_000,
        "data": [2, -2],
        "avatar_position": {"x": 1},
    }
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [superseded_pcm, _LEASE_SYNC_MESSAGE],
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    # Both sockets belong to one page, so the second one takes over as before
    # the multi-terminal change; the read-only case is the test above.
    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # A chat window opens mid-recording, takes over the global session_id
    # AND actually uses it: text session start plus a text message.
    chat_socket = _TwoPhaseWebSocket(
        [
            {"action": "start_session", "input_type": "text"},
            {
                "action": "stream_data",
                "input_type": "text",
                "data": "hello",
            },
            {"action": "ping"},
        ],
        [],
    )
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(
        lambda: any(
            json.loads(payload) == {"type": "pong"}
            for payload in chat_socket.sent_text
        )
    )

    # Negative validation: the superseded voice dispatch must not touch
    # non-voice manager state even when the frame carries avatar_position
    # (the normal dispatch path would overwrite this sentinel).
    sentinel = object()
    manager._avatar_position = sentinel

    recording_socket.release.set()
    await recording_task

    # The recording socket kept streaming: its post-takeover PCM and lease
    # control both dispatched, and it was never stale-closed.
    assert recording_socket.closed is False
    stream_payloads = [
        payload for name, payload in manager.calls if name == "stream_data"
    ]
    assert superseded_pcm in stream_payloads
    assert [name for name, _payload in manager.calls].count("control") == 2
    assert manager._avatar_position is sentinel
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(recording_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(chat_socket)

    # The chat window's text takeover worked unchanged: text session started
    # and its text message dispatched, without ever claiming voice.
    assert "start_session" in [name for name, _payload in manager.calls]
    assert any(
        payload.get("input_type") == "text" for payload in stream_payloads
    )
    assert [name for name, _payload in manager.calls].count("begin") == 1

    chat_socket.release.set()
    await chat_task
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
async def test_recording_survives_chat_window_open_and_close(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PCM_MESSAGE],
    )
    session_ids, _route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # The chat window opens AND closes again: its disconnect must NOT run the
    # manager-wide teardown (which would end the session/ASR the recording
    # runs on). Instead the global identity is handed back to the still-open
    # voice socket and teardown is deferred to that socket's own disconnect.
    chat_socket = _EventWebSocket([{"action": "ping"}])
    _same_page(chat_socket)
    await websocket_router.websocket_endpoint(chat_socket, "Lan")
    # Negative validation: no end_session/websocket-clearing cleanup ran.
    assert manager.cleanup_calls == 0
    # Manager websocket sanity: statuses/responses now reach the recorder.
    assert manager.websocket is recording_socket
    # The recorder is the current socket again, so its later disconnect
    # performs the full teardown instead of leaking the session.
    assert "Lan" in session_ids

    recording_socket.release.set()
    await recording_task

    assert recording_socket.closed is False
    assert [
        payload for name, payload in manager.calls if name == "stream_data"
    ] == [_PCM_MESSAGE, _PCM_MESSAGE]
    # The voice-owning socket's own disconnect still tears down fully.
    assert manager.cleanup_calls == 1
    assert "Lan" not in session_ids


@pytest.mark.asyncio
async def test_chat_close_hands_identity_back_and_recording_keeps_dispatching(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PCM_MESSAGE, _PCM_MESSAGE],
    )
    session_ids, _route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # The chat window takes over the global session_id, actually uses it for
    # text, then disconnects while the recording is still live.
    chat_socket = _EventWebSocket(
        [
            {"action": "start_session", "input_type": "text"},
            {"action": "ping"},
        ]
    )
    _same_page(chat_socket)
    await websocket_router.websocket_endpoint(chat_socket, "Lan")

    # Negative validation: the manager-wide teardown (end_session + websocket
    # clearing) must NOT have run — the recorder's session/ASR survive.
    assert manager.cleanup_calls == 0
    assert manager.websocket is recording_socket
    assert "Lan" in session_ids

    recording_socket.release.set()
    await recording_task

    # PCM kept dispatching after the chat window closed and the recorder was
    # never stale-closed.
    assert recording_socket.closed is False
    assert [
        payload for name, payload in manager.calls if name == "stream_data"
    ] == [_PCM_MESSAGE, _PCM_MESSAGE, _PCM_MESSAGE]
    # The voice-owning socket's own disconnect performs the full teardown.
    assert manager.cleanup_calls == 1
    assert "Lan" not in session_ids


@pytest.mark.asyncio
async def test_controller_recorder_leaving_first_tears_down_once(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PCM_MESSAGE],
    )
    session_ids, _route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(lambda: bool(chat_socket.sent_text))

    # Multi-terminal rule (2026-12-01): the chat window of another page is
    # read-only, so the recorder is still the controller. It leaves FIRST and
    # its disconnect runs the full manager teardown at once (no superseded
    # path, so no separate lease revoke is needed).
    recording_socket.release.set()
    await recording_task
    assert manager.cleanup_calls == 1
    assert [name for name, _payload in manager.calls if name == "revoke"] == []
    assert "Lan" not in session_ids

    # The read-only chat window's later disconnect tears nothing down again.
    chat_socket.release.set()
    await chat_task
    assert manager.cleanup_calls == 1
    assert "Lan" not in session_ids
    assert manager.websocket is recording_socket


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "original", "both", "successor", "during", "cancel", "error", "reclaimed", "resync", "resync_disconnect",
])
async def test_fixed_recorder_demotion_releases_only_its_connection(monkeypatch, case):
    from unittest.mock import Mock
    from uuid import uuid4
    from tests.unit.test_terminal_control import _LiveSocket

    monkeypatch.setattr(websocket_router, "_voice_connection_sockets", {})
    uid = "a" * 32

    def host():
        manager = _ProtocolManager()
        manager.lanlan_name = "Lan"
        manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": uid}}}
        manager.input_mode = "text"
        manager._clear_voice_input_websocket = Mock()
        return manager

    page = _LiveSocket()
    page.push(_LEASE_SYNC_MESSAGE)
    page.push(_PCM_MESSAGE)
    page.query_params = {"character_uid": uid, "tid": "fixed", "pid": "page"}
    old = host()
    ids, _ = _install_protocol_endpoint(monkeypatch, manager=old, websocket=page)
    sessions = {"Lan": old}
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: sessions)
    task = asyncio.create_task(websocket_router.websocket_endpoint(page, "Lan"))
    new = None
    try:
        await _drain_until(lambda: any(action == "stream_data" for action, _ in old.calls))
        connection = str(ids["Lan"])
        assert old._voice_lease_connection_id == connection
        old.websocket = None
        current = sessions["Lan"] = host()
        current.websocket = page
        if case in {"both", "during", "cancel", "error"}:
            current._begin_voice_input_connection(connection)
        if case == "successor":
            current._begin_voice_input_connection("headset")
        if case == "reclaimed":
            old._begin_voice_input_connection("headset")
        if case.startswith("resync"):
            page.push(_LEASE_SYNC_MESSAGE)
            if case == "resync_disconnect":
                # No scheduling opportunity between the last frame and close.
                page.hang_up()
                await asyncio.wait_for(task, 2)
                assert ("begin", connection) in current.calls
                assert not old._voice_lease_connection_id and current.cleanup_calls == 1
                return
            await _drain_until(lambda: current._voice_lease_connection_id == connection)
        reader = _TwoPhaseWebSocket([], [])
        reader.query_params = {"character_uid": uid, "tid": "new", "pid": "new"}
        roster = terminal_control._rosters["Lan"]
        new = terminal_control.admit("Lan", reader, uuid4(), session_id_map=ids, session_manager=sessions)
        revoke = old._revoke_voice_input_connection

        async def release(connection_id):
            released = await revoke(connection_id)
            await asyncio.sleep(0)
            if case == "during":
                current._begin_voice_input_connection("headset")
            elif case == "cancel":
                raise asyncio.CancelledError
            elif case == "error":
                raise RuntimeError("synthetic failure after release")
            return released

        old._revoke_voice_input_connection = release
        change = terminal_control._switch(roster, new, old=roster.holder)
        if case == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await change
        else:
            assert await change
        assert old._voice_lease_connection_id == ("headset" if case == "reclaimed" else "")
        assert current._voice_lease_connection_id == ("headset" if case in {"successor", "during"} else "")
        if case == "successor":
            current._clear_voice_input_websocket.assert_not_called()
        assert current.websocket is reader and ids["Lan"] == new.session_uuid
        assert "Lan" not in websocket_router._voice_connection_sockets
        assert not old.cleanup_calls and not current.cleanup_calls
    finally:
        page.hang_up()
        try:
            await asyncio.wait_for(task, 2)
        finally:
            # This manually admitted terminal has no endpoint to detach its
            # queue if send_text wins the race with pump cancellation.
            if new is not None:
                pump = new.pump
                terminal_control.depart(new, reserve_reconnect=False)
                if pump is not None:
                    await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("handoff", ["none", "display", "new_lease", "during_revoke", "replacement", "same_uid"])
async def test_expired_fixed_recorder_releases_only_its_own_voice(monkeypatch, handoff):
    uid = "a" * 32
    manager = _ProtocolManager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": uid}}}
    manager.cleanup = AsyncMock()
    original = manager.session
    recorder = _TwoPhaseWebSocket([_LEASE_SYNC_MESSAGE, _PCM_MESSAGE], [])
    recorder.query_params = {"character_uid": uid, "tid": "fixed", "pid": "recording"}
    recorder.close = AsyncMock()
    ids, _ = _install_protocol_endpoint(monkeypatch, manager=manager, websocket=recorder)
    sessions = {"Lan": manager}
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: sessions)
    task = asyncio.create_task(websocket_router.websocket_endpoint(recorder, "Lan"))
    try:
        await _drain_until(lambda: any(action == "stream_data" for action, _ in manager.calls))
        connection = str(ids["Lan"])
        assert manager._voice_lease_connection_id == connection
        # A refresh with a missing or duplicate UID keeps the active manager
        # but detaches its fixed page before the disconnect reaches the router.
        manager._window_registry_uid = None
        manager.websocket = None
        terminal_control.expire_mismatched_windows("Lan", manager)
        await _drain_until(lambda: recorder.close.await_count == 1)
        successor = object()
        if handoff == "display":
            ids["Lan"] = "display"
            manager.websocket = successor
        elif handoff == "new_lease":
            manager._begin_voice_input_connection("next")
        elif handoff == "during_revoke":
            revoke = manager._revoke_voice_input_connection

            async def replace(connection_id):
                released = await revoke(connection_id)
                manager.session = successor
                return released

            manager._revoke_voice_input_connection = replace
        elif handoff in {"replacement", "same_uid"}:
            other = sessions["Lan"] = _ProtocolManager()
            other.lanlan_name = "Lan"
            other.character_basic_config = manager.character_basic_config if handoff == "same_uid" else {}
            other._begin_voice_input_connection("another")
            other._clear_voice_input_websocket = lambda: pytest.fail("cleared the successor's voice socket")
        recorder.release.set()
        await asyncio.wait_for(task, 2)
        assert manager._voice_lease_connection_id == ("next" if handoff == "new_lease" else "")
        if handoff in {"none", "replacement", "same_uid"}:
            manager.cleanup.assert_awaited_once_with(expected_websocket=recorder, expected_session=original)
        else:
            manager.cleanup.assert_not_awaited()
        if handoff in {"replacement", "same_uid"}:
            assert other.cleanup_calls == 0 and other._voice_lease_connection_id == "another"
    finally:
        recorder.release.set()
        await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "none", "manager", "session", "page", "microphone", "late_binding", "handover", "handover_replaced",
    "idle", "idle_start", "idle_lease", "idle_generation", "idle_page",
])
async def test_fixed_page_text_disconnect_after_recorder_rebuild(monkeypatch, change):
    monkeypatch.setattr(websocket_router, "_voice_connection_sockets", {})
    uid = "a" * 32
    page = _TwoPhaseWebSocket([_LEASE_SYNC_MESSAGE, _PCM_MESSAGE], [])
    page.query_params = {"character_uid": uid, "tid": "fixed", "pid": "page"}

    def host():
        manager = _ProtocolManager()
        manager.lanlan_name = "Lan"
        manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": uid}}}
        manager.cleanup = AsyncMock()
        return manager

    original = host()
    ids, _ = _install_protocol_endpoint(monkeypatch, manager=original, websocket=page)
    sessions = {"Lan": original}
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: sessions)
    task = asyncio.create_task(websocket_router.websocket_endpoint(page, "Lan"))
    try:
        await _drain_until(lambda: any(action == "stream_data" for action, _ in original.calls))
        assert original._voice_lease_connection_id == str(ids["Lan"])
        original.websocket = None
        text = sessions["Lan"] = host()
        if change.startswith("idle"):
            successor = _TwoPhaseWebSocket([], [])
            text.session = None
            text._session_generation = 0
            text.websocket_lock = asyncio.Lock()
        else:
            text.input_mode = "text"
        session = text.session
        if change != "late_binding":
            text.websocket = page
        if change.startswith("handover"):
            text.input_mode = "audio"
            headset = _TwoPhaseWebSocket([], [])
            text._begin_voice_input_connection("headset")
            websocket_router._voice_connection_sockets["Lan"] = ("headset", headset)
        revoke = original._revoke_voice_input_connection

        async def during_release(connection_id):
            released = await revoke(connection_id)
            await asyncio.sleep(0)
            if change == "manager":
                sessions["Lan"] = host()
                sessions["Lan"].websocket = page
            elif change == "session":
                text.session = object()
            elif change == "page":
                text.websocket = object()
            elif change == "microphone":
                text._begin_voice_input_connection("next")
            elif change == "late_binding":
                text.websocket = page
            elif change == "handover_replaced":
                text._begin_voice_input_connection("later")
                ids["Lan"] = "later"
            elif change == "idle_start":
                text._starting_session_count = 1
            elif change == "idle_lease":
                text._begin_voice_input_connection("next")
            elif change == "idle_generation":
                text._session_generation += 1
            elif change == "idle_page":
                text.websocket = successor
            return released

        original._revoke_voice_input_connection = during_release
        page.release.set()
        await asyncio.wait_for(task, 2)
        assert not original._voice_lease_connection_id
        if change == "none":
            text.cleanup.assert_awaited_once_with(expected_websocket=page, expected_session=session)
        else:
            text.cleanup.assert_not_awaited()
            sessions["Lan"].cleanup.assert_not_awaited()
        if change == "handover":
            assert ids["Lan"] == "headset" and text.websocket is headset
        elif change == "handover_replaced":
            assert ids["Lan"] == "later" and text.websocket is not headset
        elif change == "idle":
            assert text.websocket is None
        elif change.startswith("idle"):
            assert text.websocket is (successor if change == "idle_page" else page)
    finally:
        page.release.set()
        await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "pending", "published", "finished", "other_page", "other_start", "other_session", "other_manager",
    "other_record", "new_display", "new_microphone", "reconnected",
    "reserved", "before_mode", "reserved_replaced", "reserved_reconnect", "stale_generation",
])
async def test_fixed_page_disconnect_during_rebuilt_text_start(monkeypatch, change):
    from dataclasses import replace
    from tests.unit.session_handoff_harness import ProviderClient, make_full_manager

    monkeypatch.setattr(websocket_router, "_voice_connection_sockets", {})
    uid = "a" * 32
    page = _TwoPhaseWebSocket([_LEASE_SYNC_MESSAGE, _PCM_MESSAGE], [])
    page.query_params = {"character_uid": uid, "tid": "fixed", "pid": "page"}
    original = _ProtocolManager()
    original.cleanup = AsyncMock()
    original.lanlan_name = "Lan"
    original.character_basic_config = {"Lan": {"_reserved": {"character_uid": uid}}}
    ids, _ = _install_protocol_endpoint(monkeypatch, manager=original, websocket=page)
    sessions = {"Lan": original}
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: sessions)
    text, _, _ = await make_full_manager(monkeypatch)
    text.lanlan_name = "Lan"
    text.character_basic_config = original.character_basic_config
    text._window_initial_uid = uid
    # Exercise real start ownership, revocation and unbinding. Physical
    # retirement is outside this routing test.
    text.end_session = AsyncMock()
    task = asyncio.create_task(websocket_router.websocket_endpoint(page, "Lan"))
    operation = None
    try:
        await _drain_until(lambda: any(action == "stream_data" for action, _ in original.calls))
        assert original._voice_lease_connection_id == str(ids["Lan"])
        original.websocket = None
        sessions["Lan"] = text
        text.websocket = page
        # start_session reserves the next generation before handoff and
        # changes the inherited audio mode only later in prepare_runtime.
        reserved = change.startswith("reserved")
        if not reserved and change != "before_mode":
            text.input_mode = "text"
        operation, token = text._claim_start_operation(
            object() if change == "other_page" else page, "start", "text", asyncio.get_running_loop().time() + 15,
            advance_generation=not reserved,
        )
        if change == "stale_generation":
            text._session_generation += 1
        assert text.session is None
        connecting = ProviderClient()
        if change in {"published", "finished", "other_record"}:
            record = text._register_connection(connecting)
            assert record.operation is operation
        successor = _TwoPhaseWebSocket([], [])
        revoke = original._revoke_voice_input_connection
        valid_at_revoke = None

        async def during_release(connection_id):
            nonlocal valid_at_revoke
            valid_at_revoke = operation.valid
            released = await revoke(connection_id)
            await asyncio.sleep(0)
            if change in {"published", "finished", "other_record"}:
                text.session = connecting
                if change == "finished":
                    operation.finished.set()
                elif change == "other_record":
                    record.operation = replace(operation, request_id="other")
            elif change == "other_start":
                text._start_operation = replace(operation, request_id="new")
            elif change in {"reserved_replaced", "reserved_reconnect"}:
                ids["Lan"] = "successor"
                text.websocket = successor
                text._voice_lease_connection_id = "successor"
                if change == "reserved_replaced":
                    text._start_operation = replace(operation, request_id="new", websocket=successor, valid=True)
            elif change == "other_session":
                text.session = object()
            elif change == "other_manager":
                sessions["Lan"] = original
            elif change == "new_display":
                text.websocket = object()
            elif change == "new_microphone":
                text._voice_lease_connection_id = "other"
            elif change == "reconnected":
                ids["Lan"] = "new"
            return released

        original._revoke_voice_input_connection = during_release
        page.release.set()
        await asyncio.wait_for(task, 2)
        assert not original._voice_lease_connection_id
        if reserved or change == "before_mode":
            # prepare_runtime must not restore the dead page after a reconnect.
            assert valid_at_revoke is False
        if reserved or change in {"pending", "published", "finished", "before_mode"}:
            assert operation.finished.is_set() or not operation.valid
            expected = connecting if change in {"published", "finished"} else None
            text.end_session.assert_awaited_once_with(
                by_server=True, expected_session=expected, reset_starting_count=True,
            )
            if change in {"reserved_replaced", "reserved_reconnect"}:
                assert text.websocket is successor
                assert text._voice_lease_connection_id == "successor"
                if change == "reserved_replaced":
                    assert text._start_operation.valid
            else:
                assert text.websocket is None
        else:
            text.end_session.assert_not_awaited()
            assert text._start_operation.valid and text.websocket is not None
    finally:
        if operation is not None:
            text._finish_start_operation(operation, token)
        page.release.set()
        await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_chat_close_after_recorder_left_still_tears_down(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PCM_MESSAGE],
    )
    session_ids, _route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    # Both sockets belong to one page, so the second one takes over as before
    # the multi-terminal change; the read-only case is the test above.
    _same_page(recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(lambda: bool(chat_socket.sent_text))

    # The recorder leaves FIRST (while superseded): no teardown yet — the
    # chat window still owns the manager going forward.
    recording_socket.release.set()
    await recording_task
    assert manager.cleanup_calls == 0
    # Codex P2: teardown is correctly skipped, but the dead socket's voice
    # lease must still be revoked. Left armed it holds the realtime dispatch
    # pause its turn took (no final can arrive to release it), which parks the
    # arbiter worker before dequeuing and silently hangs every later response
    # on the session the chat window is still using.
    revoked = [name for name, _payload in manager.calls if name == "revoke"]
    assert revoked == ["revoke"]
    assert manager._voice_lease_connection_id == ""

    # The chat window's later disconnect must not defer to the departed
    # recorder: the stale voice registration is gone, so the full manager
    # teardown runs and the session cannot leak.
    chat_socket.release.set()
    await chat_task
    assert manager.cleanup_calls == 1
    assert "Lan" not in session_ids
    assert manager.websocket is chat_socket


@pytest.mark.asyncio
async def test_superseded_voice_socket_control_rejection_goes_to_own_socket(
    monkeypatch,
) -> None:
    manager = _ProtocolManager(control_result=False)
    recording_socket = _TwoPhaseWebSocket(
        [_PCM_MESSAGE],
        [_LEASE_SYNC_MESSAGE],
    )
    _same_page(recording_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(lambda: bool(chat_socket.sent_text))

    recording_socket.release.set()
    await recording_task

    # The rejection is delivered on the superseded socket itself, not via
    # manager.send_status (whose websocket the chat window now owns).
    rejected = {
        "code": "VOICE_INPUT_CONTROL_REJECTED",
        "details": {"reason": "invalid_or_stale_control"},
    }
    assert rejected not in manager.statuses
    own_socket_statuses = [
        json.loads(json.loads(payload)["message"])
        for payload in recording_socket.sent_text
        if json.loads(payload).get("type") == "status"
    ]
    assert rejected in own_socket_statuses

    chat_socket.release.set()
    await chat_task


@pytest.mark.asyncio
async def test_superseded_voice_socket_non_voice_message_is_still_closed(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [{"action": "start_session", "input_type": "audio"}],
    )
    _same_page(recording_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(lambda: bool(chat_socket.sent_text))

    recording_socket.release.set()
    await recording_task

    # Voice ownership only shields voice-path messages: an audio-mode
    # start_session stays on newest-socket-wins and stale-closes the socket
    # before any authorization or session start.
    assert recording_socket.closed is True
    assert "authorize" not in [name for name, _payload in manager.calls]
    assert "start_session" not in [name for name, _payload in manager.calls]
    # The kick notice goes to the socket being closed, never to the window
    # that now owns the character.
    assert _SWITCHING_TERMINAL_STATUS in _statuses_sent_to(recording_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(chat_socket)
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses

    chat_socket.release.set()
    await chat_task


@pytest.mark.asyncio
async def test_superseded_recorder_pause_ends_the_session_without_a_stale_close(
    monkeypatch,
) -> None:
    # Codex P2. stopRecording() emits the lease release and THEN pause_session
    # from the same socket. Only the first half was voice-path, so the pause
    # fell through to the global-identity check and stale-closed the recorder:
    # the user stopped the microphone and got a character-switch teardown plus
    # a 3s reconnect that re-steals the identity, while the provider session
    # stayed alive because end_session never ran.
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        # Both halves of the real stopRecording(), in wire order: the lease
        # release does NOT clear _voice_lease_connection_id (only a disconnect
        # or a blocked-route revoke does), so the socket still owns voice when
        # the pause lands right behind it.
        [_LEASE_RELEASE_MESSAGE, _PAUSE_SESSION_MESSAGE],
    )
    _same_page(recording_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(lambda: bool(chat_socket.sent_text))

    recording_socket.release.set()
    await recording_task
    await _drain_until(
        lambda: "end_session" in [name for name, _payload in manager.calls]
    )

    # The stop reaches the session it owns, and the socket is never told it
    # lost a character switch it was not part of.
    assert manager.active_session_is_idle is True
    assert recording_socket.closed is False
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(recording_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(chat_socket)

    call_names = [name for name, _payload in manager.calls]
    # The lease release still applies -- that is how the backend learns the
    # audio route is free -- and the pause must reach its own branch, never the
    # stream_data tail of _dispatch_voice_message_while_superseded. Reordering
    # that branch below the game-route check would feed a pause_session to
    # stream_data() silently; only the PCM frame may reach it.
    assert call_names.count("control") == 2
    assert ("stream_data", _PAUSE_SESSION_MESSAGE) not in manager.calls
    assert call_names.count("stream_data") == 1

    chat_socket.release.set()
    await chat_task


@pytest.mark.asyncio
async def test_superseded_recorder_pause_does_not_end_a_newer_text_session(
    monkeypatch,
) -> None:
    # Codex P2. Holding the lease does not prove the live session is still ours.
    # A newer socket's text start installs self.session well BEFORE
    # _start_independent_asr_if_enabled revokes this lease, so a pause arriving
    # inside that window still satisfies _owns_voice_connection() and used to
    # fire an UNGATED end_session() against the text session just installed --
    # the exact CHARACTER_LEFT teardown 7b56afa9 removed from the frontend.
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_LEASE_RELEASE_MESSAGE, _PAUSE_SESSION_MESSAGE],
    )
    _same_page(recording_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(lambda: bool(chat_socket.sent_text))

    # The newer window's text start is in flight: input_mode has flipped and its
    # session is installed, but the lease revoke has not landed yet.
    manager.input_mode = "text"
    manager.session = object()

    recording_socket.release.set()
    await recording_task

    call_names = [name for name, _payload in manager.calls]
    assert "end_session" not in call_names
    # Still not a character switch -- the recorder keeps its socket either way.
    assert recording_socket.closed is False
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(recording_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(chat_socket)

    chat_socket.release.set()
    await chat_task


@pytest.mark.asyncio
async def test_pause_from_a_socket_that_lost_voice_is_still_a_character_switch(
    monkeypatch,
) -> None:
    # The pause exemption is scoped to "this socket still holds voice". Once a
    # NEWER socket has claimed the identity, newest-wins applies again and the
    # old socket's pause is an ordinary stale action -- otherwise classifying
    # pause_session as voice-path would quietly keep every superseded socket
    # alive, and let it end a session that is no longer its own.
    manager = _ProtocolManager()
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [_PAUSE_SESSION_MESSAGE],
    )
    _same_page(recording_socket)
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=recording_socket,
    )

    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )

    # A newer socket ENGAGES voice, moving _voice_lease_connection_id.
    takeover_socket = _TwoPhaseWebSocket([_LEASE_SYNC_MESSAGE], [])
    _same_page(takeover_socket)
    takeover_task = asyncio.create_task(
        websocket_router.websocket_endpoint(takeover_socket, "Lan")
    )
    await _drain_until(
        lambda: [name for name, _payload in manager.calls].count("begin") == 2
    )

    recording_socket.release.set()
    await recording_task

    assert recording_socket.closed is True
    assert "end_session" not in [name for name, _payload in manager.calls]
    # The kick notice goes to the socket being closed, never to the window
    # that now owns the character.
    assert _SWITCHING_TERMINAL_STATUS in _statuses_sent_to(recording_socket)
    assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(takeover_socket)
    assert _SWITCHING_TERMINAL_STATUS not in manager.statuses

    takeover_socket.release.set()
    await takeover_task


@pytest.mark.asyncio
async def test_replaced_socket_cannot_authorize_or_start_audio(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [{"action": "start_session", "input_type": "audio"}]
    )
    session_ids, _route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )
    original_receive = websocket.receive

    async def _replace_connection_before_dispatch() -> dict:
        event = await original_receive()
        if event.get("type") == "websocket.receive":
            session_ids["Lan"] = object()
        return event

    websocket.receive = _replace_connection_before_dispatch

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert "authorize" not in [name for name, _payload in manager.calls]
    assert "start_session" not in [name for name, _payload in manager.calls]
    assert websocket.closed is True


@pytest.mark.asyncio
async def test_each_start_task_keeps_its_own_voice_handshake_overrides(
    monkeypatch,
) -> None:
    manager = _DeferredHandshakeManager()
    websocket = _EventWebSocket(
        [
            {
                "action": "start_session",
                "input_type": "text",
                "independent_asr_enabled": False,
                "voice_input_resource_optimization_enabled": True,
            },
            {
                "action": "start_session",
                "input_type": "text",
                "independent_asr_enabled": True,
                "voice_input_resource_optimization_enabled": False,
            },
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )
    deferred: list[object] = []
    monkeypatch.setattr(websocket_router, "_fire_task", deferred.append)

    await websocket_router.websocket_endpoint(websocket, "Lan")
    await asyncio.gather(*deferred)

    assert manager.started_overrides == [
        (False, True),
        (True, False),
    ]


@pytest.mark.asyncio
async def test_start_session_forwards_normalized_provider_preference_handshake(
    monkeypatch,
) -> None:
    manager = _ProtocolManager()
    shared_values: list[object] = []
    manager.set_independent_asr_provider_preference_handshake = (
        shared_values.append
    )
    websocket = _EventWebSocket(
        [
            {
                "action": "start_session",
                "input_type": "text",
                "independent_asr_provider_preference": "faster_whisper",
            },
            {
                "action": "start_session",
                "input_type": "text",
                "independent_asr_provider_preference": "qwen",
            },
            {"action": "start_session", "input_type": "text"},
        ]
    )
    _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )
    deferred: list[object] = []
    monkeypatch.setattr(websocket_router, "_fire_task", deferred.append)

    await websocket_router.websocket_endpoint(websocket, "Lan")
    await asyncio.gather(*deferred)

    starts = [kwargs for name, kwargs in manager.calls if name == "start_session"]
    # Accepted value passes through, a malformed one becomes "auto", and an
    # absent field (older frontend / non-authoritative window) stays None so
    # the persisted setting decides.
    assert [kwargs["provider_preference_override"] for kwargs in starts] == [
        "faster_whisper",
        "auto",
        None,
    ]
    assert shared_values == ["faster_whisper", "qwen", None]


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['{', 'null', '[]', '123', '"x"'])
async def test_bad_json_frame_does_not_disconnect_and_valid_frame_resets_budget(monkeypatch, text):
    manager = _ProtocolManager()
    socket = _EventWebSocket([])
    # Repeated bursts of nine bad frames with valid messages between them must
    # survive; raw user data must not be passed to lifecycle logging.
    socket.events = ([{'type': 'websocket.receive', 'text': text}] * 9
                     + [{'type': 'websocket.receive', 'text': '{}'}]) * 2
    socket.events.append({'type': 'websocket.disconnect', 'code': 1000})
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    await websocket_router.websocket_endpoint(socket, 'Lan')
    assert not socket.closed
    assert not any('SERVER_ERROR' in item for item in socket.sent_text)


@pytest.mark.asyncio
@pytest.mark.parametrize('text_only', [False, True])
async def test_bad_frame_budget_applies_to_both_receive_apis(monkeypatch, text_only):
    manager = _ProtocolManager()
    socket = _EventWebSocket([])
    socket.events = [{'type': 'websocket.receive', 'text': 'null'}] * 20
    codes = []
    async def close(code=1000):
        codes.append(code)
        socket.closed = True
    socket.close = close
    if text_only:
        async def receive_text():
            return socket.events.pop(0)['text']
        socket.receive = None
        socket.receive_text = receive_text
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    await websocket_router.websocket_endpoint(socket, 'Lan')
    assert codes == [1008]
    assert len(socket.events) == 10


@pytest.mark.asyncio
@pytest.mark.parametrize('owns_voice', [False, True])
async def test_bad_frame_uses_voice_identity_and_stale_terminal_notice(monkeypatch, owns_voice):
    manager = _ProtocolManager()
    socket = _EventWebSocket([])
    session_ids, _ = _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    received_claim = False
    async def receive():
        nonlocal received_claim
        if not received_claim:
            received_claim = True
            return {'type': 'websocket.receive', 'text': json.dumps(_LEASE_SYNC_MESSAGE)}
        if socket.events:
            socket.events.clear()
            old_id = session_ids['Lan']
            session_ids['Lan'] = 'new-window'
            manager._voice_lease_connection_id = str(old_id) if owns_voice else 'new-window'
            return {'type': 'websocket.receive', 'text': 'null'}
        return {'type': 'websocket.disconnect', 'code': 1000}
    socket.receive = receive
    await websocket_router.websocket_endpoint(socket, 'Lan')
    assert socket.closed is (not owns_voice)
    notices = [item for item in socket.sent_text if 'CHARACTER_SWITCHING_TERMINAL' in item]
    assert bool(notices) is (not owns_voice)


@pytest.mark.asyncio
async def test_empty_external_route_registry_never_hijacks_main_socket_input(
    monkeypatch,
) -> None:
    """With no registered kind, start_session and stream_data take the ordinary path."""
    manager = _ProtocolManager()
    text_message = {"action": "stream_data", "input_type": "text", "data": "hi"}
    websocket = _EventWebSocket(
        [
            {"action": "start_session", "input_type": "audio"},
            dict(_PCM_MESSAGE),
            text_message,
        ]
    )
    _session_ids, route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
        game_active=True,
    )
    # Drop every kind (including the fake one just installed); conftest
    # restores the import-time registrations afterwards.
    external_route_registry._reset_for_tests()

    await websocket_router.websocket_endpoint(websocket, "Lan")

    names = [name for name, _payload in manager.calls]
    assert route_external_calls == []
    assert "authorize" in names
    streamed = [payload for name, payload in manager.calls if name == "stream_data"]
    assert any(payload.get("data") == "hi" for payload in streamed)


@pytest.mark.asyncio
async def test_route_with_on_start_session_decides_the_session_start(monkeypatch) -> None:
    """A kind that registers on_start_session replaces the game-only branch."""
    claimed: list[dict] = []

    async def _claim(_name: str, message: dict) -> bool:
        claimed.append(message)
        return True

    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [{"action": "start_session", "input_type": "audio", "request_id": "req-1"}]
    )
    _session_ids, route_external_calls = _install_protocol_endpoint(
        monkeypatch,
        manager=manager,
        websocket=websocket,
    )
    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: True,
            route_stream_message=AsyncMock(return_value=False),
            on_start_session=_claim,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "visit-1",
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert claimed == [{"input_type": "audio", "request_id": "req-1"}]
    names = [name for name, _payload in manager.calls]
    assert "start_session" not in names
    assert route_external_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", ["binary", "json"])
@pytest.mark.parametrize(
    ("consumed", "passthrough", "forwarded"),
    [
        (True, False, False),
        (True, True, True),
        (False, False, True),
    ],
    ids=["consumed-dropped", "game-style-passthrough", "not-consumed"],
)
async def test_route_consuming_microphone_audio_stops_pcm_unless_passthrough(
    monkeypatch, frame, consumed, passthrough, forwarded,
) -> None:
    """A route that consumes the audio announcement keeps PCM out of the ordinary session.

    The game kind sets ``audio_passthrough`` because it uses ordinary realtime
    as its STT provider. Mutation: ignoring the announcement's return value
    (the first version) turns the consumed-dropped cases red.
    """
    manager = _ProtocolManager()
    if frame == "binary":
        websocket = _EventWebSocket([])
        websocket.events.insert(0, {
            "type": "websocket.receive",
            "bytes": struct.pack("<4sI2h", b"NEKO", 16_000, 1, -1),
        })
    else:
        websocket = _EventWebSocket([dict(_PCM_MESSAGE)])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)
    announcements: list[dict] = []

    async def _announce(_name: str, message: dict) -> bool:
        announcements.append(message)
        return consumed

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="game",
            is_active=lambda _name: True,
            route_stream_message=_announce,
            on_start_session=None if passthrough else AsyncMock(return_value=False),
            finalize_for_character=_finalize_none,
            audio_passthrough=passthrough,
            current_instance=lambda _name: "test-instance",
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert announcements == [{"input_type": "audio", "stt_provider": "realtime"}]
    streamed = [payload for name, payload in manager.calls if name == "stream_data"]
    assert bool(streamed) is forwarded


def test_game_kind_keeps_its_stt_audio_passthrough() -> None:
    from main_routers import game_router

    game_router._register_external_route_kind()
    assert external_route_registry._snapshot_for_tests()["game"].audio_passthrough is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("passthrough", "forwarded"), [(False, False), (True, True)])
async def test_superseded_recording_socket_honours_route_audio_consumption(
    monkeypatch, passthrough, forwarded,
) -> None:
    """Same rule on the superseded recording socket's narrower dispatch path."""
    manager = _ProtocolManager()
    superseded_pcm = {
        "action": "stream_data",
        "input_type": "audio",
        "sample_rate_hz": 16_000,
        "data": [3, -3],
    }
    recording_socket = _TwoPhaseWebSocket(
        [_LEASE_SYNC_MESSAGE, _PCM_MESSAGE],
        [superseded_pcm],
    )
    _same_page(recording_socket)
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=recording_socket)
    recording_task = asyncio.create_task(
        websocket_router.websocket_endpoint(recording_socket, "Lan")
    )
    await _drain_until(
        lambda: "stream_data" in [name for name, _payload in manager.calls]
    )
    chat_socket = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat_socket)
    chat_task = asyncio.create_task(
        websocket_router.websocket_endpoint(chat_socket, "Lan")
    )
    await _drain_until(
        lambda: any(json.loads(payload) == {"type": "pong"} for payload in chat_socket.sent_text)
    )

    async def _consume(_name: str, _message: dict) -> bool:
        return True

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="game",
            is_active=lambda _name: True,
            route_stream_message=_consume,
            on_start_session=None if passthrough else AsyncMock(return_value=False),
            finalize_for_character=_finalize_none,
            audio_passthrough=passthrough,
            current_instance=lambda _name: "test-instance",
        )
    )
    recording_socket.release.set()
    await recording_task
    chat_socket.release.set()
    await chat_task

    stream_payloads = [payload for name, payload in manager.calls if name == "stream_data"]
    assert (superseded_pcm in stream_payloads) is forwarded


@pytest.mark.asyncio
async def test_superseded_socket_does_not_start_a_session_after_a_route_declines(
    monkeypatch,
) -> None:
    """The route's start decision may suspend; a newer window can take over meanwhile.

    Mutation: falling through to the ordinary start without re-checking the
    session owner turns this red.
    """
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [{"action": "start_session", "input_type": "audio", "request_id": "req-1"}]
    )
    session_ids, _route_external_calls = _install_protocol_endpoint(
        monkeypatch, manager=manager, websocket=websocket,
    )

    async def _decline_after_takeover(_name: str, _message: dict) -> bool:
        await asyncio.sleep(0)
        session_ids["Lan"] = "newer-window"
        return False

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: True,
            route_stream_message=AsyncMock(return_value=False),
            on_start_session=_decline_after_takeover,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "visit-1",
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert "start_session" not in [name for name, _payload in manager.calls]


@pytest.mark.asyncio
async def test_start_session_is_dropped_when_the_route_changed_during_its_claim(
    monkeypatch,
) -> None:
    """A declining route that was replaced meanwhile does not speak for the new owner.

    Mutation: dropping the post-claim route re-check turns this red.
    """
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [{"action": "start_session", "input_type": "audio", "request_id": "req-1"}]
    )
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)

    async def _decline_after_replacement(_name: str, _message: dict) -> bool:
        await asyncio.sleep(0)
        external_route_registry.register_external_route_kind(
            external_route_registry.ExternalRouteKind(
                kind="visit",
                is_active=lambda _name: True,
                route_stream_message=AsyncMock(return_value=False),
                on_start_session=AsyncMock(return_value=True),
                finalize_for_character=_finalize_none,
                current_instance=lambda _name: "visit-2",
            )
        )
        return False

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: True,
            route_stream_message=AsyncMock(return_value=False),
            on_start_session=_decline_after_replacement,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "visit-1",
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert "start_session" not in [name for name, _payload in manager.calls]


@pytest.mark.asyncio
async def test_start_session_asks_the_new_instance_when_the_kind_took_over(
    monkeypatch,
) -> None:
    """Same registered kind, new route instance: the old instance's decline is
    stale, so the new instance decides (here it claims the start).

    Mutation: comparing only the kind object (not its instance) turns this red.
    """
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [{"action": "start_session", "input_type": "audio", "request_id": "req-1"}]
    )
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)
    instance = {"id": "visit-1"}
    asked = []

    async def _decide(_name: str, _message: dict) -> bool:
        asked.append(instance["id"])
        if instance["id"] == "visit-1":
            await asyncio.sleep(0)
            instance["id"] = "visit-2"
            return False
        return True

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: True,
            route_stream_message=AsyncMock(return_value=False),
            on_start_session=_decide,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: instance["id"],
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert asked == ["visit-1", "visit-2"]
    assert "start_session" not in [name for name, _payload in manager.calls]


@pytest.mark.asyncio
async def test_start_session_falls_through_when_the_declining_route_ended(
    monkeypatch,
) -> None:
    """A route that ended while declining leaves no owner: the ordinary start runs.

    Mutation: treating any owner change as "drop" turns this red.
    """
    manager = _ProtocolManager()
    websocket = _EventWebSocket(
        [{"action": "start_session", "input_type": "audio", "request_id": "req-1"}]
    )
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)
    active = {"value": True}

    async def _decline_and_end(_name: str, _message: dict) -> bool:
        await asyncio.sleep(0)
        active["value"] = False
        return False

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: active["value"],
            route_stream_message=AsyncMock(return_value=False),
            on_start_session=_decline_and_end,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "visit-1" if active["value"] else None,
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")

    assert "start_session" in [name for name, _payload in manager.calls]


@pytest.mark.asyncio
@pytest.mark.parametrize("request_id", ["req-1", None])
async def test_start_session_fails_to_the_requester_when_the_owner_keeps_changing(
    monkeypatch, request_id,
) -> None:
    """An owner that never settles gets the start failed back with its request
    id. A start without one gets no failure: send_session_failed would adopt
    the id of another start in flight and fail that one instead.

    Mutation: dropping the addressed failure, or sending an unaddressed one,
    turns this red; so does starting the ordinary session instead.
    """
    manager = _ProtocolManager()
    manager.send_session_failed = AsyncMock()
    start = {"action": "start_session", "input_type": "audio"}
    if request_id:
        start["request_id"] = request_id
    websocket = _EventWebSocket([start])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)
    instance = {"n": 0}

    async def _decline_and_hand_over(_name: str, _message: dict) -> bool:
        await asyncio.sleep(0)
        instance["n"] += 1
        return False

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: True,
            route_stream_message=AsyncMock(return_value=False),
            on_start_session=_decline_and_hand_over,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: f"visit-{instance['n']}",
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")
    await asyncio.gather(*list(websocket_router._ws_bg_tasks))

    assert "start_session" not in [name for name, _payload in manager.calls]
    if request_id:
        manager.send_session_failed.assert_awaited_once_with("audio", request_id=request_id)
    else:
        manager.send_session_failed.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("request_id", ["req-text", None])
async def test_stream_data_gets_a_turn_end_when_the_owner_keeps_changing(
    monkeypatch, request_id,
) -> None:
    """Input that reached no route still settles its request on the frontend;
    without a request id (e.g. a screen frame) no turn end goes out, since an
    unaddressed one would seal an unrelated reply.

    Mutation: dropping the addressed turn end, or sending an unaddressed one,
    turns this red; so does handing the message to the ordinary chat path.
    """
    manager = _ProtocolManager()
    manager._emit_agent_callback_turn_end = AsyncMock()
    message = {"action": "stream_data", "input_type": "text", "data": "hi"}
    if request_id:
        message["request_id"] = request_id
    websocket = _EventWebSocket([message])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=websocket)
    instance = {"n": 0}

    async def _decline_and_hand_over(_name: str, _message: dict) -> bool:
        await asyncio.sleep(0)
        instance["n"] += 1
        return False

    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="visit",
            is_active=lambda _name: True,
            route_stream_message=_decline_and_hand_over,
            on_start_session=AsyncMock(return_value=False),
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: f"visit-{instance['n']}",
        )
    )

    await websocket_router.websocket_endpoint(websocket, "Lan")
    await asyncio.gather(*list(websocket_router._ws_bg_tasks))

    assert "stream_data" not in [name for name, _payload in manager.calls]
    if request_id:
        manager._emit_agent_callback_turn_end.assert_awaited_once_with(request_id)
    else:
        manager._emit_agent_callback_turn_end.assert_not_awaited()

@pytest.mark.asyncio
async def test_selected_text_observation_precedes_dispatch_and_keeps_original_text(monkeypatch):
    from main_logic import agent_event_bus

    manager = _ProtocolManager()
    socket = _EventWebSocket([
        {"action": "stream_data", "input_type": "text", "data": " raw ", "memory_text": "record", "request_id": "same"},
        {"action": "stream_data", "input_type": "text", "data": " raw ", "request_id": "same"},
        {"action": "stream_data", "input_type": "text", "data": 1},
    ])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    events = []
    def capture(name, *, fact, payload):
        assert not manager.calls or manager.calls[-1][0] != 'stream_data' or len(events) == 1
        events.append((name, fact, payload))
        return True
    monkeypatch.setattr(agent_event_bus, 'schedule_conversation_fact_observed_best_effort', capture)
    await websocket_router.websocket_endpoint(socket, 'Lan')
    await asyncio.sleep(0)
    streams = [message for name, message in manager.calls if name == 'stream_data']
    assert len(events) == 2 and len(streams) == 3
    assert events[0][1] == 'input.submitted' and events[0][2]['text'] == ' raw '
    assert events[0][2]['input_id'] == streams[0]['_conversation_input_id']
    assert events[1][2]['input_id'] == streams[1]['_conversation_input_id']
    assert events[0][2]['input_id'] != events[1][2]['input_id']
    assert streams[0]['request_id'] == 'same' and streams[0]['memory_text'] == 'record'
    assert '_conversation_input_id' not in streams[2]


@pytest.mark.asyncio
async def test_claimed_route_never_publishes_ordinary_text_observation(monkeypatch):
    from main_logic import agent_event_bus
    manager = _ProtocolManager()
    socket = _EventWebSocket([{"action": "stream_data", "input_type": "text", "data": "secret"}])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    monkeypatch.setattr(websocket_router, 'route_external_stream_message', AsyncMock(return_value=external_route_registry.RouteClaim.CLAIMED))
    capture = []
    monkeypatch.setattr(agent_event_bus, 'schedule_conversation_fact_observed_best_effort', lambda *a, **kw: capture.append(kw))
    await websocket_router.websocket_endpoint(socket, 'Lan')
    assert capture == [] and not any(name == 'stream_data' for name, _ in manager.calls)


@pytest.mark.asyncio
async def test_synthetic_avatar_drop_text_is_dispatched_without_early_user_observation(monkeypatch):
    from main_logic import agent_event_bus

    manager = _ProtocolManager()
    socket = _EventWebSocket([
        {"action": "stream_data", "input_type": "text", "data": "synthetic prompt", "source": "avatar-drop"},
        {"action": "stream_data", "input_type": "text", "data": "user text", "source": "react-chat-window"},
    ])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    observed = []
    monkeypatch.setattr(
        agent_event_bus, "schedule_conversation_fact_observed_best_effort",
        lambda name, *, fact, payload: observed.append((fact, payload)),
    )
    await websocket_router.websocket_endpoint(socket, "Lan")
    await asyncio.sleep(0)
    streams = [message for name, message in manager.calls if name == "stream_data"]
    assert len(streams) == 2
    assert streams[0]["data"] == "synthetic prompt"
    assert "_conversation_input_id" not in streams[0]
    assert [(fact, payload["text"]) for fact, payload in observed] == [("input.submitted", "user text")]
    assert streams[1]["_conversation_input_id"] == observed[0][1]["input_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_seconds", [0.7, 6.0])
async def test_reviewed_input_revalidates_age_and_rate_after_waiting_for_lock(monkeypatch, wait_seconds):
    from types import SimpleNamespace
    socket = _EventWebSocket([])
    clock = [1000.0]
    patch_module_clock(monkeypatch, websocket_router, time=lambda: clock[0], monotonic=lambda: clock[0])
    class DelayedLock:
        async def __aenter__(self):
            clock[0] += wait_seconds
        async def __aexit__(self, *args):
            pass
    manager = SimpleNamespace(websocket=socket, websocket_lock=DelayedLock())
    previous = {}
    await websocket_router._relay_reviewed_input_activity(socket, manager,
        {"lanlan_name": "Lan", "timestamp": 1000000}, "Lan", previous)
    if wait_seconds > 5:
        assert socket.sent_text == []
        assert previous == {}
    else:
        assert len(socket.sent_text) == 1
        assert previous["sent_at"] == clock[0] * 1000
        manager.websocket_lock = asyncio.Lock()
        await websocket_router._relay_reviewed_input_activity(socket, manager,
            {"lanlan_name": "Lan", "timestamp": clock[0] * 1000}, "Lan", previous)
        assert len(socket.sent_text) == 1


@pytest.mark.asyncio
async def test_huge_activity_timestamp_does_not_end_connection_before_next_valid_message(monkeypatch):
    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    patch_module_clock(monkeypatch, websocket_router, time=lambda: 1000)
    socket = _EventWebSocket([
        {"action": "reviewed_input_activity", "lanlan_name": "Lan", "timestamp": 10**400},
        {"action": "reviewed_input_activity", "lanlan_name": "Lan", "timestamp": 1000000},
    ])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    await websocket_router.websocket_endpoint(socket, "Lan")
    events = [json.loads(raw) for raw in socket.sent_text]
    assert len([event for event in events if event.get("type") == "reviewed_input_activity"]) == 1
    assert not socket.closed


@pytest.mark.asyncio
async def test_old_recording_socket_ignores_activity_and_continues_pcm(monkeypatch):
    manager = _ProtocolManager()
    socket = _TwoPhaseWebSocket([_LEASE_SYNC_MESSAGE, _PCM_MESSAGE], [
        {"action": "reviewed_input_activity", "lanlan_name": "Lan", "timestamp": 1000000},
        _PCM_MESSAGE,
    ])
    _same_page(socket)
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    recording = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    await _drain_until(lambda: "stream_data" in [name for name, _ in manager.calls])
    chat = _TwoPhaseWebSocket([{"action": "ping"}], [])
    _same_page(chat)
    displaying = asyncio.create_task(websocket_router.websocket_endpoint(chat, "Lan"))
    await _drain_until(lambda: bool(chat.sent_text))
    socket.release.set()
    try:
        await recording
        assert not socket.closed
        assert [name for name, _ in manager.calls].count("stream_data") == 2
        assert _SWITCHING_TERMINAL_STATUS not in _statuses_sent_to(socket)
        assert not any(json.loads(raw).get("type") == "reviewed_input_activity" for raw in chat.sent_text)
    finally:
        chat.release.set()
        await displaying


@pytest.mark.asyncio
@pytest.mark.parametrize("end",["send","replaced","expired"])
async def test_remaining_input_tail_after_sender_lock_wait_is_coalesced_and_revalidated(monkeypatch,end):
    from types import SimpleNamespace
    socket=_EventWebSocket([]);clock=[1000.0];sleeping=asyncio.Event();wake=asyncio.Event();delays=[]
    patch_module_clock(monkeypatch,websocket_router,time=lambda:clock[0],monotonic=lambda:clock[0])
    real_asyncio=asyncio
    class ScopedAsyncio:
        def __getattr__(self,name):return getattr(real_asyncio,name)
        async def sleep(self,delay):
            delays.append(delay);sleeping.set();await wake.wait();clock[0]+=delay
    monkeypatch.setattr(websocket_router,"asyncio",ScopedAsyncio())
    class SenderLock:
        async def __aenter__(self):clock[0]+=.7
        async def __aexit__(self,*args):pass
    manager=SimpleNamespace(websocket=socket,websocket_lock=SenderLock());previous={}
    await websocket_router._relay_reviewed_input_activity(socket,manager,{"lanlan_name":"Lan","timestamp":1000000},"Lan",previous)
    manager.websocket_lock=asyncio.Lock();clock[0]=1001.0
    for timestamp in [1000900,1000950]:
        await websocket_router._relay_reviewed_input_activity(socket,manager,{"lanlan_name":"Lan","timestamp":timestamp},"Lan",previous)
    task=previous.get("task");assert task is not None
    await asyncio.wait_for(sleeping.wait(),1);assert len(socket.sent_text)==1
    if end=="replaced":manager.websocket=object()
    if end=="expired":clock[0]+=6
    wake.set();await asyncio.wait_for(task,1)
    events=[json.loads(raw) for raw in socket.sent_text]
    assert len(events)==(2 if end=="send" else 1)
    if end=="send":assert events[-1]["timestamp"]==1000950
    assert len(delays)==1 and 0 < delays[0] <= .5

@pytest.mark.asyncio
async def test_remaining_disconnect_cancels_delayed_input_tail(monkeypatch):
    manager=_ProtocolManager();manager.websocket_lock=asyncio.Lock()
    patch_module_clock(monkeypatch,websocket_router,time=lambda:1000,monotonic=lambda:1000)
    socket=_EventWebSocket([
        {"action":"reviewed_input_activity","lanlan_name":"Lan","timestamp":999900},
        {"action":"reviewed_input_activity","lanlan_name":"Lan","timestamp":1000000}])
    _install_protocol_endpoint(monkeypatch,manager=manager,websocket=socket)
    await websocket_router.websocket_endpoint(socket,"Lan")
    assert not [task for task in asyncio.all_tasks() if task.get_coro().__name__=="_flush_reviewed_input_activity"]


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [False, True])
async def test_optional_review_input_activity_without_initialized_lock(monkeypatch, replaced):
    from types import SimpleNamespace
    socket = _EventWebSocket([])
    manager = SimpleNamespace(websocket=object() if replaced else socket, websocket_lock=None)
    patch_module_clock(monkeypatch, websocket_router, time=lambda: 1000, monotonic=lambda: 1000)
    await websocket_router._relay_reviewed_input_activity(socket, manager,
        {"lanlan_name": "Lan", "timestamp": 1000000}, "Lan", {})
    assert len(socket.sent_text) == (0 if replaced else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["send", "replaced", "expired"])
async def test_optional_review_input_tail_without_initialized_lock(monkeypatch, end):
    from types import SimpleNamespace
    socket = _EventWebSocket([])
    manager = SimpleNamespace(websocket=object() if end == "replaced" else socket, websocket_lock=None)
    patch_module_clock(monkeypatch, websocket_router,
                       time=lambda: 1006 if end == "expired" else 1000, monotonic=lambda: 1000)
    previous = {"pending": 1000000}
    await websocket_router._flush_reviewed_input_activity(socket, manager, "Lan", previous)
    assert len(socket.sent_text) == (1 if end == "send" else 0)
    assert "pending" not in previous


@pytest.mark.asyncio
@pytest.mark.parametrize(("request_id", "same_window", "should_end"), [
    ("rejected", False, False),  # B failed to join A's active Duplex session.
    ("rejected", True, False),   # A late timeout on a reused socket.
    ("original", False, False),  # A request ID alone does not own a session.
    (None, True, False),         # Failure before the browser claimed a start.
    ("original", True, True),
    ("swapped", True, False),  # Same request, but the provider has been renewed.
    ("manual", False, True),     # User stop and legacy clients carry no scope.
])
async def test_voice_start_cleanup_only_ends_its_own_session(
    monkeypatch, request_id, same_window, should_end,
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    active = manager.session = SimpleNamespace(_is_gemini_duplex=True)
    message = {"action": "end_session"}
    if request_id != "manual":
        message["failed_start_request_id"] = "original" if request_id == "swapped" else request_id
    socket = _EventWebSocket([message])
    manager._start_operation = SimpleNamespace(
        request_id="original", websocket=socket if same_window else object(),
        input_mode="audio", valid=True, finished=asyncio.Event(),
    )
    manager._start_operation.finished.set()
    record = SimpleNamespace(
        operation=None if request_id == "swapped" else manager._start_operation,
        retired=False,
    )
    manager._connection_record = lambda client: record if client is active else None
    manager.request_end_session = Mock(wraps=manager.request_end_session)
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    await websocket_router.websocket_endpoint(socket, "Lan")
    await asyncio.sleep(0)
    ends = [name for name, _ in manager.calls if name == "end_session"]
    assert len(ends) == int(should_end)
    if request_id == "original" and same_window:
        manager.request_end_session.assert_called_once_with(expected_session=active)
    assert manager.session is active


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["native", "blocked", "connecting", "selecting"])
async def test_incompatible_duplex_duplicate_and_failure_cleanup_leave_recorder_running(monkeypatch, route):
    from types import SimpleNamespace

    from main_logic.core.session_records import StartOperation

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    manager._voice_lease_connection_id = "recorder"
    manager._asr_route_mode = "native" if route == "native" else "blocked"
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager.session = SimpleNamespace(_is_gemini_duplex=True)
    operation = manager._start_operation = StartOperation(
        manager, 1, object(), "first", "audio", asyncio.get_running_loop().time() + 3, asyncio.current_task(),
    )
    if route in ("selecting", "connecting"):
        manager.session = None
    if route == "selecting":
        # Choose the model only when the other request actually waits.
        wait = operation.voice_target_ready.wait

        async def select_client():
            assert manager._voice_lease_connection_id == "recorder"
            asyncio.get_running_loop().call_soon(
                operation.select_voice_target, SimpleNamespace(_is_gemini_duplex=True),
            )
            await wait()

        monkeypatch.setattr(operation.voice_target_ready, "wait", select_client)
    else:
        operation.select_voice_target(SimpleNamespace(_is_gemini_duplex=True))
    duplicate = _TwoPhaseWebSocket([
        {"action": "start_session", "request_id": "other", "input_type": "audio",
         "independent_asr_enabled": True},
    ], [{"action": "end_session", "failed_start_request_id": "other"}])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=duplicate)
    # A real client only sends failure cleanup after receiving the failure.
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(duplicate, "Lan"))
    try:
        await _drain_until(lambda: any("GEMINI_DUPLEX_NATIVE_ASR_REQUIRED" in raw for raw in duplicate.sent_text))
    finally:
        duplicate.release.set()
        await endpoint
    assert operation.voice_target_ready.is_set()
    await asyncio.sleep(0)
    responses = [json.loads(raw) for raw in duplicate.sent_text]
    assert any(m.get("type") == "session_failed" and m.get("request_id") == "other" for m in responses)
    assert any("GEMINI_DUPLEX_NATIVE_ASR_REQUIRED" in m.get("message", "") for m in responses)
    assert manager._voice_lease_connection_id == "recorder"
    assert not any(name in ("begin", "authorize", "start_session", "end_session") for name, _ in manager.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("control", ["end_session", "pause_session", "hard_mute", "disconnect", "cleanup"])
async def test_pending_voice_selection_does_not_block_socket_controls(monkeypatch, control):
    from types import SimpleNamespace

    from main_logic.core.session_records import StartOperation

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager.session = None
    operation = manager._start_operation = StartOperation(
        manager, 1, object(), "first", "audio", asyncio.get_running_loop().time() + 15,
        asyncio.current_task(),
    )
    start = {"action": "start_session", "request_id": "other", "input_type": "audio",
             "independent_asr_enabled": True}
    if control == "hard_mute":
        message = {"action": "voice_input_control", "event": "hard_mute", "lease_generation": 2}
    elif control == "cleanup":
        message = {"action": "end_session", "failed_start_request_id": "other"}
    else:
        message = {"action": control}
    socket = _TwoPhaseWebSocket([start], [] if control == "disconnect" else [message])
    entered = asyncio.Event()
    wait = operation.voice_target_ready.wait

    task = None

    async def observe_wait():
        nonlocal task
        task = asyncio.current_task()
        entered.set()
        await wait()

    monkeypatch.setattr(operation.voice_target_ready, "wait", observe_wait)
    # Hold the socket open after the control so disconnect cleanup cannot
    # accidentally be the reason a late start is suppressed.
    read_next = asyncio.Event()
    release_disconnect = asyncio.Event()
    receive = socket.receive

    async def read_frame():
        if control != "disconnect" and socket._delivered == 2:
            read_next.set()
            await release_disconnect.wait()
        return await receive()

    monkeypatch.setattr(socket, "receive", read_frame)
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        socket.release.set()
        await _drain_until(endpoint.done if control == "disconnect" else read_next.is_set)
        assert not operation.voice_target_ready.is_set()
        operation.select_voice_target(SimpleNamespace(_is_gemini_duplex=False))
        await _drain_until(task.done)
        release_disconnect.set()
        await endpoint
        kinds = [kind for kind, _ in manager.calls]
        assert "start_session" not in kinds
        if control in ("end_session", "pause_session"):
            assert "end_session" in kinds
        elif control == "hard_mute":
            assert "control" in kinds
        else:
            assert "begin" not in kinds and "end_session" not in kinds
    finally:
        socket.release.set()
        release_disconnect.set()
        operation.voice_target_ready.set()
        endpoint.cancel()
        await asyncio.gather(endpoint, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "socket", "operation", "stale_cleanup", "newer_request"])
async def test_pending_voice_selection_rechecks_owner_before_claim(monkeypatch, change):
    from types import SimpleNamespace

    from main_logic.core.session_records import StartOperation

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    ack = AsyncMock()
    manager.session_start_guard_coordinator = SimpleNamespace(acknowledge_duplicate=ack)
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager.session = None
    operation = manager._start_operation = StartOperation(
        manager, 1, object(), "first", "audio", asyncio.get_running_loop().time() + 15,
        asyncio.current_task(),
    )
    start = {"action": "start_session", "input_type": "audio", "request_id": "other",
             "independent_asr_enabled": True}
    burst = [start]
    if change == "stale_cleanup":
        burst.append({"action": "end_session", "failed_start_request_id": "stale"})
    if change == "newer_request":
        burst.append({**start, "request_id": "newer"})
    socket = _TwoPhaseWebSocket(burst, [])
    session_ids, _ = _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    wait = operation.voice_target_ready.wait
    waiters = []

    async def observe_wait():
        waiters.append(asyncio.current_task())
        await wait()

    monkeypatch.setattr(operation.voice_target_ready, "wait", observe_wait)
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await _drain_until(lambda: socket._delivered == len(burst) and any(not w.done() for w in waiters))
        if change == "socket":
            session_ids["Lan"] = object()
        if change == "operation":
            manager._start_operation = None
        operation.select_voice_target(SimpleNamespace(_is_gemini_duplex=False))
        await _drain_until(lambda: all(w.done() for w in waiters))
        for waiter in waiters:
            if not waiter.cancelled():
                waiter.result()
        assert not any(kind == "start_session" for kind, _ in manager.calls)
        if change in ("socket", "operation"):
            ack.assert_not_awaited()
            assert not any(kind in ("begin", "authorize") for kind, _ in manager.calls)
        else:
            ack.assert_awaited_once()
            assert ack.await_args.kwargs["inflight_operation"] is operation
            assert ack.await_args.kwargs["handshake_override"] is True
            assert ack.await_args.kwargs["request_id"] == ("newer" if change == "newer_request" else "other")
    finally:
        socket.release.set()
        operation.voice_target_ready.set()
        await endpoint


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["selection", "route", "authorization", "already_selected"])
@pytest.mark.parametrize("outcome", ["success", "failed", "replaced", "swapped", "lost_window", "denied"])
async def test_duplicate_voice_start_settled_during_admission(monkeypatch, boundary, outcome):
    """A settled duplicate must get one result, never a fresh connection."""
    from types import SimpleNamespace

    from main_logic.core.session_records import StartOperation
    from main_logic.core.session_start_guard import ManagerSessionStartGuardHost, SessionStartGuardCoordinator

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager.session = None
    manager.is_active = False
    manager.session_start_guard_coordinator = SessionStartGuardCoordinator(ManagerSessionStartGuardHost(manager))
    manager._rerun_route_for_deduped_start = AsyncMock(return_value=True)
    manager.send_session_started = AsyncMock()
    manager.send_session_failed = AsyncMock()
    operation = manager._start_operation = StartOperation(
        manager, 1, object(), "first", "audio", asyncio.get_running_loop().time() + 15,
        asyncio.current_task(),
    )
    socket = _TwoPhaseWebSocket([{
        "action": "start_session", "input_type": "audio", "request_id": "other",
        "independent_asr_enabled": True,
    }], [])
    session_ids, _ = _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    gate = asyncio.Event()
    waiter = None

    async def settle(at):
        if boundary != at:
            return
        await asyncio.sleep(0)
        manager._starting_session_count = 0
        manager._starting_input_mode = None
        operation.finished.set()
        if outcome != "failed":
            manager.session = SimpleNamespace(_is_gemini_duplex=False)
            manager.is_active = True
            record = SimpleNamespace(operation=None if outcome == "swapped" else operation, retired=False)
            manager._connection_record = lambda client: record if client is manager.session else None
        if outcome == "replaced":
            manager._start_operation = None
        if outcome == "lost_window":
            session_ids["Lan"] = object()

    async def select():
        nonlocal waiter
        waiter = asyncio.current_task()
        operation.select_voice_target(SimpleNamespace(_is_gemini_duplex=False))
        await settle("selection")
        gate.set()

    async def route(*_args):
        await settle("route")
        return websocket_router.RouteClaim.UNCLAIMED, None

    async def authorize(_connection):
        await settle("already_selected" if boundary == "already_selected" else "authorization")
        return outcome != "denied"

    if boundary == "already_selected":
        operation.select_voice_target(SimpleNamespace(_is_gemini_duplex=False))
    monkeypatch.setattr(operation.voice_target_ready, "wait", select)
    monkeypatch.setattr(websocket_router, "route_external_start_session", route)
    manager._ensure_voice_input_session_authorized = authorize
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await asyncio.wait_for(gate.wait(), 2)
        await _drain_until(waiter.done)
        waiter.result()
        assert not any(kind in ("start_session", "reset_start_circuit") for kind, _ in manager.calls)
        failures = [json.loads(s) for s in socket.sent_text if json.loads(s).get("type") == "session_failed"]
        if outcome == "success":
            manager._rerun_route_for_deduped_start.assert_awaited_once()
            assert manager._rerun_route_for_deduped_start.await_args.kwargs["handshake_override"] is True
            manager.send_session_started.assert_awaited_once_with(
                "audio", request_id="other", also_notify=socket, microphone_route_override=None,
            )
        else:
            manager._rerun_route_for_deduped_start.assert_not_awaited()
            manager.send_session_started.assert_not_awaited()
        manager.send_session_failed.assert_not_awaited()
        if outcome == "denied":
            assert manager.statuses[-1]["code"] == "VOICE_INPUT_LEASE_REQUIRED"
        assert [event["request_id"] for event in failures] == (
            [] if outcome in ("success", "lost_window") else ["other"]
        )
    finally:
        socket.release.set()
        await endpoint


class _VoiceStartSocket(_TwoPhaseWebSocket):
    """Admission grants control independently of the voice start result."""

    async def receive(self) -> dict:
        if not self._delivered:
            self.admission_scope = getattr(self, "_neko_action_scope", None)
        return await super().receive()

    def has_start_result(self) -> bool:
        return any(json.loads(raw)["type"] in ("session_started", "session_failed") for raw in self.sent_text)

    def replies(self) -> list[dict]:
        from uuid import UUID

        from config.session_settings import role_runtime_enabled

        frames = [json.loads(raw) for raw in self.sent_text]
        if role_runtime_enabled():
            scope = UUID(self.admission_scope)
            assert scope.version == 4 and scope.hex == self.admission_scope
            grant, *frames = frames
            assert grant == {
                "type": "terminal_control", "event": "action_scope", "action_scope": self.admission_scope,
            }
        else:
            assert self.admission_scope is None
        return frames

    def assert_failure(self, request_id: str, *, incompatible: bool = False) -> None:
        failed, *rest = self.replies()
        assert failed == {"type": "session_failed", "input_mode": "audio", "request_id": request_id}
        if incompatible:
            status, = rest
            assert status["type"] == "status"
            assert json.loads(status["message"])["code"] == "GEMINI_DUPLEX_NATIVE_ASR_REQUIRED"
        else:
            assert not rest


@pytest.mark.asyncio
@pytest.mark.parametrize("selecting", [False, True])
@pytest.mark.parametrize(("handshake", "persisted", "slot", "reject"), [
    (None, True, False, True),
    ("invalid", True, False, True),
    (False, True, True, True),
    (False, True, False, False),
    (None, False, False, False),
    (None, "unreadable", False, True),
    (None, "cancel", False, False),
    (None, "superseded", False, False),
])
async def test_duplex_duplicate_resolves_asr_before_moving_microphone(
    monkeypatch, selecting, handshake, persisted, slot, reject,
):
    from types import SimpleNamespace

    from main_logic import core
    from main_logic.core.session_records import StartOperation

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    manager.core_api_type = "gemini"
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager.session = None
    manager._voice_lease_connection_id = "recorder"
    manager._asr_route_mode = "blocked"
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=slot)
    reading, proceed = asyncio.Event(), asyncio.Event()
    reader = None

    async def read_settings(*, strict):
        nonlocal reader
        assert strict
        reader = asyncio.current_task()
        reading.set()
        if persisted == "unreadable":
            raise OSError("settings unavailable")
        if persisted in ("cancel", "superseded"):
            await proceed.wait()
        return {"independentAsrEnabled": persisted}

    settings = AsyncMock(side_effect=read_settings)
    monkeypatch.setattr(core, "aload_global_conversation_settings", settings)
    operation = manager._start_operation = StartOperation(
        manager, 1, object(), "first", "audio", asyncio.get_running_loop().time() + 5,
        asyncio.current_task(),
    )
    target = SimpleNamespace(_is_gemini_duplex=True)
    if not selecting:
        operation.select_voice_target(target)
    ready_to_join = asyncio.Event()
    finish_wait = operation.finished.wait

    async def wait_for_first():
        ready_to_join.set()
        await finish_wait()

    monkeypatch.setattr(operation.finished, "wait", wait_for_first)
    request = {"action": "start_session", "input_type": "audio", "request_id": "other"}
    if handshake is not None:
        request["independent_asr_enabled"] = handshake
    cleanup = [{"action": "end_session", "failed_start_request_id": "other"}] if persisted == "cancel" else []
    socket = _VoiceStartSocket([request], cleanup)
    session_ids, _ = _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    ack = AsyncMock()
    manager.session_start_guard_coordinator = SimpleNamespace(acknowledge_duplicate=ack)
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        if selecting:
            await _drain_until(lambda: socket._delivered == 1)
            assert manager._voice_lease_connection_id == "recorder"
            operation.select_voice_target(target)
        if persisted in ("cancel", "superseded"):
            async with asyncio.timeout(2):
                await reading.wait()
                if persisted == "cancel":
                    socket.release.set()
                    await asyncio.shield(endpoint)
                    assert reader.cancelled()
                else:
                    session_ids["Lan"] = object()
                    proceed.set()
                    await asyncio.shield(reader)
            assert manager._voice_lease_connection_id == "recorder"
            assert socket.replies() == []
            ack.assert_not_awaited()
            return
        if not reject:
            # A compatible request may only take over the installed native
            # route. Model selection alone does not mean the mic is ready.
            async with asyncio.timeout(2):
                await ready_to_join.wait()
            assert manager._voice_lease_connection_id == "recorder"
            manager.session = target
            manager.is_active = True
            manager._asr_route_mode = "native"
            manager._starting_session_count = 0
            record = SimpleNamespace(operation=operation, retired=False)
            manager._connection_record = lambda client: record if client is target else None
            operation.finished.set()
        async with asyncio.timeout(2):
            while not (socket.has_start_result() or ack.await_count
                       or any(k == "start_session" for k, _ in manager.calls)):
                await asyncio.sleep(0.001)
        assert not any(k == "start_session" for k, _ in manager.calls)
        if reject:
            assert manager._voice_lease_connection_id == "recorder"
            assert not any(k in ("begin", "authorize", "asr_handshake") for k, _ in manager.calls)
            socket.assert_failure("other", incompatible=True)
            ack.assert_not_awaited()
        else:
            assert manager._voice_lease_connection_id == "recorder"
            ack.assert_awaited_once()
            assert socket.replies() == []
            assert ack.await_args.kwargs["inflight_operation"] is operation
        if isinstance(handshake, bool):
            settings.assert_not_awaited()
        else:
            settings.assert_awaited_once_with(strict=True)
    finally:
        proceed.set()
        socket.release.set()
        await endpoint


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["late", "changed", "blocked", "failed", "cancelled", "replaced", "timeout"])
async def test_duplex_duplicate_keeps_recorder_until_original_is_ready(monkeypatch, case):
    from types import SimpleNamespace

    from main_logic import core
    from main_logic.core.session_records import StartOperation
    from main_logic.core.session_start_guard import ManagerSessionStartGuardHost, SessionStartGuardCoordinator

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    manager.core_api_type = "gemini"
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager._voice_lease_connection_id = "recorder"
    manager._asr_route_mode = "blocked"
    manager.session = SimpleNamespace(_is_gemini_duplex=True)
    manager.is_active = True
    if case == "timeout":
        monkeypatch.setattr(core._shared, "FRONTEND_START_SESSION_TIMEOUT_SECONDS", 0.6)
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=False)
    manager.session_start_guard_coordinator = SessionStartGuardCoordinator(ManagerSessionStartGuardHost(manager))
    manager.send_session_started = AsyncMock()
    manager.send_session_failed = AsyncMock()
    settings = AsyncMock(return_value={"independentAsrEnabled": False})
    monkeypatch.setattr(core, "aload_global_conversation_settings", settings)
    # The first start is still within its own budget, but the 250 ms
    # response margin has already expired for it, not for this requester.
    loop = asyncio.get_running_loop()
    operation = manager._start_operation = StartOperation(
        manager, 1, object(), "first", "audio", loop.time() + (0.2 if case == "late" else 5),
        asyncio.current_task(),
    )
    operation.select_voice_target(manager.session)
    record = SimpleNamespace(operation=operation, retired=False)
    manager._connection_record = lambda _session: record
    waiting = asyncio.Event()
    wait = operation.finished.wait

    async def observe_wait():
        waiting.set()
        await wait()

    monkeypatch.setattr(operation.finished, "wait", observe_wait)
    # A transfer during the first route decision invalidates that decision;
    # a second settings read on the blocked route would now reject Duplex.
    async def reroute(*_args, **_kwargs):
        if manager._asr_route_mode == "blocked":
            return not (await settings())["independentAsrEnabled"]
        return True

    manager._rerun_route_for_deduped_start = AsyncMock(side_effect=reroute)
    cleanup = [{"action": "end_session", "failed_start_request_id": "other"}] if case == "cancelled" else []
    requests = [{"action": "start_session", "request_id": "other"}]
    if case == "changed":
        requests.extend([
            {"action": "voice_input_control", "event": "lease_sync", "owner": "core",
             "lease_generation": 1, "hard_muted": False, "focus_suppressed": False, "engaged": True},
            {"action": "stream_data", "input_type": "audio", "data": [0, 0]},
        ])
    socket = _VoiceStartSocket(requests, cleanup)
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        async with asyncio.timeout(2):
            while not (waiting.is_set() or any(k == "begin" for k, _ in manager.calls)
                       or manager.send_session_failed.await_count or socket.has_start_result()):
                await asyncio.sleep(0.001)
        if case == "cancelled":
            socket.release.set()
            await endpoint
        if case == "timeout":
            async with asyncio.timeout(2):
                while not socket.has_start_result():
                    await asyncio.sleep(0.005)
        if case == "changed":
            await _drain_until(lambda: socket._delivered == len(requests))
            assert not any(k in ("control", "stream_data") for k, _ in manager.calls)
            settings.return_value = {"independentAsrEnabled": True}
        if case == "replaced":
            record.operation = None
        if case == "failed":
            manager.is_active = False
        before_finish = manager._voice_lease_connection_id
        if before_finish == "recorder" and case != "blocked":
            manager._asr_route_mode = "native"
        manager._starting_session_count = 0
        manager._starting_input_mode = None
        operation.finished.set()
        if case != "cancelled":
            async with asyncio.timeout(2):
                while not (manager.send_session_started.await_count or manager.send_session_failed.await_count
                           or socket.has_start_result()):
                    await asyncio.sleep(0.001)
        assert not any(k == "start_session" for k, _ in manager.calls)
        if case in ("late", "changed"):
            manager.send_session_started.assert_not_awaited()
            assert socket.replies() == [{
                "type": "session_started", "input_mode": "audio", "request_id": "other",
                "microphone_route": "native", "duplex_handoff": True,
            }]
            # No capture from the receiving window yet.
            assert manager._voice_lease_connection_id == "recorder"
        else:
            manager.send_session_started.assert_not_awaited()
            assert manager._voice_lease_connection_id == "recorder"
            if case == "cancelled":
                assert socket.replies() == []
            else:
                socket.assert_failure("other")
        assert before_finish == "recorder"
        manager._rerun_route_for_deduped_start.assert_not_awaited()
        manager.send_session_failed.assert_not_awaited()
        settings.assert_awaited_once_with(strict=True)
    finally:
        socket.release.set()
        operation.finished.set()
        await endpoint


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "case"), [
    *(("duplex", case) for case in (
        "cancel", "capture_failed", "timeout", "wrong_id", "renewed", "other_owner",
        "active_conflict", "active_join", "activated", "slow_route", "disconnected",
    )),
    *((route, case) for route in ("native", "independent") for case in ("capture_failed", "activated", "timeout")),
])
async def test_voice_handoff_preserves_original_until_ack_and_scopes_cleanup(monkeypatch, route, case):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from main_logic import core
    from main_logic.core.session_records import StartOperation
    from main_logic.core.session_start_guard import ManagerSessionStartGuardHost, SessionStartGuardCoordinator

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    duplex = route == "duplex"
    manager.core_api_type = "gemini" if duplex else "qwen"
    manager._starting_session_count = 0 if case.startswith("active_") else 1
    manager._starting_input_mode = "audio"
    manager._voice_lease_connection_id = "recorder"
    manager._asr_route_mode = "native" if duplex else route
    manager._rerun_route_for_deduped_start = AsyncMock(return_value=True)
    manager.is_active = True
    client = manager.session = SimpleNamespace(_is_gemini_duplex=duplex, _connection_generation=1)
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=False)
    manager.session_start_guard_coordinator = SessionStartGuardCoordinator(ManagerSessionStartGuardHost(manager))
    manager.request_end_session = Mock(wraps=manager.request_end_session)
    manager.send_session_ended_by_server = AsyncMock()
    manager.send_session_failed = AsyncMock()
    holder = object()
    operation = manager._start_operation = StartOperation(
        manager, 1, holder, "first", "audio", asyncio.get_running_loop().time() + 5, asyncio.current_task(),
    )
    operation.select_voice_target(client)
    record = SimpleNamespace(operation=operation, retired=False)
    manager._connection_record = lambda session: record if session is client else None
    if not manager._starting_session_count:
        operation.finished.set()
    start = {"action": "start_session", "input_type": "audio", "request_id": "second",
             "independent_asr_enabled": not duplex or case == "active_conflict"}
    failure = {"action": "end_session", "failed_start_request_id": "wrong" if case == "wrong_id" else "second"}
    if case not in ("timeout", "cancel"):
        failure["capture_failed"] = True
    after = [failure, failure] if case != "disconnected" else []
    if case in ("activated", "active_join"):
        after = [_ENGAGED_LEASE_SYNC_MESSAGE, _PCM_MESSAGE, failure]
    if case in ("capture_failed", "activated", "timeout"):
        # Waiting for device permission counts as engaged, not as capturing.
        after.insert(0, {**_ENGAGED_LEASE_SYNC_MESSAGE, "owner": "none"})
    socket = _VoiceStartSocket([start], after)
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    entered, release = asyncio.Event(), asyncio.Event()
    original_send = socket.send_text

    async def send_text(payload):
        if case == "cancel" and json.loads(payload)["type"] == "session_started":
            entered.set()
            await release.wait()
        await original_send(payload)

    async def authorize(_id):
        if case == "cancel":
            entered.set()
            await release.wait()
        return True

    async def send_ack(*args, **kwargs):
        await socket.send_text(json.dumps({"type": "session_started", "request_id": kwargs["request_id"]}))

    async def claim(*args):
        if case == "slow_route":
            await release.wait()
        return websocket_router.RouteClaim.UNCLAIMED, None

    if case == "slow_route":
        monkeypatch.setattr(core._shared, "FRONTEND_START_SESSION_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(websocket_router, "route_external_start_session", claim)
    socket.send_text = send_text
    manager._ensure_voice_input_session_authorized = authorize
    manager.send_session_started = send_ack
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        await _drain_until(lambda: socket._delivered == 1)
        if manager._starting_session_count:
            # Let admission bind to the in-flight operation before it settles.
            await _drain_until(lambda: socket._delivered == 1 and manager.websocket is socket)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            manager._starting_session_count = 0
            operation.finished.set()
        async with asyncio.timeout(1.5):
            while not (socket.has_start_result() or entered.is_set()
                       or any(k == "start_session" for k, _ in manager.calls)):
                await asyncio.sleep(0.002)
        assert not any(k == "start_session" for k, _ in manager.calls)
        if case == "renewed":
            client._connection_generation += 1
        if case == "other_owner":
            manager._voice_lease_connection_id = "successor"
        replies = socket.replies()
        if case == "cancel":
            assert replies == []
        elif case in ("active_conflict", "slow_route"):
            socket.assert_failure("second", incompatible=case == "active_conflict")
        else:
            started, = replies
            assert started["type"] == "session_started" and started["request_id"] == "second"
        socket.release.set()
        async with asyncio.timeout(2):
            await asyncio.shield(endpoint)
        assert socket.replies() == replies
        if case in ("capture_failed", "activated", "timeout"):
            assert not any(k == "control" and value.get("owner") == "none" for k, value in manager.calls)
        if case == "capture_failed":
            manager.request_end_session.assert_called_once_with(expected_session=client)
            manager.send_session_ended_by_server.assert_awaited_once_with(handoff_failed=True)
        else:
            manager.request_end_session.assert_not_called()
        if case in ("active_join", "activated"):
            assert sum(k == "begin" for k, _ in manager.calls) == 1
            assert any(k == "control" and value.get("owner") == "core" for k, value in manager.calls)
            assert any(k == "stream_data" for k, _ in manager.calls)
        elif case != "other_owner":
            assert not any(k == "begin" for k, _ in manager.calls)
    finally:
        release.set()
        operation.finished.set()
        socket.release.set()
        await asyncio.gather(endpoint, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("duplex", [True, False])
async def test_delayed_start_keeps_control_frames_out_until_ack(monkeypatch, duplex):
    from types import SimpleNamespace

    from main_logic.core.session_records import StartOperation
    from main_logic.core.session_start_guard import ManagerSessionStartGuardHost, SessionStartGuardCoordinator

    manager = _ProtocolManager()
    manager.websocket_lock = asyncio.Lock()
    manager._voice_lease_connection_id = "original"
    manager._starting_session_count = 1
    manager._starting_input_mode = "audio"
    manager._asr_route_mode = "native" if duplex else "blocked"
    manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=False)
    manager.core_api_type = "gemini" if duplex else "qwen"
    manager.is_active = True
    manager.session = SimpleNamespace(_is_gemini_duplex=duplex)
    manager.session_start_guard_coordinator = SessionStartGuardCoordinator(ManagerSessionStartGuardHost(manager))
    manager._rerun_route_for_deduped_start = AsyncMock(return_value=True)
    manager.send_session_started = AsyncMock()
    manager.send_session_failed = AsyncMock()
    op = manager._start_operation = StartOperation(
        manager, 1, object(), "original", "audio", asyncio.get_running_loop().time() + 5, asyncio.current_task(),
    )
    op.select_voice_target(manager.session)
    record = SimpleNamespace(operation=op, retired=False)
    manager._connection_record = lambda _session: record
    socket = _TwoPhaseWebSocket([
        {"action": "start_session", "input_type": "audio", "request_id": "second",
         "independent_asr_enabled": not duplex},
    ], [_ENGAGED_LEASE_SYNC_MESSAGE, _PCM_MESSAGE, {"action": "ping"}])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    first_wait, entering, proceed, closing = (asyncio.Event() for _ in range(4))
    wait, send, receive = op.finished.wait, socket.send_text, socket.receive

    async def wait_for_original():
        first_wait.set()
        await wait()

    async def authorize(_connection):
        entering.set()
        await proceed.wait()
        return not any(name == "control" for name, _ in manager.calls)

    async def send_frame(raw):
        if json.loads(raw)["type"] == "session_started":
            entering.set()
            await proceed.wait()
        await send(raw)

    async def next_frame():
        if socket._delivered == 4:
            await closing.wait()
        return await receive()

    monkeypatch.setattr(op.finished, "wait", wait_for_original)
    manager._ensure_voice_input_session_authorized = authorize
    socket.receive, socket.send_text = next_frame, send_frame
    task = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    try:
        async with asyncio.timeout(3):
            await first_wait.wait()
            manager._starting_session_count = 0
            op.finished.set()
            await entering.wait()
            socket.release.set()
            while not any(json.loads(raw)["type"] == "pong" for raw in socket.sent_text):
                await asyncio.sleep(0)
            assert not any(k in ("control", "stream_data") for k, _ in manager.calls)
            if duplex:
                assert manager._voice_lease_connection_id == "original"
            proceed.set()
            while not (manager.send_session_started.await_count or
                       any(json.loads(raw)["type"] == "session_started" for raw in socket.sent_text)):
                await asyncio.sleep(0)
            manager.send_session_failed.assert_not_awaited()
            assert not manager.statuses
    finally:
        op.finished.set()
        proceed.set()
        closing.set()
        socket.release.set()
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["memory", "retiring"])
async def test_failed_voice_request_cancels_only_replacement_before_install(monkeypatch, phase):
    from tests.unit.session_handoff_harness import ProviderClient, drain_manager, make_full_manager

    manager, created, clients = await make_full_manager(monkeypatch)
    manager._init_session_lifecycle_state()
    old = manager.session = ProviderClient()
    manager._register_connection(old)
    manager.is_active = True
    manager.input_mode = "text"
    manager.send_session_failed = AsyncMock()
    manager.cleanup = AsyncMock()
    abandoned = manager._user_session_abandon_epoch
    memory = asyncio.get_running_loop().create_future()
    if phase == "memory":
        manager._idle_memory_barriers.add(memory)
    else:
        await manager.lock.acquire()
    socket = _TwoPhaseWebSocket([
        {"action": "start_session", "request_id": "replacement", "input_type": "audio"},
    ], [
        {"action": "end_session", "failed_start_request_id": "replacement"},
        {"action": "end_session", "failed_start_request_id": "replacement"},
        {"action": "ping"},
    ])
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=socket)
    closing = asyncio.Event()
    receive = socket.receive

    async def next_frame():
        if socket._delivered == 4:
            await closing.wait()
        return await receive()

    socket.receive = next_frame
    endpoint = asyncio.create_task(websocket_router.websocket_endpoint(socket, "Lan"))
    op = None
    try:
        async with asyncio.timeout(3):
            while manager._start_operation is None or (phase == "retiring" and not manager._session_retirements):
                await asyncio.sleep(0)
            op = manager._start_operation
            assert op.previous_session is manager.session is old
            socket.release.set()
            while not any(json.loads(raw)["type"] == "pong" for raw in socket.sent_text):
                await asyncio.sleep(0)
            assert manager._user_session_abandon_epoch == abandoned + 1
            assert not op.valid
            await op.finished.wait()
            assert manager._starting_session_count == 0
            if phase == "memory":
                assert manager.session is old and not manager._connection_record(old).retired
                assert not memory.cancelled()
            else:
                assert len(manager._session_retirements) == 1
            assert not clients and created.empty()
    finally:
        manager._idle_memory_barriers.discard(memory)
        if not memory.done():
            memory.set_result(None)
        if phase == "retiring" and manager.lock.locked():
            manager.lock.release()
        socket.release.set()
        closing.set()
        await endpoint
        await drain_manager(manager, clients, *([op.task] if op else []))
    assert created.empty()
