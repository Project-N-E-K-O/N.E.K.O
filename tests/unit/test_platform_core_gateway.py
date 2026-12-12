"""Live conversation routing; fake providers/network, real Core output/access."""
import asyncio
from dataclasses import replace
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    body = request().__dict__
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


@pytest.mark.parametrize("retirement", [None, "session", "epoch"])
@pytest.mark.parametrize("with_media", [False, True])
@pytest.mark.parametrize("playback", ["idle", "active", "stale"])
async def test_actual_core_text_ingress_reuses_session_and_callbacks(monkeypatch, with_media, playback, retirement):
    from time import monotonic
    from main_logic import core, public_knowledge, turn_context as tc
    from tests.unit.test_core_game_route_memory_contract import (
        _make_callback_media_manager, _make_offline_session_for_callback_media,
    )
    session = _make_offline_session_for_callback_media()
    manager = _make_callback_media_manager(session)
    manager._voice_playback_active = playback != "idle"
    manager._voice_playback_started_ts = monotonic()
    if playback == "stale":
        manager._voice_playback_started_ts -= manager._VOICE_PLAYBACK_STALE_S + 1
    manager._clear_tts_pipeline = AsyncMock(wraps=manager._clear_tts_pipeline)
    manager.send_user_activity = AsyncMock(wraps=manager.send_user_activity)
    manager._dialogue_ingress = DialogueIngress()
    manager.input_mode = "text"
    manager.memory_server_port = 1
    manager.session_start_time = None
    manager._finalize_turn_after_emit = AsyncMock()
    manager._push_focus_thinking = AsyncMock()
    manager._flush_ai_turn_text_to_tracker = lambda **kw: None
    # Restore the real publisher, which the older harness stubs for media tests.
    del manager.send_lanlan_response
    manager.sync_message_queue = Queue()
    session.is_idle = lambda: True
    session.history = ["desktop earlier"]
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *a: None)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(tc, "_post_json", AsyncMock(return_value={}))
    seen = []
    canonical = "QQ text " * 100
    from unittest.mock import Mock
    manager._start_turn_context = Mock(wraps=manager._start_turn_context)

    async def stream_text(text, **kwargs):
        seen.append((list(session.history), current_platform_turn(manager)))
        session.history.append(kwargs.get("history_replacement_text", text))
        if kwargs.get("on_turn_committed"):
            kwargs["on_turn_committed"]()
        transcript = kwargs.get("input_transcript_callback")
        if transcript:
            await transcript(text)
        reply = "reply to " + text
        await manager.handle_text_data(reply, True)
        session.history.append(reply)
        await kwargs["response_done_callback"]()

    session.stream_text = AsyncMock(side_effect=stream_text)
    from tests.unit.test_core_game_route_memory_contract import _media_callback
    callback = _media_callback("desktop agent finished", ["desktop-image"])
    manager.pending_agent_callbacks = [callback]
    manager._claim_agent_callbacks_for_llm = Mock(wraps=manager._claim_agent_callbacks_for_llm)
    resolve = AsyncMock(return_value={"media_texts": [""], "transcripts": [[]], "guidance": "", "images": [{"data": "actual-pixels"}]})
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), resolve_media=resolve)
    contents = [{"text": canonical, "attachments": [{"type": "image", "url": "https://cdn.example/i"}]}] if with_media else []
    manager._process_stream_input = AsyncMock(wraps=manager._process_stream_input)
    if playback == "active":
        assert session.is_idle()
        blocked = await gateway.submit(request(text=canonical, contents=contents))
        assert blocked == {"ok": False, "text": "", "reason": "session_busy", "started": False}
        manager._process_stream_input.assert_not_awaited()
        manager._clear_tts_pipeline.assert_not_awaited()
        manager.send_user_activity.assert_not_awaited()
        resolve.assert_not_awaited()
        assert session.history == ["desktop earlier"]
        manager._voice_playback_active = False
    if retirement:
        original_collect = manager._collect_turn_context
        original_epoch = getattr(manager, "_user_session_abandon_epoch", 0)
        successor = _make_offline_session_for_callback_media()
        successor.stream_text = AsyncMock()

        async def collect_then_retire(*args, **kwargs):
            context = await original_collect(*args, **kwargs)
            if retirement == "session":
                manager.session = successor
            else:
                manager._user_session_abandon_epoch = original_epoch + 1
            return context

        manager._collect_turn_context = collect_then_retire
        rejected = await gateway.submit(request(text=canonical, contents=contents))
        assert rejected == {"ok": False, "text": "", "reason": "session_busy", "started": False}
        session.stream_text.assert_not_awaited()
        successor.stream_text.assert_not_awaited()
        manager._finalize_turn_after_emit.assert_not_awaited()
        assert session.history == ["desktop earlier"]
        manager.session = session
        manager._user_session_abandon_epoch = original_epoch
        manager._collect_turn_context = original_collect
        manager._clear_tts_pipeline.reset_mock()
        manager.send_user_activity.reset_mock()
    result = await gateway.submit(request(text=canonical, contents=contents))
    assert not manager._voice_playback_active
    manager._clear_tts_pipeline.assert_awaited_once()
    manager.send_user_activity.assert_awaited_once()
    assert result["ok"] and result["started"]
    assert session.stream_text.call_args.kwargs["history_replacement_text"].strip() == canonical.strip()
    assert manager.pending_agent_callbacks == [callback]
    manager._claim_agent_callbacks_for_llm.assert_not_called()
    assert not session.stream_text.call_args.kwargs.get("system_prefix_images")
    assert manager._start_turn_context.call_args.args[0].strip() == canonical.strip()
    assert result["text"].replace("\n", "").strip() == ("reply to " + canonical.strip())
    if with_media:
        assert session.stream_text.call_args.kwargs["turn_images"] == ["actual-pixels"]
    else:
        assert "turn_images" not in session.stream_text.call_args.kwargs
    assert not session._pending_images
    assert manager.session is session
    assert seen[0][0] == ["desktop earlier"] and seen[0][1] is not None
    # Reusing the actual platform request id/source on desktop is not trust.
    # Only the request-local bound platform context may bypass the 500-char scrub.
    forged_id = manager._process_stream_input.call_args.args[0]["request_id"]
    assert forged_id.startswith("platform:")
    assert session.stream_text.call_args.kwargs["consume_pending_images"] is False
    dirty_memory = "desktop\x00 " + "after " * 150
    await manager.stream_data({"input_type": "text", "data": "desktop after", "request_id": forged_id,
                               "source": "platform_owner", "memory_text": dirty_memory})
    assert session.stream_text.await_count == 2
    cleaned = manager._clean_frontend_memory_text(dirty_memory)
    assert len(cleaned) == 500 and "\x00" not in cleaned
    assert session.stream_text.call_args.kwargs["history_replacement_text"] == cleaned
    manager._claim_agent_callbacks_for_llm.assert_called_once()
    assert manager.pending_agent_callbacks == []
    assert session.stream_text.call_args.kwargs["system_prefix_images"] == ["desktop-image"]
    assert [text.replace("\n", "").strip() for text in seen[1][0]] == ["desktop earlier", canonical.strip(), "reply to " + canonical.strip()]
    assert "turn_images" not in session.stream_text.call_args.kwargs
    assert not session._pending_images
    assert seen[1][1] is None
    messages = list(manager.sync_message_queue.queue)
    assert any(m.get("data", {}).get("metadata", {}).get("source") == "platform_owner"
               for m in messages if isinstance(m.get("data"), dict))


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


async def test_media_identity_and_revocation_are_rechecked():
    manager = Manager()
    auth = AsyncMock(return_value=True)
    async def resolve(*args):
        auth.return_value = False
        return {"media_texts": ["secret"], "transcripts": [[]], "guidance": "", "images": [{"data": "pixels"}]}
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth, resolve_media=resolve)
    result = await gateway.submit(request(contents=[{"attachments": [{"type": "image"}]}]))
    assert result["reason"] == "owner_not_authorized" and not result["started"]
    assert manager.calls == 0 and manager.history == ["desktop earlier"]


async def test_media_fingerprint_prevents_changed_attachment_replay():
    manager = Manager()
    resolve = AsyncMock(return_value={"media_texts": ["voice"], "transcripts": [["voice"]], "guidance": "", "images": []})
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), resolve_media=resolve)
    contents = [{"attachments": [{"type": "audio", "url": "https://cdn.example/a"}]}]
    assert (await gateway.submit(request(contents=contents)))["ok"]
    assert (await gateway.submit(request(contents=contents)))["ok"]
    assert resolve.await_count == manager.calls == 1
    changed = [{"attachments": [{"type": "audio", "url": "https://cdn.example/b"}]}]
    assert (await gateway.submit(request(contents=changed)))["reason"] == "request_conflict"


async def test_media_route_requires_service_proof_and_has_no_dialogue(monkeypatch):
    from config import nekopower_settings as settings
    from main_routers import platform_dialogue_router as routes
    from utils.instance_access import internal_service_proof, INTERNAL_SERVICE_HEADER
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_media_resolver = SimpleNamespace(resolve=AsyncMock(return_value={"media_texts": [], "transcripts": [], "guidance": "", "images": []}))
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48911") as client:
        body = {"character": "cat", "contents": [{"text": "x"}]}
        assert (await client.post("/internal/platform/media", json=body)).status_code == 403
        proof = internal_service_proof("test-key", "POST", "/internal/platform/media", port=48911)
        response = await client.post("/internal/platform/media", json=body, headers={INTERNAL_SERVICE_HEADER: proof})
        assert response.status_code == 200
    app.state.platform_media_resolver.resolve.assert_awaited_once_with("cat", [{"text": "x"}], allow_images=True, image_offset=0,
        byte_budget=settings.PLATFORM_MEDIA_BATCH_BYTES, text_budget=settings.PLATFORM_MEDIA_TEXT_CHARS)
    assert not hasattr(app.state, "platform_dialogue_gateway")


async def test_voice_transcript_reaches_shared_core_without_unreadable_fallback():
    from config.prompts.prompts_platform_input import PLATFORM_AUDIO_GUIDANCE
    from nekopower.host.platform_input import render_content
    from utils.platform_media import PlatformMediaResolver

    content = {"text": "", "attachments": [{"type": "audio", "name": "voice.amr",
               "transcript": "Can you hear me?", "url": "https://example.com/secret"}]}
    fallback = render_content("", content)
    download, transcribe = AsyncMock(), AsyncMock()
    resolver = PlatformMediaResolver(transcribe, downloader=download)
    manager = Manager()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
                                    resolve_media=resolver.resolve)
    result = await gateway.submit(request(text=fallback, contents=[content]))
    assert result["ok"] and manager.calls == 1
    turn = manager.history[-1]
    assert PLATFORM_AUDIO_GUIDANCE in turn and "Can you hear me?" in turn
    assert '"body_status": "platform_transcript"' in turn
    assert "NOT been downloaded or read" not in turn and '"body_status": "not_read"' not in turn
    assert "https://example.com/secret" not in turn
    assert manager.history[0] == "desktop earlier"
    download.assert_not_awaited()
    transcribe.assert_not_awaited()


async def test_preparation_does_not_reserve_desktop_lane_and_rechecks_epoch():
    manager = Manager()
    entered, release = asyncio.Event(), asyncio.Event()
    async def resolve(*args):
        entered.set()
        await release.wait()
        return {"guidance": "", "media_texts": ["voice"], "transcripts": [["voice"]], "images": []}
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), resolve_media=resolve)
    task = asyncio.create_task(gateway.submit(request(contents=[{"text": "original"}])))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert manager._dialogue_ingress.platform_waiters == 0
        async with manager._dialogue_ingress.desktop():
            manager._user_session_abandon_epoch = 1
        release.set()
        assert (await asyncio.wait_for(task, 2))["reason"] == "session_busy"
        assert manager.calls == 0
        assert len(gateway.entries) == 1
        assert all(gateway._confirmed_unstarted(e[1]) for e in gateway.entries.values())
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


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


async def test_canonical_platform_history_is_not_media_guidance():
    manager = Manager()
    original = manager._process_stream_input
    received = []
    async def capture(message):
        received.append(message)
        await original(message)
    manager._process_stream_input = capture
    media = AsyncMock(return_value={"guidance": "SECRET GUIDANCE", "media_texts": ["JSON annotations"], "transcripts": [[]], "images": []})
    text = "original words " * 100
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), resolve_media=media)
    assert (await gateway.submit(request(contents=[{"text": text}])))["ok"]
    assert received[0]["memory_text"] == text.strip()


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


async def test_media_preserves_long_body_and_structured_speech_in_history():
    from utils.platform_media import PlatformMediaResolver
    from utils.tokenize import count_tokens
    body = "a " * 6000 + "FINAL QUESTION?"
    assert count_tokens(body) > 4000
    contents = [{"text": body, "attachments": [
        {"type": "audio", "transcript": "Can you hear me?"},
        {"type": "file", "name": "private.txt", "url": "https://example.com/secret"}]}]
    resolver = PlatformMediaResolver(AsyncMock(), downloader=AsyncMock(return_value=b"FILE BODY IS NOT SPEECH"))
    manager = Manager()
    original = manager._process_stream_input
    captured = []
    async def process(message):
        captured.append(message)
        await original(message)
    manager._process_stream_input = process
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
                                        resolve_media=resolver.resolve).submit(request(text=body, contents=contents))
    assert result["ok"]
    message = captured[0]
    assert body in message["data"]
    assert message["memory_text"] == body + "\nCan you hear me?"
    assert "FILE BODY IS NOT SPEECH" in message["data"]
    assert "secret" not in message["memory_text"]


async def test_voice_only_history_uses_transcript_not_attachment_placeholder():
    from utils.platform_media import PlatformMediaResolver
    manager = Manager()
    original = manager._process_stream_input
    captured = []
    async def process(message):
        captured.append(message)
        await original(message)
    manager._process_stream_input = process
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=PlatformMediaResolver(AsyncMock()).resolve).submit(request(
            contents=[{"attachments": [{"type": "audio", "transcript": "Can you hear me?"}]}]))
    assert result["ok"] and captured[0]["memory_text"] == "Can you hear me?"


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


async def test_malformed_media_does_not_archive_unseen_transcript():
    manager = Manager()
    original = manager._process_stream_input
    received = []
    async def capture(message):
        received.append(message)
        await original(message)
    manager._process_stream_input = capture
    media = AsyncMock(return_value={"transcripts": [["unseen speech"]],
        "media_texts": [], "guidance": "", "images": [{}]})
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), resolve_media=media)
    result = await gateway.submit(request(text="typed words", contents=[{"text": "typed words"}]))
    assert result["ok"]
    assert received[0]["data"] == received[0]["memory_text"] == "typed words"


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

@pytest.mark.parametrize("contents", [
    [{"attachments": [{"type": "audio", "transcript": "I like tea"}]}, {"text": "Correction: I like coffee"}],
    [{"text": "I like tea"}, {"attachments": [{"type": "audio", "transcript": "Correction: I like coffee"}]}],
])
async def test_voice_and_text_preserve_message_order(contents):
    from utils.platform_media import PlatformMediaResolver
    manager = Manager()
    original = manager._process_stream_input
    captured = []
    async def process(message):
        captured.append(message)
        await original(message)
    manager._process_stream_input = process
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=PlatformMediaResolver(AsyncMock()).resolve).submit(request(contents=contents))
    assert result["ok"]
    assert captured[0]["memory_text"] == "I like tea\nCorrection: I like coffee"
    assert captured[0]["data"].startswith(captured[0]["memory_text"])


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


async def test_media_failure_keeps_supplied_speech_in_order_without_evidence():
    manager = Manager()
    manager._process_stream_input = AsyncMock(wraps=manager._process_stream_input)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=AsyncMock(side_effect=RuntimeError("unavailable")))
    contents = [
        {"text": "", "attachments": [{"type": "audio", "transcript": "I like tea"}]},
        {"text": "Correction, coffee", "reference": {"text": "not my words"},
         "attachments": [{"type": "file", "transcript": "not speech"}]},
    ]
    assert (await gateway.submit(request(contents=contents, memory_text="Correction, coffee")))["ok"]
    message = manager._process_stream_input.call_args.args[0]
    assert message["memory_text"] == "I like tea\nCorrection, coffee"


async def test_recovered_media_waiter_can_retry_confirmed_unstarted_turn():
    manager = Manager()
    entered, release = asyncio.Event(), asyncio.Event()
    async def resolve(*args):
        entered.set()
        await release.wait()
        return {"guidance": "", "media_texts": [], "transcripts": [[]], "images": []}
    auth = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth, resolve_media=resolve)
    original = request(contents=[{"text": "QQ text"}])
    first = asyncio.create_task(gateway.submit(original))
    recovered = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        recovered = asyncio.create_task(gateway.submit(replace(original, recover_only=True)))
        # Both submitters must have reached the same shielded Core task.
        await asyncio.sleep(0)
        # Two submitters plus the fresh pre-media authorization check.
        assert auth.await_count == 3
        assert len(gateway.entries) == 1
        manager.is_hot_swap_imminent = True
        release.set()
        results = await asyncio.wait_for(asyncio.gather(first, recovered), 2)
        assert all(r["reason"] == "session_busy" and not r["started"] for r in results)
        assert manager.calls == 0
        manager.is_hot_swap_imminent = False
        results = await asyncio.gather(*(gateway.submit(replace(original, recover_only=True)) for _ in range(2)))
        assert all(r["ok"] for r in results), results
        assert results[0] == results[1]
        assert manager.calls == 1
        assert manager.history == ["desktop earlier", "QQ text"]
    finally:
        release.set()
        await asyncio.gather(first, *([recovered] if recovered else []), return_exceptions=True)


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


@pytest.mark.parametrize("recover_only", [False, True])
async def test_confirmed_unstarted_request_accepts_updated_content_once(recover_only):
    manager = Manager()
    manager.is_hot_swap_imminent = True
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True))
    gateway.resolve_media = AsyncMock(return_value={"transcripts": [[]], "images": []})
    original = request(contents=[{"text": "QQ text", "owner_verification_pending": True}])
    result = await gateway.submit(original)
    assert result["reason"] == "session_busy" and not result["started"]
    manager.is_hot_swap_imminent = False
    updated = replace(original, contents=[{"text": "QQ text"}], recover_only=recover_only)
    results = await asyncio.gather(*(gateway.submit(updated) for _ in range(3)))
    assert all(r["ok"] for r in results), results
    assert manager.calls == 1
    assert (await gateway.submit(original))["reason"] == "request_conflict"
    assert await gateway.submit(updated) == results[0]
    assert manager.calls == 1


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


@pytest.mark.parametrize("limit", ["count", "deadline", "text_exhausted", "text_truncated"])
async def test_supplied_speech_survives_media_budgets_in_core_and_history(monkeypatch, limit):
    from config import nekopower_settings as settings
    from utils.platform_media import PlatformMediaResolver

    if limit == "deadline":
        monkeypatch.setattr(settings, "PLATFORM_MEDIA_RESOLVE_SECONDS", 0)
    elif limit.startswith("text_"):
        monkeypatch.setattr(settings, "PLATFORM_MEDIA_TEXT_CHARS", 0 if limit == "text_exhausted" else 4)
    contents = [
        {"text": "First caption", "attachments": [
            {"type": "audio", "transcript": f"  Earlier speech {i}  "} for i in range(8)
        ]},
        {"text": "Correction", "attachments": [
            {"type": "audio", "transcript": "  I now prefer coffee  "},
        ], "reference": {"text": "Third party words"}},
    ]
    expected = "\n".join(["First caption", *[f"Earlier speech {i}" for i in range(8)],
                           "Correction", "I now prefer coffee"])
    manager = Manager()
    original = manager._process_stream_input
    captured = []

    async def process(message):
        captured.append(message)
        await original(message)

    manager._process_stream_input = process
    downloader, transcriber = AsyncMock(), AsyncMock()
    resolver = PlatformMediaResolver(transcriber, downloader=downloader)
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve).submit(request(contents=contents))
    assert result["ok"]
    assert captured[0]["memory_text"] == expected
    assert captured[0]["data"].startswith(expected)
    downloader.assert_not_awaited()
    transcriber.assert_not_awaited()


async def test_durable_host_speech_reused_after_media_cache_loss():
    from utils.platform_media import PlatformMediaResolver
    manager = Manager()
    download = AsyncMock(side_effect=AssertionError("expired voice must not be downloaded"))
    transcribe = AsyncMock(side_effect=AssertionError("ASR must not run twice"))
    resolver = PlatformMediaResolver(transcribe, downloader=download)
    persist = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve, persist_speech=persist)
    content = {"text": "body", "attachments": [{"type": "audio", "url": "expired"}]}
    result = await gateway.submit(request(contents=[content], message_ids=[1], stored_transcriptions=[{"0": "original speech"}]))
    assert result["ok"] and manager.calls == 1
    assert "original speech" in manager.history[-1]
    download.assert_not_awaited()
    transcribe.assert_not_awaited()
    persist.assert_awaited_once()
    assert "transcript" not in content["attachments"][0]


async def test_unverified_stored_speech_never_reaches_resolver_or_core():
    manager = Manager()
    resolve = AsyncMock()
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolve, persist_speech=AsyncMock(return_value=False))
    result = await gateway.submit(request(contents=[{"attachments": [{"type": "audio"}]}],
                                           message_ids=[1], stored_transcriptions=[{"0": "unverified"}]))
    assert result["reason"] == "session_busy" and manager.calls == 0
    resolve.assert_not_awaited()


@pytest.mark.parametrize("oversize", [False, True])
async def test_verified_speech_survives_resolver_rejection(monkeypatch, oversize):
    from config import nekopower_settings as settings
    from utils.platform_media import PlatformMediaResolver
    from utils.platform_content import platform_content_fingerprint
    speech = "s" * (settings.PLATFORM_CORE_MAX_TEXT_CHARS + 1 if oversize else 3000)
    content = {"text": "body", "attachments": [{"type": "audio", "url": "expired", "name": "x" * 65000}]}
    fingerprint = platform_content_fingerprint(content)
    manager = Manager()
    capture = AsyncMock(wraps=manager._process_stream_input)
    manager._process_stream_input = capture
    resolver = PlatformMediaResolver(AsyncMock(), downloader=AsyncMock())
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve, persist_speech=AsyncMock(return_value=True)).submit(
            request(contents=[content], message_ids=[1], stored_transcriptions=[{"0": speech}]))
    assert platform_content_fingerprint(content) == fingerprint
    assert "transcript" not in content["attachments"][0]
    if oversize:
        assert result["reason"] == "invalid_core_input" and manager.calls == 0
    else:
        assert result["ok"]
        message = capture.await_args.args[0]
        assert message["memory_text"] == "body\n" + speech
        assert message["data"].startswith("body\n")
        assert message["data"].count(speech) == 1


@pytest.mark.parametrize("failure", ["media_busy", "platform_content_too_long"])
@pytest.mark.parametrize("speech_kind", ["none", "platform", "stored"])
async def test_media_failure_preserves_quote_and_unread_context_without_archiving_it(failure, speech_kind):
    import copy
    from config.prompts.prompts_platform_input import PLATFORM_CONTENT_LIMITATION
    from nekopower.host.platform_input import render_content
    from utils.platform_content import platform_content_fingerprint

    contents = [
        {"text": "First question", "attachments": []},
        {"text": "Correction, explain this quote", "reference": {
            "text": "Someone else's claim", "sender_name": "Other speaker", "status": "resolved"},
         "attachments": [{"type": "file", "name": "unread.pdf"}, {"type": "image", "name": "unseen.png"}]},
    ]
    if speech_kind != "none":
        contents[0]["attachments"] = [{"type": "audio", "name": "voice.silk"}]
        if speech_kind == "platform":
            contents[0]["attachments"][0]["transcript"] = "Earlier recognized speech"
    before = copy.deepcopy(contents)
    fingerprints = [platform_content_fingerprint(c) for c in contents]
    host_text = "\n".join(render_content(c["text"], c) for c in contents)
    stored = [{"0": "Earlier recognized speech"}, {}] if speech_kind == "stored" else []
    manager = Manager()
    manager._process_stream_input = AsyncMock(wraps=manager._process_stream_input)
    persist = AsyncMock(return_value=True)
    resolver = AsyncMock(side_effect=ValueError(failure))
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
                                   resolve_media=resolver, persist_speech=persist)
    result = await gateway.submit(request(text=host_text, contents=contents, message_ids=[1, 2],
                                          stored_transcriptions=stored))
    assert result["ok"] and manager.calls == 1
    message = manager._process_stream_input.await_args.args[0]
    expected = "First question\n" + ("Earlier recognized speech\n" if speech_kind != "none" else "")
    expected += "Correction, explain this quote"
    assert message["memory_text"] == expected
    assert message["data"].count("First question") == 1
    assert message["data"].count("Correction, explain this quote") == 1
    if speech_kind != "none":
        assert message["data"].count("Earlier recognized speech") == 1
        assert message["data"].index("First question") < message["data"].index("Earlier recognized speech")
        assert message["data"].index("Earlier recognized speech") < message["data"].index("Correction, explain this quote")
    else:
        assert message["data"] == host_text
    assert PLATFORM_CONTENT_LIMITATION in message["data"]
    assert '"body_status": "not_read"' in message["data"]
    assert "Someone else's claim" in message["data"] and "Other speaker" in message["data"]
    assert all(text not in message["memory_text"] for text in ("Someone else's claim", "unread.pdf", "unseen.png"))
    assert contents == before
    assert [platform_content_fingerprint(c) for c in contents] == fingerprints
    assert persist.await_count == (1 if speech_kind == "stored" else 0)


async def test_unstarted_busy_retry_recovers_failed_audio_without_retranscribing_success():
    from utils import platform_media as media
    from tests.unit.test_platform_media_understanding import wav
    manager = Manager()
    attempts = []
    async def download(url, **kwargs):
        attempts.append(url)
        if url == "later" and attempts.count("later") == 1:
            manager.input_mode = "audio"  # Desktop took the lane while extraction awaited I/O.
            raise media.MediaNotReadError("media_http_error")
        return wav()
    transcribe = AsyncMock(side_effect=["saved first words", "recovered second words"])
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True), resolve_media=resolver.resolve)
    req = request(contents=[{"text": "voice", "attachments": [
        {"type": "audio", "url": "first"}, {"type": "audio", "url": "later"}]}])
    first = await gateway.submit(req)
    assert first["reason"] == "session_busy" and not first["started"] and manager.calls == 0
    manager.input_mode = "text"
    second = await gateway.submit(req)
    assert second["ok"] and manager.calls == 1
    assert attempts == ["first", "later", "later"] and transcribe.await_count == 2
    assert "saved first words" in manager.history[-1] and "recovered second words" in manager.history[-1]
    assert await gateway.submit(req) == second
    assert attempts == ["first", "later", "later"] and manager.calls == 1


async def test_busy_retry_with_durable_speech_reuses_original_image_identity():
    import copy
    from utils import platform_media as media
    from tests.unit.test_platform_media_understanding import wav, png
    manager = Manager()
    capture = AsyncMock(wraps=manager._process_stream_input)
    manager._process_stream_input = capture
    attempts, stored = [], [{}]
    contents = [{"text": "question", "attachments": [
        {"type": "image", "url": "picture"}, {"type": "audio", "url": "first"},
        {"type": "audio", "url": "later"}]}]
    original = copy.deepcopy(contents)
    async def download(url, **kwargs):
        attempts.append(url)
        if url == "picture":
            if attempts.count(url) > 1:
                raise media.MediaNotReadError("media_http_error")
            return png()
        if url == "later" and attempts.count(url) == 1:
            manager.input_mode = "audio"
            raise media.MediaNotReadError("media_http_error")
        return wav()
    async def persist(req, words):
        assert req.contents == original
        for target, values in zip(stored, words):
            for index, speech in values.items():
                assert index not in target or target[index] == speech
                target[index] = speech
        return True
    transcribe = AsyncMock(side_effect=["saved words", "recovered words"])
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve, persist_speech=persist)
    req = request(contents=contents, message_ids=[1])
    first = await gateway.submit(req)
    assert first["reason"] == "session_busy" and not first["started"]
    assert stored == [{"1": "saved words"}]
    manager.input_mode = "text"
    retry = replace(req, stored_transcriptions=copy.deepcopy(stored))
    second = await gateway.submit(retry)
    assert second["ok"] and manager.calls == 1
    assert attempts == ["picture", "first", "later", "later"]
    assert capture.await_args.args[0]["platform_images"]
    assert capture.await_args.args[0]["memory_text"] == "question\nsaved words\nrecovered words"
    assert contents == original and transcribe.await_count == 2
    assert await gateway.submit(retry) == second
    assert attempts == ["picture", "first", "later", "later"]


async def test_shared_cache_seeded_by_verified_speech_persists_each_inbound_row():
    import copy
    from utils import platform_media as media
    from tests.unit.test_platform_media_understanding import wav
    manager = Manager()
    stored = {1: {}, 2: {}}
    contents = [{"text": "voice", "attachments": [{"type": "audio", "url": "same-voice"}]}]
    original = copy.deepcopy(contents)
    async def persist(req, words):
        stored[req.message_ids[0]].update(words[0])
        if req.message_ids[0] == 1 and not req.stored_transcriptions:
            manager.input_mode = "audio"
        return True
    download = AsyncMock(return_value=wav())
    transcribe = AsyncMock(return_value="remember these words")
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve, persist_speech=persist)
    first = request(contents=contents, message_ids=[1])
    assert (await gateway.submit(first))["reason"] == "session_busy"
    assert stored[1] == {"0": "remember these words"}
    # Simulate expiration, then repopulate the shared cache from Host-verified ASR.
    resolver.entries.clear()
    manager.input_mode = "text"
    assert (await gateway.submit(replace(first, stored_transcriptions=[dict(stored[1])])))["ok"]
    cached_task = next(iter(resolver.entries.values()))[0]
    second = replace(first, request_id="event2", message_ids=[2])
    assert (await gateway.submit(second))["ok"]
    assert next(iter(resolver.entries.values()))[0] is cached_task
    assert stored[2] == stored[1] and "remember these words" in manager.history[-1]
    assert download.await_count == transcribe.await_count == 1 and contents == original


@pytest.mark.parametrize("size", [16001, 32000])
async def test_oversized_asr_is_terminal_before_host_writeback(size):
    manager = Manager()
    words = "x" * size
    resolve = AsyncMock(return_value={"transcriptions": [{"0": words}], "transcripts": [[words]],
        "media_texts": [""], "images": [], "guidance": ""})
    persist = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolve, persist_speech=persist)
    result = await gateway.submit(request(contents=[{"attachments": [{"type": "audio", "url": "voice"}]}]))
    assert result["reason"] == "invalid_core_input" and not result["started"]
    persist.assert_not_awaited()
    assert manager.calls == 0


async def test_gateway_uses_durable_speech_over_conflicting_shared_cache():
    from tests.unit.test_platform_media_understanding import wav
    from utils.platform_media import PlatformMediaResolver
    downloader = AsyncMock(return_value=wav())
    transcribe = AsyncMock(return_value="fresh different ASR")
    resolver = PlatformMediaResolver(transcribe, downloader=downloader)
    contents = [{"attachments": [{"type": "audio", "url": "voice"}]}]
    await resolver.resolve("cat", contents)
    manager = Manager()
    persist = AsyncMock(return_value=True)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve, persist_speech=persist)
    result = await gateway.submit(request(contents=contents, message_ids=[1],
        stored_transcriptions=[{"0": "durable original ASR"}]))
    assert result["ok"]
    assert "durable original ASR" in manager.history[-1] and "fresh different ASR" not in manager.history[-1]
    # The existing hint is authenticated once; no conflicting fresh write follows.
    persist.assert_awaited_once()
    assert persist.await_args.args[1] == [{"0": "durable original ASR"}]
    transcribe.assert_awaited_once()
    downloader.assert_awaited_once()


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


@pytest.mark.parametrize("status", [422, 503])
async def test_speech_writeback_validation_is_distinct_from_unavailability(monkeypatch, status):
    from main_routers import platform_dialogue_router as routes
    from main_logic.platform_gateway import PlatformSpeechValidationError
    monkeypatch.setattr(routes, "instance_key", lambda: "test-instance-key")
    response = httpx.Response(status, json={"detail": "private provider details"},
                              request=httpx.Request("POST", "http://test/trust"))
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(routes, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    if status == 422:
        with pytest.raises(PlatformSpeechValidationError, match="^invalid_platform_speech$"):
            await routes._authorize(request(), speech=[{"transcripts": {"0": "words"}}])
    else:
        assert await routes._authorize(request(), speech=[{"transcripts": {"0": "words"}}]) is None
    post.assert_awaited_once()


@pytest.mark.parametrize("stored", [False, True])
async def test_host_speech_validation_failure_ends_turn_without_generation(stored):
    from main_logic.platform_gateway import PlatformSpeechValidationError
    manager = Manager()
    resolve = AsyncMock(return_value={"transcriptions": [{"0": "words"}], "transcripts": [["words"]],
        "media_texts": [""], "images": [], "guidance": ""})
    persist = AsyncMock(side_effect=PlatformSpeechValidationError("invalid_platform_speech"))
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolve, persist_speech=persist)
    result = await gateway.submit(request(contents=[{"attachments": [{"type": "audio"}]}], message_ids=[1],
        stored_transcriptions=[{"0": "words"}] if stored else []))
    assert result["reason"] == "invalid_core_input" and not result["started"]
    persist.assert_awaited_once()
    assert manager.calls == 0


@pytest.mark.parametrize("failure", [None, False, RuntimeError("temporarily unavailable")])
async def test_oversized_asr_preserves_valid_sibling_writeback_before_rejection(monkeypatch, failure):
    import copy
    from main_routers import platform_dialogue_router as routes
    from utils.platform_content import platform_content_fingerprint
    manager = Manager()
    contents = [{"attachments": [{"type": "audio", "url": "long"}]},
                {"attachments": [{"type": "audio", "url": "short"}]}]
    recognized = [{"0": "x" * 16001}, {"0": "remember I drink tea"}]
    original = copy.deepcopy(recognized)
    resolve = AsyncMock(return_value={"transcriptions": recognized,
        "transcripts": [list(row.values()) for row in recognized], "media_texts": ["", ""], "images": []})
    authorize = AsyncMock(return_value=True if failure is None else failure)
    if isinstance(failure, Exception):
        authorize.side_effect = failure
    monkeypatch.setattr(routes, "_authorize", authorize)
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolve, persist_speech=routes._persist_speech)
    result = await gateway.submit(request(contents=contents, message_ids=[101, 102]))
    assert result["reason"] == ("invalid_core_input" if failure is None else "session_busy")
    assert not result["started"] and manager.calls == 0
    authorize.assert_awaited_once()
    assert authorize.await_args.kwargs["speech"] == [{"message_id": 102,
        "content_hash": platform_content_fingerprint(contents[1]), "transcripts": recognized[1]}]
    assert recognized == original


async def test_valid_speech_in_rejected_batch_reaches_host_memory(tmp_path, monkeypatch):
    import json
    from fastapi import FastAPI
    from app.agent_server import api_platform_adapters as host_routes
    from main_routers import platform_dialogue_router as routes
    from config import TOOL_SERVER_PORT
    from tests.unit.nekopower.test_platform_speech_writeback import setup, prepare, stored, admission
    from tests.unit.test_platform_media_understanding import wav
    from utils.platform_media import PlatformMediaResolver
    async with setup(tmp_path) as state:
        adapter, long_content, long_mid = await prepare(state)
        short_content = {"version": 1, "text": "", "attachments": [{"type": "audio", "url": "short"}]}
        from utils.platform_content import render_platform_content
        short_mid = await state.seed(render_platform_content("", short_content))
        await state.ledger.run(lambda c: c.execute(
            "UPDATE channel_messages SET content_json=?,status='running' WHERE id=?",
            (json.dumps(short_content), short_mid)))
        monkeypatch.setattr(host_routes, "instance_key", lambda: "speech-key")
        monkeypatch.setattr(routes, "instance_key", lambda: "speech-key")
        app = FastAPI()
        app.include_router(host_routes.build_platform_internal_router(
            AsyncMock(return_value=SimpleNamespace(channel_adapter=adapter))))
        transcribe = AsyncMock(side_effect=["x" * 16001, "remember I drink tea"])
        resolver = PlatformMediaResolver(transcribe, downloader=AsyncMock(return_value=wav()))
        manager = Manager()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url=f"http://127.0.0.1:{TOOL_SERVER_PORT}") as client:
            monkeypatch.setattr(routes, "get_internal_http_client", lambda: client)
            gateway = OwnerDialogueGateway(lambda: {"Neko": manager}, routes._authorize,
                resolve_media=resolver.resolve, persist_speech=routes._persist_speech)
            result = await gateway.submit(OwnerDialogueRequest(**admission(), request_id="mixed-asr",
                text="metadata", contents=[long_content, short_content], message_ids=[long_mid, short_mid]))
        assert result["reason"] == "invalid_core_input" and not result["started"] and manager.calls == 0
        assert "host_audio_transcripts" not in await stored(state, long_mid)
        assert (await stored(state, short_mid))["host_audio_transcripts"] == {"0": "remember I drink tea"}
        assert transcribe.await_count == 2
        await state.ledger.run(lambda c: c.execute("UPDATE channel_messages SET status='done' WHERE id IN (?,?)",
                                                  (long_mid, short_mid)))
        assert (await state.run())["status"] == "consolidated"
        assert state.memory.extract_calls[0]["messages"] == ["remember I drink tea"]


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


@pytest.mark.parametrize("verdict", [False, None])
async def test_startup_authorization_change_prevents_media_resolution(verdict):
    manager = Manager()
    manager.is_active = manager.session_ready = False
    entered, release = asyncio.Event(), asyncio.Event()
    auth = AsyncMock(return_value=True)
    async def start(socket, **kwargs):
        entered.set()
        await release.wait()
        await manager.start(socket, **kwargs)
    manager.start_session.side_effect = start
    resolve = AsyncMock(return_value={"media_texts": [], "transcripts": [[]], "images": [], "guidance": ""})
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth, resolve_media=resolve)
    req = request(contents=[{"attachments": [{"type": "audio", "url": "https://example.com/voice.wav"}]}])
    task = asyncio.create_task(gateway.submit(req))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        auth.return_value = verdict
        release.set()
        result = await asyncio.wait_for(asyncio.shield(task), 2)
        assert result["reason"] == ("session_busy" if verdict is None else "owner_not_authorized")
        assert not result["started"] and manager.calls == 0
        resolve.assert_not_awaited()
        # Restored authorization can retry a proven unstarted turn.
        auth.return_value = True
        assert (await gateway.submit(replace(req, recover_only=True)))["ok"]
        resolve.assert_awaited_once()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)


async def test_multiple_long_platform_transcripts_reach_core_without_annotation_loss():
    from utils.platform_media import PlatformMediaResolver
    manager = Manager()
    asr = AsyncMock()
    downloader = AsyncMock()
    resolver = PlatformMediaResolver(asr, downloader=downloader)
    attachments = [{"type": "audio", "transcript": str(i) * 2000} for i in range(6)]
    original = manager._process_stream_input
    captured = []
    async def process(message):
        captured.append(message)
        await original(message)
    manager._process_stream_input = process
    result = await OwnerDialogueGateway(lambda: {"cat": manager}, AsyncMock(return_value=True),
        resolve_media=resolver.resolve).submit(request(text="", contents=[{"text": "", "attachments": attachments}]))
    assert result["ok"]
    assert captured[0]["memory_text"] == "\n".join(a["transcript"] for a in attachments)
    for a in attachments:
        assert a["transcript"] in captured[0]["data"]
    asr.assert_not_awaited()
    downloader.assert_not_awaited()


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
