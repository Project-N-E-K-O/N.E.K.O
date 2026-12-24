"""Plugin results enter the existing guest call with one short-lived role receipt."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry, ToolResult


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    machine = ToolCallingMixin()
    machine.lanlan_name = "Test"
    machine.character_basic_config = {"Test": {"_reserved": {"character_uid": "a" * 32}}}
    machine.session = object()
    machine.tool_registry = ToolRegistry()
    machine.tool_registry.register(ToolDefinition(
        name="score", description="Fixture", metadata={"source": "plugin:fixture"},
    ))
    return machine


def ask(chat, **call):
    return chat._make_tool_call_handler(chat.session)(ToolCall("score", {}, "c1", **call))


@pytest.mark.parametrize("error", [False, True])
@pytest.mark.parametrize("use_default", [False, True])
async def test_plugin_turn_publishes_only_the_outcome(chat, monkeypatch, error, use_default):
    if use_default:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    host = get_runtime(chat)
    result = ToolResult("c1", "score", {"score": 3}, is_error=error)
    reads = []
    original = host.kernel.read

    def read(parent, branch, *, revision):
        answer = original(parent, branch, revision=revision)
        assert parent is host.root
        reads.append(answer)
        return answer

    async def local(call):
        branch, = (s for s in host.kernel.list_sessions() if s.kind == "plugin_call")
        assert branch.parent_id == host.root.session_id
        return result

    monkeypatch.setattr(host.kernel, "read", read)
    chat.tool_registry.execute = AsyncMock(side_effect=local)
    assert await ask(chat) is result
    assert reads == [{"ok": not error}]
    assert not any(s.kind == "plugin_call" for s in host.kernel.list_sessions())
    chat.tool_registry.execute.assert_awaited_once()


async def test_disabled_or_builtin_keeps_normal_dispatch(chat, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    expected = ToolResult("c1", "score", {"score": 3})
    chat.tool_registry.execute = AsyncMock(return_value=expected)
    assert await ask(chat) is expected
    assert getattr(chat, "_role_runtime", None) is None
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    chat.tool_registry.register(ToolDefinition(
        name="notes", description="Local", handler=lambda _: None, metadata={"source": "builtin"},
    ))
    assert await chat._on_tool_call(ToolCall("notes", {}, "c2")) is expected
    assert getattr(chat, "_role_runtime", None) is None


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("change", ["session", "input"])
async def test_superseded_plugin_turn_never_replays_or_projects_old_body(chat, monkeypatch, before, change):
    host = get_runtime(chat)
    fork = Mock(wraps=host.kernel.fork)
    publish = Mock(wraps=host.kernel.publish)
    monkeypatch.setattr(host.kernel, "fork", fork)
    monkeypatch.setattr(host.kernel, "publish", publish)

    def advance():
        if change == "input":
            session, revision = chat.session, host.input_revision
            interrupt(chat)
            assert chat.session is session and host.input_revision == revision + 1
        else:
            chat.session = object()

    async def wait(_):
        if before:
            advance()

    async def local(call):
        if not before:
            advance()
        return ToolResult("c1", "score", {"score": 3})

    chat._push_focus_thinking = wait
    chat.tool_registry.execute = AsyncMock(side_effect=local)
    never_ran = []
    result = await ask(chat, never_ran=never_ran)
    assert never_ran == (["score"] if before else [])
    error = "plugin_unavailable" if before else "plugin_outcome_unknown"
    assert result.is_error and result.output == {"error": error, "retry": False}
    assert chat.tool_registry.execute.await_count == fork.call_count == int(not before)
    publish.assert_not_called()
    assert not any(s.kind == "plugin_call" for s in get_runtime(chat).kernel.list_sessions())


async def test_cancelling_plugin_turn_returns_the_slot(chat):
    async def cancelled(call):
        raise asyncio.CancelledError()

    chat.tool_registry.execute = cancelled
    with pytest.raises(asyncio.CancelledError):
        await ask(chat)
    assert not any(s.kind == "plugin_call" for s in get_runtime(chat).kernel.list_sessions())


def _register_local(mgr, handler):
    mgr.tool_registry.register(ToolDefinition(
        name="score", description="Local score", handler=handler,
        metadata={"source": "plugin:fixture"},
    ))


@pytest.mark.parametrize("replace_session", [True, False, pytest.param(None, id="no-session")])
async def test_local_plugin_checks_the_invoking_session_before_fork(chat, monkeypatch, replace_session):
    if replace_session is None:
        chat.session = None
    host = get_runtime(chat)
    fork = Mock(wraps=host.kernel.fork)
    monkeypatch.setattr(host.kernel, "fork", fork)
    handler = Mock(return_value={"score": 3})
    _register_local(chat, handler)

    async def wait(_):
        if replace_session:
            chat.session = object()

    chat._push_focus_thinking = wait
    result = await ask(chat)
    if replace_session:
        assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
        handler.assert_not_called()
        fork.assert_not_called()
    else:
        assert not result.is_error and result.output == {"score": 3}
        handler.assert_called_once()
        fork.assert_called_once()


@pytest.mark.parametrize("close_at", ["waiting", "executing"])
async def test_turn_closing_tracks_actual_plugin_dispatch(chat, close_at):
    from main_logic.core.turn import TurnMixin

    chat._drop_tool_wait_bubble = Mock()
    chat.current_speech_id = "first"
    chat._turn_provisional_acts = set()
    chat._turn_acted_through_tools = False
    reached = asyncio.Event()
    resume = asyncio.Event()

    async def bubble(visible):
        if visible and close_at == "waiting":
            reached.set()
            await resume.wait()

    async def local(_):
        if close_at == "executing":
            reached.set()
            await resume.wait()
        return {"score": 7}

    handler = AsyncMock(side_effect=local)
    _register_local(chat, handler)
    chat._push_focus_thinking = bubble
    pending = asyncio.create_task(ask(chat))
    try:
        await asyncio.wait_for(reached.wait(), 1)
        acted = TurnMixin._close_turn_tool_state(chat)
    finally:
        resume.set()
        result = await pending

    assert handler.await_count == int(acted)
    assert not TurnMixin._close_turn_tool_state(chat)
    if close_at == "executing" or acted:
        handler.assert_awaited_once_with({})
        assert not result.is_error and result.output == {"score": 7}
    else:
        assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}


@pytest.mark.parametrize("end", ["close", "finish", "busy"])
@pytest.mark.parametrize("deferred", [False, True])
async def test_realtime_plugin_dispatch_precedes_and_invalidates_delayed_bubbles(chat, end, deferred):
    from contextlib import ExitStack

    from main_logic.core.turn import TurnMixin
    from main_logic.omni_realtime_client import OmniRealtimeClient
    from main_logic.role_runtime.plugin_call import _PLUGIN_CALL

    chat.session = Mock(spec=OmniRealtimeClient)
    chat.current_speech_id = "first"
    chat._turn_provisional_acts = set()
    chat._drop_tool_wait_bubble = TurnMixin._drop_tool_wait_bubble.__get__(chat)
    chat._push_focus_thinking = AsyncMock()
    tasks = []
    closed = []

    def fire(coro):
        tasks.append(asyncio.create_task(coro))
        return tasks[-1]

    async def local(_):
        if end == "close":
            # Response ends before the scheduled bubble runs. The admitted plugin continues.
            closed.append(TurnMixin._close_turn_tool_state(chat))
            await asyncio.sleep(0)
        return {"score": 7}

    # Some hosts queue work without returning a cancellable handle.
    chat._fire_task = tasks.append if deferred else fire
    handler = AsyncMock(side_effect=local)
    _register_local(chat, handler)
    with ExitStack() as stack:
        if end == "busy":
            for _ in range(_PLUGIN_CALL.concurrency):
                stack.enter_context(_PLUGIN_CALL.work(get_runtime(chat)))
        result = await ask(chat)
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(value is None or isinstance(value, asyncio.CancelledError) for value in outcomes)
    if end != "close":
        closed.append(TurnMixin._close_turn_tool_state(chat))
    assert closed == [end != "busy"]
    assert not TurnMixin._close_turn_tool_state(chat)
    if end == "busy":
        handler.assert_not_awaited()
        assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
    else:
        handler.assert_awaited_once_with({})
        assert not result.is_error and result.output == {"score": 7}
    chat._push_focus_thinking.assert_not_awaited()
    assert not getattr(chat, "_tool_wait_bubble", False)


@pytest.mark.parametrize("first", ["blocked", "overlap", "visible", "already_visible"])
async def test_realtime_plugin_bubble_cache_matches_what_the_window_saw(chat, first):
    from starlette.websockets import WebSocketState

    from main_logic.core.focus import FocusMixin
    from main_logic.omni_realtime_client import OmniRealtimeClient

    chat.session = Mock(spec=OmniRealtimeClient)
    chat.current_speech_id = "same-turn"
    shown = asyncio.Event()
    chat.websocket = Mock(
        client_state=WebSocketState.CONNECTED, send_json=AsyncMock(side_effect=lambda _: shown.set()),
    )
    chat.websocket_lock = asyncio.Lock()
    chat._push_focus_thinking = FocusMixin._push_focus_thinking.__get__(chat)
    tasks = []
    executed = []
    entered = {name: asyncio.Event() for name in ("A", "B")}

    def fire(coro):
        tasks.append(asyncio.create_task(coro))
        return tasks[-1]

    async def local(args):
        name = args["name"]
        executed.append(name)
        await asyncio.sleep(0)  # Let the bubble attempt delivery before the plugin finishes.
        entered[name].set()
        if first == "overlap":
            # B is already running when A ends. B stays live until the window sees its bubble.
            await (entered["B"] if name == "A" else shown).wait()
        return {"score": 7}

    chat._fire_task = fire
    _register_local(chat, local)
    invoke = chat._make_tool_call_handler(chat.session)
    if first == "already_visible":
        await chat._push_focus_thinking(True)
    if first != "visible":
        await chat.websocket_lock.acquire()
    a = asyncio.create_task(invoke(ToolCall("score", {"name": "A"}, "a")))
    b = None
    try:
        if first == "overlap":
            await asyncio.wait_for(entered["A"].wait(), 1)
            b = asyncio.create_task(invoke(ToolCall("score", {"name": "B"}, "b")))
        result_a = await asyncio.wait_for(a, 1)
        assert chat.websocket.send_json.await_count == int(first in {"visible", "already_visible"})
    finally:
        if first != "visible":
            chat.websocket_lock.release()
    if b is None:
        b = invoke(ToolCall("score", {"name": "B"}, "b"))
    result_b = await asyncio.wait_for(b, 1)
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(value is None or isinstance(value, asyncio.CancelledError) for value in outcomes)
    assert not result_a.is_error and not result_b.is_error and executed == ["A", "B"]
    chat.websocket.send_json.assert_awaited_once_with({"type": "focus_thinking", "active": True})
    assert chat._focus_thinking_active


async def test_realtime_plugin_still_dispatches_if_the_bubble_cannot_be_scheduled(chat):
    import inspect

    from main_logic.core.turn import TurnMixin
    from main_logic.omni_realtime_client import OmniRealtimeClient

    chat.session = Mock(spec=OmniRealtimeClient)
    chat.current_speech_id = "first"
    chat._drop_tool_wait_bubble = Mock()
    chat._fire_task = Mock(side_effect=RuntimeError("cannot schedule waiting bubble"))
    chat._push_focus_thinking = AsyncMock()
    handler = AsyncMock(return_value={"score": 7})
    _register_local(chat, handler)
    result = await ask(chat)
    assert not result.is_error and result.output == {"score": 7}
    handler.assert_awaited_once_with({})
    assert TurnMixin._close_turn_tool_state(chat)
    chat._push_focus_thinking.assert_not_awaited()
    chat._fire_task.assert_called_once()
    assert inspect.getcoroutinestate(chat._fire_task.call_args.args[0]) == inspect.CORO_CLOSED


async def test_two_roles_can_run_the_same_local_tool_without_sharing_receipts(chat, monkeypatch):
    other = ToolCallingMixin()
    other.lanlan_name = "Other"
    other.character_basic_config = {"Other": {"_reserved": {"character_uid": "b" * 32}}}
    other.session = object()
    other.tool_registry = ToolRegistry()
    running = asyncio.Event()
    resume = asyncio.Event()
    recorded = []
    views = []

    def observe(manager):
        host = get_runtime(manager)
        read = host.kernel.read

        def track(parent, branch, **kwargs):
            receipt = read(parent, branch, **kwargs)
            views.append((manager.lanlan_name, parent is host.root, receipt))
            return receipt

        monkeypatch.setattr(host.kernel, "read", track)

    async def first(_):
        recorded.append("first")
        running.set()
        await resume.wait()
        return {"score": 3}

    def second(_):
        recorded.append("second")
        return {"score": 5}

    for mgr, handler in ((chat, first), (other, second)):
        observe(mgr)
        _register_local(mgr, handler)

    pending = asyncio.create_task(ask(chat))
    try:
        await asyncio.wait_for(running.wait(), 1)
        result = await ask(other)
        assert not result.is_error and result.output == {"score": 5}
    finally:
        resume.set()
        answer = await pending
    assert not answer.is_error and answer.output == {"score": 3}
    assert recorded == ["first", "second"]
    assert views == [("Other", True, {"ok": True}), ("Test", True, {"ok": True})]
    for mgr in (chat, other):
        assert not any(s.kind == "plugin_call" for s in get_runtime(mgr).kernel.list_sessions())


@pytest.mark.parametrize("stop", ["cancel", "close"])
async def test_inflight_local_plugin_leaves_no_replay_after_stop(chat, stop):
    from main_logic.role_runtime.runtime import close_all

    host = get_runtime(chat)
    started = asyncio.Event()
    release = asyncio.Event()
    events = []

    async def local(_):
        events.append("start")
        started.set()
        try:
            await release.wait()
            return {"score": 7}
        finally:
            events.append("finish")

    _register_local(chat, local)
    pending = asyncio.create_task(ask(chat))
    try:
        await asyncio.wait_for(started.wait(), 1)
        if stop == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            await close_all([chat])
            await close_all([chat])
            release.set()
            result = await pending
            assert result.is_error and result.output == {"error": "plugin_outcome_unknown", "retry": False}
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
    assert events == ["start", "finish"]
    assert not any(s.kind == "plugin_call" for s in host.kernel.list_sessions())


async def test_disabled_partition_preserves_local_callback_and_result(chat, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    handler = AsyncMock(return_value={"score": 8})
    _register_local(chat, handler)
    assert (await ask(chat)).output == {"score": 8}
    handler.assert_awaited_once_with({})
    assert getattr(chat, "_role_runtime", None) is None


@pytest.mark.parametrize("timeout, work_s, image_s, expired", [
    pytest.param(None, 35, 0, False, id="slow-local"),
    pytest.param(10, 9, 2, False, id="picture-after-plugin-timeout"),
    pytest.param(None, 3601, 0, True, id="host-expired-during-work"),
    pytest.param(3600, 3599, 2, True, id="host-expired-during-picture"),
])
async def test_plugin_partition_uses_its_own_deadline(chat, monkeypatch, timeout, work_s, image_s, expired):
    host = get_runtime(chat)
    clock = Mock(return_value=host.kernel._clock())
    monkeypatch.setattr(host.kernel, "_clock", clock)
    metadata = {"source": "plugin:fixture"}
    if timeout is not None:
        metadata["timeout_seconds"] = timeout

    async def local(_):
        clock.return_value += work_s
        score = {"score": 3}
        if not image_s:
            return score
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        return {"output": score, "images": [{"data_b64": png, "mime": "image/png"}]}

    async def route(result, *, invoking_session, abandon_if):
        assert invoking_session is chat.session and len(result.images) == 1
        assert not abandon_if()
        clock.return_value += image_s
        assert abandon_if() is expired

    handler = AsyncMock(side_effect=local)
    chat.tool_registry.register(ToolDefinition(
        name="score", description="Local score", handler=handler, metadata=metadata,
    ))
    chat._route_tool_images = AsyncMock(side_effect=route)
    result = await ask(chat)
    handler.assert_awaited_once_with({})
    assert chat._route_tool_images.await_count == int(bool(image_s))
    if expired:
        assert result.is_error and result.output == {"error": "plugin_outcome_unknown", "retry": False}
        assert not result.images
    else:
        assert not result.is_error and result.output == {"score": 3}
    assert not any(s.kind == "plugin_call" for s in host.kernel.list_sessions())


@pytest.mark.parametrize("state", ["reload", "retired", "install_error", "no_role", "disabled"])
async def test_plugin_dispatch_distinguishes_absent_and_unavailable_hosts(chat, monkeypatch, state):
    from main_logic.role_runtime import runtime

    handler = AsyncMock(return_value={"score": 8})
    _register_local(chat, handler)
    if state in {"reload", "disabled"}:
        chat._reload_pending = True
        if state == "disabled":
            monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    elif state == "retired":
        runtime.retire(chat)
    elif state == "install_error":
        install = Mock(side_effect=RuntimeError("local install failed"))
        monkeypatch.setattr(runtime.composition, "install", install)
    else:
        chat.character_basic_config = {}

    result = await ask(chat)
    if state in {"no_role", "disabled"}:
        handler.assert_awaited_once_with({})
        assert not result.is_error and result.output == {"score": 8}
    else:
        handler.assert_not_called()
        assert result.is_error and result.output == {"error": "plugin_unavailable", "retry": False}
    if state == "install_error":
        install.assert_called_once()
