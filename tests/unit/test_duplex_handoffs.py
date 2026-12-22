"""Duplex on the existing role, device and Google interaction boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.core.tool_dispatch import ToolDispatchCoordinator
from main_logic.role_runtime import action_confirm, composition, runtime
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry, ToolResult
from tests.unit.test_enable_nekopower_tool import _flagged
from tests.unit.test_gemini_duplex import Socket, setup, until
from tests.unit.test_live_plugin import candidate
from tests.unit.test_live_utterance import _bootstrap


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["active", "parked", "switched", "panel_and_card"])
async def test_enable_uses_one_notice_not_a_second_connection(case):
    manager = _flagged()
    manager._fire_task = asyncio.ensure_future
    manager.session = SimpleNamespace(_is_gemini_duplex=True, waiting_for_voice_activation=case == "parked")
    manager.send_status = AsyncMock(return_value=True)
    manager.update_agent_flags({"agent_enabled": True, "user_plugin_enabled": True})
    if case == "switched":
        manager.session = object()
    if case == "panel_and_card":
        await manager.after_nekopower_enabled()
    await manager._nekopower_renewal[1]
    assert not manager.renewals
    if case in ("active", "panel_and_card"):
        manager.send_status.assert_awaited_once()
        assert json.loads(manager.send_status.await_args.args[0]) == {"code": "GEMINI_DUPLEX_TOOLS_DEFERRED"}
    else:
        manager.send_status.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("screen", [True, False], ids=["screen", "music"])
@pytest.mark.parametrize("after_gap", ["normal", "write_failed", "interrupted", "new_turn", "withdrawn"])
async def test_duplex_slow_first_result_after_spoken_acknowledgement(monkeypatch, screen, after_gap):
    socket = Socket()
    client, _ = setup(monkeypatch, socket)
    started, release = asyncio.Event(), asyncio.Event()
    evidence = {"screen": "blue"} if screen else {"track": "blue"}

    async def inspect(call):
        started.set()
        await release.wait()
        return ToolResult(call.call_id, call.name, evidence, screen_evidence=screen, expires_with_reply=not screen)

    client.set_tools([ToolDefinition("toolkit", "query")])
    client.on_tool_call = AsyncMock(side_effect=inspect)
    client.on_response_done = AsyncMock()
    await client.connect("test")
    conn = client.ws
    now = 10.0
    conn.dialogue.clock = lambda: now
    try:
        conn.dialogue.transcript({"delta": "check", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        conn.dialogue.transcript({"delta": "checking", "start_ms": 2, "end_ms": 3}, user=False)
        await conn._pump()
        conn._function_call(SimpleNamespace(name="toolkit", call_id="one", arguments={}))
        await asyncio.wait_for(started.wait(), 2)
        now += conn.dialogue.QUIET_S + 0.1
        await conn._pump()
        client.on_response_done.assert_awaited_once()
        if after_gap == "interrupted":
            conn.dialogue.discard_output()
        elif after_gap == "new_turn":
            client.note_user_turn_started()
        elif after_gap == "withdrawn":
            client.set_tools([])
        send = AsyncMock(side_effect=ConnectionError() if after_gap == "write_failed" else None)
        socket.send = send
        release.set()
        await asyncio.gather(*tuple(client._tool_tasks), return_exceptions=True)
        client.on_tool_call.assert_awaited_once()
        assert not conn._unsent
        if after_gap == "new_turn":
            send.assert_not_awaited()
            return
        send.assert_awaited_once()
        result = send.await_args.args[0]["result"]
        if after_gap in ("normal", "write_failed"):
            assert result == evidence
        else:
            assert result == {"status": "tool_returned", "result_withheld": True, "retry": False}
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["repeat", "different_args", "same_socket", "withdraw", "next_turn", "stop",
                                  "second_failure", "normal_write", "mismatch_then_match", "taken",
                                  "taken_before_error", "expired_with_reply", "interrupted",
                                  "interrupted_temp", "interrupted_screen", "interrupted_in_queue",
                                  "completed", "completed_temp", "completed_screen", "completed_in_queue"])
async def test_receipt_after_reconnect_never_replays_the_action(monkeypatch, case):
    first, second = Socket(), Socket()
    client, api = setup(monkeypatch, first, second)
    client.set_tools([ToolDefinition("save", "save a note")])
    client.on_response_done = AsyncMock()

    async def save(call):
        if case == "taken_before_error":
            await client.cancel_for_audio_takeover()
        return ToolResult("one", "save", {"saved": True},
                          expires_with_reply=case in ("expired_with_reply", "interrupted_temp", "interrupted_in_queue",
                                                      "completed_temp", "completed_in_queue"),
                          screen_evidence=case in ("interrupted_screen", "completed_screen"))

    client.on_tool_call = AsyncMock(side_effect=save)
    attempts = []

    def observe(socket, fail):
        send = socket.send

        async def write(event):
            if event["event_type"] == "function_result":
                attempts.append(event)
                if fail:
                    raise ConnectionError("connection ended")
            await send(event)

        socket.send = write

    observe(first, case != "normal_write")
    observe(second, case == "second_failure")
    await client.connect("test")
    loop = asyncio.create_task(client.handle_messages())
    try:
        await client.stream_audio(b"\x00\x11" * 1600)
        first.caption("user", "u", "save")
        call = dict(call_id="one", name="save", arguments={"note": "blue"})
        first.push("function_call", **call)
        await until(lambda: attempts and not client._tool_tasks)
        if case in ("interrupted", "interrupted_temp", "interrupted_screen"):
            first.push("output.interrupted")
        elif case in ("completed", "completed_temp", "completed_screen"):
            first.caption("model", "reply", "ok")
            await until(lambda: client.on_response_done.await_count)
        if case != "same_socket":
            first.push("interaction.requires_reconnection")
            first.items.put_nowait(None)
            await until(lambda: client.ws.socket is second)
        if case == "withdraw":
            client.set_tools([])
        elif case == "next_turn":
            client.note_user_turn_started()
        elif case == "stop":
            client.ws.interrupt()
        elif case == "different_args":
            call["arguments"] = {"note": "red"}
        elif case in ("interrupted_in_queue", "completed_in_queue"):
            async with client.ws.send_lock:
                client.ws._function_call(SimpleNamespace(**call))
                assert client._tool_tasks
                if case == "completed_in_queue":
                    second.caption("model", "reply", "ok")
                    await until(lambda: client.on_response_done.await_count)
                else:
                    before = client.ws._reply_epoch
                    second.push("output.interrupted")
                    await until(lambda: client.ws._reply_epoch != before)
        elif case == "mismatch_then_match":
            for change in ({"arguments": {"note": "red"}}, {"name": "wrong"}):
                client.ws._function_call(SimpleNamespace(**(call | change)))
                await asyncio.gather(*tuple(client._tool_tasks), return_exceptions=True)
                assert len(attempts) == 1
        elif case in ("taken", "expired_with_reply"):
            await client.cancel_for_audio_takeover()
        for _ in range(2):
            client.ws._function_call(SimpleNamespace(**call))
            await asyncio.gather(*tuple(client._tool_tasks), return_exceptions=True)
        replay = case in ("repeat", "second_failure", "mismatch_then_match", "taken", "taken_before_error",
                          "interrupted", "completed")
        assert len(attempts) == (2 if replay else 1)
        assert attempts[0] == attempts[-1]
        api.create.assert_awaited_once()
        client.on_tool_call.assert_awaited_once()
    finally:
        await client.close()
        await asyncio.wait_for(loop, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["yes", "no", "off", "unset", "role_change", "replacement", "stop",
                                  "read", "impersonation", "remote_old", "stale", "timeout", "long", "limit", "oversize",
                                  "unicode", "escaped_overflow"])
async def test_duplex_dispatch_requires_the_original_click(monkeypatch, case):
    if case == "unset":
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0" if case == "off" else "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    host, session = _bootstrap("gemini", "gemini-live-duplex-1", "")
    host.character_basic_config = {"synthetic": {"_reserved": {"character_uid": "a" * 32}}}
    host.user_language = "en"
    host.websocket = AsyncMock(_neko_action_scope="scope")
    host._turn_provisional_acts = set()
    host._turn_acted_through_tools = False
    host.tool_registry = registry = ToolRegistry()
    name = "recall_memory" if case in ("read", "impersonation") else "save"
    handler = AsyncMock(return_value="ok")
    tool = candidate(name=name, source="builtin" if case == "read" else "plugin:notes",
                     handler=None if case == "remote_old" else handler)
    registry.register(tool)
    host._only_looks_up = lambda key: key == "recall_memory" and case == "read"

    async def execute(call, *, invoking_session):
        assert invoking_session is session
        return await registry.execute(call)

    host._on_tool_call = AsyncMock(side_effect=execute)
    runtime.get_runtime(host)
    session.ws = SimpleNamespace(current=lambda: True, tools_paused=False)
    title = "blue"
    if case == "unicode":
        title = "原文\u202e档案\u200b\u2066\U000e0001\u2069\\u202e"
    if case == "escaped_overflow":
        title = "\u200b" * 700
    if case in ("long", "limit", "oversize"):
        size = {"long": 1100, "limit": 4096, "oversize": 4097}[case]
        title += "海" * (size - len('plugin:notes / save\n{"title":"blue-END"}')) + "-END"
    call = ToolCall(name, {"title": title}, "one", may_run=lambda key: not session.ws.tools_paused)
    handle = ToolDispatchCoordinator(host)._make_tool_call_handler(session)
    task = asyncio.create_task(handle(call))
    try:
        await until(lambda: task.done() or host.websocket.send_json.await_count)
        if case == "read":
            assert not (await task).is_error
            handler.assert_awaited_once()
            host.websocket.send_json.assert_not_awaited()
            return
        if case in ("off", "unset", "remote_old", "oversize", "escaped_overflow"):
            assert task.done()
            handler.assert_not_called()
            rejected = await task
            assert rejected.is_error and rejected.output == {"error": "tool unavailable", "retry": False}
            host.websocket.send_json.assert_not_called()
            host._on_tool_call.assert_not_called()
            return
        assert not task.done()
        handler.assert_not_called()
        card = host.websocket.send_json.await_args.args[0]
        assert card["question"]["category"] == "tool_arguments"
        shown = card["question"]["question"]
        assert json.loads(shown.split("\n", 1)[1]) == {"title": title}
        if case == "unicode":
            import unicodedata
            assert "原文" in shown and "档案" in shown and r"\u202e" in shown
            assert all(unicodedata.category(c) != "Cf" for c in shown)
        payload = {"question_id": card["question_id"], "choice": "no" if case == "no" else "yes"}

        async def click():
            return await action_confirm.answer(card["task_id"], payload, {"synthetic": host}, action_scope="scope")

        if case == "stop":
            session.ws.tools_paused = True
        elif case == "stale":
            runtime.interrupt(host)
        elif case == "role_change":
            host.lanlan_name = "other"
        elif case == "replacement":
            registry.register(candidate(handler=AsyncMock()), replace=True)
        elif case == "timeout":
            action_confirm._open[card["task_id"]].deadline = 0
        decision = await click()
        assert await click() == "not_taken"
        result = await asyncio.wait_for(task, 1)
        if case in ("yes", "impersonation", "long", "limit", "unicode"):
            assert decision == "applied" and not result.is_error
            handler.assert_awaited_once_with({"title": title})
        else:
            assert result.is_error
            host._on_tool_call.assert_not_called()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        runtime.retire(host)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ok", "failed", "reconnected", "role", "reset", "expired", "withdrawn",
                                  "superseded", "many", "recall", "voice", "session", "overflow", "no_space", "failed_replacement"])
async def test_duplex_card_at_next_text_request(monkeypatch, case):
    from main_logic.omni_offline_client import OmniOfflineClient, TurnContext
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY, DELIVERY_RETRACTED_KEY
    from main_logic.turn_context import prepare_duplex_cards, with_task_note
    from tests.unit.test_core_task_outcome_coordinator import _FakeWS
    from tests.unit.test_proactive_sm_integration import _make_mgr
    from utils.llm_client import HumanMessage
    from utils.tokenize import count_tokens

    client, _ = setup(monkeypatch, Socket())
    await client.connect("test")
    manager = _make_mgr(session=client)
    manager._window_initial_uid = "a" * 32
    manager.commit_task_outcome = AsyncMock(return_value=case not in ("failed", "reconnected"))
    manager.websocket = _FakeWS()
    card = {"status": "completed", "summary": "blue note saved", "_callback_delivery_id": "task",
            "_task_outcome_block": {"type": "task_outcome"}, "task_id": "one", "detail": "BODY_NOT_FOR_MODEL"}
    if case == "overflow":
        card["summary"] = "x " * 450 + "cancelled"
    manager.enqueue_agent_callback(card)
    try:
        if case == "withdrawn":
            card[DELIVERY_RETRACTED_KEY] = True
        await manager.trigger_agent_callbacks()
        if case == "reconnected":
            manager.websocket = _FakeWS()
            manager.commit_task_outcome.return_value = True
            assert await manager.flush_pending_task_outcome_commits() == 1
        if case == "voice":
            assert await prepare_duplex_cards(manager, client) is None
        cards = manager.task_outcome_coordinator.duplex_cards
        if case == "many":
            for n in range(15):
                cards[str(n)] = {**cards["one"], "summary": f"Card {n} completed"}
        text = manager.session = object.__new__(OmniOfflineClient)
        text.offers_tool = lambda name: False
        reader = await prepare_duplex_cards(manager, text)
        if case == "session":
            manager.session = object()
        elif case == "role":
            manager._window_initial_uid = "b" * 32
        elif case == "reset":
            manager._bump_task_outcome_generation()
        elif case == "expired":
            cards["one"][CALLBACK_EXPIRES_AT_KEY] = 1.0
        elif case in ("superseded", "failed_replacement"):
            replacement = {"_callback_delivery_id": "replacement", "task_id": "one",
                           "_task_outcome_block": {"type": "task_outcome"}, "summary": "new"}
            manager.task_outcome_coordinator.track_callback(replacement)
            manager.commit_task_outcome.return_value = case == "superseded"
            await manager.task_outcome_coordinator.commit_callback(replacement, mode="standalone")
        elif case == "no_space":
            full = TurnContext(ephemeral=HumanMessage(content="x" * 7000), read_card=reader)
            assert full.request_ephemeral() is full.ephemeral
            assert not cards
        base = TurnContext(ephemeral=HumanMessage(content="original memory")) if case == "recall" else TurnContext()
        context = with_task_note(manager, base, text, "what happened?", card_reader=reader)
        first = context.request_ephemeral()
        if case in ("ok", "reconnected", "voice", "many", "recall", "failed_replacement"):
            assert "task_card" in first.content and "BODY_NOT_FOR_MODEL" not in first.content
            assert count_tokens(first.content) - count_tokens(getattr(base.ephemeral, "content", "")) <= 128
            if case == "recall":
                assert "original memory" in first.content
            if case != "many":
                assert "blue note saved" in first.content
        else:
            assert first is None
        assert context.request_ephemeral() is base.ephemeral
    finally:
        await client.close()


def _confirmation_host(monkeypatch):
    from tests.unit.test_core_reply_and_tool_dispatch import _host

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    host = _host()
    host.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    host.user_language = "en"
    host.websocket = AsyncMock(_neko_action_scope="scope")
    host._turn_provisional_acts = set()
    host._turn_acted_through_tools = False
    host._push_focus_thinking = AsyncMock()
    host._fire_task = asyncio.create_task
    host.tool_registry = ToolRegistry()
    return host


@pytest.mark.asyncio
@pytest.mark.parametrize("role_runtime", [None, "1", "0"], ids=["default", "explicit", "off"])
@pytest.mark.parametrize("held", [True, False])
async def test_dispatch_is_held_after_an_external_answer_whatever_the_role_runtime(monkeypatch, role_runtime, held):
    from config.prompts.prompts_task_tools import ASK_TOOL_DISPATCH_HELD

    host = _confirmation_host(monkeypatch)
    if role_runtime is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", role_runtime)
    host.input_mode = "text"
    host._post_to_task_system = AsyncMock(return_value=({"kind": "accepted", "text": "taken"}, True))
    host.tool_registry.register(ToolDefinition(
        "dispatch_task", "send task", handler=host._handle_dispatch_task_call, metadata={"source": "builtin"},
    ))
    runtime.get_runtime(host)
    if held:
        host._external_answer_at, host._utterance_after_said_at = 2.0, 1.0
    try:
        result = await host._on_tool_call(ToolCall("dispatch_task", {"task": "save"}, "one"))
        assert result.output == (ASK_TOOL_DISPATCH_HELD["en"] if held else "taken")
        assert host._post_to_task_system.await_count == int(not held)
    finally:
        runtime.retire(host)


@pytest.mark.asyncio
async def test_duplex_dispatch_held_after_an_external_answer_shows_no_card(monkeypatch):
    # The user is not asked to confirm what would then be refused, and she is told why.
    from config.prompts.prompts_task_tools import ASK_TOOL_DISPATCH_HELD

    host = _confirmation_host(monkeypatch)
    host.input_mode = "audio"
    host.user_language = "en"
    host._post_to_task_system = AsyncMock()
    item = ToolDefinition("dispatch_task", "send task", handler=host._handle_dispatch_task_call,
                          metadata={"source": "builtin"})
    host.tool_registry.register(item)
    runtime.get_runtime(host)
    socket = Socket()
    host.session, _ = setup(monkeypatch, socket)
    client = host.session
    client.set_tools([item])
    client.on_tool_call = host._make_tool_call_handler(client)
    await client.connect("test")
    try:
        conn = client.ws
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        host._external_answer_at, host._utterance_after_said_at = 2.0, 1.0
        conn._function_call(SimpleNamespace(name=item.name, call_id="one", arguments={"task": "save"}))
        await until(lambda: host.websocket.send_json.await_count or socket.sent)
        host.websocket.send_json.assert_not_awaited()
        host._post_to_task_system.assert_not_awaited()
        (receipt,) = [e for e in socket.sent if e["event_type"] == "function_result"]
        assert receipt["is_error"] is False
        assert receipt["result"] == {"value": ASK_TOOL_DISPATCH_HELD["en"]}
    finally:
        await client.close()
        runtime.retire(host)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "change"), [
    ("query", "current"), ("query", "direct_input"),
    ("plugin", "current"), ("plugin", "direct_input"),
    ("plugin", "session"), ("plugin", "reload"), ("plugin", "unregistered"),
])
async def test_reconnect_rechecks_role_before_replaying_frozen_receipt(monkeypatch, kind, change):
    from config.prompts.prompts_task_tools import QUERY_TOOL_NAME

    host = _confirmation_host(monkeypatch)
    plugin = kind == "plugin"
    if not plugin:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    host.input_mode = "audio"
    payload = {"value": "original"}
    handler = AsyncMock(return_value=payload)
    item = candidate(handler=handler) if plugin else ToolDefinition(
        QUERY_TOOL_NAME, "query", handler=handler, metadata={"source": "builtin"},
    )
    host.tool_registry.register(item)
    runtime.get_runtime(host)
    first, second = Socket(), Socket()
    first.send = AsyncMock(side_effect=ConnectionError("connection ended"))
    client, api = setup(monkeypatch, first, second)
    host.session = client
    client.set_tools([item])
    client.on_tool_call = host._make_tool_call_handler(client)
    await client.connect("test")
    conn = client.ws
    try:
        conn.dialogue.transcript({"delta": "check", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        args = {"title": "blue"} if plugin else {"question": "status"}
        call = dict(name=item.name, call_id="one", arguments=args)
        conn._function_call(SimpleNamespace(**call))
        tasks = tuple(client._tool_tasks)
        if plugin:
            await until(lambda: host.websocket.send_json.await_count or first.send.await_count)
            handler.assert_not_called()
            card = host.websocket.send_json.await_args.args[0]
            assert await action_confirm.answer(
                card["task_id"], {"question_id": card["question_id"], "choice": "yes"},
                {"Lan": host}, action_scope="scope",
            ) == "applied"
        with pytest.raises(ConnectionError, match="connection ended"):
            await asyncio.wait_for(asyncio.gather(*tasks), 2)
        first.send.assert_awaited_once()
        original = {"event_type": "function_result", "call_id": "one", "name": item.name,
                    "is_error": False, "result": {"value": "original"}}
        assert first.send.await_args.args[0] == original
        payload["value"] = "changed after failure"

        first.push("interaction.requires_reconnection")
        first.items.put_nowait(None)
        second.push("function_call", **call)
        repeated = await asyncio.wait_for(conn._next_event(), 2)
        assert conn.socket is second and not second.sent
        writable = conn._writable

        async def wait_for_socket():
            # Even a no-retry receipt belongs only to the original session and tool.
            if change != "current":
                runtime.interrupt(host, source="direct")
            if change == "session":
                host.session = object()
            elif change == "reload":
                host._reload_generation = getattr(host, "_reload_generation", 0) + 1
            elif change == "unregistered":
                host.tool_registry.unregister(item.name)
            return await writable()

        monkeypatch.setattr(conn, "_writable", wait_for_socket)
        conn._function_call(repeated)
        await asyncio.wait_for(asyncio.gather(*client._tool_tasks), 2)
        conn._function_call(repeated)
        assert not client._tool_tasks and not conn._unsent
        if plugin and change == "direct_input":
            assert second.sent == [{
                **original, "is_error": True, "result": {"error": "plugin_outcome_unknown", "retry": False},
            }]
        else:
            assert second.sent == ([original] if change == "current" else [])
        api.create.assert_awaited_once()
        handler.assert_awaited_once_with(args)
    finally:
        await client.close()
        runtime.retire(host)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "status", "outcome"), [
    ("accepted", 200, "applied"), ("received", 202, "pending"), ("stopped", 200, "applied"),
    ("answered", 200, "applied"), ("told", 200, "applied"), ("duplicate", 409, "not_taken"),
    ("missing_text", 504, "unknown"), ("ambiguous", 409, "not_taken"),
    ("no_capability", 409, "not_taken"), ("unreachable", 409, "not_taken"),
    ("lost", 504, "unknown"), ("unrecognized", 504, "unknown"), ("stop_failed", 504, "unknown"),
])
async def test_duplex_confirmation_requires_task_receipt(monkeypatch, kind, status, outcome):
    from main_routers import agent_router

    host = _confirmation_host(monkeypatch)
    host.input_mode = "audio"
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {"Lan": host})
    # The same localized text can accompany different business outcomes.
    data = None if kind in ("unreachable", "lost") else {"kind": kind, "text": "receipt", "success": True}
    if kind == "missing_text":
        data = {"kind": "accepted", "success": True}
    host._post_to_task_system = AsyncMock(return_value=(data, kind != "unreachable"))
    item = ToolDefinition("dispatch_task", "send task", handler=host._handle_dispatch_task_call,
                          metadata={"source": "builtin"})
    host.tool_registry.register(item)
    runtime.get_runtime(host)
    socket = Socket()
    host.session, _ = setup(monkeypatch, socket)
    client = host.session
    client.set_tools([item])
    client.on_tool_call = host._make_tool_call_handler(client)
    await client.connect("test")
    try:
        conn = client.ws
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        conn._function_call(SimpleNamespace(name=item.name, call_id="one", arguments={"task": "save"}))
        await until(lambda: host.websocket.send_json.await_count or socket.sent)
        host._post_to_task_system.assert_not_awaited()
        card = host.websocket.send_json.await_args.args[0]
        reply = await agent_router.proxy_commission_answer(
            card["task_id"], {"question_id": card["question_id"], "choice": "yes"}, action_scope="scope",
        )
        host._post_to_task_system.assert_awaited_once()
        if status == 200:
            assert reply == {"success": True, "applied": True}
        elif status == 202:
            assert getattr(reply, "status_code", 200) == status, reply
            assert json.loads(reply.body) == {"success": True, "applied": False, "pending": True}
        else:
            assert getattr(reply, "status_code", 200) == status, reply
            assert json.loads(reply.body)["detail"]["code"] == outcome
        await until(lambda: any(e["event_type"] == "function_result" for e in socket.sent))
        assert len([e for e in socket.sent if e["event_type"] == "function_result"]) == 1
    finally:
        await client.close()
        runtime.retire(host)


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", ["none", "stop", "turn", "close", "decline", "expire", "parallel", "sequential"])
async def test_duplex_real_manager_admits_plugin_only_after_click(monkeypatch, retire):
    host = _confirmation_host(monkeypatch)
    registry = host.tool_registry
    started, release = asyncio.Event(), asyncio.Event()
    writes = []

    async def save(args):
        started.set()
        await release.wait()
        writes.append(args)
        return "saved"

    handler = AsyncMock(side_effect=save)
    item = candidate(handler=handler)
    registry.register(item)
    runtime.get_runtime(host)
    socket = Socket()
    host.session, _ = setup(monkeypatch, socket)
    client = host.session
    client.set_tools([item])
    client.on_tool_call = host._make_tool_call_handler(client)
    await client.connect("test")
    try:
        conn = client.ws
        conn.dialogue.transcript({"delta": "save", "start_ms": 0, "end_ms": 1}, user=True)
        await conn.dialogue.commit_input()
        request = SimpleNamespace(name="save", call_id="one", arguments={"title": "blue"})
        conn._function_call(request)
        await until(lambda: host.websocket.send_json.await_count or socket.sent)
        handler.assert_not_called()
        assert not host._turn_acted_through_tools
        card = host.websocket.send_json.await_args.args[0]
        await client.stream_audio(b"\x00\x11" * 1600)
        assert socket.sent and not any(e["event_type"] == "function_result" for e in socket.sent)
        if retire in ("decline", "expire", "parallel", "sequential"):
            async def reject():
                return await action_confirm.answer(
                    card["task_id"], {"question_id": card["question_id"], "choice": "no"},
                    {"Lan": host}, action_scope="scope",
                )

            def receipts():
                return {e["call_id"]: e for e in socket.sent if e["event_type"] == "function_result"}

            if retire == "parallel":
                conn._function_call(SimpleNamespace(name="save", call_id="two", arguments={"title": "red"}))
                await until(lambda: "two" in receipts())
            if retire == "expire":
                action_confirm._open[card["task_id"]].deadline = 0
                assert await reject() == "not_taken"
            else:
                assert await reject() == "declined"
            await until(lambda: "one" in receipts())
            if retire == "sequential":
                conn._function_call(SimpleNamespace(name="save", call_id="two", arguments={"title": "red"}))
                await until(lambda: "two" in receipts())
            handler.assert_not_called()
            assert not conn._unsent
            assert receipts()["one"]["is_error"] is True
            assert receipts()["one"]["result"] == {"error": "action_not_confirmed", "retry": False}
            if retire in ("parallel", "sequential"):
                assert receipts()["two"]["is_error"] is True
                assert receipts()["two"]["result"] == {"error": "one_confirmation_per_turn", "retry": False}
            return

        answer = asyncio.create_task(action_confirm.answer(
            card["task_id"], {"question_id": card["question_id"], "choice": "yes"},
            {"Lan": host}, action_scope="scope",
        ))
        await asyncio.wait_for(started.wait(), 2)
        if retire == "stop":
            conn.interrupt()
        elif retire == "turn":
            client.note_user_turn_started()
        elif retire == "close":
            await client.close()
        if retire != "none":
            await until(lambda: not client._tool_tasks)
        release.set()
        outcome = await asyncio.wait_for(answer, 2)
        if retire != "none":
            assert not writes
            assert outcome == "unknown"
            assert not any(e["event_type"] == "function_result" for e in socket.sent)
            return
        assert outcome == "applied"
        assert writes == [{"title": "blue"}]
        conn._function_call(request)
        await until(lambda: not client._tool_tasks)
        handler.assert_awaited_once_with({"title": "blue"})
        replies = [e for e in socket.sent if e["event_type"] == "function_result"]
        assert len(replies) == 1 and not replies[0]["is_error"]
        # A second distinct write cannot reuse the first click.
        conn._function_call(SimpleNamespace(name="save", call_id="two", arguments={"title": "red"}))
        await until(lambda: not client._tool_tasks)
        replies = [e for e in socket.sent if e["event_type"] == "function_result"]
        assert replies[-1]["call_id"] == "two"
        assert replies[-1]["result"] == {"error": "one_confirmation_per_turn", "retry": False}
        handler.assert_awaited_once_with({"title": "blue"})
    finally:
        await client.close()
        runtime.retire(host)


def test_only_builtin_queries_can_skip_confirmation():
    from main_logic.duplex_tools import _direct
    from main_logic.core.tool_calling import TOOLKIT_TOOL_NAME
    from tests.unit.test_core_reply_and_tool_dispatch import _host

    host = _host()
    host.tool_registry = ToolRegistry()
    for name, args, expected in [
        ("recall_memory", {}, True), ("query_tasks", {}, True), ("query_public_knowledge", {}, True),
        (TOOLKIT_TOOL_NAME, {"component": "music", "action": "status"}, True),
        (TOOLKIT_TOOL_NAME, {"component": "music", "action": "stop"}, False),
        ("self_settings", {"action": "list"}, True), ("self_settings", {"action": "get"}, True),
        ("self_settings", {"action": " GET "}, True), ("self_settings", {"action": " List "}, True),
        ("self_settings", {"action": " SET "}, False), ("self_settings", {"action": " UNDO "}, False),
        ("self_settings", {"action": "set"}, False), ("self_settings", {"action": "undo"}, False),
        ("dispatch_task", {"task": "write"}, False),
        ("ask_task_agent", {"target": "group", "question": "what"}, True),
    ]:
        tool = candidate(name, source="builtin", handler=AsyncMock())
        host.tool_registry.register(tool, replace=True)
        assert _direct(host, tool, args) is expected
        assert not _direct(host, candidate(name), args)


@pytest.mark.asyncio
async def test_late_card_retry_never_overrides_a_later_delivered_summary():
    from tests.unit.test_core_task_outcome_coordinator import _FakeWS
    from tests.unit.test_proactive_sm_integration import _make_mgr

    manager = _make_mgr()
    manager.websocket = _FakeWS()
    manager.commit_task_outcome = AsyncMock(side_effect=[False, True, True])
    coord = manager.task_outcome_coordinator
    for key in ("old", "new"):
        card = {"_callback_delivery_id": key, "_task_outcome_block": {"type": "task_outcome"},
                "task_id": "one", "_duplex_card_role": ("Lan", "uid"), "summary": key}
        coord.track_callback(card)
        await coord.commit_callback(card, mode="standalone")
    assert coord.duplex_cards["one"]["summary"] == "new"
    assert "old" in coord.pending_commits
    await coord.flush_pending_commits()
    assert coord.duplex_cards["one"]["summary"] == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("consume", [False, True])
async def test_untracked_old_delivery_cannot_reintroduce_a_superseded_summary(consume):
    from tests.unit.test_proactive_sm_integration import _make_mgr
    from main_logic.core.task_outcome import _MAX_TRACKED_CALLBACKS

    manager = _make_mgr()
    manager.commit_task_outcome = AsyncMock(return_value=True)
    coord = manager.task_outcome_coordinator

    def track(task, key):
        cb = {"_callback_delivery_id": key, "_task_outcome_block": {"type": "task_outcome"},
              "task_id": task, "_duplex_card_role": ("Lan", "uid"), "summary": key}
        coord.track_callback(cb)
        return cb

    old = track("one", "old")
    for i in range(_MAX_TRACKED_CALLBACKS):
        track(str(i), f"filler-{i}")
    assert "old" not in coord.tracked_callbacks and "old" not in coord.pending_commits
    new = track("one", "new")
    await coord.commit_callback(new, mode="standalone")
    assert coord.duplex_cards["one"]["summary"] == "new"
    if consume:
        coord.duplex_cards.clear()
    await coord.commit_callback(old, mode="standalone")
    assert coord.duplex_cards.get("one", {}).get("summary") == (None if consume else "new")
