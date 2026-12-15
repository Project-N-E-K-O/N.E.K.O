"""Live conversation routing; fake providers/network, real Core output/access."""
import asyncio
from dataclasses import replace
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from main_logic.platform_gateway import OwnerDialogueGateway, OwnerDialogueRequest
from main_logic.platform_turn import (
    DialogueIngress, OwnerTurnAccess, PlatformTurnOutput, bind_platform_turn,
    current_platform_turn, dialogue_access_for,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def request(**changes):
    return replace(OwnerDialogueRequest("cat", "qq_official", "owner", "owner", "event1", "QQ text"), **changes)


class Manager:
    def __init__(self):
        self._dialogue_ingress = DialogueIngress()
        self.session = SimpleNamespace(is_idle=lambda: True)
        self.is_active = self.session_ready = True
        self.websocket = object()
        self.input_mode = "text"
        self.history = ["desktop earlier"]
        self.calls = 0
        self._finalize_turn_after_emit = AsyncMock()
        self.start_session = AsyncMock(side_effect=self.start)

    async def start(self, socket, **kwargs):
        assert socket is self.websocket
        self.is_active = self.session_ready = True

    async def _process_stream_input(self, message):
        self.calls += 1
        turn = current_platform_turn(self)
        assert turn.access.allows("desktop_context")
        assert not turn.access.allows("tool", tool_name="dispatch_task")
        assert message["source"] == "platform_owner"
        self.history.append(message["data"])
        await turn.output.send_text({"type": "gemini_response", "request_id": message["request_id"],
                                     "text": " / ".join(self.history)})
        await turn.output.send_turn_end({"data": "turn end", "request_id": message["request_id"]})


async def test_shared_manager_history_no_websocket_or_policy_swap():
    manager = Manager()
    socket = manager.websocket
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    result = await gateway.submit(request())
    assert result["ok"] and "desktop earlier / QQ text" == result["text"]
    assert manager.history[-1] == "QQ text"
    assert manager.websocket is socket and dialogue_access_for(manager) is None
    manager.history.append("desktop after")
    assert "desktop after" in (await gateway.submit(request(request_id="event2")))["text"]
    assert manager.calls == 2


async def test_headless_starts_real_session_without_fake_socket():
    manager = Manager()
    manager.is_active = manager.session_ready = False
    manager.websocket = None
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    assert (await gateway.submit(request()))["ok"]
    manager.start_session.assert_awaited_once_with(None, new=False, input_mode="text")
    assert manager.websocket is None


@pytest.mark.parametrize("attribute,value", [
    ("input_mode", "audio"), ("_takeover_active", True), ("is_starting", True),
    ("pending_input_data", [1]), ("_request_staged_images", [1]),
])
async def test_busy_modes_never_generate_and_can_retry(attribute, value):
    manager = Manager()
    setattr(manager, attribute, value)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    result = await gateway.submit(request())
    assert result == {"ok": False, "text": "", "reason": "session_busy", "started": False}
    assert manager.calls == 0
    assert all(gateway._confirmed_unstarted(e[1]) for e in gateway.entries.values())


async def test_duplicate_request_shares_task_conflicting_text_rejected():
    manager = Manager()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    results = await asyncio.gather(*(gateway.submit(request()) for _ in range(4)))
    assert manager.calls == 1 and all(result == results[0] for result in results)
    assert (await gateway.submit(request(text="changed")))["reason"] == "request_conflict"


async def test_revoked_owner_cannot_get_cached_private_reply():
    manager = Manager()
    auth = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    assert (await gateway.submit(request()))["ok"]
    auth.return_value = False
    assert not (await gateway.submit(request()))["text"]
    assert manager.calls == 1


async def test_revocation_while_generating_suppresses_output():
    manager = Manager()
    auth = AsyncMock(return_value=True)
    original = manager._process_stream_input
    async def run(message):
        await original(message)
        auth.return_value = False
    manager._process_stream_input = run
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, auth).submit(request())
    assert result["started"] and not result["text"]


async def test_cancelled_http_waiter_does_not_cancel_generation():
    manager = Manager()
    entered, release = asyncio.Event(), asyncio.Event()
    original = manager._process_stream_input
    async def run(message):
        entered.set()
        await release.wait()
        await original(message)
    manager._process_stream_input = run
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    waiter = asyncio.create_task(gateway.submit(request()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
        assert (await asyncio.wait_for(gateway.submit(request()), 2))["ok"]
        assert manager.calls == 1
    finally:
        release.set()
        tasks = [waiter, *(entry[1] for entry in gateway.entries.values())]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_desktop_platform_desktop_order_without_changing_desktop_barge_in():
    lane = DialogueIngress()
    order = []
    release = asyncio.Event()
    async def desktop1():
        async with lane.desktop():
            order.append("desktop1")
            await release.wait()
    async def platform():
        async with lane.platform():
            order.append("platform")
    async def desktop2():
        async with lane.desktop():
            order.append("desktop2")
    one = asyncio.create_task(desktop1())
    await asyncio.sleep(0)
    two = asyncio.create_task(platform())
    await asyncio.sleep(0)
    three = asyncio.create_task(desktop2())
    await asyncio.sleep(0)
    assert order == ["desktop1"]
    release.set()
    await asyncio.wait_for(asyncio.gather(one, two, three), 2)
    assert order == ["desktop1", "platform", "desktop2"]


async def test_late_callback_never_uses_desktop_or_next_turn_output():
    manager = Manager()
    port, access = PlatformTurnOutput("a"), OwnerTurnAccess()
    release = asyncio.Event()
    async def late():
        await release.wait()
        turn = current_platform_turn(manager)
        assert turn.output is port
        assert not turn.access.allows("desktop_context")
        return await turn.output.send_text({"request_id": "a", "text": "late"})
    async with bind_platform_turn(manager, port, access):
        task = asyncio.create_task(late())
    release.set()
    assert await task is False
    assert port.parts == []


async def test_real_core_publication_routes_only_request_and_keeps_memory(monkeypatch):
    from main_logic.core import LLMSessionManager, manager as manager_module
    from tests.unit.session_handoff_harness import MemoryConfig, ConnectedSocket
    from main_logic import public_knowledge
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: MemoryConfig())
    manager = LLMSessionManager(Queue(), "cat", "persona")
    manager.websocket = ConnectedSocket()
    manager._push_focus_thinking = AsyncMock()
    manager._flush_ai_turn_text_to_tracker = lambda **kwargs: None
    port = PlatformTurnOutput("request")
    async with bind_platform_turn(manager, port, OwnerTurnAccess()):
        assert manager._is_dialogue_tool_allowed("recall_memory")
        assert not manager._is_dialogue_tool_allowed("dispatch_task")
        assert not await manager._maybe_handle_mini_game_magic_command({"data": "/一起看"})
        await manager.send_lanlan_response("reply", True, request_id="request",
                                          track_ai_turn=False, cache_for_new_session=False)
        await manager._emit_turn_end("request")
    assert port.parts == ["reply"] and port.ended.is_set()
    assert not manager.websocket.messages
    queued = list(manager.sync_message_queue.queue)
    assert queued[0]["data"]["metadata"]["source"] == "platform_owner"
    assert manager._is_dialogue_tool_allowed("dispatch_task")


async def test_router_requires_signed_internal_proof_even_on_loopback(monkeypatch):
    from main_routers import platform_dialogue_router as routes
    from utils.instance_access import INTERNAL_SERVICE_HEADER, internal_service_proof
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_dialogue_gateway = SimpleNamespace(submit=AsyncMock(return_value={"ok": True}))
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    body = dict(request().__dict__, lease_token="active-lease")
    body.pop("admission_token")  # Internal attempt identity is not part of the HTTP model.
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48911") as client:
        assert (await client.post("/internal/platform/dialogue", json=body)).status_code == 403
        proof = internal_service_proof("test-key", "POST", "/internal/platform/dialogue", port=48911)
        response = await client.post("/internal/platform/dialogue", json=body, headers={INTERNAL_SERVICE_HEADER: proof})
        assert response.status_code == 200, response.text
        wrong = internal_service_proof("test-key", "POST", "/wrong", port=48911)
        assert (await client.post("/internal/platform/dialogue", json=body,
                                  headers={INTERNAL_SERVICE_HEADER: wrong})).status_code == 403
    app.state.platform_dialogue_gateway.submit.assert_awaited_once()


async def test_history_copy_does_not_duplicate_owner_fact_extraction_or_dispatch():
    from app.memory_server.rows import _iter_role_tagged_rows
    from main_logic.cross_server import _turn_to_check
    from memory.message_sources import is_platform_owner_memory_message
    message = {"type": "human", "data": {"content": "QQ owner",
               "metadata": {"source": "platform_owner"}}}
    assert is_platform_owner_memory_message(message)
    assert list(_iter_role_tagged_rows([(1, "s", message)])) == []
    assert _turn_to_check([{"role": "user", "content": "remote", "metadata": {"sources": ["platform_owner"]}},
                           {"role": "assistant", "content": "reply"}]) is None




async def test_trust_temporarily_unavailable_can_retry_without_generation():
    manager = Manager()
    auth = AsyncMock(return_value=None)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    result = await gateway.submit(request())
    assert result["reason"] == "session_busy" and not result["started"]
    assert manager.calls == 0
    auth.return_value = True
    assert (await gateway.submit(request()))["ok"]


async def test_assistant_archive_preserves_platform_origin():
    from main_logic.cross_server import _assistant_history_message
    from memory.message_sources import is_platform_owner_memory_message
    message = _assistant_history_message("reply", None, source="platform_owner")
    assert is_platform_owner_memory_message(message)


async def test_request_policy_does_not_poison_persistent_tool_snapshots(monkeypatch):
    from main_logic.core import LLMSessionManager, manager as manager_module
    from main_logic import public_knowledge
    from main_logic.tool_calling import ToolDefinition, ToolRegistry
    from tests.unit.session_handoff_harness import MemoryConfig
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: MemoryConfig())
    manager = LLMSessionManager(Queue(), "cat", "persona")
    manager.tool_registry = ToolRegistry()
    for name in ("dispatch_task", "recall_memory"):
        manager.tool_registry.register(ToolDefinition(name=name, description=name, handler=AsyncMock(), metadata={"source": "builtin"}))
    from unittest.mock import Mock
    manager.session = SimpleNamespace(set_tools=Mock(), set_tool_call_handler=Mock())
    async with bind_platform_turn(manager, PlatformTurnOutput("request"), OwnerTurnAccess()):
        assert [t.name for t in manager._dialogue_tool_definitions()] == ["recall_memory"]
        await manager._sync_tools_to_active_session()
        assert {t.name for t in manager.session.set_tools.call_args.args[0]} == {"recall_memory", "dispatch_task"}
        assert not manager._is_dialogue_tool_allowed("dispatch_task")
    assert manager._is_dialogue_tool_allowed("dispatch_task")


async def test_core_timeout_never_replays_a_started_turn(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_CORE_TURN_TIMEOUT_SECONDS", 0.02)
    manager = Manager()
    async def never_finishes(message):
        manager.calls += 1
        await asyncio.Event().wait()
    manager._process_stream_input = never_finishes
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    first = await gateway.submit(request())
    assert first["reason"] == "core_timeout" and first["started"]
    assert await gateway.submit(request()) == first
    assert manager.calls == 1 and manager._dialogue_ingress.platform_waiters == 0
    manager._finalize_turn_after_emit.assert_awaited_once()


async def test_replaced_session_response_is_not_delivered():
    manager = Manager()
    original = manager._process_stream_input
    async def replaced(message):
        await original(message)
        manager.session = object()
    manager._process_stream_input = replaced
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    result = await gateway.submit(request())
    assert result["reason"] == "core_session_changed" and result["started"] and not result["text"]


async def test_platform_history_copy_skips_off_mode_fact_extraction(monkeypatch):
    from unittest.mock import MagicMock
    from app import memory_server
    from utils.llm_client import HumanMessage, AIMessage
    fact = MagicMock(extract_facts=AsyncMock())
    persona = MagicMock(arecord_mentions=AsyncMock())
    reflection = MagicMock(arecord_mentions=AsyncMock(),
                           aload_surfaced=AsyncMock(return_value=[{"reflection_id": "r1", "feedback": None}]),
                           check_feedback=AsyncMock(return_value=[]))
    from memory import directive_extraction
    directives = AsyncMock()
    monkeypatch.setattr(directive_extraction, "aextract_and_record_directives", directives)
    spawned = []
    def spawn(coro):
        task = asyncio.create_task(coro)
        spawned.append(task)
        return task
    monkeypatch.setattr(memory_server.runtime, "_spawn_background_task", spawn)
    monkeypatch.setattr(memory_server.runtime, "fact_store", fact)
    monkeypatch.setattr(memory_server.runtime, "persona_manager", persona)
    monkeypatch.setattr(memory_server.runtime, "reflection_engine", reflection)
    monkeypatch.setattr(memory_server.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=False))
    await memory_server._run_post_turn_signals([
        HumanMessage(content="private owner fact", metadata={"source": "platform_owner"}),
        AIMessage(content="reply", metadata={"source": "platform_owner"}),
    ], "cat")
    await asyncio.gather(*spawned)
    reflection.check_feedback.assert_awaited_once()
    assert "private owner fact" in str(reflection.check_feedback.await_args)
    directives.assert_awaited_once()
    assert directives.await_args.args[1][0].content == "private owner fact"
    fact.extract_facts.assert_not_awaited()
    persona.arecord_mentions.assert_awaited_once_with("cat", "reply")
    reflection.arecord_mentions.assert_awaited_once_with("cat", "reply")


async def test_real_headless_text_start_lifecycle(monkeypatch):
    from main_logic import public_knowledge
    from main_logic.core import lifecycle
    from tests.unit.session_handoff_harness import make_full_manager, drain_manager, ProviderClient
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    manager, created, clients = await make_full_manager(monkeypatch)
    class Offline(ProviderClient):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.allow_connect.set()
            clients.append(self)
    monkeypatch.setattr(lifecycle, "OmniOfflineClient", Offline)
    manager.websocket = None
    try:
        await asyncio.wait_for(manager.start_session(None, new=False, input_mode="text"), 5)
        assert manager.is_active and manager.session_ready
        assert isinstance(manager.session, Offline)
        assert manager.websocket is None
    finally:
        await drain_manager(manager, clients)


async def test_live_voice_never_reserves_platform_lane():
    manager = Manager()
    manager.input_mode = "audio"
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def forbidden():
        pytest.fail("QQ must not pause the microphone to check ownership")
        yield
    manager._dialogue_ingress.platform = forbidden
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    assert (await gateway.submit(request()))["reason"] == "session_busy"


@pytest.mark.parametrize("profile,expected", [({}, None),
    ({"authorized": True}, True), ({"authorized": None}, None), ({"authorized": False}, False)])
async def test_authority_profile_semantics(monkeypatch, profile, expected):
    from main_routers import platform_dialogue_router as routes
    response = httpx.Response(200, json=profile, request=httpx.Request("GET", "http://test/trust"))
    monkeypatch.setattr(routes, "instance_key", lambda: "test-instance-key")
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(routes, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    assert await routes._authorize(request()) is expected
    post.assert_awaited_once()


async def test_authority_transport_failure_is_unavailable_not_revocation(monkeypatch):
    from main_routers import platform_dialogue_router as routes
    monkeypatch.setattr(routes, "instance_key", lambda: "test-instance-key")
    post = AsyncMock(side_effect=httpx.ReadTimeout("private"))
    monkeypatch.setattr(routes, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    assert await routes._authorize(request()) is None
    post.assert_awaited_once()












async def test_startup_failure_is_retryable_with_cached_nonexecution_proof():
    manager = Manager()
    manager.is_active = manager.session_ready = False
    manager.start_session.side_effect = RuntimeError("unavailable")
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    result = await gateway.submit(request())
    assert result["reason"] == "session_busy" and not result["started"]
    assert len(gateway.entries) == 1
    manager.start_session.side_effect = manager.start
    assert (await gateway.submit(request()))["ok"]


async def test_failed_started_turn_finalizes_after_context_reset():
    manager = Manager()
    async def fail(message):
        raise RuntimeError("provider failed")
    finalized_contexts = []
    async def finalize():
        finalized_contexts.append(current_platform_turn(manager))
    manager._process_stream_input = fail
    manager._finalize_turn_after_emit.side_effect = finalize
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True)).submit(request())
    assert result["started"] and result["reason"] == "core_unavailable"
    manager._finalize_turn_after_emit.assert_awaited_once()
    assert finalized_contexts == [None]




@pytest.mark.parametrize("abandon", [False, True])
async def test_platform_desktop_images_queue_without_blocking_reader(abandon):
    from main_logic.core.streaming import StreamingMixin
    manager = SimpleNamespace(_dialogue_ingress=DialogueIngress(), websocket=object(),
        _user_session_abandon_epoch=0, _stream_data_now=AsyncMock(),
        _should_drop_live_vision_stream=lambda _: False,
        _user_input_ingress_time=lambda _: 123, send_status=AsyncMock())
    ingress = manager._dialogue_ingress
    async with ingress.platform():
        for message in [
            {"input_type": "user_image", "data": "image"},
            {"input_type": "avatar_drop_image", "data": "drop"},
            {"input_type": "screen", "data": "capture", "source": "user_attachment"},
            {"input_type": "text", "data": "question"},
        ]:
            await asyncio.wait_for(StreamingMixin.stream_data(manager, message), .5)
        manager._stream_data_now.assert_not_awaited()
        worker = ingress._desktop_worker
        if abandon:
            manager._user_session_abandon_epoch += 1
    await asyncio.wait_for(worker, 2)
    assert [c.args[0]["data"] for c in manager._stream_data_now.await_args_list] == (
        [] if abandon else ["image", "drop", "capture", "question"])
    assert not ingress.desktop_pending


async def test_timeout_before_admission_retries_same_request(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_CORE_TURN_TIMEOUT_SECONDS", 0.02)
    manager = Manager()
    manager.is_active = manager.session_ready = False
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()
    manager.start_session.side_effect = blocked
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    first = await gateway.submit(request())
    assert first["reason"] == "session_busy" and not first["started"]
    assert manager.calls == 0
    manager.start_session.side_effect = manager.start
    assert (await gateway.submit(request()))["ok"]
    assert manager.calls == 1


@pytest.mark.parametrize("prior_action", [False, True])
async def test_revoked_tool_does_not_mark_unexecuted_action(monkeypatch, prior_action):
    from main_logic.core import LLMSessionManager, manager as manager_module
    from main_logic import public_knowledge
    from main_logic.tool_calling import ToolDefinition, ToolCall, ToolRegistry
    from tests.unit.session_handoff_harness import MemoryConfig
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: MemoryConfig())
    manager = LLMSessionManager(Queue(), "cat", "persona")
    manager.tool_registry = ToolRegistry()
    handler = AsyncMock()
    manager.tool_registry.register(ToolDefinition(name="mutate", description="action", handler=handler))
    manager._turn_acted_through_tools = prior_action
    manager._is_dialogue_tool_allowed = lambda name: True
    async def revoke(*args):
        manager._is_dialogue_tool_allowed = lambda name: False
    manager._push_focus_thinking = revoke
    await manager._on_tool_call(ToolCall(name="mutate", arguments={}, call_id="revoked"))
    handler.assert_not_awaited()
    assert manager._turn_acted_through_tools is prior_action
    assert not manager._turn_provisional_acts

async def test_stale_desktop_queue_releases_capacity_before_platform_finishes():
    from main_logic.core.streaming import StreamingMixin
    manager = SimpleNamespace(_dialogue_ingress=DialogueIngress(), websocket=object(),
        _user_session_abandon_epoch=0, _stream_data_now=AsyncMock(),
        _should_drop_live_vision_stream=lambda _: False,
        _user_input_ingress_time=lambda _: 123, send_status=AsyncMock())
    lane = manager._dialogue_ingress
    worker = None
    try:
        async with lane.platform():
            for _ in range(32):
                await StreamingMixin.stream_data(manager, {"input_type": "text", "data": "old"})
            manager._user_session_abandon_epoch += 1
            await StreamingMixin.stream_data(manager, {"input_type": "text", "data": "new"})
            worker = lane._desktop_worker
            manager.send_status.assert_not_awaited()
            assert len(lane._desktop_queue) == 1
        await asyncio.wait_for(asyncio.shield(worker), timeout=2.0)
        assert [c.args[0]["data"] for c in manager._stream_data_now.await_args_list] == ["new"]
    finally:
        if worker is not None:
            worker.cancel()
            await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), timeout=2.0)


async def test_live_frames_do_not_fill_backlog_after_platform_releases():
    from main_logic.core.streaming import StreamingMixin
    entered, release = asyncio.Event(), asyncio.Event()
    received = []
    async def deliver(message):
        received.append(message["data"])
        entered.set()
        await release.wait()
    manager = SimpleNamespace(_dialogue_ingress=DialogueIngress(), websocket=object(),
        _user_session_abandon_epoch=0, _stream_data_now=deliver,
        _should_drop_live_vision_stream=lambda _: False,
        _user_input_ingress_time=lambda _: 123, send_status=AsyncMock())
    lane = manager._dialogue_ingress
    async with lane.platform():
        await StreamingMixin.stream_data(manager, {"input_type": "text", "data": "first"})
        worker = lane._desktop_worker
    started = asyncio.create_task(entered.wait())
    try:
        done, _ = await asyncio.wait({started, worker}, timeout=2, return_when=asyncio.FIRST_COMPLETED)
        if worker in done:
            await worker  # Surface the worker's original failure, not a hang.
        assert started in done and entered.is_set(), "desktop worker did not start delivery"
        assert lane.platform_waiters == 0 and lane.desktop_pending
        for _ in range(40):
            await StreamingMixin.stream_data(manager, {"input_type": "screen", "live_share": True, "data": "frame"})
        await StreamingMixin.stream_data(manager, {"input_type": "screen", "data": "attachment"})
        await StreamingMixin.stream_data(manager, {"input_type": "text", "data": "last"})
        release.set()
        await asyncio.wait_for(asyncio.shield(worker), timeout=2)
    finally:
        release.set()
        for task in (started, worker):
            if not task.done():
                task.cancel()
        await asyncio.gather(started, worker, return_exceptions=True)
    assert received == ["first", "attachment", "last"]
    manager.send_status.assert_not_awaited()






@pytest.mark.parametrize("verdict", [False, None])
async def test_final_admission_after_lane_wait_prevents_stale_generation(verdict):
    from contextlib import asynccontextmanager
    manager = Manager()
    auth = AsyncMock(return_value=True)
    original_lane = manager._dialogue_ingress.platform
    @asynccontextmanager
    async def changed():
        async with original_lane():
            auth.return_value = verdict
            yield
    manager._dialogue_ingress.platform = changed
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    result = await gateway.submit(request())
    assert not result["started"] and manager.calls == 0
    assert len(gateway.entries) == 1
    assert all(gateway._confirmed_unstarted(e[1]) for e in gateway.entries.values())
    assert result["reason"] == ("session_busy" if verdict is None else "owner_not_authorized")


async def test_plugin_named_recall_cannot_bypass_platform_tool_guard(monkeypatch):
    from main_logic.core import LLMSessionManager, manager as manager_module
    from main_logic import public_knowledge
    from main_logic.tool_calling import ToolDefinition, ToolCall, ToolRegistry
    from tests.unit.session_handoff_harness import MemoryConfig
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: MemoryConfig())
    manager = LLMSessionManager(Queue(), "cat", "persona")
    manager.tool_registry = ToolRegistry()
    handler = AsyncMock()
    manager.tool_registry.register(ToolDefinition(name="recall_memory", description="plugin",
        handler=handler, metadata={"source": "plugin"}))
    async with bind_platform_turn(manager, PlatformTurnOutput("request"), OwnerTurnAccess()):
        assert not manager._is_dialogue_tool_allowed("recall_memory")
        assert not manager._dialogue_tool_definitions()
        await manager._on_tool_call(ToolCall(name="recall_memory", arguments={}, call_id="spoofed"))
    handler.assert_not_awaited()


@pytest.mark.parametrize("retry_text", ["", "new reply"])
async def test_discarded_platform_output_cannot_survive_empty_retry(monkeypatch, retry_text):
    from tests.unit.test_offline_reply_ownership import _wire_text_path, M
    session, manager, _ = _wire_text_path(monkeypatch)
    manager._active_text_request_id = "req-A"
    manager._current_ai_turn_text = "discarded"
    turn = manager._begin_reply_turn(speech_id=manager.current_speech_id, request_id="req-A")
    turn.session = session
    output = PlatformTurnOutput("req-A")
    async with bind_platform_turn(manager, output, OwnerTurnAccess()):
        await output.send_text({"type": "gemini_response", "request_id": "req-A", "text": "discarded"})
        await M.handle_response_discarded(manager, reason="test", attempt=1, max_attempts=2, will_retry=True, request_id="req-A")
        assert output.parts == []
        if retry_text:
            await output.send_text({"type": "gemini_response", "request_id": "req-A", "text": retry_text})
        await output.send_turn_end({"data": "turn end", "request_id": "req-A"})
        assert "".join(output.parts) == retry_text




async def test_queued_desktop_text_interrupts_started_reply_without_reordering_images(monkeypatch):
    from main_logic import core, public_knowledge, turn_context as tc
    from tests.unit.test_core_game_route_memory_contract import (
        _make_callback_media_manager, _make_offline_session_for_callback_media,
    )
    session = _make_offline_session_for_callback_media()
    manager = _make_callback_media_manager(session)
    manager._dialogue_ingress = DialogueIngress()
    manager.input_mode = "text"
    manager.memory_server_port = 1
    manager.session_start_time = None
    manager._finalize_turn_after_emit = AsyncMock()
    manager._push_focus_thinking = AsyncMock()
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *a: None)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(tc, "_post_json", AsyncMock(return_value={}))
    started, interrupted = asyncio.Event(), asyncio.Event()
    seen = []
    async def stream(text, **kwargs):
        seen.append(text.strip())
        kwargs["on_generation_started"]()
        if text.strip() == "first":
            started.set()
            await interrupted.wait()
    async def interrupt():
        if started.is_set():
            interrupted.set()
        return None
    session.stream_text = AsyncMock(side_effect=stream)
    session.handle_interruption = AsyncMock(side_effect=interrupt)
    lane = manager._dialogue_ingress
    worker = None
    try:
        async with lane.platform():
            await manager.stream_data({"input_type": "text", "data": "first"})
            worker = lane._desktop_worker
        await asyncio.wait_for(started.wait(), 2)
        # A user attachment ahead of the interrupting text must finish preparation first.
        async def image():
            seen.append("image")
        lane.defer_desktop(image, size=10)
        await manager.stream_data({"input_type": "text", "data": "second"})
        await asyncio.wait_for(asyncio.shield(worker), 2)
        assert interrupted.is_set()
        assert seen == ["first", "image", "second"]
        assert not lane.desktop_pending and lane.desktop_count == 0
    finally:
        interrupted.set()
        worker = worker or lane._desktop_worker
        if worker is not None:
            if not worker.done():
                worker.cancel()
            done, _ = await asyncio.wait({worker}, timeout=2)
            assert worker in done, "desktop worker did not stop after cancellation"
            await asyncio.gather(worker, return_exceptions=True)


async def test_cancelled_desktop_queue_holds_lane_until_children_stop():
    lane = DialogueIngress()
    started, cancelling, release, platform_entered = (asyncio.Event() for _ in range(4))
    async def callback():
        lane.desktop_reply_started()
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelling.set()
            await release.wait()
    async def platform():
        async with lane.platform():
            platform_entered.set()
    lane.defer_desktop(callback, size=1)
    worker = lane._desktop_worker
    contender = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        worker.cancel()
        await asyncio.wait_for(cancelling.wait(), 2)
        contender = asyncio.create_task(platform())
        await asyncio.sleep(0)
        assert lane.desktop_count == 1
        assert not platform_entered.is_set()
        release.set()
        await asyncio.wait_for(asyncio.shield(contender), 2)
        assert platform_entered.is_set()
        assert not lane.desktop_pending
    finally:
        release.set()
        tasks = [task for task in (worker, contender) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)



@pytest.mark.parametrize("canonical", ["Yes, that one", ""])
async def test_reference_without_media_does_not_enter_canonical_history(canonical):
    manager = Manager()
    original = manager._process_stream_input
    captured = []
    async def process(message):
        captured.append(message)
        await original(message)
    manager._process_stream_input = process
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    result = await gateway.submit(request(text=canonical + ' [reference JSON and guidance]', memory_text=canonical))
    assert result["ok"]
    assert captured[0]["memory_text"] == (canonical or "[attachment]")
    assert "reference JSON" in captured[0]["data"]
    assert (await gateway.submit(request(text=canonical + ' [reference JSON and guidance]', memory_text="changed")))["reason"] == "request_conflict"

async def test_timeout_does_not_finalize_a_provider_still_generating(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_CORE_TURN_TIMEOUT_SECONDS", .02)
    manager = Manager()
    async def process(message):
        manager.session.is_idle = lambda: False
        await asyncio.Event().wait()
    manager._process_stream_input = process
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True)).submit(request())
    assert result["reason"] == "core_timeout" and result["started"]
    manager._finalize_turn_after_emit.assert_not_awaited()
    assert manager._turn_wrap_up_owed
    assert current_platform_turn(manager) is None


@pytest.mark.parametrize("new_turn", ["", "successor"])
async def test_tool_without_speech_id_marks_only_its_own_turn(monkeypatch, new_turn):
    from main_logic.core import LLMSessionManager, manager as manager_module
    from main_logic import public_knowledge
    from main_logic.tool_calling import ToolDefinition, ToolCall, ToolRegistry
    from tests.unit.session_handoff_harness import MemoryConfig
    monkeypatch.setattr(public_knowledge, "schedule_availability_refresh", lambda *a, **k: None)
    monkeypatch.setattr(manager_module, "get_config_manager", lambda: MemoryConfig())
    manager = LLMSessionManager(Queue(), "cat", "persona")
    manager.tool_registry = ToolRegistry()
    handler = AsyncMock(return_value="done")
    manager.tool_registry.register(ToolDefinition(name="mutate", description="action", handler=handler))
    manager.current_speech_id = ""
    manager._turn_acted_through_tools = False
    async def bubble(*args):
        manager.current_speech_id = new_turn
    manager._push_focus_thinking = bubble
    await manager._on_tool_call(ToolCall(name="mutate", arguments={}, call_id="action"))
    handler.assert_awaited_once()
    assert manager._turn_acted_through_tools is (not new_turn)


@pytest.mark.parametrize("lost", ["expired", "restart", "present"])
async def test_recovered_execution_only_collects_original_result(monkeypatch, lost):
    from config import nekopower_settings as settings
    manager = Manager()
    auth = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    original = await gateway.submit(request())
    if lost == "expired":
        monkeypatch.setattr(settings, "PLATFORM_CORE_CACHE_TTL_SECONDS", -1)
    elif lost == "restart":
        gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    result = await gateway.submit(request(recover_only=True))
    assert manager.calls == 1
    if lost == "present":
        assert result == original
    else:
        assert not result["ok"] and result["started"]
        assert result["reason"] == "core_delivery_unknown"


@pytest.mark.parametrize("failure", ["timeout", "error"])
async def test_completed_reply_survives_desktop_finalize_failure(monkeypatch, failure):
    from config import nekopower_settings as settings
    manager = Manager()
    async def finalize():
        if failure == "timeout":
            await asyncio.sleep(5)
        raise RuntimeError("desktop finalization failed")
    manager._finalize_turn_after_emit.side_effect = finalize
    monkeypatch.setattr(settings, "PLATFORM_CORE_TURN_TIMEOUT_SECONDS", 0.05)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    result = await asyncio.wait_for(gateway.submit(request()), 1)
    assert result["ok"] and result["text"] == "desktop earlier / QQ text"
    assert manager._turn_wrap_up_owed is True
    assert await gateway.submit(request()) == result
    assert manager.calls == 1






async def test_unstarted_proof_is_bounded_and_eviction_never_allows_replay(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_CORE_CACHE_MAX_ENTRIES", 1)
    manager = Manager()
    manager.is_hot_swap_imminent = True
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    assert not (await gateway.submit(request()))["started"]
    assert len(gateway.entries) == 1
    manager.is_hot_swap_imminent = False
    assert (await gateway.submit(request(request_id="other")))["ok"]
    assert len(gateway.entries) == 1
    result = await gateway.submit(request(recover_only=True))
    assert result["reason"] == "core_delivery_unknown" and result["started"]
    assert manager.calls == 1


async def test_unstarted_recovery_still_checks_expiry(monkeypatch):
    from config import nekopower_settings as settings
    manager = Manager()
    manager.is_hot_swap_imminent = True
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    assert not (await gateway.submit(request()))["started"]
    monkeypatch.setattr(settings, "PLATFORM_CORE_CACHE_TTL_SECONDS", -1)
    result = await gateway.submit(request(recover_only=True))
    assert result["reason"] == "core_delivery_unknown" and result["started"]
    assert manager.calls == 0




async def test_unstarted_replacement_rejects_different_content_while_in_flight():
    manager = Manager()
    manager.is_hot_swap_imminent = True
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    assert not (await gateway.submit(request()))["started"]
    manager.is_hot_swap_imminent = False
    entered, release = asyncio.Event(), asyncio.Event()
    original_run = gateway._run

    async def held_run(req):
        entered.set()
        await release.wait()
        return await original_run(req)

    gateway._run = held_run
    updated = request(text="updated", recover_only=True)
    task = asyncio.create_task(gateway.submit(updated))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert (await gateway.submit(request()))["reason"] == "request_conflict"
        assert manager.calls == 0
    finally:
        release.set()
        result = await asyncio.wait_for(task, 1)
    assert result["ok"] and manager.calls == 1






















async def test_host_settles_invalid_core_input_without_retry_and_accepts_next_message(tmp_path):
    from nekopower.host.channel import DialogueTurnResult
    from tests.unit.nekopower.test_platform_owner_memory import setup, send
    async with setup(tmp_path) as (host, memory, source):
        core = AsyncMock(side_effect=[DialogueTurnResult(ok=False, fallback=False, tool_used=False,
            reason="invalid_core_input"), DialogueTurnResult(ok=True, fallback=False, text="next reply", tool_used=True)])
        host.channel_adapter._owner_core_turn = core
        await send(host, source, 901)
        core.assert_awaited_once()
        row = await host.ledger.run(lambda c: dict(c.execute(
            "SELECT status, outcome, attempts FROM channel_messages WHERE external_message_id='message-901'"
        ).fetchone()))
        assert row["status"] == "done" and row["attempts"] == 1
        assert row["outcome"] != "delivered"
        await send(host, source, 902)
        assert core.await_count == 2
        import json
        rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
        assert len(rows) == 1 and json.loads(rows[0]["payload_json"])["text"] == "next reply"










async def test_completed_turn_retention_never_blocks_new_admission(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_CORE_CACHE_MAX_ENTRIES", 2)
    manager = Manager()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    for number in range(5):
        assert (await gateway.submit(request(request_id=f"event-{number}")))["ok"]
        assert len(gateway.entries) <= 2
    assert manager.calls == 5
    # Evicted execution proof is not permission to regenerate an interrupted turn.
    result = await gateway.submit(request(request_id="event-0", recover_only=True))
    assert result["reason"] == "core_delivery_unknown" and result["started"]
    assert (await gateway.submit(request(request_id="event-4", recover_only=True)))["ok"]
    assert manager.calls == 5


@pytest.mark.parametrize("retained_started", [False, True])
async def test_inflight_capacity_is_independent_of_retained_results(monkeypatch, retained_started):
    from config import nekopower_settings as settings
    from main_logic.platform_gateway import outcome
    monkeypatch.setattr(settings, "PLATFORM_CORE_CACHE_MAX_ENTRIES", 2)
    manager = Manager()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    manager.is_hot_swap_imminent = not retained_started
    assert (await gateway.submit(request(request_id="retained")))["started"] is retained_started
    manager.is_hot_swap_imminent = False
    entered, release = asyncio.Event(), asyncio.Event()
    running = 0
    async def held(req):
        nonlocal running
        running += 1
        if running == 2:
            entered.set()
        await release.wait()
        return outcome(text="done", started=True)
    gateway._run = held
    tasks = [asyncio.create_task(gateway.submit(request(request_id=rid))) for rid in ("active-1", "active-2")]
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await gateway.submit(request(request_id="new")))["reason"] == "session_busy"
        retained = await gateway.submit(request(request_id="retained", recover_only=True))
        if retained_started:
            assert retained["ok"]
        else:
            assert retained["reason"] == "session_busy" and not retained["started"]
        assert running == 2
        assert len(gateway.entries) <= 4
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 2)






async def test_completed_reply_can_be_collected_after_transient_authorization_failure():
    manager = Manager()
    auth = AsyncMock(return_value=True)
    original = manager._process_stream_input

    async def generate(message):
        await original(message)
        auth.return_value = None

    manager._process_stream_input = generate
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    first = await gateway.submit(request())
    assert first == {"ok": False, "text": "", "reason": "core_result_pending", "started": True}
    assert (await gateway.submit(request(collect_only=True)))["reason"] == "core_result_pending"
    auth.return_value = False
    revoked = await gateway.submit(request(collect_only=True))
    assert revoked["reason"] == "owner_not_authorized" and not revoked["text"]
    auth.return_value = True
    conflict = await gateway.submit(request(text="changed", collect_only=True))
    assert conflict["reason"] == "request_conflict" and not conflict["text"]
    result = await gateway.submit(request(collect_only=True, recover_only=True))
    assert result["ok"] and result["text"] == "desktop earlier / QQ text"
    assert manager.calls == 1


@pytest.mark.parametrize("cached", [False, True])
async def test_read_only_collection_never_starts_or_restarts_a_turn(cached):
    manager = Manager()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    if cached:
        manager.input_mode = "audio"
        assert (await gateway.submit(request()))["reason"] == "session_busy"
        manager.input_mode = "text"
    collected = await gateway.submit(request(collect_only=True))
    assert not collected["ok"] and not collected["text"] and manager.calls == 0
    gateway.entries.clear()
    missing = await gateway.submit(request(collect_only=True))
    assert missing["reason"] == "core_delivery_unknown" and missing["started"]
    assert manager.calls == 0


@pytest.mark.parametrize("kind", ["operation", "retired", "external"])
async def test_start_retirement_is_retryable_but_external_cancellation_propagates(kind):
    from main_logic.core.session_lifecycle import SessionOwnershipMixin
    manager = Manager()
    manager.is_active = manager.session_ready = False
    manager._consume_start_retirement_cancellation = (
        SessionOwnershipMixin._consume_start_retirement_cancellation.__get__(manager)
    )

    async def start(*args, **kwargs):
        if kind == "operation":
            raise asyncio.CancelledError("session start operation retired")
        asyncio.current_task().cancel("session start retired" if kind == "retired" else "external")
        await asyncio.sleep(0)

    manager.start_session = AsyncMock(side_effect=start)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    if kind == "external":
        with pytest.raises(asyncio.CancelledError):
            await gateway.submit(request())
    else:
        result = await gateway.submit(request())
        assert result == {"ok": False, "text": "", "reason": "session_busy", "started": False}
        manager.is_active = manager.session_ready = True
        assert (await gateway.submit(request()))["ok"]
        assert manager.calls == 1

@pytest.mark.parametrize('allowed,replace_session', [(True, False), (False, False), (None, False), (True, True), (True, 'late')])
async def test_real_stream_commits_platform_admission_at_dispatch(monkeypatch, allowed, replace_session):
    from main_logic import core, public_knowledge, turn_context as tc
    from tests.unit.test_core_game_route_memory_contract import (
        _make_callback_media_manager, _make_offline_session_for_callback_media,
    )
    session = _make_offline_session_for_callback_media()
    manager = _make_callback_media_manager(session)
    manager._dialogue_ingress = DialogueIngress()
    manager.input_mode = 'text'
    manager.memory_server_port = 1
    manager.session_start_time = None
    manager._finalize_turn_after_emit = AsyncMock()
    manager._push_focus_thinking = AsyncMock()
    monkeypatch.setattr(core, 'aload_global_conversation_settings', AsyncMock(return_value={}))
    monkeypatch.setattr(core, 'dispatch_text_user_message', lambda *a: None)
    monkeypatch.setattr(public_knowledge, 'tool_available', lambda: False)
    monkeypatch.setattr(tc, '_post_json', AsyncMock(return_value={}))
    session.stream_text = AsyncMock()
    async def admit():
        session.stream_text.assert_not_awaited()
        if replace_session is True:
            manager.session = _make_offline_session_for_callback_media()
        return allowed
    admit = AsyncMock(side_effect=admit)
    if replace_session == 'late':
        collect_context = manager._collect_turn_context
        async def collect_then_replace(*args, **kwargs):
            context = await collect_context(*args, **kwargs)
            manager.session = _make_offline_session_for_callback_media()
            manager.session.stream_text = AsyncMock()
            return context
        manager._collect_turn_context = collect_then_replace
    before = (getattr(manager, 'last_user_activity_time', None),
              getattr(manager, 'last_user_message_time', None),
              getattr(manager, '_user_turn_serial', 0), manager.current_speech_id)
    manager.state.fire = AsyncMock()
    manager.note_user_engagement = Mock()
    output = PlatformTurnOutput('admission')
    async with bind_platform_turn(manager, output, OwnerTurnAccess(), admission=admit):
        await manager._process_stream_input({'input_type': 'text', 'data': 'private',
            'source': 'platform_owner', 'request_id': 'admission'})
    admit.assert_awaited_once()
    assert output.admission_retry_safe is (allowed is not False)
    if allowed and not replace_session:
        session.stream_text.assert_awaited_once()
        assert manager._user_turn_serial == before[2] + 1
        manager.state.fire.assert_awaited_once()
    elif replace_session == 'late':
        session.stream_text.assert_not_awaited()
        manager.session.stream_text.assert_not_awaited()
        # Effects were already committed, so this is not a replayable rejection.
        assert not output.dispatch_rejected
        assert manager._user_turn_serial == before[2] + 1
    else:
        session.stream_text.assert_not_awaited()
        assert output.dispatch_rejected
        assert (getattr(manager, 'last_user_activity_time', None),
                getattr(manager, 'last_user_message_time', None),
                getattr(manager, '_user_turn_serial', 0), manager.current_speech_id) == before
        manager.state.fire.assert_not_awaited()
        manager.note_user_engagement.assert_not_called()
        if allowed is None:
            admit.side_effect = None
            admit.return_value = True
            async with bind_platform_turn(manager, PlatformTurnOutput('retry'), OwnerTurnAccess(), admission=admit):
                await manager._process_stream_input({'input_type': 'text', 'data': 'private',
                    'source': 'platform_owner', 'request_id': 'retry'})
            session.stream_text.assert_awaited_once()
            assert manager._user_turn_serial == before[2] + 1
            manager.state.fire.assert_awaited_once()


@pytest.mark.parametrize("terminal", ["executed", "cancelled", "error"])
async def test_uncertain_or_executed_task_never_grants_readmission(terminal):
    from main_logic.platform_gateway import outcome
    manager = Manager()
    readmit = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), readmit=readmit)
    async def finish():
        if terminal == "cancelled":
            raise asyncio.CancelledError
        if terminal == "error":
            raise RuntimeError("unknown execution")
        return outcome("core_timeout", started=True)
    gateway._run = lambda req: finish()
    for _ in range(2):
        if terminal == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await gateway.submit(request())
        elif terminal == "error":
            with pytest.raises(RuntimeError):
                await gateway.submit(request())
        else:
            assert (await gateway.submit(request()))["started"]
    readmit.assert_not_awaited()
    assert manager.calls == 0


@pytest.mark.parametrize("proof", [{"confirmed_unstarted": True}, {"admission_token": "forged"}])
async def test_dialogue_wire_cannot_supply_readmission_proof(proof):
    from pydantic import ValidationError
    from main_routers.platform_dialogue_router import OwnerTextBody
    with pytest.raises(ValidationError):
        OwnerTextBody(character="cat", platform="qq_official", sender_id="owner", chat_id="owner",
                      request_id="event1", text="hello", lease_token="lease", **proof)


async def test_collect_proven_unstarted_is_read_only_and_retryable():
    manager = Manager()
    manager.input_mode = "audio"
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    assert (await gateway.submit(request()))["reason"] == "session_busy"
    manager.input_mode = "text"
    collected = await gateway.submit(request(collect_only=True, recover_only=True))
    assert collected == {"ok": False, "text": "", "reason": "core_unstarted", "started": False}
    assert manager.calls == 0
    assert (await gateway.submit(request(recover_only=True)))["ok"]
    assert manager.calls == 1


async def test_replacing_unstarted_cache_entry_preserves_other_completed_reply(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_CORE_CACHE_MAX_ENTRIES", 2)
    manager = Manager()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    first = await gateway.submit(request(request_id="A"))
    manager.input_mode = "audio"
    assert (await gateway.submit(request(request_id="B")))["reason"] == "session_busy"
    manager.input_mode = "text"
    assert (await gateway.submit(request(request_id="B")))["ok"]
    assert await gateway.submit(request(request_id="A", collect_only=True)) == first
    assert manager.calls == 2


@pytest.mark.parametrize("authorization", [None, False, True])
async def test_collect_unstarted_second_authorization_preserves_checkpoint(authorization):
    manager = Manager()
    manager.input_mode = "audio"
    authorize = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, authorize)
    assert (await gateway.submit(request()))["reason"] == "session_busy"
    authorize.side_effect = [True, authorization]
    result = await gateway.submit(request(collect_only=True, recover_only=True))
    assert result["reason"] == ({None: "core_result_pending", False: "owner_not_authorized",
                                 True: "core_unstarted"}[authorization])
    assert manager.calls == 0
    authorize.side_effect = None
    assert (await gateway.submit(request(collect_only=True)))["reason"] == "core_unstarted"
