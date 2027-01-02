"""Multi-terminal input ownership on the main ``/ws`` endpoint.

One terminal controls input; the others are read-only, see a copy of the
controller's display frames and may only ask for control (a queue, with a
pre-handover check answered by the controller). A lone controller needs no
mirror hook. Only the role runtime sends it a private action scope.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from types import SimpleNamespace

import pytest

import main_routers.websocket_router as websocket_router
from main_routers import terminal_control
from utils import external_route_registry
from utils.visit_route_state import VISIT_SOCKET_BOUND_ATTR

from tests.support.loop_waits import wait_until as _until
from tests.support.websocket_source_harness import read_websocket_source


@pytest.fixture(autouse=True)
def _fresh_roster(monkeypatch):
    terminal_control.reset_for_tests()
    monkeypatch.setattr(terminal_control, "IDLE_POLL_S", 0.01)
    yield
    terminal_control.reset_for_tests()


class _LiveSocket:
    client = "test-client"

    def __init__(self, tid: str = "", pid: str = "") -> None:
        if tid or pid:
            self.query_params = {"tid": tid, "pid": pid}
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent_text: list[str] = []
        self.closed = False
        self.close_code = None

    async def accept(self) -> None:
        return None

    async def receive(self) -> dict:
        return await self.inbox.get()

    def push(self, message: dict) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    def hang_up(self) -> None:
        self.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    async def send_text(self, payload: str) -> None:
        self.sent_text.append(payload)

    async def send_json(self, payload: dict) -> None:
        self.sent_text.append(json.dumps(payload))

    async def close(self, code: int = 1000) -> None:
        self.closed = True
        self.close_code = code
        self.hang_up()

    def frames(self) -> list[dict]:
        return [json.loads(text) for text in self.sent_text]

    def control(self, event: str | None = None) -> list[dict]:
        return [
            frame for frame in self.frames()
            if frame.get("type") == terminal_control.CONTROL_TYPE
            and (event is None or frame.get("event") == event)
        ]


class _Manager:
    def __init__(self) -> None:
        self.pending_agent_callbacks = []
        self.websocket = None
        self.websocket_lock = asyncio.Lock()
        self.active_session_is_idle = True
        self.input_mode = "text"
        self.session = None
        self._starting_session_count = 0
        self.calls: list[tuple[str, object]] = []
        self.statuses: list[dict] = []
        self.cleanup_calls = 0
        self.voice_playing = False
        self.state = SimpleNamespace(phase=SimpleNamespace(name="IDLE"))

    def _is_voice_playing(self) -> bool:
        return self.voice_playing

    def set_goodbye_silent(self, active, reason) -> None:
        self.calls.append(("goodbye", active))

    def reset_session_start_circuit(self) -> None:
        return None

    def start_session(self, websocket, *_args, **_kwargs):
        self.calls.append(("start_session", websocket))

        async def _done() -> None:
            return None

        return _done()

    async def stream_data(self, message: dict) -> None:
        self.calls.append(("stream_data", message))

    def note_stream_input_ingress(self, _message) -> bool:
        return True

    async def handle_avatar_interaction(self, message) -> None:
        self.calls.append(("avatar_interaction", message))

    def request_end_session(self, **_kwargs):
        self.calls.append(("end_session", None))
        return asyncio.create_task(asyncio.sleep(0))

    async def send_status(self, payload: str) -> None:
        self.statuses.append(json.loads(payload))

    async def cleanup(self, expected_websocket=None, **_kwargs) -> None:
        self.cleanup_calls += 1
        if self.websocket is expected_websocket:
            self.websocket = None


async def _finalize_none(_name: str) -> int:
    return 0


def _install(monkeypatch, manager: _Manager, names=("Lan",)) -> dict:
    session_ids: dict[str, object] = {}
    sessions = {name: manager for name in names}

    async def _route_external(_name: str, _message: dict):
        return False

    monkeypatch.setattr(websocket_router, "get_config_manager", lambda: object())
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: sessions)
    monkeypatch.setattr(websocket_router, "get_session_id", lambda: session_ids)
    external_route_registry.register_external_route_kind(
        external_route_registry.ExternalRouteKind(
            kind="game",
            is_active=lambda _name: False,
            route_stream_message=_route_external,
            on_start_session=None,
            finalize_for_character=_finalize_none,
            current_instance=lambda _name: "test-instance",
            audio_passthrough=True,
        )
    )
    return session_ids


async def _settle(rounds: int = 20) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


def _connect(socket: _LiveSocket, name: str = "Lan") -> asyncio.Task:
    return asyncio.create_task(websocket_router.websocket_endpoint(socket, name))


async def _two_terminals(monkeypatch, manager: _Manager | None = None):
    manager = manager or _Manager()
    session_ids = _install(monkeypatch, manager)
    a = _LiveSocket("tid-a", "pid-a")
    a_task = _connect(a)
    await _until(lambda: manager.websocket is a)
    b = _LiveSocket("tid-b", "pid-b")
    b_task = _connect(b)
    await _until(lambda: b.control("role"))
    return manager, session_ids, a, a_task, b, b_task


async def _close(*pairs) -> None:
    for socket, task in pairs:
        if not task.done():
            socket.hang_up()
    for _socket, task in pairs:
        try:
            await _until(task.done)
        except AssertionError:
            # A stuck handler must not keep running behind the failure.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        await task


def _request(socket: _LiveSocket, op: str = "request") -> None:
    socket.push({"action": terminal_control.CONTROL_TYPE, "op": op})


def _answer(socket: _LiveSocket, answer: str, check: dict) -> None:
    socket.push({
        "action": terminal_control.CONTROL_TYPE,
        "op": "check_reply",
        "check_id": check["check_id"],
        "answer": answer,
    })


async def _hand_over(controller: _LiveSocket, requester: _LiveSocket) -> None:
    seen = len(controller.control("check"))
    _request(requester)
    await _until(lambda: len(controller.control("check")) == seen + 1)
    _answer(controller, "ok", controller.control("check")[-1])
    await _until(lambda: len(controller.control("check")) == seen + 2)
    assert controller.control("check")[-1]["phase"] == "final"
    _answer(controller, "ok", controller.control("check")[-1])
    await _until(lambda: requester.control("role")[-1]["role"] == "controller"
                 and controller.control("role")
                 and controller.control("role")[-1]["role"] == "readonly")


# ---------------------------------------------------------------------------
# Controller grants
# ---------------------------------------------------------------------------


@pytest.fixture(params=[None, "1", "0"], ids=["default", "enabled", "disabled"])
def scopes_enabled(monkeypatch, request) -> bool:
    if request.param is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", request.param)
    return request.param != "0"


def _scope_frame(controller: _LiveSocket) -> dict:
    scope = controller._neko_action_scope
    parsed = uuid.UUID(scope)
    assert parsed.hex == scope and parsed.version == 4
    return {"type": terminal_control.CONTROL_TYPE, "event": "action_scope", "action_scope": scope}


async def _controller_grant(controller: _LiveSocket, enabled: bool, *readers: _LiveSocket) -> list[dict]:
    """Wait for the private sender, then check the entire initial control stream."""
    if enabled:
        await _until(lambda: controller.control("action_scope"))
    await _settle()
    frames = [_scope_frame(controller)] if enabled else []
    if not enabled:
        assert not getattr(controller, "_neko_action_scope", None)
    assert controller.control() == frames
    for reader in readers:
        assert not getattr(reader, "_neko_action_scope", None)
        assert reader.control("action_scope") == []
    return frames


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [("tid-a", "pid-a"), ("", "")])
async def test_single_terminal_has_only_its_grant_and_is_not_hooked(monkeypatch, identity, scopes_enabled) -> None:
    manager = _Manager()
    session_ids = _install(monkeypatch, manager)
    a = _LiveSocket(*identity)
    task = _connect(a)
    await _until(lambda: manager.websocket is a)
    grant = await _controller_grant(a, scopes_enabled)
    a.push({"action": "ping"})
    a.push({"action": "stream_data", "input_type": "text", "data": "hello"})
    await _until(lambda: ("stream_data" in [name for name, _ in manager.calls]))

    assert a.frames() == [*grant, {"type": "pong"}]
    assert not getattr(a, "_neko_terminal_mirror", False)
    assert "Lan" in session_ids
    assert terminal_control.readonly_count("Lan") == 0

    await _close((a, task))
    assert manager.cleanup_calls == 1
    assert not getattr(a, "_neko_action_scope", None)
    assert a.frames() == [*grant, {"type": "pong"}]


@pytest.mark.asyncio
async def test_same_page_reconnect_takes_over_without_role_frames(monkeypatch, scopes_enabled) -> None:
    manager = _Manager()
    _install(monkeypatch, manager)
    a = _LiveSocket("tid-a", "pid-a")
    a_task = _connect(a)
    await _until(lambda: manager.websocket is a)
    first = await _controller_grant(a, scopes_enabled)
    again = _LiveSocket("tid-a", "pid-a")
    again_task = _connect(again)
    await _until(lambda: manager.websocket is again)

    second = await _controller_grant(again, scopes_enabled)
    assert a.control() == first and not getattr(a, "_neko_action_scope", None)
    if scopes_enabled:
        assert first != second
    assert terminal_control.readonly_count("Lan") == 0
    await _close((a, a_task), (again, again_task))


# ---------------------------------------------------------------------------
# Read-only terminals
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_second_terminal_is_readonly_and_its_input_is_dropped(monkeypatch) -> None:
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    owner_id = session_ids["Lan"]

    assert b.control("role") == [{"type": "terminal_control", "event": "role", "role": "readonly"}]
    assert manager.websocket is a
    for message in (
        {"action": "start_session", "input_type": "text"},
        {"action": "stream_data", "input_type": "text", "data": "from b"},
        {"action": "avatar_interaction", "interaction_id": "x"},
        {"action": "goodbye_state", "active": True},
        {"action": "end_session"},
        {"action": "some_future_action"},
        {"action": "ping"},
    ):
        b.push(message)
    await _until(lambda: {"type": "pong"} in b.frames())

    assert manager.calls == []
    assert manager.statuses == []
    assert session_ids["Lan"] == owner_id
    assert terminal_control.readonly_count("Lan") == 1

    disconnect_time = websocket_router._ws_disconnect_time.get("Lan")
    await _close((b, b_task))
    assert manager.cleanup_calls == 0
    assert websocket_router._ws_disconnect_time.get("Lan") == disconnect_time
    await _close((a, a_task))


@pytest.mark.asyncio
async def test_readonly_page_still_reports_its_music_player_state(monkeypatch) -> None:
    # A demoted page keeps playing the song it started: its player state is
    # still recorded (the narrow path a superseded socket also takes) under its
    # own connection, so the record is dropped when that page closes, and
    # nothing else it sends gets through.
    recorded: list[tuple[object, dict, object]] = []
    monkeypatch.setattr(websocket_router, "handle_music_playback_state",
                        lambda mgr, message, *, websocket=None:
                        recorded.append((mgr, message, websocket)) or True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    state = {"action": "music_playback_state", "state": "ended", "playback_id": "p1",
             "playback_window_id": "w1", "playback_started_at": 1.0, "track": {"name": "song"}}

    b.push(state)
    b.push({"action": "stream_data", "input_type": "text", "data": "from b"})
    b.push({"action": "ping"})
    await _until(lambda: {"type": "pong"} in b.frames())

    assert recorded == [(manager, state, b)]
    assert manager.calls == []
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_controller_display_frames_are_copied_by_type(monkeypatch, scopes_enabled) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    grant = await _controller_grant(a, scopes_enabled, b)
    setattr(b, VISIT_SOCKET_BOUND_ATTR, True)  # passed visit_bind

    await manager.websocket.send_json({"type": "assistant_response", "text": "hi", "isNewMessage": True})
    await manager.websocket.send_json({"type": "plugin_view", "view": {"id": "v1"}})
    await manager.websocket.send_text(json.dumps({"type": "visit_line", "text": "hello"}))
    await manager.websocket.send_json({"type": "status", "message": "{}"})
    await manager.websocket.send_json({"type": "audio_chunk", "data": "x"})
    await manager.websocket.send_json({"type": "session_started", "input_mode": "text"})
    await manager.websocket.send_json({"type": "pong"})
    await manager.websocket.send_json({"type": "brand_new_type"})
    await _until(lambda: len(b.frames()) >= 5)
    await _settle()

    assert a.control() == grant
    assert b.control() == [{"type": terminal_control.CONTROL_TYPE, "event": "role", "role": "readonly"}]
    # Both sockets start with the exact control frames above. Only the four
    # display frames, including the new type, are copied byte for byte.
    assert [frame["type"] for frame in b.frames()[1:]] == [
        "assistant_response", "plugin_view", "visit_line", "brand_new_type",
    ]
    display = a.sent_text[len(grant):]
    assert b.sent_text[1:] == [display[0], display[1], display[2], display[7]]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_studio_actions_and_originals_stay_with_the_actual_controller(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from starlette.websockets import WebSocketState

    from main_logic.core.turn import TurnMixin
    from main_logic.role_runtime import runtime
    from utils import preferences

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    settings = {"companionHobbies": True}
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(
        return_value=SimpleNamespace(revision=1, settings=settings),
    ))
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value=settings))
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager.render_chat_blocks = TurnMixin.render_chat_blocks.__get__(manager)
    owner = runtime.get_runtime(manager)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    a.client_state = b.client_state = WebSocketState.CONNECTED

    def views(page):
        return [frame for frame in page.frames() if frame.get("type") == "life_surface"]

    async def request(page, op, revision=None):
        count = len(views(page))
        page.push({"action": "life_surface", "op": op, "revision": revision})
        await _until(lambda: len(views(page)) > count)
        return views(page)[-1]

    try:
        await _controller_grant(a, True, b)
        # The desktop pages subscribe to visit updates even during ordinary chat.
        setattr(a, VISIT_SOCKET_BOUND_ATTR, True)
        original = await request(a, "sync")
        assert not list(tmp_path.rglob("*.sqlite3"))
        with monkeypatch.context() as visit:
            visit.setattr(websocket_router, "_visit_owns_input", lambda name: True)
            a.push({"action": "life_surface", "op": "work", "revision": original["revision"]})
            a.push({"action": "ping"})
            await _until(lambda: any(f["type"] == "pong" for f in a.frames()))
            assert not owner.component("work").mode and views(a) == [original]
        b.push({"action": "life_surface", "op": "work", "revision": original["revision"]})
        picked = await request(a, "choose_cover", original["revision"])
        assert not picked["working"] and picked["work"]["kind"] == "cover"
        shown = await request(a, "show_work", picked["revision"])
        assert shown["result"] == "ok"
        assert any(frame.get("type") == "chat_blocks" and frame.get("request_id") == shown["request_id"]
                   for frame in a.frames())
        await _hand_over(a, b)
        assert not views(b) and not any(frame.get("type") == "chat_blocks" for frame in b.frames())
        transferred = await request(b, "sync")
        assert transferred["revision"] != picked["revision"]
        assert (await request(b, "work", picked["revision"]))["result"] == "stale"
        assert not manager.calls and not manager.statuses and not owner.input_revision
    finally:
        await _close((a, a_task), (b, b_task))
        await owner.aclose()


def test_sync_admission_tracks_controller_and_reader_without_starting_senders(monkeypatch) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.websocket = _LiveSocket("tid-a", "pid-a")
    roster = dict(session_id_map={}, session_manager={"Lan": manager})
    controller = terminal_control.admit("Lan", manager.websocket, uuid.uuid4(), **roster)
    reader = terminal_control.admit("Lan", _LiveSocket("tid-b", "pid-b"), uuid.uuid4(), **roster)

    assert terminal_control.current_viewing_controller(manager) is controller
    assert terminal_control.is_readonly(reader)
    assert terminal_control.readonly_count("Lan") == 1
    for terminal in (controller, reader):
        assert terminal.queue is None and terminal.pump is None
        assert not getattr(terminal.websocket, "_neko_action_scope", None)
        assert terminal.websocket.frames() == []


@pytest.mark.asyncio
async def test_action_scope_follows_control_not_the_shared_page_stamp(monkeypatch, scopes_enabled) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    try:
        first = await _controller_grant(a, scopes_enabled, b)
        if scopes_enabled:
            assert a._neko_action_scope != a.query_params["pid"]

        await _hand_over(a, b)
        await _settle()
        second = [_scope_frame(b)] if scopes_enabled else []
        assert b.control("action_scope") == second
        assert a.control("action_scope") == first
        assert manager.websocket is b and not getattr(a, "_neko_action_scope", None)

        await _hand_over(b, a)
        await _settle()
        third = [_scope_frame(a)] if scopes_enabled else []
        assert a.control("action_scope") == first + third
        assert b.control("action_scope") == second
        assert manager.websocket is a and not getattr(b, "_neko_action_scope", None)
        if scopes_enabled:
            assert len({f["action_scope"] for f in first + second + third}) == 3
    finally:
        await _close((a, a_task), (b, b_task))
    assert not getattr(a, "_neko_action_scope", None)


@pytest.mark.asyncio
async def test_action_scope_rotates_on_same_page_reconnect(monkeypatch) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _Manager()
    _install(monkeypatch, manager)
    original, again = _LiveSocket("tid-a", "pid-a"), _LiveSocket("tid-a", "pid-a")
    first_task = _connect(original)
    await _until(lambda: bool(original.control("action_scope")))
    initial = original.control("action_scope")[0]["action_scope"]
    next_task = _connect(again)
    try:
        await _until(lambda: bool(again.control("action_scope")))
        await _settle()
        assert len(original.control("action_scope")) == len(again.control("action_scope")) == 1
        assert again.control("action_scope")[0]["action_scope"] != initial
        assert not original._neko_action_scope
        assert manager.websocket is again
    finally:
        await _close((original, first_task), (again, next_task))


@pytest.mark.asyncio
async def test_role_confirmation_stays_on_controller_socket(monkeypatch) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    try:
        for task_id in ("role-action:local", "self-settings:one", "nekopower-enable:two", "ordinary"):
            for question in ({"kind": "confirmation"}, None):
                await manager.websocket.send_json({
                    "type": "nekopower_question", "task_id": task_id, "question": question,
                })
        await _until(lambda: any(f.get("task_id") == "ordinary" and f["question"] is None for f in b.frames()))
        assert [f.get("task_id") for f in a.frames()].count("role-action:local") == 2
        assert [f["task_id"] for f in b.frames() if f.get("type") == "nekopower_question"] == [
            "self-settings:one", "self-settings:one", "nekopower-enable:two", "nekopower-enable:two",
            "ordinary", "ordinary",
        ]
    finally:
        await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_visit_frames_reach_only_readers_that_passed_visit_bind(monkeypatch) -> None:
    # Visit frames (invite codes, transcripts) go only to sockets that passed
    # visit_bind; a read-only page that did not must not get them as copies.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    setattr(c, VISIT_SOCKET_BOUND_ATTR, True)

    await manager.websocket.send_text(json.dumps({"type": "visit_line", "text": "hello"}))
    await manager.websocket.send_json({"type": "assistant_response", "text": "hi", "isNewMessage": True})
    await _until(lambda: [f for f in b.frames() if f.get("type") == "assistant_response"]
                 and [f for f in c.frames() if f.get("type") == "assistant_response"])
    await _settle()

    assert [f["type"] for f in b.frames() if f.get("type") != terminal_control.CONTROL_TYPE] == ["assistant_response"]
    assert [f["type"] for f in c.frames() if f.get("type") != terminal_control.CONTROL_TYPE] == [
        "visit_line", "assistant_response"]
    assert c.closed is False and b.closed is False
    await _close((a, a_task), (b, b_task), (c, c_task))


@pytest.mark.asyncio
async def test_task_outcome_cards_are_copied(monkeypatch) -> None:
    # Agent task outcome cards (sent to the controller's socket in two steps)
    # only render in chat, so read-only pages see them too.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "task_outcome_stage", "delivery_id": "d1", "block": {}})
    await manager.websocket.send_json({"type": "task_outcome_commit", "delivery_id": "d1", "mode": "standalone"})
    await _until(lambda: len([f for f in b.frames() if f.get("type", "").startswith("task_outcome")]) == 2)

    copied = [frame["type"] for frame in b.frames() if frame.get("type") != terminal_control.CONTROL_TYPE]
    assert copied == ["task_outcome_stage", "task_outcome_commit"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_typed_text_is_copied_as_user_transcript(monkeypatch) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "stream_data", "input_type": "text", "data": "  hello there "})
    a.push({"action": "stream_data", "input_type": "screen", "data": "data:image/png;base64,AAAA"})
    await _until(lambda: [m for m in b.frames() if m.get("type") == "user_transcript"])
    await _settle()

    transcripts = [m for m in b.frames() if m.get("type") == "user_transcript"]
    assert transcripts == [{"type": "user_transcript", "text": "hello there"}]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_emotion_result_reaches_readonly_terminals(monkeypatch) -> None:
    from main_routers.system_router import emotion

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    emotion._push_emotion_update("Lan", "happy", 0.9)
    await _until(lambda: [m for m in b.frames() if m.get("type") == "emotion"])

    assert [m for m in b.frames() if m.get("type") == "emotion"] == [
        {"type": "emotion", "emotion": "happy", "confidence": 0.9}
    ]
    assert not [m for m in a.frames() if m.get("type") == "emotion"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_stalled_readonly_terminal_is_disconnected_instead_of_losing_frames(monkeypatch) -> None:
    monkeypatch.setattr(terminal_control, "QUEUE_MAX", 2)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    await _settle()
    stuck = asyncio.Event()

    async def never_sends(_payload):
        await stuck.wait()

    b.send_text = never_sends
    for index in range(6):
        await manager.websocket.send_json({"type": "assistant_response", "text": str(index)})
    await _until(lambda: b.closed)

    assert b.close_code == terminal_control.CLOSE_CODE_TRY_AGAIN
    assert terminal_control.readonly_count("Lan") == 0
    assert manager.websocket is a
    stuck.set()
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_promoted_terminal_with_a_full_queue_is_disconnected_not_left_locked(monkeypatch) -> None:
    # A read-only page that fell behind is promoted with its copy queue full.
    # Its role frame cannot be queued: rather than dropping it (the page would
    # stay locked while the roster counts it as the controller), the socket is
    # closed and the page comes back as itself.
    monkeypatch.setattr(terminal_control, "QUEUE_MAX", 2)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    delivered: list[int] = []

    async def trigger_agent_callbacks() -> None:
        delivered.append(len(manager.pending_agent_callbacks))

    manager.trigger_agent_callbacks = trigger_agent_callbacks
    manager.pending_agent_callbacks = ["task finished"]
    await _settle()
    _request(b)
    await _until(lambda: a.control("check"))
    await _until(lambda: b.control("queue"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)

    stuck = asyncio.Event()

    async def never_sends(_payload):
        await stuck.wait()

    b.send_text = never_sends
    roster = terminal_control._rosters["Lan"]
    reader = next(t for t in roster.terminals if t.websocket is b)
    filler = json.dumps({"type": "assistant_response", "text": "backlog"})
    terminal_control._enqueue(reader, filler)  # taken by the pump, stuck sending
    await _settle()
    while not reader.queue.full():
        reader.queue.put_nowait(filler)

    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.closed)

    assert b.close_code == terminal_control.CLOSE_CODE_TRY_AGAIN
    assert a.control("role")[-1]["role"] == "readonly"  # the handover did happen
    await _until(lambda: not terminal_control._rosters["Lan"].switching)
    await _settle()
    # Nothing is caught up on the socket being closed: its page reconnects.
    assert delivered == []
    stuck.set()
    await _close((a, a_task), (b, b_task))


# ---------------------------------------------------------------------------
# Asking for control
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_check_and_handover_when_controller_is_idle(monkeypatch) -> None:
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    a_id = session_ids["Lan"]

    _request(b)
    await _until(lambda: a.control("check"))
    assert b.control("queue")[-1]["state"] == "queued"
    first = a.control("check")[-1]
    assert first["phase"] == "request"
    _answer(a, "ok", first)
    await _until(lambda: [c for c in a.control("check") if c["phase"] == "final"])
    assert a.control("handover_pending")
    assert manager.websocket is a  # not switched before the final check
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b and a.control("role")
                 and b.control("role")[-1]["role"] == "controller")

    assert session_ids["Lan"] != a_id
    assert a.control("role")[-1]["role"] == "readonly"

    # Roles really swapped: the old controller's input is dropped now.
    a.push({"action": "stream_data", "input_type": "text", "data": "late"})
    b.push({"action": "stream_data", "input_type": "text", "data": "mine"})
    await _until(lambda: [c for c in manager.calls if c[0] == "stream_data"])
    await _settle()
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == ["mine"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_handover_waits_for_the_turn_and_blocks_new_input(monkeypatch) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    a.push({"action": "start_session", "input_type": "text"})
    a.push({"action": "stream_data", "input_type": "text", "data": "one more"})
    a.push({"action": "end_session"})
    await _until(lambda: ("end_session", None) in manager.calls)
    await asyncio.sleep(0.05)
    assert [c[0] for c in manager.calls] == ["end_session"]
    assert len(a.control("check")) == 1  # still waiting for the reply to finish

    manager.session._is_responding = False
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    await _close((a, a_task), (b, b_task))


async def _proactive_round(manager: _Manager, *, speaking: bool):
    from main_logic.session_state import SessionEvent, SessionStateMachine

    manager.state = SessionStateMachine(lanlan_name="Lan")
    await manager.state.fire(SessionEvent.PROACTIVE_START, round_id="r1")
    if speaking:
        await manager.state.fire(SessionEvent.PROACTIVE_PHASE2, round_id="r1")
    return manager.state


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["request", "take_now"])
async def test_handover_cancels_a_proactive_round_still_preparing(monkeypatch, op) -> None:
    # Opening a page starts a greeting round that may spend a minute fetching
    # before it says anything; typed input would cancel it, so does a handover.
    manager = _Manager()
    state = await _proactive_round(manager, speaking=False)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    assert not state.is_proactive_preempted()

    _request(b, op)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    assert a.control("check")[-1]["phase"] == "final"
    assert state.is_proactive_preempted()  # it aborts at its next checkpoint
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_handover_waits_for_a_proactive_round_already_speaking(monkeypatch) -> None:
    from main_logic.session_state import SessionEvent

    manager = _Manager()
    state = await _proactive_round(manager, speaking=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    await asyncio.sleep(0.05)
    assert len(a.control("check")) == 1  # waits for it to finish speaking
    assert not state.is_proactive_preempted()

    await state.fire(SessionEvent.PROACTIVE_DONE, round_id="r1")
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_send_opened_before_the_request_is_finished_before_handing_over(monkeypatch) -> None:
    # A typed send with no session running: start_session goes out first and
    # its text only seconds later. A request in between must neither hand over
    # nor drop that text.
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    await asyncio.sleep(0.1)
    assert len(a.control("check")) == 1  # the send is still opening: no final check

    a.push({"action": "stream_data", "input_type": "text", "data": "sent before"})
    await _until(lambda: any(c[0] == "stream_data" for c in manager.calls))
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == ["sent before"]

    # Once the send is in, the next one is a new turn and is dropped again.
    a.push({"action": "stream_data", "input_type": "text", "data": "one more"})
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == ["sent before"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_opened_send_whose_text_never_comes_does_not_hold_the_handover(monkeypatch) -> None:
    monkeypatch.setattr(terminal_control, "TEXT_OPENING_S", 0.1)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
@pytest.mark.parametrize("same_page", [True, False])
async def test_an_unfinished_send_stays_with_the_page_that_opened_it(monkeypatch, same_page) -> None:
    # A opens a typed send and its connection drops before the text. The same
    # page reconnecting may still send that text; another page that becomes
    # the controller is not finishing A's send, so its text is a new turn.
    manager = _Manager()
    _install(monkeypatch, manager)
    a = _LiveSocket("tid-a", "pid-a")
    a_task = _connect(a)
    await _until(lambda: manager.websocket is a)
    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    a.hang_up()
    await asyncio.wait_for(a_task, 2)

    nxt = _LiveSocket("tid-a", "pid-a") if same_page else _LiveSocket("tid-b", "pid-b")
    nxt_task = _connect(nxt)
    await _until(lambda: manager.websocket is nxt)
    roster = terminal_control._rosters["Lan"]
    assert roster.holder is not None and roster.holder.pid == nxt.query_params["pid"]
    assert terminal_control._opening(roster, manager) is same_page
    await _close((nxt, nxt_task))


@pytest.mark.asyncio
async def test_an_unfinished_send_is_not_inherited_by_a_connection_without_ids(monkeypatch) -> None:
    # Two connections without a pid cannot be told apart: the second one is
    # not taken for the page that opened the send.
    manager = _Manager()
    _install(monkeypatch, manager)
    a = _LiveSocket()
    a_task = _connect(a)
    await _until(lambda: manager.websocket is a)
    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    a.hang_up()
    await asyncio.wait_for(a_task, 2)

    nxt = _LiveSocket()
    nxt_task = _connect(nxt)
    await _until(lambda: manager.websocket is nxt)
    roster = terminal_control._rosters["Lan"]
    assert roster.holder is not None and roster.holder.pid == ""
    assert terminal_control._opening(roster, manager) is False
    await _close((nxt, nxt_task))


@pytest.mark.asyncio
async def test_demotion_stops_the_old_controllers_screen_share(monkeypatch) -> None:
    # The demoted page's own screen_share_stopped arrives read-only and is
    # dropped, so the router stops the share for it: frames it sent before
    # the handover must not reach the next controller's session.
    class _ShareManager(_Manager):
        def handle_screen_share_stopped(self) -> None:
            self.calls.append(("screen_share_stopped", self.websocket))

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, _ShareManager())
    assert not any(c[0] == "screen_share_stopped" for c in manager.calls)
    await _hand_over(a, b)
    await _until(lambda: any(c[0] == "screen_share_stopped" for c in manager.calls))
    assert [c for c in manager.calls if c[0] == "screen_share_stopped"] == [("screen_share_stopped", b)]

    # The new controller's own stop is handled as before.
    b.push({"action": "screen_share_stopped"})
    await _until(lambda: len([c for c in manager.calls if c[0] == "screen_share_stopped"]) == 2)
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_voice_session_start_does_not_open_a_send(monkeypatch) -> None:
    # Only typed sends wait for their text; a voice start_session keeps the
    # existing behaviour (idle controller hands over at once).
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "audio"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    await _close((a, a_task), (b, b_task))


class _LeaseManager(_Manager):
    """The microphone lease bookkeeping the router drives (MicLease mixin)."""

    def __init__(self) -> None:
        super().__init__()
        self._voice_lease_connection_id = ""
        self._voice_lease_generation = -1

    def _begin_voice_input_connection(self, connection_id: str) -> bool:
        if connection_id == self._voice_lease_connection_id:
            return False
        self._voice_lease_connection_id = connection_id
        self._voice_lease_generation = -1
        return True

    def _set_voice_input_websocket(self, _connection_id, _websocket) -> None:
        return None

    def _clear_voice_input_websocket(self) -> None:
        return None

    async def _revoke_voice_input_connection(self, connection_id: str) -> bool:
        if connection_id != self._voice_lease_connection_id:
            return False
        self._voice_lease_connection_id = ""
        self._voice_lease_generation = -1
        return True

    async def _handle_voice_input_control(self, _event, lease_generation, **_kwargs) -> bool:
        if int(lease_generation) <= self._voice_lease_generation:
            return False
        self._voice_lease_generation = int(lease_generation)
        return True


def _lease_sync(socket: _LiveSocket, generation: int, *, engaged: bool) -> None:
    socket.push({
        "action": "voice_input_control",
        "event": "lease_sync",
        "owner": "core",
        "hard_muted": False,
        "focus_suppressed": False,
        "engaged": engaged,
        "lease_generation": generation,
    })


@pytest.mark.asyncio
async def test_passive_lease_sync_after_regaining_control_does_not_block_the_next_controller(monkeypatch) -> None:
    # Each page numbers its lease messages itself. A terminal that used voice,
    # lost control and got it back must not apply its passive snapshot to the
    # (revoked) lease: that raised the generation past what the other page had
    # counted to, and every control from that page was then rejected as stale.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, _LeaseManager())

    _lease_sync(a, 5, engaged=True)
    await _until(lambda: manager._voice_lease_generation == 5)
    await _hand_over(a, b)
    assert manager._voice_lease_connection_id == ""
    _lease_sync(b, 1, engaged=True)
    await _until(lambda: manager._voice_lease_generation == 1)
    await _hand_over(b, a)

    _lease_sync(a, 9, engaged=False)  # sent by the handshake on regaining control
    a.push({"action": "ping"})
    await _until(lambda: {"type": "pong"} in a.frames())
    assert manager._voice_lease_generation == -1
    await _hand_over(a, b)

    _lease_sync(b, 2, engaged=False)
    _lease_sync(b, 3, engaged=True)  # starting voice claims the lease again
    await _until(lambda: manager._voice_lease_generation == 3)
    assert not [s for s in manager.statuses if s.get("code") == "VOICE_INPUT_CONTROL_REJECTED"]
    assert manager._voice_lease_connection_id == str(_ids["Lan"])
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_take_now_does_not_wait_for_the_turn(monkeypatch) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b, "take_now")
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    assert a.control("check")[-1]["phase"] == "final"
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["busy", "declined"])
async def test_busy_or_declined_controller_keeps_control(monkeypatch, answer) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, answer, a.control("check")[-1])
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == answer
    assert not a.control("handover_pending")
    assert not a.control("check_cancel")
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_confirming_controller_is_waited_for_without_a_time_limit(monkeypatch) -> None:
    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.5)  # room for the "confirming" reply to arrive first
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "confirming", a.control("check")[-1])
    await _until(lambda: b.control("queue") and b.control("queue")[-1]["state"] == "confirming")
    await asyncio.sleep(0.7)  # past the reply timeout
    assert manager.websocket is a
    assert not a.control("handover_pending")

    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_asking_again_does_not_time_out_a_controller_still_confirming(monkeypatch) -> None:
    # A browser's leave dialog holds the controller page: it said
    # "confirming" and cannot answer anything until its user does. The
    # requester cancelling and asking again must not turn that silence into "ok".
    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.3)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "confirming", a.control("check")[-1])
    await _until(lambda: b.control("queue") and b.control("queue")[-1]["state"] == "confirming")
    _request(b, "cancel")
    await _until(lambda: a.control("check_cancel"))

    _request(b)
    await _until(lambda: len(a.control("check")) == 2)
    await _until(lambda: b.control("queue") and b.control("queue")[-1]["state"] == "confirming")
    await asyncio.sleep(0.5)  # past the reply timeout
    assert manager.websocket is a
    assert not a.control("handover_pending")

    # The page answers again once its user has: checks are timed as before.
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    assert terminal_control._rosters["Lan"].confirming_holder is None
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["busy", "confirming"])
async def test_take_now_cannot_skip_a_busy_or_confirming_controller(monkeypatch, answer) -> None:
    # "Take now" only skips waiting for the turn to finish. A controller that
    # is busy (e.g. saving) or still asking its user keeps control.
    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.5)  # room for the reply to arrive first
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b, "take_now")
    await _until(lambda: a.control("check"))
    _answer(a, answer, a.control("check")[-1])
    if answer == "busy":
        await _until(lambda: b.control("denied"))
        assert b.control("denied")[-1]["reason"] == "busy"
    else:
        await _until(lambda: b.control("queue") and b.control("queue")[-1]["state"] == "confirming")
        await asyncio.sleep(0.7)  # past the reply timeout

    assert manager.websocket is a
    assert len(a.control("check")) == 1
    assert not a.control("handover_pending")
    assert not [r for r in b.control("role") if r["role"] == "controller"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_unresponsive_controller_frontend_counts_as_ok(monkeypatch) -> None:
    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.02)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    _request(b)
    await _until(lambda: manager.websocket is b and a.control("role"))
    assert a.control("role")[-1]["role"] == "readonly"
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_cancel_withdraws_the_request_and_clears_handover(monkeypatch) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    _request(b, "cancel")
    await _until(lambda: a.control("handover_cleared"))

    a.push({"action": "stream_data", "input_type": "text", "data": "back to normal"})
    await _until(lambda: [c for c in manager.calls if c[0] == "stream_data"])
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_cancel_is_said_back_to_the_terminal_that_cancelled(monkeypatch) -> None:
    # A desktop pet window shares the connection with the chat window whose
    # card was cancelled: it learns from this that it is no longer queued.
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b)
    await _until(lambda: b.control("queue"))
    _request(b, "cancel")
    await _until(lambda: b.control("queue")[-1]["state"] == "cancelled")
    _request(b, "cancel")  # no longer queued: nothing more is said
    await _settle()
    assert [f["state"] for f in b.control("queue")].count("cancelled") == 1
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["request", "take_now"])
async def test_visit_in_progress_denies_the_request(monkeypatch, op) -> None:
    import utils.visit_route_state as visit_route_state

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    monkeypatch.setattr(visit_route_state, "is_visit_route_active", lambda _name: True)

    _request(b, op)
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "visit"
    assert not a.control("check")
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_visit_starting_while_the_handover_waits_denies_it(monkeypatch) -> None:
    import utils.visit_route_state as visit_route_state

    visiting = False
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    monkeypatch.setattr(visit_route_state, "is_visit_route_active", lambda _name: visiting)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    visiting = True  # started before the turn ended
    manager.session._is_responding = False
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "visit"
    assert len(a.control("check")) == 1  # no final check
    await _until(lambda: a.control("handover_cleared"))
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_visit_starting_during_the_final_check_keeps_the_controller(monkeypatch) -> None:
    # The busy check runs before the final check is sent; a visit that
    # starts while the controller tidies its windows must still stop it.
    import utils.visit_route_state as visit_route_state

    visiting = False
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    monkeypatch.setattr(visit_route_state, "is_visit_route_active", lambda _name: visiting)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    assert a.control("check")[-1]["phase"] == "final"
    visiting = True
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "visit"
    assert manager.websocket is a
    assert not [f for f in b.control("role") if f["role"] == "controller"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_game_starting_during_the_final_check_leaves_the_voice_session_alone(monkeypatch) -> None:
    # Refused before the old controller's voice session is ended: control
    # stays with it, so its voice chat must not be cut for nothing.
    import utils.game_route_state as game_route_state

    playing = False
    manager = _Manager()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=False)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    monkeypatch.setattr(game_route_state, "is_game_route_active", lambda _name: playing)

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    assert a.control("check")[-1]["phase"] == "final"
    playing = True
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "game"
    assert ("end_session", None) not in manager.calls
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_game_starting_while_take_now_waits_for_the_reply_leaves_the_voice_session_alone(monkeypatch) -> None:
    # "Take now" waits for the voice reply before ending the session. A game
    # started in that wait keeps control with the controller, so its voice
    # chat must not be cut on the way to the refusal.
    import utils.game_route_state as game_route_state

    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.05)
    playing = False
    manager = _Manager()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    monkeypatch.setattr(game_route_state, "is_game_route_active", lambda _name: playing)

    _request(b, "take_now")
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: terminal_control._rosters["Lan"].switching)
    playing = True
    manager.session._is_responding = False
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "game"
    assert ("end_session", None) not in manager.calls
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_controller_leaving_during_the_switch_is_a_takeover_even_while_busy(monkeypatch) -> None:
    # The final check went unanswered, so its timer runs the switch in a task
    # of its own. The controller closes its page while the switch waits for
    # its voice session: that is a takeover, the busy check is for a
    # controller still there (its page holds the visit transport).
    import utils.visit_route_state as visit_route_state

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def slow_voice_end(*_args, **_kwargs):
        waiting.set()
        await release.wait()
        return "ok"

    monkeypatch.setattr(terminal_control, "_end_old_voice_session", slow_voice_end)
    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.05)
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await asyncio.wait_for(waiting.wait(), 3)
    roster = terminal_control._rosters["Lan"]
    monkeypatch.setattr(visit_route_state, "is_visit_route_active", lambda _name: True)
    a.hang_up()
    await asyncio.wait_for(a_task, 2)
    release.set()
    await _until(lambda: not roster.switching)

    assert roster.holder is not None and roster.holder.websocket is b
    assert manager.websocket is b
    await _until(lambda: [f for f in b.control("role") if f["role"] == "controller"])
    assert not b.control("denied")
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_theater_in_progress_denies_the_request(monkeypatch) -> None:
    import utils.theater_activity as theater_activity

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    monkeypatch.setattr(theater_activity, "is_theater_active", lambda _name, **_kw: True)

    _request(b, "take_now")
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "theater"
    assert not a.control("check")
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["request", "take_now"])
async def test_third_terminal_cannot_ask_while_another_request_is_open(monkeypatch, op) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))

    _request(b)
    await _until(lambda: a.control("check"))
    _request(c, op)
    await _until(lambda: c.control("denied"))
    assert c.control("denied")[-1]["reason"] == "another_request"
    assert len(a.control("check")) == 1

    # B's request goes on unaffected and B gets control.
    _answer(a, "ok", a.control("check")[-1])
    manager.session._is_responding = False
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: manager.websocket is b)

    # Once that request is settled, C may ask again (now B is asked).
    _request(c)
    await _until(lambda: b.control("check"))
    assert c.control("queue")[-1]["state"] == "queued"
    await _close((a, a_task), (b, b_task), (c, c_task))


@pytest.mark.asyncio
async def test_rapid_back_and_forth_handovers_stay_consistent(monkeypatch) -> None:
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    for _ in range(3):
        await _hand_over(a, b)
        assert manager.websocket is b
        await _hand_over(b, a)
        assert manager.websocket is a
    assert terminal_control.readonly_count("Lan") == 1

    b.push({"action": "stream_data", "input_type": "text", "data": "read-only"})
    a.push({"action": "stream_data", "input_type": "text", "data": "controller"})
    await _until(lambda: [c for c in manager.calls if c[0] == "stream_data"])
    await _settle()
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == ["controller"]
    await _close((a, a_task), (b, b_task))


# ---------------------------------------------------------------------------
# Disconnects and reconnects
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_controller_leaving_hands_control_to_the_queued_terminal(monkeypatch) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    _request(b)
    await _until(lambda: a.control("check"))
    await _close((a, a_task))
    await _until(lambda: b.control("role") and b.control("role")[-1]["role"] == "controller")

    assert manager.websocket is b
    assert manager.cleanup_calls == 1
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_controller_reconnecting_within_reservation_gets_control_back(monkeypatch, scopes_enabled) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    previous = await _controller_grant(a, scopes_enabled, b)

    await _close((a, a_task))
    assert manager.websocket is None
    refreshed = _LiveSocket("tid-a", "pid-a2")
    refreshed_task = _connect(refreshed)
    await _until(lambda: manager.websocket is refreshed)

    current = await _controller_grant(refreshed, scopes_enabled, b)
    assert not getattr(a, "_neko_action_scope", None)
    if scopes_enabled:
        assert current != previous
    assert b.control("role")[-1]["role"] == "readonly"
    await _close((refreshed, refreshed_task), (b, b_task))


@pytest.mark.asyncio
async def test_lapsed_reservation_hands_control_to_the_earliest_readonly(monkeypatch) -> None:
    monkeypatch.setattr(terminal_control, "RESERVATION_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await _close((a, a_task))
    await _until(lambda: b.control("role") and b.control("role")[-1]["role"] == "controller")
    assert manager.websocket is b
    await _close((b, b_task))


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["failed", "succeeded", "invalid", "reconnected", "cancelled", "left"])
async def test_reservation_lapsing_during_switch_keeps_only_the_original_waiter(monkeypatch, outcome) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    ids = _install(monkeypatch, manager)
    holder = _LiveSocket("holder", "holder")
    first = _connect(holder)
    await _until(lambda: manager.websocket is holder)
    original, waiter = _LiveSocket("b", "b"), _LiveSocket("c", "c")
    original.query_params["character_uid"] = "a" * 32
    if outcome == "invalid":
        waiter.query_params["character_uid"] = "a" * 32
    pairs = [(holder, first)]
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_voice_end(*_args, **_kwargs):
        entered.set()
        await release.wait()
        return "ok"

    monkeypatch.setattr(terminal_control, "_end_old_voice_session", slow_voice_end)
    pending = []
    try:
        for page in (original, waiter):
            pairs.append((page, _connect(page)))
            await _until(lambda: page.control("role"))
        roster = terminal_control._rosters["Lan"]
        if outcome == "cancelled":
            # The final check can time out and start a switch in its own
            # task. B then cancels, so C can queue before the switch exits.
            monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.05)
            _request(original)
            await _until(lambda: holder.control("check"))
            _answer(holder, "ok", holder.control("check")[-1])
            await asyncio.wait_for(entered.wait(), 2)
            _request(original, "cancel")
            await _until(lambda: not roster.waiting)
        else:
            pending.append(asyncio.create_task(terminal_control._switch(
                roster, roster.readers()[0], old=roster.holder,
            )))
            await asyncio.wait_for(entered.wait(), 2)

        _request(waiter)
        await _until(lambda: waiter.control("queue"))
        await _close((holder, first))
        reservation = roster.reservation
        assert reservation is not None and reservation.value == "c"
        roster.reservation_timer.cancel()
        reservation.expires_at = time.monotonic() - 1
        pending.append(asyncio.create_task(terminal_control._reservation_lapsed(roster, reservation)))
        await _settle()
        assert roster.switching and roster.reservation is None and roster.holder is None
        if outcome == "left":
            await _close(pairs[-1])
        elif outcome == "reconnected":
            again = _LiveSocket("c", "c")
            pairs.append((again, _connect(again)))
            await _until(lambda: again.control("role"))
        if outcome not in ("succeeded", "cancelled"):
            manager._window_registry_uid = "b" * 32
        release.set()
        await asyncio.wait_for(asyncio.gather(*pending), 2)
        await _until(lambda: not roster.switching)
        await _settle()
        if outcome in ("invalid", "reconnected", "left"):
            assert roster.holder is None and manager.websocket is None
            assert not waiter.control("action_scope")
            if outcome == "invalid":
                assert waiter.close_code == 4409 and not roster.readers()
            if outcome == "reconnected":
                assert not again.control("action_scope") and not again.closed
                assert [t.websocket for t in roster.readers()] == [again]
        else:
            winner = original if outcome == "succeeded" else waiter
            loser = waiter if winner is original else original
            assert manager.websocket is winner and roster.holder.websocket is winner
            assert ids["Lan"] == roster.holder.session_uuid
            assert winner.control("action_scope") == [_scope_frame(winner)]
            assert not loser.control("action_scope")
    finally:
        release.set()
        await asyncio.gather(*pending, return_exceptions=True)
        await _close(*pairs)


@pytest.mark.asyncio
async def test_page_joining_as_the_reservation_lapses_does_not_cancel_the_handover(monkeypatch) -> None:
    # The controller left and B waits for its reservation to lapse. A page
    # that connects after the deadline but before the lapse has run joins
    # read-only; the lapse must still hand control to B, or no page holds it.
    monkeypatch.setattr(terminal_control, "RESERVATION_S", 30)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    await _close((a, a_task))
    roster = terminal_control._rosters["Lan"]
    reservation = roster.reservation
    assert reservation is not None and roster.reservation_timer is not None
    reservation.expires_at = time.monotonic() - 0.01  # past due, lapse not run yet

    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    assert c.control("role")[-1]["role"] == "readonly"

    await terminal_control._reservation_lapsed(roster, reservation)  # the timer firing
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert manager.websocket is b
    assert c.control("role")[-1]["role"] == "readonly"
    await _close((b, b_task), (c, c_task))


@pytest.mark.asyncio
async def test_duplicated_tab_comes_back_readonly_with_a_new_terminal_id(monkeypatch) -> None:
    manager = _Manager()
    _install(monkeypatch, manager)
    original = _LiveSocket("tid-a", "pid-a")
    original_task = _connect(original)
    await _until(lambda: manager.websocket is original)
    duplicate = _LiveSocket("tid-a", "pid-copy")
    duplicate_task = _connect(duplicate)
    await _until(lambda: manager.websocket is duplicate)

    # The displaced page reconnects while the copy still lives.
    returning = _LiveSocket("tid-a", "pid-a")
    returning_task = _connect(returning)
    await _until(lambda: returning.control("role"))

    role = returning.control("role")[-1]
    assert role["role"] == "readonly"
    assert role["tid"] and role["tid"] != "tid-a"
    assert manager.websocket is duplicate
    await _close((original, original_task), (duplicate, duplicate_task), (returning, returning_task))


@pytest.mark.asyncio
async def test_config_reload_gives_control_back_to_the_same_tab(monkeypatch, scopes_enabled) -> None:
    # Saving settings sends reload_page and every page reloads (new pid, same
    # tid). Whichever page comes back first, the tab that had control gets
    # it back and the other stays read-only.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    previous = await _controller_grant(a, scopes_enabled, b)

    await manager.websocket.send_json({"type": "reload_page"})
    await _until(lambda: [m for m in b.frames() if m.get("type") == "reload_page"])
    await _close((a, a_task), (b, b_task))

    # Strict reservation: even a brand-new tab opened while the pages reload
    # does not take control ahead of the tab that had it.
    reservation = terminal_control._rosters["Lan"].reservation
    assert reservation is not None and reservation.kind == "tid" and reservation.value == "tid-a"
    assert reservation.strict
    fresh = _LiveSocket("tid-new", "pid-new")
    fresh_task = _connect(fresh)
    await _until(lambda: fresh.control("role"))
    assert fresh.control("role")[-1]["role"] == "readonly"

    b2 = _LiveSocket("tid-b", "pid-b2")
    b2_task = _connect(b2)
    await _until(lambda: b2.control("role"))
    assert b2.control("role")[-1]["role"] == "readonly"
    assert manager.websocket is None

    a2 = _LiveSocket("tid-a", "pid-a2")
    a2_task = _connect(a2)
    await _until(lambda: manager.websocket is a2)
    current = await _controller_grant(a2, scopes_enabled, b2, fresh)
    assert not getattr(a, "_neko_action_scope", None)
    if scopes_enabled:
        assert current != previous
    assert [r["role"] for r in b2.control("role")] == ["readonly"]
    assert [r["role"] for r in fresh.control("role")] == ["readonly"]
    await _close((a2, a2_task), (b2, b2_task), (fresh, fresh_task))


@pytest.mark.asyncio
async def test_request_from_a_page_about_to_reload_is_ignored(monkeypatch) -> None:
    # After reload_page every page reloads within seconds and the manager
    # waits for the reloaded controller (_reload_pending). A request from a
    # page that has not reloaded yet must not bind its dying socket.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "reload_page"})
    manager._reload_pending = True
    await _until(lambda: [m for m in b.frames() if m.get("type") == "reload_page"])
    _request(b, "take_now")
    await _settle()
    await asyncio.sleep(0.05)

    assert manager.websocket is a
    assert a.control("check") == []
    assert b.control("queue") == [] and b.control("denied") == []
    assert [r["role"] for r in b.control("role")] == ["readonly"]
    assert manager._reload_pending is True
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_reloaded_page_can_take_control_while_the_reload_wait_lasts(monkeypatch) -> None:
    # The tab that had control has not come back yet, so the manager still
    # waits (_reload_pending). A page that already reloaded asks for control:
    # it is a live socket, so it gets control and the reload wait ends, or
    # its start_session would keep being dropped.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "reload_page"})
    manager._reload_pending = True
    await _until(lambda: [m for m in b.frames() if m.get("type") == "reload_page"])
    await _close((a, a_task), (b, b_task))
    manager.websocket = None  # what the reload does to the manager

    b2 = _LiveSocket("tid-b", "pid-b2")
    b2_task = _connect(b2)
    await _until(lambda: b2.control("role"))
    assert b2.control("role")[-1]["role"] == "readonly"
    _request(b2)
    await _until(lambda: manager.websocket is b2 and b2.control("role")[-1]["role"] == "controller")

    assert manager._reload_pending is False
    await _close((b2, b2_task))


@pytest.mark.asyncio
async def test_lapsed_reservation_after_reload_ends_the_reload_wait(monkeypatch) -> None:
    monkeypatch.setattr(terminal_control, "RESERVATION_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "reload_page"})
    manager._reload_pending = True
    await _until(lambda: [m for m in b.frames() if m.get("type") == "reload_page"])
    await _close((a, a_task), (b, b_task))
    manager.websocket = None

    # Only the read-only tab comes back; the controller's tab never does.
    b2 = _LiveSocket("tid-b", "pid-b2")
    b2_task = _connect(b2)
    await _until(lambda: manager.websocket is b2)

    assert manager._reload_pending is False
    await _close((b2, b2_task))


@pytest.mark.asyncio
async def test_disconnected_readonly_terminal_reconnects_readonly(monkeypatch, scopes_enabled) -> None:
    # A read-only page that was cut off (here: it stopped draining its copy)
    # reconnects as the same page: it is read-only again and the controller
    # never notices.
    monkeypatch.setattr(terminal_control, "QUEUE_MAX", 2)
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    a_id = session_ids["Lan"]
    grant = await _controller_grant(a, scopes_enabled, b)
    stuck = asyncio.Event()

    async def never_sends(_payload):
        await stuck.wait()

    b.send_text = never_sends
    for index in range(6):
        await manager.websocket.send_json({"type": "assistant_response", "text": str(index)})
    await _until(lambda: b.closed)
    stuck.set()
    await asyncio.wait_for(b_task, 2)

    again = _LiveSocket("tid-b", "pid-b")
    again_task = _connect(again)
    await _until(lambda: again.control("role"))
    assert again.control("role")[-1]["role"] == "readonly"
    assert terminal_control.readonly_count("Lan") == 1

    assert manager.websocket is a
    assert session_ids["Lan"] == a_id
    assert await _controller_grant(a, scopes_enabled, again) == grant
    again.push({"action": "stream_data", "input_type": "text", "data": "read-only"})
    a.push({"action": "stream_data", "input_type": "text", "data": "controller"})
    await _until(lambda: [c for c in manager.calls if c[0] == "stream_data"])
    await _settle()
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == ["controller"]

    await manager.websocket.send_json({"type": "assistant_response", "text": "after"})
    await _until(lambda: [m for m in again.frames() if m.get("text") == "after"])
    await _close((a, a_task), (again, again_task))


@pytest.mark.asyncio
async def test_greeting_budget_counts_only_the_controller(monkeypatch) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    assert websocket_router._ws_active_count["Lan"] - terminal_control.readonly_count("Lan") == 1
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_character_switch_reserves_the_new_character_for_the_switching_page(monkeypatch) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "catgirl_switched", "new_catgirl": "Mio", "old_catgirl": "Lan"})
    await _until(lambda: [m for m in b.frames() if m.get("type") == "catgirl_switched"])

    reservation = terminal_control._rosters["Mio"].reservation
    assert reservation is not None and reservation.kind == "pid" and reservation.value == "pid-a"
    assert reservation.strict
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_locked_page_asking_for_its_role_after_reconnect_is_told(monkeypatch, scopes_enabled) -> None:
    # A page that was read-only reconnects as the only terminal: no role frame
    # comes on its own, so it asks once and learns it is the controller.
    manager = _Manager()
    _install(monkeypatch, manager)
    alone = _LiveSocket("tid-b", "pid-b")
    alone_task = _connect(alone)
    await _until(lambda: manager.websocket is alone)
    grant = await _controller_grant(alone, scopes_enabled)

    _request(alone, "sync")
    await _until(lambda: alone.control("role"))
    assert alone.control() == [
        *grant, {"type": terminal_control.CONTROL_TYPE, "event": "role", "role": "controller"}
    ]

    reader = _LiveSocket("tid-c", "pid-c")
    reader_task = _connect(reader)
    await _until(lambda: reader.control("role"))
    _request(reader, "sync")
    await _until(lambda: len(reader.control("role")) == 2)
    assert reader.control("role")[-1]["role"] == "readonly"
    assert reader.control("action_scope") == []
    assert manager.websocket is alone
    await _close((alone, alone_task), (reader, reader_task))


@pytest.mark.asyncio
async def test_desktop_chat_window_asking_on_open_is_answered_only_when_read_only(monkeypatch, scopes_enabled) -> None:
    # The desktop chat window borrows its pet window's socket and may open
    # after that socket's role frame: it asks once. A single terminal and a
    # controller get nothing new; a read-only connection is told again.
    manager = _Manager()
    _install(monkeypatch, manager)
    alone = _LiveSocket("tid-a", "pid-a")
    alone_task = _connect(alone)
    await _until(lambda: manager.websocket is alone)
    grant = await _controller_grant(alone, scopes_enabled)
    alone.push({"action": terminal_control.CONTROL_TYPE, "op": "sync", "initial": True})
    await _settle()
    await asyncio.sleep(0.02)
    assert alone.control() == grant

    desktop = _LiveSocket("tid-d", "pid-d")
    desktop_task = _connect(desktop)
    await _until(lambda: desktop.control("role"))
    desktop.push({"action": terminal_control.CONTROL_TYPE, "op": "sync", "initial": True})
    await _until(lambda: len(desktop.control("role")) == 2)
    assert desktop.control("role")[-1]["role"] == "readonly"

    alone.push({"action": terminal_control.CONTROL_TYPE, "op": "sync", "initial": True})
    await _settle()
    await asyncio.sleep(0.02)
    assert await _controller_grant(alone, scopes_enabled, desktop) == grant
    await _close((alone, alone_task), (desktop, desktop_task))


@pytest.mark.asyncio
async def test_desktop_chat_window_opening_mid_handover_is_told_it_is_pending(monkeypatch) -> None:
    # The controller's chat window opened after handover_pending went out:
    # asking on open, it is told again (only while the handover is approved).
    manager = _Manager()
    manager.voice_playing = True  # the controller's turn is not over yet
    _install(monkeypatch, manager)
    a = _LiveSocket("tid-a", "pid-a")
    a_task = _connect(a)
    await _until(lambda: manager.websocket is a)
    b = _LiveSocket("tid-b", "pid-b")
    b_task = _connect(b)
    await _until(lambda: b.control("role"))

    a.push({"action": terminal_control.CONTROL_TYPE, "op": "sync", "initial": True})
    await _settle()
    await asyncio.sleep(0.02)
    assert a.control("handover_pending") == []  # nothing is pending yet

    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("handover_pending")) == 1)
    a.push({"action": terminal_control.CONTROL_TYPE, "op": "sync", "initial": True})
    await _until(lambda: len(a.control("handover_pending")) == 2)
    assert a.control("role") == []
    await _close((a, a_task), (b, b_task))


# ---------------------------------------------------------------------------
# Handover races (review round 1)
# ---------------------------------------------------------------------------


async def _approved_and_switching(a: _LiveSocket, b: _LiveSocket, op: str = "request") -> None:
    """B asks, A approves both checks; the switch then starts."""
    _request(b, op)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])


@pytest.mark.asyncio
async def test_requester_leaving_while_the_switch_waits_changes_nothing(monkeypatch) -> None:
    # The requester closes its page while the switch waits for the manager's
    # websocket lock: the session must not be left pointing at its dead
    # socket, so its disconnect does not end the controller's session.
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    a_id = session_ids["Lan"]
    await manager.websocket_lock.acquire()
    await _approved_and_switching(a, b)
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    await _close((b, b_task))
    manager.websocket_lock.release()
    await _until(lambda: not terminal_control._rosters["Lan"].switching)

    assert session_ids["Lan"] == a_id
    assert manager.websocket is a
    assert manager.cleanup_calls == 0
    assert not a.control("role")
    a.push({"action": "stream_data", "input_type": "text", "data": "still mine"})
    await _until(lambda: [c for c in manager.calls if c[0] == "stream_data"])
    await _close((a, a_task))


@pytest.mark.asyncio
async def test_requester_reconnecting_while_take_now_waits_still_gets_control(monkeypatch) -> None:
    # The approved "take now" waits for the manager's websocket lock; the
    # requester's page reconnects meanwhile and its new connection takes its
    # queue place. The handover goes on, to the new connection.
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    await manager.websocket_lock.acquire()
    try:
        await _approved_and_switching(a, b, "take_now")
        await _until(lambda: terminal_control._rosters["Lan"].switching)
        again = _LiveSocket("tid-b", "pid-b")
        again_task = _connect(again)
        await _until(lambda: again.control("queue"))
    finally:
        manager.websocket_lock.release()
    await _until(lambda: again.control("role") and again.control("role")[-1]["role"] == "controller")

    roster = terminal_control._rosters["Lan"]
    assert roster.holder.websocket is again
    assert manager.websocket is again
    assert session_ids["Lan"] == roster.holder.session_uuid
    assert a.control("role")[-1]["role"] == "readonly"
    await _close((a, a_task), (b, b_task), (again, again_task))


@pytest.mark.asyncio
async def test_switch_gives_way_to_a_page_that_took_control_meanwhile(monkeypatch, scopes_enabled) -> None:
    # The controller refreshed (its tab is reserved); a read-only page asks in
    # that gap and its switch waits for the lock while the refreshed page
    # comes back and takes control by the reservation. The switch must give
    # way instead of demoting the page that came back.
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    previous = await _controller_grant(a, scopes_enabled, b)
    await _close((a, a_task))
    await manager.websocket_lock.acquire()
    _request(b)
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    refreshed = _LiveSocket("tid-a", "pid-a2")
    refreshed_task = _connect(refreshed)
    # The roster hands it control on accept; binding the manager websocket
    # also takes websocket_lock (serialized against manager reloads), so that
    # part waits for the lock behind the pending switch.
    await _until(lambda: terminal_control._rosters["Lan"].holder is not None
                 and terminal_control._rosters["Lan"].holder.websocket is refreshed)
    manager.websocket_lock.release()
    await _until(lambda: manager.websocket is refreshed)
    await _until(lambda: not terminal_control._rosters["Lan"].switching)

    roster = terminal_control._rosters["Lan"]
    assert roster.holder is not None and roster.holder.websocket is refreshed
    assert session_ids["Lan"] == roster.holder.session_uuid
    assert manager.websocket is refreshed
    current = await _controller_grant(refreshed, scopes_enabled, b)
    assert not getattr(a, "_neko_action_scope", None)
    if scopes_enabled:
        assert current != previous
    assert [r["role"] for r in b.control("role")] == ["readonly"]
    await _close((refreshed, refreshed_task), (b, b_task))


@pytest.mark.asyncio
async def test_switch_binds_the_manager_rebuilt_while_it_waited(monkeypatch) -> None:
    # Saving settings rebuilds the manager while holding websocket_lock (the
    # same per-character lock) and moves the socket over. A switch waiting on
    # that lock must bind the new controller to the rebuilt manager, not to
    # the one it looked up before waiting.
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    await _close((a, a_task))
    await manager.websocket_lock.acquire()
    _request(b)
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    rebuilt = _Manager()
    rebuilt.websocket_lock = manager.websocket_lock
    rebuilt.websocket = manager.websocket
    websocket_router.get_session_manager()["Lan"] = rebuilt
    manager.websocket_lock.release()
    await _until(lambda: not terminal_control._rosters["Lan"].switching)

    assert rebuilt.websocket is b
    assert manager.websocket is not b
    assert session_ids["Lan"] == terminal_control._rosters["Lan"].holder.session_uuid
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_controller_closing_during_take_now_still_hands_over(monkeypatch) -> None:
    # "Take now" during a voice reply. A's page never answers the final check,
    # so the switch runs from the reply timeout (not inside A's own message
    # loop) and waits for the reply text. A closes its page in that wait; the
    # queued terminal must still get control as soon as the wait ends.
    monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.05)
    manager = _Manager()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    _request(b, "take_now")
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    await _close((a, a_task))
    manager.session._is_responding = False
    await _until(lambda: manager.websocket is b and b.control("role")[-1]["role"] == "controller")
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_queued_terminal_gets_control_even_if_disconnect_cleanup_fails(monkeypatch) -> None:
    # The old controller's disconnect cleanup raises before the handover step
    # runs: the reservation left for the queued terminal still hands over.
    monkeypatch.setattr(terminal_control, "RESERVATION_S", 0.05)
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    async def failing_cleanup(*_args, **_kwargs):
        raise RuntimeError("cleanup failed")

    manager.cleanup = failing_cleanup
    a.hang_up()
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(a_task, 2)
    await _until(lambda: manager.websocket is b and b.control("role")[-1]["role"] == "controller")
    del manager.cleanup  # B's own disconnect cleans up normally
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_promoted_terminal_delivers_pending_agent_results(monkeypatch) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    delivered: list[int] = []

    async def trigger_agent_callbacks() -> None:
        delivered.append(len(manager.pending_agent_callbacks))

    manager.trigger_agent_callbacks = trigger_agent_callbacks
    manager.pending_agent_callbacks = ["task finished"]

    await _hand_over(a, b)
    await _until(lambda: delivered)
    assert delivered == [1]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_failed_accept_leaves_no_dead_controller_behind(monkeypatch, scopes_enabled) -> None:
    # The accept fails before the connection's try/finally (character just
    # renamed, accept cancelled): the next page alone must still get control.
    manager = _Manager()
    _install(monkeypatch, manager)
    real_card = websocket_router._show_waiting_enable_card
    failures = iter([True])

    async def card_once_failing(websocket, character_name):
        if next(failures, False):
            raise RuntimeError("accept failed")
        await real_card(websocket, character_name)

    monkeypatch.setattr(websocket_router, "_show_waiting_enable_card", card_once_failing)
    dead = _LiveSocket("tid-a", "pid-a")
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(_connect(dead), 2)

    alone = _LiveSocket("tid-n", "pid-n")
    alone_task = _connect(alone)
    await _until(lambda: manager.websocket is alone)
    assert not getattr(dead, "_neko_action_scope", None)
    await _controller_grant(alone, scopes_enabled)
    await _close((alone, alone_task))


@pytest.mark.asyncio
async def test_queued_page_reconnecting_is_shown_its_queue_place(monkeypatch) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    again = _LiveSocket("tid-b", "pid-b")
    again_task = _connect(again)
    await _until(lambda: again.control("queue"))

    assert again.control("role")[-1]["role"] == "readonly"
    assert again.control("queue")[-1]["state"] == "queued"
    await _close((a, a_task), (b, b_task), (again, again_task))


@pytest.mark.asyncio
async def test_copy_of_a_readonly_tab_gets_its_own_identity(monkeypatch) -> None:
    # A read-only tab is duplicated (same tid in sessionStorage). After the
    # original takes control, refreshing the copy must not take it over.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    copy = _LiveSocket("tid-b", "pid-copy")
    copy_task = _connect(copy)
    await _until(lambda: copy.control("role"))
    copy_tid = copy.control("role")[-1].get("tid") or "tid-b"

    await _hand_over(a, b)
    refreshed = _LiveSocket(copy_tid, "pid-copy-2")
    refreshed_task = _connect(refreshed)
    await _until(lambda: refreshed.control("role") or manager.websocket is refreshed)

    assert copy_tid != "tid-b"
    assert manager.websocket is b
    assert refreshed.control("role")[-1]["role"] == "readonly"
    await _close((a, a_task), (b, b_task), (copy, copy_task), (refreshed, refreshed_task))


async def _fixed_controller(monkeypatch):
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    ids = _install(monkeypatch, manager)
    controller = _LiveSocket("fixed", "fixed")
    controller.query_params["character_uid"] = "a" * 32
    task = _connect(controller)
    await _until(lambda: manager.websocket is controller)
    return manager, ids, controller, task


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [True, False])
async def test_expired_controller_hands_over_without_waiting_for_reconnect(monkeypatch, queued) -> None:
    manager, ids, old, old_task = await _fixed_controller(monkeypatch)
    stale = _LiveSocket("stale", "stale")
    stale.query_params["character_uid"] = "a" * 32
    first = _LiveSocket("first", "first")
    last = _LiveSocket("last", "last")
    pairs = [(old, old_task)]
    try:
        for socket in (stale, first, last):
            pairs.append((socket, _connect(socket)))
            await _until(lambda: socket.control("role"))
        if queued:
            _request(last)
            await _until(lambda: old.control("check"))
        manager.websocket = None
        manager._window_registry_uid = "b" * 32
        terminal_control.expire_mismatched_windows("Lan", manager)
        await asyncio.wait_for(old_task, 2)
        await _settle()
        expected = last if queued else first
        roster = terminal_control._rosters["Lan"]
        assert old.close_code == stale.close_code == 4409
        assert not stale.control("action_scope")
        assert manager.websocket is expected and roster.holder.websocket is expected
        assert ids["Lan"] == roster.holder.session_uuid and roster.reservation is None
        assert [r["role"] for r in expected.control("role")] == ["readonly", "controller"]
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_reader", [False, True])
async def test_seen_page_can_take_control_when_admission_expires_old_uid(monkeypatch, with_reader) -> None:
    manager, ids, old, old_task = await _fixed_controller(monkeypatch)
    previous = _LiveSocket("main", "first")
    prior_task = _connect(previous)
    await _until(lambda: previous.control("role"))
    await _close((previous, prior_task))
    pairs = [(old, old_task)]
    try:
        if with_reader:
            other = _LiveSocket("other", "other")
            pairs.append((other, _connect(other)))
            await _until(lambda: other.control("role"))
        manager._window_registry_uid = "b" * 32
        new = _LiveSocket("main", "new")
        pairs.append((new, _connect(new)))
        await asyncio.wait_for(old_task, 2)
        await _settle()
        roster = terminal_control._rosters["Lan"]
        assert old.close_code == 4409
        assert manager.websocket is new and roster.holder.websocket is new
        assert ids["Lan"] == roster.holder.session_uuid and roster.reservation is None
        assert not new.control("role")
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [
    "replacement", "removed", "reader_left", "new_controller", "new_generation", "new_roster",
])
async def test_expiry_during_switch_rechecks_the_surviving_reader_after_unlock(monkeypatch, outcome) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager, ids, holder, first = await _fixed_controller(monkeypatch)
    sessions = websocket_router.get_session_manager()
    other = sessions["Mia"] = _Manager()
    peer = _LiveSocket("peer", "peer")
    requesting = _LiveSocket("requesting", "requesting")
    requesting.query_params["character_uid"] = "a" * 32
    observer = _LiveSocket("observer", "observer")
    pairs = [(holder, first), (peer, _connect(peer, "Mia"))]
    try:
        await _until(lambda: other.websocket is peer)
        peer_id = ids["Mia"]
        for page in (requesting, observer):
            pairs.append((page, _connect(page)))
            await _until(lambda: page.control("role"))
        roster = terminal_control._rosters["Lan"]
        async with manager.websocket_lock:
            await _approved_and_switching(holder, requesting)
            await _until(lambda: roster.switching)
            manager.websocket = None
            manager._window_registry_uid = "b" * 32
            terminal_control.expire_mismatched_windows("Lan", manager)
            await _settle()  # the expiry grant runs before the old switch can finish
            assert roster.switching and roster.holder is None and roster.reservation is None
            assert not observer.control("action_scope")
            if outcome == "reader_left":
                await _close(pairs[-1])
            elif outcome == "new_generation":
                terminal_control._on_config_reload(roster)
            elif outcome == "new_roster":
                monkeypatch.setitem(terminal_control._rosters, "Lan", terminal_control._Roster("Lan"))
            elif outcome == "new_controller":
                # A different tab reclaimed its reserved place while the old
                # switch still held the slot. Its socket bind also waits for the lock.
                incoming = _LiveSocket("incoming", "incoming")
                terminal_control._set_reservation(roster, "tid", "incoming", strict=True)
                pairs.append((incoming, _connect(incoming)))
                await _until(lambda: roster.holder is not None and roster.holder.websocket is incoming)
            if outcome != "removed":
                replacement = sessions["Lan"] = _Manager()
                replacement.websocket_lock = manager.websocket_lock
                replacement.lanlan_name = "Lan"
                replacement.character_basic_config = {"Lan": {"_reserved": {"character_uid": "b" * 32}}}
                terminal_control.expire_mismatched_windows("Lan", replacement)
            else:
                del sessions["Lan"]
                terminal_control.expire_mismatched_windows("Lan", None)

        await _until(lambda: not roster.switching)
        await _settle()
        assert holder.close_code == requesting.close_code == 4409
        assert not requesting.control("action_scope")
        assert other.websocket is peer and peer_id == ids["Mia"]
        if outcome == "replacement":
            assert replacement.websocket is observer and roster.holder.websocket is observer
            assert ids["Lan"] == roster.holder.session_uuid
            assert [r["role"] for r in observer.control("role")] == ["readonly", "controller"]
            assert observer.control("action_scope") == [_scope_frame(observer)]
        elif outcome == "new_controller":
            assert replacement.websocket is incoming and roster.holder.websocket is incoming
            assert not observer.control("action_scope")
        else:
            assert roster.holder is None and not observer.control("action_scope")
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("when", ["before_task", "under_lock"])
async def test_expired_controller_reselects_when_first_reader_leaves(monkeypatch, when, queued) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager, ids, old, old_task = await _fixed_controller(monkeypatch)
    first, survivor = _LiveSocket("first", "first"), _LiveSocket("survivor", "survivor")
    pairs = [(old, old_task)]
    try:
        for reader in (first, survivor):
            pairs.append((reader, _connect(reader)))
            await _until(lambda: reader.control("role"))
        roster = terminal_control._rosters["Lan"]
        if queued:
            _request(first)
            await _until(lambda: old.control("check"))
        async with manager.websocket_lock:
            manager.websocket = None
            manager._window_registry_uid = "b" * 32
            terminal_control.expire_mismatched_windows("Lan", manager)
            if when == "before_task":
                # The disconnect reaches the endpoint's synchronous cleanup
                # before the scheduled recovery can take its first step.
                terminal_control.depart(roster.readers()[0])
            else:
                await _until(lambda: roster.switching)
            await _close(pairs[1])
            assert roster.holder is None and roster.reservation is None
        await _settle()
        assert old.close_code == 4409 and not first.control("action_scope")
        assert manager.websocket is survivor and roster.holder.websocket is survivor
        assert ids["Lan"] == roster.holder.session_uuid
        assert [r["role"] for r in survivor.control("role")] == ["readonly", "controller"]
        assert survivor.control("action_scope") == [_scope_frame(survivor)]
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
async def test_expired_controller_does_not_promote_a_page_awaiting_reload(monkeypatch) -> None:
    manager, _ids, old, old_task = await _fixed_controller(monkeypatch)
    stale = _LiveSocket("stale", "stale")
    stale_task = _connect(stale)
    try:
        await _until(lambda: stale.control("role"))
        await old.send_json({"type": "reload_page"})
        await _until(lambda: any(m["type"] == "reload_page" for m in stale.frames()))
        manager._reload_pending = True
        manager.websocket = None
        manager._window_registry_uid = "b" * 32
        terminal_control.expire_mismatched_windows("Lan", manager)
        await asyncio.wait_for(old_task, 2)
        await _settle()
        roster = terminal_control._rosters["Lan"]
        assert roster.holder is None and roster.reservation is None
        assert manager.websocket is None and manager._reload_pending
        assert [r["role"] for r in stale.control("role")] == ["readonly"]
    finally:
        await _close((old, old_task), (stale, stale_task))


@pytest.mark.asyncio
async def test_expiring_fixed_reader_does_not_suppress_the_controllers_greeting(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    old_uid = "a" * 32
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": old_uid}}}
    manager.trigger_greeting = AsyncMock()
    ids = _install(monkeypatch, manager)
    last_disconnect = time.time() - 60
    monkeypatch.setitem(websocket_router._ws_disconnect_time, "Lan", last_disconnect)
    monkeypatch.setattr(websocket_router, "_publish_agent_intent_restore_signal", AsyncMock())
    monkeypatch.setattr(websocket_router, "has_new_character_greeting_pending", AsyncMock(return_value=False))
    controller = _LiveSocket("controller", "controller")
    first = _connect(controller)
    await _until(lambda: manager.websocket is controller)
    owner = ids["Lan"]
    reader = _LiveSocket("reader", "reader")
    reader.query_params["character_uid"] = old_uid
    second = _connect(reader)
    try:
        await _until(lambda: reader.control("role"))
        assert reader.control("role")[-1]["role"] == "readonly"
        manager._window_registry_uid = "b" * 32
        terminal_control.expire_mismatched_windows("Lan", manager)
        await asyncio.wait_for(second, 2)
        assert reader.close_code == 4409 and manager.cleanup_calls == 0
        assert manager.websocket is controller and ids["Lan"] == owner
        controller.push({"action": "greeting_check"})
        controller.push({"action": "ping"})
        await _until(lambda: {"type": "pong"} in controller.frames())
        await _settle()
        assert websocket_router._ws_disconnect_time["Lan"] == last_disconnect
        manager.trigger_greeting.assert_awaited_once()
    finally:
        await _close((reader, second), (controller, first))
    assert websocket_router._ws_disconnect_time["Lan"] > last_disconnect
    assert manager.cleanup_calls == 1


@pytest.mark.asyncio
async def test_repeated_depart_preserves_role_and_hands_over_only_once(monkeypatch) -> None:
    manager, _ids, controller, first, reader, second = await _two_terminals(monkeypatch)
    try:
        roster = terminal_control._rosters["Lan"]
        holder, waiting = roster.holder, roster.readers()[0]
        _request(reader)
        await _until(lambda: controller.control("check"))
        departure = terminal_control.depart(holder)
        assert not departure.was_readonly and departure.grant_to is waiting
        reservation = roster.reservation
        repeated = terminal_control.depart(holder)
        assert not repeated.was_readonly and repeated.grant_to is None
        assert roster.reservation is reservation
        assert terminal_control.depart(waiting).was_readonly
        assert terminal_control.depart(waiting).was_readonly
    finally:
        await _close((reader, second), (controller, first))


@pytest.mark.asyncio
async def test_kicked_readonly_terminal_still_leaves_as_readonly(monkeypatch) -> None:
    # A read-only page disconnected for falling behind must not count as a
    # controller leaving: the disconnect time decides whether the next new
    # page is greeted as a refresh.
    monkeypatch.setattr(terminal_control, "QUEUE_MAX", 2)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    await _settle()
    before = websocket_router._ws_disconnect_time.get("Lan")
    stuck = asyncio.Event()

    async def never_sends(_payload):
        await stuck.wait()

    b.send_text = never_sends
    for index in range(6):
        await manager.websocket.send_json({"type": "assistant_response", "text": str(index)})
    await _until(lambda: b.closed)
    stuck.set()
    await asyncio.wait_for(b_task, 2)

    assert websocket_router._ws_disconnect_time.get("Lan") == before
    assert manager.websocket is a
    await _close((a, a_task))


def test_gaining_control_does_not_resend_the_pages_goodbye_state() -> None:
    # A read-only page's goodbye state is stale: the controller may have called
    # the character back meanwhile. Sending it on promotion put her back to
    # sleep for everyone, so the catch-up handshake must not send it.
    source = read_websocket_source()
    start = source.index("window.nekoResendConnectHandshake = function")
    end = source.index("\n    };", start)
    assert "goodbye_state" not in source[start:end]


# ---------------------------------------------------------------------------
# Handover edge cases: waits, queues, sends
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_while_take_now_waits_for_the_voice_reply_keeps_the_controller(monkeypatch) -> None:
    # The switch waits for A's voice reply; B cancels meanwhile and A is told
    # the handover is off. When the wait ends nothing may be handed over.
    manager = _Manager()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=True)
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    a_id = session_ids["Lan"]
    await _approved_and_switching(a, b, "take_now")
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    _request(b, "cancel")
    await _until(lambda: a.control("handover_cleared"))
    manager.session._is_responding = False
    await _until(lambda: not terminal_control._rosters["Lan"].switching)

    assert session_ids["Lan"] == a_id
    assert manager.websocket is a
    assert terminal_control._rosters["Lan"].holder.websocket is a
    assert not a.control("role")
    assert [r["role"] for r in b.control("role")] == ["readonly"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_config_reload_while_the_switch_waits_binds_no_dying_page(monkeypatch) -> None:
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    a_id = session_ids["Lan"]
    await manager.websocket_lock.acquire()
    await _approved_and_switching(a, b)
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    await manager.websocket.send_json({"type": "reload_page"})
    manager._reload_pending = True
    manager.websocket_lock.release()
    await _until(lambda: not terminal_control._rosters["Lan"].switching)

    assert session_ids["Lan"] == a_id
    assert manager.websocket is a
    assert manager._reload_pending is True
    assert [r["role"] for r in b.control("role")] == ["readonly"]
    await _close((a, a_task), (b, b_task))


class _SlowDemotionManager(_Manager):
    """Demotion cleanup that waits (the router revokes the microphone lease)."""

    def __init__(self) -> None:
        super().__init__()
        self.revoke_started = asyncio.Event()
        self.revoke_gate = asyncio.Event()

    async def _revoke_voice_input_connection(self, _session_id) -> None:
        self.revoke_started.set()
        await self.revoke_gate.wait()


@pytest.mark.asyncio
async def test_demotion_stops_the_share_before_the_new_controller_can_send(monkeypatch) -> None:
    # The new controller hears its role as soon as the demotion cleanup
    # yields (here: while the microphone lease is revoked). The old share must
    # already be stopped then, or the new controller's first frames would be
    # dropped as older than the stop and the old frames would still count.
    class _SlowShareManager(_SlowDemotionManager):
        def handle_screen_share_stopped(self) -> None:
            self.calls.append(("screen_share_stopped", self.websocket))

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, _SlowShareManager())
    await _approved_and_switching(a, b)
    try:
        await _until(lambda: manager.revoke_started.is_set())
        assert [c for c in manager.calls if c[0] == "screen_share_stopped"] == [("screen_share_stopped", b)]
    finally:
        manager.revoke_gate.set()
    await _until(lambda: not terminal_control._rosters["Lan"].switching)
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_request_during_the_switch_callbacks_is_not_dropped(monkeypatch) -> None:
    # A third terminal asks while the old controller's demotion cleanup is
    # still running: it is asked about by the new controller, after that
    # controller has been told its role, and is not silently cleared.
    manager = _SlowDemotionManager()
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    await _approved_and_switching(a, b)
    try:
        await _until(lambda: manager.revoke_started.is_set())
        await _until(lambda: b.control("role")[-1]["role"] == "controller")
        _request(c)
        await _until(lambda: b.control("check"))
    finally:
        manager.revoke_gate.set()
    await _until(lambda: not terminal_control._rosters["Lan"].switching)
    await _settle()

    events = [f["event"] for f in b.control() if f["event"] in ("role", "check")]
    assert events.index("check") > len(events) - 1 - events[::-1].index("role")
    assert terminal_control._rosters["Lan"].waiting[0].websocket is c
    assert c.control("queue")[-1]["state"] == "queued"
    assert not c.control("denied")
    await _close((a, a_task), (b, b_task), (c, c_task))


class _SlowCleanupManager(_Manager):
    def __init__(self) -> None:
        super().__init__()
        self.cleanup_gate = asyncio.Event()

    async def cleanup(self, expected_websocket=None, **kwargs) -> None:
        await self.cleanup_gate.wait()
        await super().cleanup(expected_websocket=expected_websocket, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", ["cancel", "cancel_then_lapse", "new_reservation", "new_reservation_under_lock"])
async def test_old_disconnect_cannot_replay_a_cancelled_or_replaced_grant(monkeypatch, interrupt) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager, _ids, holder, first, waiter, second = await _two_terminals(monkeypatch, _SlowCleanupManager())
    next_page = _LiveSocket("tid-d", "pid-d")
    third = _connect(next_page)
    try:
        await _until(lambda: next_page.control("role"))
        _request(waiter)
        await _until(lambda: holder.control("check"))
        holder.hang_up()
        roster = terminal_control._rosters["Lan"]
        await _until(lambda: roster.holder is None)
        old = roster.reservation
        assert old and old.matches(roster.waiting[0])
        async with manager.websocket_lock:
            if interrupt == "new_reservation_under_lock":
                manager.cleanup_gate.set()
                await _until(lambda: roster.switching)
            if interrupt.startswith("cancel"):
                _request(waiter, "cancel")
                await _until(lambda: waiter.control("queue")[-1]["state"] == "cancelled")
                await _settle()
                assert roster.holder is None  # cleanup has not finished and the timer has not fired
            else:
                terminal_control._set_reservation(roster, "pid", "pid-d", strict=True)
                successor = roster.reservation
        if interrupt == "cancel_then_lapse":
            await terminal_control._reservation_lapsed(roster, old)
        manager.cleanup_gate.set()
        await asyncio.wait_for(first, 2)
        await _settle()
        assert not waiter.control("action_scope")
        if interrupt.startswith("cancel"):
            assert roster.reservation is None
            assert manager.websocket is next_page and roster.holder.websocket is next_page
        else:
            assert roster.holder is None and roster.reservation is successor
    finally:
        manager.cleanup_gate.set()
        await _close((holder, first), (waiter, second), (next_page, third))


@pytest.mark.asyncio
async def test_new_character_reservation_supersedes_a_lapsed_grant_even_when_both_lapse(monkeypatch) -> None:
    manager, _ids, holder, first, waiter, second = await _two_terminals(monkeypatch, _SlowCleanupManager())
    source = websocket_router.get_session_manager()["Mia"] = _Manager()
    switching = _LiveSocket("tid-d", "pid-d")
    arriving = _LiveSocket("tid-d", "pid-d")
    pairs = [(holder, first), (waiter, second), (switching, _connect(switching, "Mia")),
             (arriving, _connect(arriving))]
    roster = terminal_control._rosters["Lan"]
    timers = []

    def lapse():
        reservation = roster.reservation
        roster.reservation_timer.cancel()
        reservation.expires_at = time.monotonic() - 1
        timers.append(asyncio.create_task(terminal_control._reservation_lapsed(roster, reservation)))

    try:
        await _until(lambda: source.websocket is switching and arriving.control("role"))
        _request(waiter)
        await _until(lambda: holder.control("check"))
        holder.hang_up()
        await _until(lambda: roster.holder is None)
        async with manager.websocket_lock:
            lapse()
            await _until(lambda: roster.switching)
            terminal_control._on_character_switch(terminal_control._rosters["Mia"], {"new_catgirl": "Lan"})
            assert roster.reservation.strict and roster.reservation.value == "pid-d"
            lapse()
            await _settle()
            assert roster.reservation is None and roster.holder is None
        await asyncio.wait_for(asyncio.gather(*timers), 2)
        manager.cleanup_gate.set()
        await asyncio.wait_for(first, 2)
        assert manager.websocket is arriving and roster.holder.websocket is arriving
        assert not waiter.control("action_scope")
    finally:
        manager.cleanup_gate.set()
        await asyncio.gather(*timers, return_exceptions=True)
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("queue", ["reader", "second_waiter", "alone"])
async def test_withdrawn_waiter_never_wins_a_lapsed_handoff(monkeypatch, queue) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager, ids, holder, first, waiter, second = await _two_terminals(monkeypatch, _SlowCleanupManager())
    pairs = [(holder, first), (waiter, second)]
    roster = terminal_control._rosters["Lan"]
    other = _LiveSocket("other", "other")
    try:
        _request(waiter)
        await _until(lambda: holder.control("check"))
        if queue != "alone":
            pairs.append((other, _connect(other)))
            await _until(lambda: other.control("role"))
            _request(other)
            await _until(lambda: other.control("denied"))
            assert other.control("denied")[-1]["reason"] == "another_request"
            assert [t.websocket for t in roster.waiting] == [waiter]
            if queue == "second_waiter":
                # The current UI admits one request. Also exercise the review's
                # hypothetical multi-request state without changing that rule.
                roster.waiting.append(roster.readers()[-1])
        holder.hang_up()
        await _until(lambda: roster.holder is None)
        async with manager.websocket_lock:
            manager.cleanup_gate.set()
            await _until(lambda: roster.switching)
            reservation = roster.reservation
            roster.reservation_timer.cancel()
            reservation.expires_at = time.monotonic() - 1
            lapse = asyncio.create_task(terminal_control._reservation_lapsed(roster, reservation))
            await _settle()
            _request(waiter, "cancel")
            await _until(lambda: waiter.control("queue")[-1]["state"] == "cancelled")
        await asyncio.wait_for(asyncio.gather(first, lapse), 2)
        await _settle()
        assert not waiter.control("action_scope")
        if queue == "alone":
            assert roster.holder is None and manager.websocket is None
            _request(waiter)
            await _until(lambda: manager.websocket is waiter)
        else:
            assert manager.websocket is other and roster.holder.websocket is other
            assert ids["Lan"] == roster.holder.session_uuid
            assert other.control("action_scope") == [_scope_frame(other)]
    finally:
        manager.cleanup_gate.set()
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("close_first", [True, False])
async def test_reconnect_does_not_revive_a_cancelled_handoff(monkeypatch, close_first) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager, _ids, holder, first, waiter, second = await _two_terminals(monkeypatch, _SlowCleanupManager())
    pairs = [(holder, first), (waiter, second)]
    try:
        _request(waiter)
        await _until(lambda: holder.control("check"))
        holder.hang_up()
        roster = terminal_control._rosters["Lan"]
        await _until(lambda: roster.holder is None)
        _request(waiter, "cancel")
        await _until(lambda: waiter.control("queue")[-1]["state"] == "cancelled")
        if close_first:
            await _close((waiter, second))
        again = _LiveSocket("tid-b", "pid-b")
        pairs.append((again, _connect(again)))
        await _until(lambda: again.control("role") or manager.websocket is again)
        manager.cleanup_gate.set()
        await asyncio.wait_for(first, 2)
        await _settle()
        assert roster.holder is None and not again.control("action_scope")
        _request(again)
        await _until(lambda: manager.websocket is again)
    finally:
        manager.cleanup_gate.set()
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["switch", "lock"])
@pytest.mark.parametrize("outcome", ["left", "overlap", "fresh", "new_uid", "legacy"])
async def test_lapsed_handoff_selects_current_readers_at_commit(monkeypatch, phase, outcome) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _SlowCleanupManager()
    manager.lanlan_name = "Lan"
    if outcome != "legacy":
        manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    manager, ids, holder, first, earlier, second = await _two_terminals(monkeypatch, manager)
    applicant = _LiveSocket("applicant", "page")
    pairs = [(holder, first), (earlier, second), (applicant, _connect(applicant))]
    roster = terminal_control._rosters["Lan"]
    try:
        await _until(lambda: applicant.control("role"))
        _request(applicant)
        await _until(lambda: holder.control("check"))
        holder.hang_up()
        await _until(lambda: roster.holder is None)
        original = roster.waiting[0]
        async with manager.websocket_lock:
            if phase == "switch":
                manager.cleanup_gate.set()
                await _until(lambda: roster.switching)
            reservation = roster.reservation
            roster.reservation_timer.cancel()
            reservation.expires_at = time.monotonic() - 1
            lapse = asyncio.create_task(terminal_control._reservation_lapsed(roster, reservation))
            await _until(lambda: roster.reservation is None and roster.switching)
            if outcome in ("left", "fresh"):
                await _close(pairs[-1])
            if outcome != "left":
                again = _LiveSocket("applicant", "page")
                pairs.append((again, _connect(again)))
                await _until(lambda: again.control("role"))
                assert [t.websocket for t in roster.waiting] == ([] if outcome == "fresh" else [again])
            current = manager
            if outcome in ("overlap", "new_uid"):
                current = websocket_router.get_session_manager()["Lan"] = _Manager()
                current.websocket_lock = manager.websocket_lock
                current.lanlan_name = "Lan"
                uid = ("a" if outcome == "overlap" else "b") * 32
                current.character_basic_config = {"Lan": {"_reserved": {"character_uid": uid}}}

        manager.cleanup_gate.set()
        await asyncio.wait_for(asyncio.gather(first, lapse), 2)
        await _settle()
        winner = again if outcome in ("overlap", "legacy") else earlier
        assert current.websocket is winner and roster.holder.websocket is winner
        assert ids["Lan"] == roster.holder.session_uuid != original.session_uuid
        assert winner.control("action_scope") == [_scope_frame(winner)]
        assert all(not page.control("action_scope") for page, _ in pairs[1:] if page is not winner)
    finally:
        manager.cleanup_gate.set()
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["cancelled", "reloading", "cleanup"])
@pytest.mark.parametrize("copied_tid", [False, True])
async def test_new_page_takes_an_unreserved_slot_with_only_ineligible_readers(monkeypatch, state, copied_tid) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    if state == "reloading":
        manager, ids, holder, first = await _fixed_controller(monkeypatch)
        reader = _LiveSocket("tid-b", "pid-b")
        second = _connect(reader)
        await _until(lambda: reader.control("role"))
    else:
        manager, ids, holder, first, reader, second = await _two_terminals(monkeypatch, _SlowCleanupManager())
    roster = terminal_control._rosters["Lan"]
    pairs = [(holder, first), (reader, second)]
    try:
        if state == "reloading":
            await holder.send_json({"type": "reload_page"})
            await _until(lambda: any(f["type"] == "reload_page" for f in reader.frames()))
            manager._reload_pending = True
            manager.websocket = None
            manager._window_registry_uid = "b" * 32
            terminal_control.expire_mismatched_windows("Lan", manager)
        else:
            _request(reader)
            await _until(lambda: holder.control("check"))
            holder.hang_up()
            await _until(lambda: roster.holder is None)
            _request(reader, "cancel")
            await _until(lambda: reader.control("queue")[-1]["state"] == "cancelled")
            if state == "cancelled":
                manager.cleanup_gate.set()
        if state != "cleanup":
            await asyncio.wait_for(first, 2)
            await _settle()
            assert roster.holder is None and roster.reservation is None

        fresh = _LiveSocket("tid-b" if copied_tid else "tid-c", "pid-c")
        pairs.append((fresh, _connect(fresh)))
        await _until(lambda: manager.websocket is fresh or fresh.control("role"))
        if state == "cleanup":
            assert roster.holder is None and roster.reservation is not None
            assert fresh.control("role")[-1]["role"] == "readonly"
            manager.cleanup_gate.set()
            await asyncio.wait_for(first, 2)
        await _settle()
        assert manager.websocket is fresh and roster.holder.websocket is fresh
        assert ids["Lan"] == roster.holder.session_uuid and roster.reservation is None
        assert fresh.control("action_scope") == [_scope_frame(fresh)]
        assert not reader.control("action_scope")
        if copied_tid:
            assert fresh.control("role")[0]["tid"] == roster.holder.tid != "tid-b"
    finally:
        if state != "reloading":
            manager.cleanup_gate.set()
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["request", "take_now", "refresh", "next_request", "vacancy"])
async def test_stale_inherited_request_releases_control_and_the_queue(monkeypatch, path) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    ids = _install(monkeypatch, manager)
    holder = _LiveSocket("holder", "holder")
    if path == "vacancy":
        holder.query_params["character_uid"] = "a" * 32
    first = _connect(holder)
    await _until(lambda: manager.websocket is holder)
    old, again = _LiveSocket("a", "a"), _LiveSocket("a", "a")
    pairs = [(holder, first), (old, _connect(old))]
    roster = terminal_control._rosters["Lan"]
    try:
        await _until(lambda: old.control("role"))
        _request(old, "take_now" if path == "take_now" else "request")
        await _until(lambda: holder.control("check"))
        pairs.append((again, _connect(again)))
        await _until(lambda: again.control("queue"))
        inherited, = roster.waiting
        assert inherited.websocket is again and inherited.queue_origin is not None
        if path != "vacancy":
            other = _LiveSocket("other", "other")
            pairs.append((other, _connect(other)))
            await _until(lambda: other.control("role"))

        async with manager.websocket_lock:
            if path in ("request", "take_now"):
                _answer(holder, "ok", holder.control("check")[-1])
                await _until(lambda: len(holder.control("check")) == 2)
                _answer(holder, "ok", holder.control("check")[-1])
                await _until(lambda: roster.switching)
            current = websocket_router.get_session_manager()["Lan"] = _Manager()
            current.websocket_lock = manager.websocket_lock
            current.lanlan_name = "Lan"
            current.character_basic_config = {"Lan": {"_reserved": {"character_uid": "b" * 32}}}
            current.websocket = None if path == "vacancy" else holder
            if path in ("refresh", "vacancy"):
                terminal_control.expire_mismatched_windows("Lan", current)
        await _settle()
        if path == "next_request":
            _request(other)
            await _settle()
        assert inherited not in roster.waiting and inherited.queue_origin is None
        assert [q["state"] for q in again.control("queue")].count("cancelled") == 1
        if path == "vacancy":
            assert holder.close_code == 4409
            assert current.websocket is again and ids["Lan"] == inherited.session_uuid
            assert again.control("action_scope") == [_scope_frame(again)]
        else:
            assert current.websocket is holder and not terminal_control.input_blocked(roster.holder)
            assert not again.control("action_scope")
            if path != "next_request":
                assert not roster.approved and roster.check is None and roster.poll_task is None
                holder.push({"action": "stream_data", "input_type": "text", "data": "still here"})
                await _until(lambda: any(c[0] == "stream_data" for c in current.calls))
                _request(other)
            await _until(lambda: other.control("queue"))
            assert not other.control("denied") and roster.waiting[0].websocket is other
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["missing", "duplicate", "old_snapshot"])
async def test_ordinary_reader_can_request_again_without_a_unique_uid(monkeypatch, profile) -> None:
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager._window_initial_uid = manager._window_registry_uid = "a" * 32
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    manager, ids, holder, first, old, second = await _two_terminals(monkeypatch, manager)
    pairs = [(holder, first), (old, second)]
    roster = terminal_control._rosters["Lan"]
    try:
        _request(old)
        await _until(lambda: holder.control("check"))
        again = _LiveSocket("tid-b", "pid-b")
        pairs.append((again, _connect(again)))
        await _until(lambda: again.control("queue"))
        inherited, = roster.waiting
        assert inherited.websocket is again and inherited.queue_origin is not None

        # An ambiguous registry does not rebuild the active manager. Its
        # local config may even still contain the previously unique UID.
        manager._window_registry_uid = None
        if profile == "missing":
            manager.character_basic_config["Lan"] = {}
        elif profile == "duplicate":
            manager.character_basic_config["Other"] = manager.character_basic_config["Lan"]
        terminal_control.expire_mismatched_windows("Lan", manager)
        await _until(lambda: again.control("queue")[-1]["state"] == "cancelled")
        assert not roster.waiting and not roster.approved and roster.check is None

        await _hand_over(holder, again)
        assert manager.websocket is again and ids["Lan"] == inherited.session_uuid
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "publish", "late_cancel", "published_cancel", "reconnect", "left", "new_holder", "reload", "reserved",
])
async def test_late_profile_publication_resumes_only_the_unfilled_vacancy(monkeypatch, change) -> None:
    from main_logic.role_runtime import window

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager, ids, holder, first = await _fixed_controller(monkeypatch)
    manager._window_initial_uid = "a" * 32
    old, again = _LiveSocket("a", "a"), _LiveSocket("a", "a")
    pairs = [(holder, first), (old, _connect(old))]
    roster = terminal_control._rosters["Lan"]
    current = _Manager()
    current.lanlan_name = "Lan"
    current.websocket_lock = manager.websocket_lock
    current.character_basic_config = {"Lan": {"_reserved": {"character_uid": "b" * 32}}}
    try:
        await _until(lambda: old.control("role"))
        _request(old)
        await _until(lambda: holder.control("check"))
        pairs.append((again, _connect(again)))
        await _until(lambda: again.control("queue"))
        reader, = roster.waiting
        expired = roster.holder

        async def deliver_cancel():
            # A click on the visible queue card can reach the server after
            # it sent the cancellation notice. Wait for this connection to
            # process the withdrawal before advancing the handoff.
            _request(again, "cancel")
            again.push({"action": "ping"})
            await _until(lambda: any(f["type"] == "pong" for f in again.frames()))

        # Startup and prewarm both read profiles outside the publication
        # lock. Let recovery exhaust the old profile before the rebuild.
        with pytest.raises(asyncio.CancelledError):
            await window.refresh_profiles(manager, current.character_basic_config, holder)
        await asyncio.wait_for(expired.expiry_recovery, 2)
        await asyncio.wait_for(first, 2)
        assert holder.close_code == 4409 and roster.holder is None and manager.websocket is None
        assert not roster.waiting and reader.awaiting_profile and not again.control("action_scope")

        if change == "reconnect":
            again = _LiveSocket("a", "a")
            pairs.append((again, _connect(again)))
            await _until(lambda: again.control("role"))
            reader, = roster.readers()
            assert reader.websocket is again and reader.queue_origin is None and not roster.waiting
            assert not again.control("action_scope") and not again.control("queue")
        elif change == "left":
            await _close(pairs[-1])
        elif change == "new_holder":
            other = _LiveSocket("other", "other")
            pairs.append((other, _connect(other)))
            await _until(lambda: manager.websocket is other)
            current.websocket = other
        elif change == "reserved":
            terminal_control._set_reservation(roster, "pid", "other", strict=True)
        elif change == "reload":
            terminal_control._on_config_reload(roster)
        if change in ("late_cancel", "reconnect", "reload"):
            await deliver_cancel()
            if change != "late_cancel":
                assert not roster.declined(reader)  # another connection or vacancy

        async with current.websocket_lock:
            websocket_router.get_session_manager()["Lan"] = current
            terminal_control.expire_mismatched_windows("Lan", current)
            terminal_control.expire_mismatched_windows("Lan", current)
            if change == "published_cancel":
                await _until(lambda: roster.switching)
                assert not reader.awaiting_profile
                await deliver_cancel()
        await _settle()

        if change in ("publish", "reconnect"):
            assert current.websocket is again and roster.holder is reader
            assert ids["Lan"] == reader.session_uuid
            assert again.control("action_scope") == [_scope_frame(again)]
        else:
            assert not again.control("action_scope")
            if change == "new_holder":
                assert current.websocket is other and roster.holder.websocket is other
            else:
                assert current.websocket is None and roster.holder is None
                if change == "reserved":
                    assert roster.reservation.value == "other"
                if change in ("late_cancel", "published_cancel"):
                    assert [f["state"] for f in again.control("queue")].count("cancelled") == 1
                    _request(again)
                    await _until(lambda: again.control("action_scope"))
                    assert current.websocket is again and ids["Lan"] == reader.session_uuid
                    assert again.control("action_scope") == [_scope_frame(again)]
    finally:
        await _close(*pairs)


@pytest.mark.asyncio
async def test_queued_terminal_keeps_its_turn_when_the_controller_leaves(monkeypatch) -> None:
    # A leaves while B is queued; until A's disconnect is handled, control is
    # kept for B. C asking in that gap is told so instead of taking it.
    manager = _SlowCleanupManager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    _request(b)
    await _until(lambda: a.control("check"))

    a.hang_up()
    try:
        await _until(lambda: terminal_control._rosters["Lan"].holder is None)
        _request(c)
        await _until(lambda: c.control("denied"))
        assert c.control("denied")[-1]["reason"] == "another_request"
    finally:
        manager.cleanup_gate.set()
    await asyncio.wait_for(a_task, 2)
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert manager.websocket is b
    assert [r["role"] for r in c.control("role")] == ["readonly"]
    await _close((b, b_task), (c, c_task))


@pytest.mark.asyncio
async def test_depart_during_completed_send_cannot_leave_an_orphan_pump(monkeypatch) -> None:
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    socket = _LiveSocket()

    async def send_and_disconnect(payload):
        socket.sent_text.append(payload)
        # Disconnect after send completes, before wait_for resumes its caller.
        asyncio.get_running_loop().call_soon(terminal_control.depart, terminal)

    socket.send_text = send_and_disconnect
    terminal = terminal_control.admit(
        "Lan", socket, uuid.uuid4(), session_id_map={}, session_manager={"Lan": _Manager()},
    )
    pump = terminal.pump
    try:
        done, _ = await asyncio.wait({pump}, timeout=1)
        assert socket.control("action_scope")
        assert terminal.queue is None and terminal.pump is None
        assert pump in done, "detached sender is still waiting on its abandoned queue"
    finally:
        if not pump.done():
            pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.asyncio
async def test_controller_send_timeout_closes_its_socket(monkeypatch) -> None:
    # A control frame that cannot reach the controller is lost; the socket is
    # closed so the page reconnects and its role is set again, instead of
    # every later frame piling up unsent.
    monkeypatch.setattr(terminal_control, "SEND_TIMEOUT_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    stuck = asyncio.Event()

    async def never_sends(_payload):
        await stuck.wait()

    a.send_text = never_sends
    _request(b)
    try:
        await _until(lambda: a.closed)
    finally:
        stuck.set()

    assert a.close_code == terminal_control.CLOSE_CODE_TRY_AGAIN
    await asyncio.wait_for(a_task, 2)
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert manager.websocket is b
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_attachments_and_text_of_a_send_opened_before_the_handover_all_go_through(monkeypatch) -> None:
    # A typed send with two images and a screenshot: each attachment goes out
    # as its own stream_data before the text. All of them belong to the send
    # that opened before the handover was approved.
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    for input_type, data in (("user_image", "img-1"), ("user_image", "img-2"),
                             ("screen", "shot"), ("text", "words")):
        a.push({"action": "stream_data", "input_type": input_type, "data": data})
    await _until(lambda: len([c for c in manager.calls if c[0] == "stream_data"]) == 4)

    a.push({"action": "stream_data", "input_type": "user_image", "data": "next turn"})
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == [
        "img-1", "img-2", "shot", "words"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_text_after_a_slow_session_start_still_goes_through(monkeypatch) -> None:
    # The session start outlasts TEXT_OPENING_S: the handover keeps waiting
    # for it, so its text must not be dropped either.
    monkeypatch.setattr(terminal_control, "TEXT_OPENING_S", 0.05)
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    manager.is_starting = True

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    await asyncio.sleep(0.1)

    a.push({"action": "stream_data", "input_type": "text", "data": "late text"})
    await _until(lambda: any(c[0] == "stream_data" for c in manager.calls))
    manager.is_starting = False
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_voice_session_still_starting_is_not_handed_over(monkeypatch) -> None:
    # Mid-start the session binds the controller's socket once it is up, so
    # handing over before then would point it back at the old page.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    manager.is_starting = True

    a.push({"action": "start_session", "input_type": "audio"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))
    await asyncio.sleep(0.1)
    assert len(a.control("check")) == 1

    manager.is_starting = False
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_take_now_waits_for_a_starting_voice_session_and_ends_it(monkeypatch) -> None:
    manager = _Manager()
    manager.input_mode = "audio"
    manager.is_starting = True
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    await _approved_and_switching(a, b, "take_now")
    await _until(lambda: terminal_control._rosters["Lan"].switching)
    await asyncio.sleep(0.1)
    assert manager.websocket is a

    manager.session = SimpleNamespace(_is_responding=False)
    manager.is_starting = False
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert ("end_session", None) in manager.calls
    assert manager.websocket is b
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_copies_queued_for_a_promoted_reader_are_not_copied_again(monkeypatch) -> None:
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    gate = asyncio.Event()
    deliver = b.send_text

    async def slow(payload):
        await gate.wait()
        await deliver(payload)

    b.send_text = slow
    # The first copy is already being sent when B is promoted; the second
    # still waits in B's queue and goes out through B's new controller hook.
    await manager.websocket.send_json({"type": "assistant_response", "text": "one", "isNewMessage": True})
    await manager.websocket.send_json({"type": "assistant_response", "text": "two", "isNewMessage": False})
    try:
        await _approved_and_switching(a, b)
        await _until(lambda: terminal_control._rosters["Lan"].holder.websocket is b)
    finally:
        gate.set()
    await _until(lambda: b.control("role") and b.control("role")[-1]["role"] == "controller")
    await _settle()

    def replies(socket):
        return [f for f in socket.frames() if f.get("type") == "assistant_response"]

    assert len(replies(a)) == 2  # its own originals only
    assert len(replies(b)) == 2
    assert len(replies(c)) == 2
    await _close((a, a_task), (b, b_task), (c, c_task))


@pytest.mark.asyncio
async def test_avatar_interaction_is_blocked_while_handing_over(monkeypatch) -> None:
    manager = _Manager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    touch = {"action": "avatar_interaction", "interactionId": "i-1", "toolId": "lollipop",
             "actionId": "offer", "target": "avatar"}

    a.push(touch)
    await _until(lambda: any(c[0] == "avatar_interaction" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    a.push({**touch, "interactionId": "i-2"})
    a.push({"action": "end_session"})
    await _until(lambda: ("end_session", None) in manager.calls)
    await _settle()
    assert len([c for c in manager.calls if c[0] == "avatar_interaction"]) == 1
    await _close((a, a_task), (b, b_task))


class _CatReturnManager(_Manager):
    def __init__(self) -> None:
        super().__init__()
        self.cycles_used = 0

    def consume_goodbye_cycle_duration(self) -> float:
        self.cycles_used += 1
        return 60.0

    async def trigger_cat_greeting(self, duration, *_args, **_kwargs) -> None:
        self.calls.append(("cat_greeting", duration))


@pytest.mark.asyncio
async def test_cat_return_greeting_is_skipped_while_handing_over(monkeypatch) -> None:
    # The return ball's goodbye_state still goes through while handing over;
    # the greeting that follows it would start a new turn.
    manager = _CatReturnManager()
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    check = {"action": "cat_greeting_check", "cat_duration_seconds": 60, "tier": "", "was_auto": False}

    a.push(check)  # not handing over: greeted as before
    await _until(lambda: ("cat_greeting", 60.0) in manager.calls)
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    a.push({"action": "goodbye_state", "active": False, "reason": "return"})
    a.push(check)
    a.push({"action": "end_session"})
    await _until(lambda: ("end_session", None) in manager.calls)
    await _settle()
    assert ("goodbye", False) in manager.calls
    assert [c for c in manager.calls if c[0] == "cat_greeting"] == [("cat_greeting", 60.0)]
    assert manager.cycles_used == 2  # used up, not left for a later return
    await _close((a, a_task), (b, b_task))


class _PlaybackManager(_Manager):
    def __init__(self) -> None:
        super().__init__()
        self.playback_signals: list[tuple[bool, str]] = []

    def on_voice_playback_signal(self, *, playing: bool, **meta) -> None:
        self.voice_playing = playing
        self.playback_signals.append((playing, meta.get("source")))


@pytest.mark.asyncio
async def test_demotion_ends_the_old_pages_playback(monkeypatch) -> None:
    # The demoted page stops its audio, but its voice_play_end is a read-only
    # frame by then and dropped: the handover ends the playback itself.
    manager = _PlaybackManager()
    manager.voice_playing = True
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    await _approved_and_switching(a, b, "take_now")
    await _until(lambda: b.control("role")[-1]["role"] == "controller")

    assert manager.voice_playing is False
    assert manager.playback_signals == [(False, "terminal_demoted")]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_promoted_reader_whose_send_times_out_is_reconnected_as_controller(monkeypatch) -> None:
    # B's pump is stuck sending a copy when B is promoted; its controller role
    # frame waits behind it. The send times out with B already the
    # controller: its socket is closed, and its page reconnects with control.
    # The stuck send raises the timeout only once B is the controller, so a
    # slow run cannot time it out while B is still read-only.
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    promoted = asyncio.Event()

    async def stuck(payload):
        await promoted.wait()
        raise asyncio.TimeoutError

    b.send_text = stuck
    try:
        await manager.websocket.send_json({"type": "assistant_response", "text": "hi", "isNewMessage": True})
        await _approved_and_switching(a, b, "take_now")
        await _until(lambda: terminal_control._rosters["Lan"].holder.websocket is b)
        promoted.set()
        await _until(lambda: b.closed)
    finally:
        promoted.set()
    assert b.close_code == terminal_control.CLOSE_CODE_TRY_AGAIN
    await asyncio.wait_for(b_task, 2)

    again = _LiveSocket("tid-b", "pid-b")
    again_task = _connect(again)
    await _until(lambda: manager.websocket is again)
    assert terminal_control._rosters["Lan"].holder.websocket is again
    await _close((a, a_task), (again, again_task))


@pytest.mark.asyncio
async def test_screenshot_after_an_expired_opening_does_not_reopen_it(monkeypatch) -> None:
    # A typed start_session whose text never came: its opening has expired.
    # A later lone screen frame must not reopen it, or the next text would
    # slip past the handover guard.
    monkeypatch.setattr(terminal_control, "TEXT_OPENING_S", 0.05)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    await asyncio.sleep(0.1)
    a.push({"action": "stream_data", "input_type": "screen", "data": "frame"})
    await _until(lambda: any(c[0] == "stream_data" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    a.push({"action": "stream_data", "input_type": "text", "data": "new turn"})
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert [c[1]["data"] for c in manager.calls if c[0] == "stream_data"] == ["frame"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_take_now_gives_up_when_the_session_start_outlasts_the_wait(monkeypatch) -> None:
    # The start is still running after START_WAIT_S: handing over now would
    # let it bind the old page's socket once it is up. The request is denied.
    monkeypatch.setattr(terminal_control, "START_WAIT_S", 0.1)
    manager = _Manager()
    manager.input_mode = "audio"
    manager.is_starting = True
    manager, session_ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    a_id = session_ids["Lan"]

    await _approved_and_switching(a, b, "take_now")
    await _until(lambda: b.control("denied"))

    assert b.control("denied")[-1]["reason"] == "busy"
    assert a.control("handover_cleared")
    assert manager.websocket is a and session_ids["Lan"] == a_id
    assert [r["role"] for r in b.control("role")] == ["readonly"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_cancel_while_waiting_for_the_voice_reply_leaves_the_session_running(monkeypatch) -> None:
    manager = _Manager()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=True)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    await _approved_and_switching(a, b, "take_now")
    await _until(lambda: terminal_control._rosters["Lan"].switching)

    _request(b, "cancel")
    await _until(lambda: a.control("handover_cleared"))
    manager.session._is_responding = False
    await _until(lambda: not terminal_control._rosters["Lan"].switching)

    assert ("end_session", None) not in manager.calls
    assert manager.websocket is a
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_take_now_approved_during_the_previous_switch_callbacks_goes_through(monkeypatch) -> None:
    # A hands over to B; while A's demotion cleanup still runs, C asks to take
    # control now and B approves both checks. That switch is turned away (one
    # at a time) and is asked again once the first switch is done.
    manager = _SlowDemotionManager()
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    await _approved_and_switching(a, b)
    try:
        await _until(lambda: manager.revoke_started.is_set())
        await _until(lambda: b.control("role")[-1]["role"] == "controller")
        _request(c, "take_now")
        await _until(lambda: b.control("check"))
        _answer(b, "ok", b.control("check")[-1])
        await _until(lambda: len(b.control("check")) == 2)
        _answer(b, "ok", b.control("check")[-1])
        await _settle()
    finally:
        manager.revoke_gate.set()

    await _until(lambda: len(b.control("check")) == 3)
    assert b.control("check")[-1]["phase"] == "final"
    _answer(b, "ok", b.control("check")[-1])
    await _until(lambda: c.control("role")[-1]["role"] == "controller")
    assert manager.websocket is c
    await _close((a, a_task), (b, b_task), (c, c_task))


class _FocusManager(_Manager):
    """Re-sends the focus glow on its websocket, like main_logic/core/focus.py."""

    def __init__(self) -> None:
        super().__init__()
        self.focus_resyncs = 0

    async def resync_focus_for_new_window(self) -> None:
        self.focus_resyncs += 1
        if self.websocket is not None:
            await self.websocket.send_json({"type": "focus_charge", "level": 0.7})
            await self.websocket.send_json({"type": "focus_state", "active": True})


@pytest.mark.asyncio
async def test_reader_joining_mid_focus_gets_the_current_focus_glow(monkeypatch) -> None:
    # A page that joins read-only while the character is already focusing sees
    # the glow at once; later changes reach it through the copy hook anyway.
    manager = _FocusManager()
    _ids = _install(monkeypatch, manager)
    a = _LiveSocket("tid-a", "pid-a")
    a_task = _connect(a)
    await _until(lambda: manager.websocket is a)
    await _settle()
    assert manager.focus_resyncs == 0  # a single terminal: nothing new

    b = _LiveSocket("tid-b", "pid-b")
    b_task = _connect(b)
    await _until(lambda: [f for f in b.frames() if f.get("type") == "focus_state"])

    assert manager.focus_resyncs == 1
    glow = [f for f in b.frames() if f.get("type", "").startswith("focus_")]
    assert glow == [{"type": "focus_charge", "level": 0.7}, {"type": "focus_state", "active": True}]
    assert b.control("role")[-1]["role"] == "readonly"
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_visit_debrief_blocks_reach_only_readers_that_passed_visit_bind(monkeypatch) -> None:
    # The visit debrief cards and diary/fact previews go out as chat_blocks on
    # the bound controller socket. They are visit display frames all the same:
    # a read-only page that did not pass visit_bind must not get them, while an
    # ordinary chat_blocks frame is still copied to every read-only page.
    from main_routers.visit_router import display_socket
    from main_routers.visit_router.host_port import ManagerHost

    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    setattr(a, VISIT_SOCKET_BOUND_ATTR, True)
    c = _LiveSocket("tid-c", "pid-c")
    c_task = _connect(c)
    await _until(lambda: c.control("role"))
    setattr(c, VISIT_SOCKET_BOUND_ATTR, True)

    block = {"type": "text", "text": "diary preview"}
    assert await ManagerHost("Lan", manager).render_chat_blocks([block], request_id="debrief-1", source_name="visit")
    frame = display_socket.chat_blocks_frame([block], request_id="debrief-2", source_name="visit")
    assert await display_socket._send(manager.websocket, frame)
    await manager.websocket.send_json({"type": "chat_blocks", "blocks": [block], "request_id": "chat-1"})
    await _until(lambda: [f for f in b.frames() if f.get("request_id") == "chat-1"]
                 and [f for f in c.frames() if f.get("request_id") == "chat-1"])
    await _settle()

    def copied(socket):
        return [f["request_id"] for f in socket.frames() if f.get("type") == "chat_blocks"]

    assert copied(b) == ["chat-1"]
    assert copied(c) == ["debrief-1", "debrief-2", "chat-1"]
    await _close((a, a_task), (b, b_task), (c, c_task))


@pytest.mark.asyncio
async def test_live_share_frames_do_not_keep_a_typed_opening_alive(monkeypatch) -> None:
    # Screen sharing sends a frame every second. Those frames are not part of
    # the typed send that opened the session, so they must not keep its
    # opening alive past its limit and hold off (or slip text past) a handover.
    monkeypatch.setattr(terminal_control, "TEXT_OPENING_S", 0.2)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    for i in range(8):
        a.push({"action": "stream_data", "input_type": "screen", "data": f"live-{i}", "live_share": True})
        await asyncio.sleep(0.05)
    await _until(lambda: len([c for c in manager.calls if c[0] == "stream_data"]) == 8)
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    a.push({"action": "stream_data", "input_type": "text", "data": "new turn"})
    await _until(lambda: len(a.control("check")) == 2)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert "new turn" not in [c[1]["data"] for c in manager.calls if c[0] == "stream_data"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_avatar_interaction_holds_the_handover_until_its_reply_can_start(monkeypatch) -> None:
    # Touching the model starts its reply from a background task. A request
    # approved in between must not find the controller idle and hand over.
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.4)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "avatar_interaction", "interactionId": "i-1", "toolId": "lollipop",
            "actionId": "offer", "target": "avatar"})
    await _until(lambda: any(c[0] == "avatar_interaction" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await asyncio.sleep(0.15)
    assert len(a.control("check")) == 1  # not idle yet: no final check
    assert b.control("role")[-1]["role"] == "readonly"

    await _until(lambda: len(a.control("check")) == 2, timeout=3.0)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_avatar_interaction_does_not_reopen_an_expired_typed_opening(monkeypatch) -> None:
    # A typed send opened and its text never came. Touching the model after
    # the opening expired holds the handover for its own reply, but text that
    # arrives once the handover is approved is a new turn and stays blocked.
    monkeypatch.setattr(terminal_control, "TEXT_OPENING_S", 0.1)
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.6)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    a.push({"action": "start_session", "input_type": "text"})
    await _until(lambda: any(c[0] == "start_session" for c in manager.calls))
    await asyncio.sleep(0.2)  # the opening has expired
    a.push({"action": "avatar_interaction", "interactionId": "i-1", "toolId": "fist",
            "actionId": "poke", "target": "avatar"})
    await _until(lambda: any(c[0] == "avatar_interaction" for c in manager.calls))
    _request(b)
    await _until(lambda: a.control("check"))
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: a.control("handover_pending"))

    a.push({"action": "stream_data", "input_type": "text", "data": "new turn"})
    await _until(lambda: len(a.control("check")) == 2, timeout=3.0)
    _answer(a, "ok", a.control("check")[-1])
    await _until(lambda: b.control("role")[-1]["role"] == "controller")
    assert "new turn" not in [c[1].get("data") for c in manager.calls if c[0] == "stream_data"]
    await _close((a, a_task), (b, b_task))


@pytest.mark.asyncio
async def test_controller_reconnecting_during_the_start_wait_is_asked_again(monkeypatch) -> None:
    # Take now waits for the voice session to finish starting. The controller's
    # page reconnects meanwhile and is asked again on its new socket; when the
    # old wait gives up it must not deny that new check.
    monkeypatch.setattr(terminal_control, "START_WAIT_S", 0.3)
    manager = _Manager()
    manager.input_mode = "audio"
    manager.is_starting = True
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch, manager)

    await _approved_and_switching(a, b, "take_now")
    a2 = _LiveSocket("tid-a", "pid-a")
    a2_task = _connect(a2)
    await _until(lambda: a2.control("check"))
    await asyncio.sleep(0.5)  # the old wait has given up by now

    assert not b.control("denied")
    assert not a2.control("check_cancel")
    assert terminal_control._rosters["Lan"].waiting[0].websocket is b
    await _close((a, a_task), (a2, a2_task), (b, b_task))


@pytest.mark.asyncio
async def test_reload_reservation_outlasts_a_slow_reload_of_the_controller(monkeypatch) -> None:
    # After reload_page the controller's page takes longer than the
    # reservation to come back, and only pages about to reload are connected
    # when it lapses. The reservation is kept, so the controller's page still
    # takes control when it returns, instead of every page coming back
    # read-only with no one in control.
    monkeypatch.setattr(terminal_control, "RESERVATION_S", 0.1)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "reload_page"})
    manager._reload_pending = True
    await _until(lambda: [m for m in b.frames() if m.get("type") == "reload_page"])
    await _close((a, a_task))
    manager.websocket = None
    await asyncio.sleep(0.35)  # lapses while only b (about to reload) is here

    a2 = _LiveSocket("tid-a", "pid-a2")
    a2_task = _connect(a2)
    await _until(lambda: a2.control("role") or manager.websocket is a2)
    await _until(lambda: manager.websocket is a2)
    assert terminal_control._rosters["Lan"].holder.websocket is a2
    await _close((a2, a2_task), (b, b_task))


@pytest.mark.asyncio
async def test_readonly_page_replaced_by_its_own_reconnect_still_leaves_as_readonly(monkeypatch) -> None:
    # The page reconnected before its old socket closed: the old socket is
    # replaced, and its close must not record a disconnect time either (the
    # next new page would be taken for a refresh and not greeted).
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)
    await _settle()
    before = websocket_router._ws_disconnect_time.get("Lan")
    again = _LiveSocket("tid-b", "pid-b")
    again_task = _connect(again)
    await _until(lambda: again.control("role"))
    assert again.control("role")[-1]["role"] == "readonly"

    await _close((b, b_task))
    assert websocket_router._ws_disconnect_time.get("Lan") == before
    assert manager.websocket is a
    await _close((again, again_task), (a, a_task))


@pytest.mark.asyncio
async def test_reload_reservation_stops_waiting_for_a_page_that_never_reloads(monkeypatch) -> None:
    # Only a page about to reload is left and it never does (a throttled
    # background tab): the reservation is kept a few periods, then dropped,
    # so its timer does not run forever. Anyone may ask for control then.
    monkeypatch.setattr(terminal_control, "RESERVATION_S", 0.05)
    monkeypatch.setattr(terminal_control, "RESERVATION_EXTENSIONS_MAX", 2)
    manager, _ids, a, a_task, b, b_task = await _two_terminals(monkeypatch)

    await manager.websocket.send_json({"type": "reload_page"})
    manager._reload_pending = True
    await _until(lambda: [m for m in b.frames() if m.get("type") == "reload_page"])
    await _close((a, a_task))
    manager.websocket = None
    roster = terminal_control._rosters["Lan"]
    await _until(lambda: roster.reservation is not None and roster.reservation.extensions == 2)
    await _until(lambda: roster.reservation is None)
    await asyncio.sleep(0.15)

    assert roster.reservation is None
    assert roster.reservation_timer is None
    assert roster.holder is None
    await _close((b, b_task))


@pytest.mark.asyncio
async def test_ending_the_old_voice_session_leaves_a_session_that_replaced_it() -> None:
    # While the voice reply finished, an agent callback started a text session
    # in its place: that session is not the handover's to end.
    manager = _Manager()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=True)
    roster = terminal_control._roster("Lan")

    async def replace() -> None:
        await asyncio.sleep(0.05)
        manager.input_mode = "text"  # as the host's start_session sets it
        manager.session = SimpleNamespace(_is_responding=False)

    replacing = asyncio.create_task(replace())
    result = await terminal_control._end_old_voice_session(
        roster, manager, wait_for_reply=True, gen=roster.handover_gen)
    await replacing

    assert result == "ok"
    assert ("end_session", None) not in manager.calls


@pytest.mark.asyncio
async def test_ending_the_old_voice_session_ends_the_one_hot_swapped_in() -> None:
    # The turn the handover waits for ends with a hot swap: a new voice
    # session of the same voice chat takes the old one's place. That one is
    # ended, or the old page's voice chat would go on after the handover.
    ended = []

    class _Ending(_Manager):
        def request_end_session(self, **kwargs):
            ended.append(kwargs.get("expected_session"))
            return super().request_end_session(**kwargs)

    manager = _Ending()
    manager.input_mode = "audio"
    manager.session = SimpleNamespace(_is_responding=True)
    swapped_in = SimpleNamespace(_is_responding=False)
    roster = terminal_control._roster("Lan")

    async def hot_swap() -> None:
        await asyncio.sleep(0.05)
        manager.session = swapped_in

    swapping = asyncio.create_task(hot_swap())
    result = await terminal_control._end_old_voice_session(
        roster, manager, wait_for_reply=True, gen=roster.handover_gen)
    await swapping

    assert result == "ok"
    assert ended == [swapped_in]


async def test_reset_stops_a_pump_whose_send_finishes_as_it_is_cancelled():
    """wait_for keeps a finished send and drops the cancel. The pump then waited for good."""
    sockets = _LiveSocket("A", "A"), _LiveSocket("B", "B")
    manager = SimpleNamespace(websocket=sockets[0])
    _, reader = [
        terminal_control.admit("Reset", ws, uuid.uuid4(), session_id_map={}, session_manager={"Reset": manager})
        for ws in sockets
    ]
    await _settle()

    async def send_text(_text):
        # Runs after this send is done and before wait_for hears of it.
        asyncio.get_running_loop().call_soon(terminal_control.reset_for_tests)

    reader.websocket.send_text = send_text
    terminal_control._send_control(reader, "check")
    pump = reader.pump
    try:
        done, _ = await asyncio.wait({pump}, timeout=1)
        assert "Reset" not in terminal_control._rosters, "only the send triggers the reset"
        assert done == {pump}
    finally:
        pump.cancel()


def test_reset_works_from_a_sync_fixture_with_a_pump_left_over():
    loop = asyncio.new_event_loop()
    try:
        socket = _LiveSocket("A", "A")

        async def leave_a_pump():
            terminal = terminal_control.admit(
                "Reset", socket, uuid.uuid4(), session_id_map={},
                session_manager={"Reset": SimpleNamespace(websocket=socket)},
            )
            terminal_control._send_control(terminal, "check")
            return terminal.pump

        pump = loop.run_until_complete(leave_a_pump())
        assert not pump.done()
        terminal_control.reset_for_tests()
        assert "Reset" not in terminal_control._rosters
        loop.run_until_complete(asyncio.wait({pump}, timeout=1))
        assert pump.done()
    finally:
        loop.close()
