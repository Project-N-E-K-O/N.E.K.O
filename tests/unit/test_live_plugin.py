"""A voice model's guess never dispatches a plugin without the local confirmation."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import live_plugin
from main_logic.role_runtime import action_confirm, composition, runtime
from main_logic.tool_calling import ToolDefinition, ToolRegistry
from tests.unit.test_live_utterance import _bootstrap
from tests.unit.test_voice_live_sessions import Socket, caption, delegation

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}


def candidate(name="save", source="plugin:notes", handler=None):
    return ToolDefinition(name, "note", SCHEMA, handler=handler, metadata={"source": source})


def test_model_limits_and_no_keyword_gate():
    from utils.tokenize import count_tokens

    oversized = candidate()
    oversized.description = "a " * 6000
    tools, prompt = live_plugin._shortlist(
        "totally unrelated", [oversized] + [candidate(str(i)) for i in range(30)],
        input_budget=live_plugin.PLUGIN_INPUT_MAX_TOKENS,
    )
    assert len(tools) == 8 and oversized not in tools
    assert count_tokens(prompt) + count_tokens(live_plugin._INSTRUCTIONS) <= 1500
    assert live_plugin._decode('{"index":0,"arguments":{"title":"a"}}', tools)[0] is tools[0]
    for invalid in ("null", "not JSON", "[]", '{"index":0,"arguments":{}}',
                    '{"index":0,"arguments":{"title":42}}',
                    '{"index":8,"arguments":{"title":"b"}}', '{"index":true,"arguments":{"title":"b"}}',
                    '{"index":1,"arguments":{"title":"b","extra":1}}', "a " * 500):
        assert live_plugin._decode(invalid, tools) is None

def test_enum_without_type_keeps_booleans_separate_from_numbers():
    tool = candidate()
    tool.parameters = {"properties": {"n": {"enum": [1, False]}}}
    for arg, accepted in (("true", False), ("0", False), ("1", True), ("false", True)):
        raw = '{"index":0,"arguments":{"n":' + arg + '}}'
        assert bool(live_plugin._decode(raw, [tool])) is accepted


@pytest.mark.asyncio
@pytest.mark.parametrize("allow", [False, True])
async def test_one_model_call_at_most_and_quota(monkeypatch, allow):
    from utils import config_manager, llm_client

    monkeypatch.delenv("NEKO_OFFLINE_REVIEW", raising=False)
    manager = SimpleNamespace(
        aget_model_api_config=AsyncMock(return_value={"model": "agent", "api_key": "synthetic"}),
        aconsume_agent_daily_quota=AsyncMock(return_value=(allow, {})),
    )
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **_: manager)
    llm = AsyncMock()
    llm.__aenter__.return_value = llm
    llm.ainvoke.return_value = SimpleNamespace(content='{"index":0,"arguments":{"title":"test"}}')
    factory = AsyncMock(return_value=llm)
    monkeypatch.setattr(llm_client, "create_chat_llm_async", factory)
    # An oversized request cannot become a partial command or consume quota.
    assert await live_plugin._select("a " * 3000, [candidate()], lambda: True) is None
    manager.aget_model_api_config.assert_not_awaited()
    manager.aconsume_agent_daily_quota.assert_not_awaited()
    factory.assert_not_called()
    result = await live_plugin._select("note", [candidate()], lambda: True)
    assert (result is not None) == allow
    assert llm.ainvoke.await_count == int(allow)
    manager.aget_model_api_config.assert_awaited_once_with("agent")
    assert factory.await_args.kwargs["max_completion_tokens"] == 300
    assert factory.await_args.kwargs["max_retries"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "yes", "no", "changed", "replaced", "closed", "chat", "disabled", "off",
    "after_reply", "after_action", "new_input", "overtaken", "next_offer",
])
async def test_local_confirmation_owns_exact_one_plugin_call(monkeypatch, case):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0" if case == "off" else "1")
    monkeypatch.setenv("NEKO_OPENAI_LIVE_PLUGINS", "0" if case == "disabled" else "1")
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(composition, "install", lambda owner: None)
    sock = Socket()
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=sock))
    host, client = _bootstrap("openai", "gpt-live-1.2", "wss://api.openai.com/v1/realtime")
    host.character_basic_config = {"synthetic": {"_reserved": {"character_uid": "a" * 32}}}
    host.user_language = "en"
    host.websocket = AsyncMock(_neko_action_scope="scope")
    host._turn_provisional_acts = set()
    host._turn_acted_through_tools = False
    # What the turn end also reads for the hold on dispatch after an external chat answered.
    host._asked_external_this_input = lambda: False
    host._last_said_at = 0.0
    host.tool_registry = registry = ToolRegistry()
    plugin = AsyncMock(return_value="saved")
    item = candidate(handler=plugin)
    registry.register(item)
    client.on_tool_call = registry.execute
    runtime.get_runtime(host)
    choose = AsyncMock(return_value=(item, '{"title":"blue"}', 'plugin:notes / save\n{"title":"blue"}'))
    monkeypatch.setattr(live_plugin, "_select", choose)
    client.on_live_intent = AsyncMock(return_value="chat" if case == "chat" else "plugin")
    client.on_live_delegation = AsyncMock(return_value=None)
    await client.connect("persona")
    try:
        live = client.ws
        await live.handle(caption("save my note"))
        await live.dialogue.commit_input()
        if case in ("after_reply", "after_action", "new_input"):
            from main_logic.core.turn import TurnMixin

            host._turn_toolkit_outcomes = []
            host._turn_acted_through_tools = case == "after_action"
            assert TurnMixin._close_turn_tool_state(host) == (case == "after_action")
            if case == "new_input":
                host._user_turn_serial += 1
        await live.handle(delegation("one"))
        await live.handle(delegation("one"))
        await asyncio.gather(*live.pending)
        await asyncio.sleep(0)
        plugin.assert_not_called()
        assert "tools" not in sock.sent[0]["session"]
        if case in ("chat", "disabled", "off", "after_action", "new_input"):
            choose.assert_not_called()
            host.websocket.send_json.assert_not_called()
            return
        choose.assert_awaited_once()
        if case == "after_reply":
            assert not host._turn_provisional_acts
        card = host.websocket.send_json.await_args.args[0]
        assert "blue" in card["question"]["question"]
        if case in ("overtaken", "next_offer"):
            from main_logic.core.turn import TurnMixin

            host._activity_tracker = Mock()
            host._turn_toolkit_outcomes = []
            runtime.interrupt(host)
            TurnMixin._note_user_turn(host, text="another request")
            if case == "next_offer":
                assert await client.capture_live_plugin()("another request", lambda: True)
                await asyncio.sleep(0)
                frames = [a.args[0] for a in host.websocket.send_json.await_args_list if a.args[0].get("question")]
                assert len(frames) == 2
                assert frames[0]["question_id"] != frames[1]["question_id"]
                plugin.assert_not_called()
                return
            assert not TurnMixin._close_turn_tool_state(host)
            assert getattr(host, "_last_live_action_serial", None) != host._user_turn_serial
            assert not host._turn_provisional_acts
            return
        if case == "changed":
            await live.handle(caption("cancel", 500))
        elif case == "replaced":
            registry.register(candidate(handler=Mock()), replace=True)
        elif case == "closed":
            await client.close()

        async def answer(choice):
            payload = {"question_id": card["question_id"], "choice": choice}
            return await action_confirm.answer(
                card["task_id"], payload, {host.lanlan_name: host}, action_scope="scope",
            )

        result = await answer("no" if case == "no" else "yes")
        assert (result == "applied") == (case in ("yes", "after_reply"))
        assert await answer("yes") == "not_taken"
        if case in ("yes", "after_reply"):
            plugin.assert_awaited_once_with({"title": "blue"})
            assert json.loads(sock.sent[-1]["content"]) == {"tool": "save", "ok": True, "result": "saved"}
        else:
            plugin.assert_not_called()
    finally:
        await client.close()
        await runtime.close_all([host])


@pytest.mark.asyncio
async def test_registration_to_original_window_confirmation_and_host_dispatch(monkeypatch):
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.tool_calling import ToolResult
    from main_routers import tool_router

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_OPENAI_LIVE_PLUGINS", "1")
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(composition, "install", lambda owner: None)
    sock = Socket()
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=sock))
    host, client = _bootstrap("openai", "gpt-live-1.2", "wss://api.openai.com/v1/realtime")
    host.character_basic_config = {"synthetic": {"_reserved": {"character_uid": "a" * 32}}}
    host.websocket = AsyncMock(_neko_action_scope="scope")
    host.pending_session = None
    host.user_language = "en"
    host._turn_provisional_acts = set()
    host._turn_acted_through_tools = host._turn_has_spoken = False
    host.current_speech_id = ""
    host._push_focus_thinking = None
    host._tool_sync_lock = asyncio.Lock()
    host._tool_dispatch = None
    for name in ("_make_tool_call_handler", "_on_tool_call",
                 "register_tool_and_sync", "_sync_tools_to_active_session"):
        setattr(host, name, getattr(ToolCallingMixin, name).__get__(host))
    host._is_screen_toolkit_call = ToolCallingMixin._is_screen_toolkit_call

    async def deliver(call, metadata):
        assert metadata["source"] == "plugin:notes"
        assert call.provider_meta["live_confirmation"] == ("service", "registration")
        assert call.provider_meta["live_role"] == host.lanlan_name
        return ToolResult(call.call_id, call.name, "saved")

    plugin = AsyncMock(side_effect=deliver)
    host.tool_registry = ToolRegistry(remote_dispatcher=plugin)
    runtime.get_runtime(host)
    monkeypatch.setattr(tool_router, "_resolve_target_managers", lambda _: [host])
    monkeypatch.setattr(tool_router, "_ensure_dispatcher_bound", lambda _: None)
    monkeypatch.setattr(tool_router, "_remote_tool_ledger", {})
    request = tool_router.ToolRegisterRequest(
        name="save", source="plugin:notes", description="save a note", role="synthetic",
        parameters=SCHEMA, callback_url="http://127.0.0.1:48912/api/llm-tools/callback/notes/save",
        host_instance_id="service", host_pid=123, host_process_started_at=1,
        registration_id="registration", live_confirmation=True,
    )
    client.on_live_intent = AsyncMock(return_value="plugin")

    async def select(text, tools, valid):
        assert valid()
        return live_plugin._decode('{"index":0,"arguments":{"title":"one"}}', tools)

    monkeypatch.setattr(live_plugin, "_select", select)
    await client.connect("test")
    try:
        assert (await tool_router.register_tool(request))["affected_roles"] == ["synthetic"]
        await client.ws.handle(caption("save one"))
        await client.ws.dialogue.commit_input()
        await asyncio.gather(*client.ws.pending)
        await asyncio.sleep(0)
        frame = host.websocket.send_json.await_args.args[0]
        payload = {"question_id": frame["question_id"], "choice": "yes"}
        managers = {"synthetic": host}
        answer = action_confirm.answer
        assert await answer(frame["task_id"], payload, managers, action_scope="other") == "not_taken"
        plugin.assert_not_called()
        assert await answer(frame["task_id"], payload, managers, action_scope="scope") == "applied"
        plugin.assert_awaited_once()
        assert plugin.await_args.args[0].arguments == {"title": "one"}
        assert await answer(frame["task_id"], payload, managers, action_scope="scope") == "not_taken"
        assert host._turn_acted_through_tools is True
        assert sock.sent[-1]["type"] == "session.commentary.append"
    finally:
        await client.close()
        await runtime.close_all([host])


@pytest.mark.parametrize(("value", "accepted"), [('"one"', True), ("null", True), ("0", False), ("true", False)])
def test_plugin_candidate_accepts_nullable_schema(value, accepted):
    item = candidate()
    item.parameters = {"type": "object", "properties": {"title": {"type": ["string", "null"]}}}
    raw = '{"index":0,"arguments":{"title":' + value + '}}'
    assert (live_plugin._decode(raw, [item]) is not None) == accepted
