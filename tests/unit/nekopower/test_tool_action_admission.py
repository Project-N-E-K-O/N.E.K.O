"""Admission at the normal registry boundary with synthetic task and plugin receipts."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from config.prompts.prompts_task_tools import DISPATCH_TOOL_NAME, QUERY_TOOL_NAME, TASK_TOOL_UNCERTAIN
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.role_runtime import actions
from main_logic.role_runtime.execution import tool_action
from main_logic.role_runtime.runtime import interrupt
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    mgr = ToolCallingMixin()
    mgr.lanlan_name = "Test"
    mgr.character_basic_config = {"Test": {"_reserved": {"character_uid": "d" * 32}}}
    mgr.session = object()
    mgr.input_mode = "text"
    mgr.user_language = "en"
    mgr.tool_registry = ToolRegistry()
    mgr._is_agent_enabled = mgr._nekopower_master_on = lambda: True
    mgr._register_task_tools()
    mgr._post_to_task_system = AsyncMock(return_value=({"kind": "accepted", "text": "filed"}, True))
    return mgr


@pytest.fixture
def outcomes(monkeypatch):
    seen = []
    finish = actions.Ticket.finish

    def record(ticket, outcome):
        seen.append((ticket.capability, outcome))
        finish(ticket, outcome)

    monkeypatch.setattr(actions.Ticket, "finish", record)
    return seen


def dispatch(manager, key="dispatch-a", task="file A"):
    call = ToolCall(DISPATCH_TOOL_NAME, {"task": task}, key)
    return manager._make_tool_call_handler(manager.session)(call)


@pytest.mark.parametrize("kind, outcome", [
    ("accepted", "accepted"), ("received", "accepted"), ("told", "accepted"),
    ("answered", "accepted"), ("stopped", "done"),
    ("stop_failed", "failed"), ("no_capability", "failed"),
])
async def test_dispatch_tracks_the_first_receipt_only(manager, outcomes, kind, outcome):
    manager._post_to_task_system.return_value = ({"kind": kind, "text": "native receipt"}, True)
    assert (await dispatch(manager)).output == "native receipt"
    assert outcomes == [(DISPATCH_TOOL_NAME, outcome)]
    assert tool_action.get() is None
    await dispatch(manager)
    assert manager._post_to_task_system.await_count == (2 if outcome == "failed" else 1)


@pytest.mark.parametrize("enabled", [True, False])
async def test_uncertain_delivery_is_not_success_or_an_invitation_to_replay(manager, outcomes, monkeypatch, enabled):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    manager._post_to_task_system.side_effect = [
        (None, True),
        ({"kind": "accepted", "text": "filed"}, True),
    ]
    assert (await dispatch(manager)).output == TASK_TOOL_UNCERTAIN["en"]
    replay = await dispatch(manager)
    if enabled:
        assert manager._post_to_task_system.await_count == 1
        assert replay.output == TASK_TOOL_UNCERTAIN["en"]
        assert outcomes == [(DISPATCH_TOOL_NAME, "unknown")]
        interrupt(manager)
        assert (await dispatch(manager)).output == "filed"
    else:
        assert replay.output == "filed"
        assert outcomes == []
    assert manager._post_to_task_system.await_count == 2


async def test_task_in_flight_does_not_block_an_independent_action_or_query(manager, outcomes):
    entered = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def post(path, body):
        seen.append((path, body["text"]))
        if len(seen) == 1:
            entered.set()
            await release.wait()
        return {"kind": "accepted", "text": "filed"}, True

    manager._post_to_task_system.side_effect = post
    first = asyncio.create_task(dispatch(manager))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert (await dispatch(manager)).output != "filed"
        assert (await dispatch(manager, "dispatch-b", "file B")).output == "filed"
        await manager._on_tool_call(ToolCall(QUERY_TOOL_NAME, {"question": "status"}, "query"))
        assert outcomes == [(DISPATCH_TOOL_NAME, "accepted")]
    finally:
        release.set()
        await first
    assert seen == [
        ("/nekopower/dispatch", "file A"), ("/nekopower/dispatch", "file B"),
        ("/nekopower/query", "status"),
    ]
    interrupt(manager)
    assert (await dispatch(manager)).output == "filed"
    assert len(seen) == 4


@pytest.mark.parametrize("key", ["", "call_0"])
async def test_missing_or_positional_id_does_not_alias_independent_calls(manager, key):
    await dispatch(manager, key)
    await dispatch(manager, key, "file B")
    assert manager._post_to_task_system.await_count == 2


@pytest.mark.parametrize("change", ["session", "input", "reload"])
async def test_task_ownership_is_captured_before_waiting(manager, change):
    async def wait(_):
        if change == "session":
            manager.session = object()
        elif change == "input":
            interrupt(manager)
        else:
            manager._reload_generation = 1

    manager._push_focus_thinking = wait
    assert (await dispatch(manager)).is_error
    manager._post_to_task_system.assert_not_awaited()
    assert not getattr(manager, "_turn_acted_through_tools", False)
    assert not manager._turn_provisional_acts


async def test_dispatch_cancelled_while_waiting_for_receipt_suppresses_replay(manager, outcomes):
    posted = asyncio.Event()

    async def wait_for_receipt(path, body):
        posted.set()
        await asyncio.Event().wait()

    manager._post_to_task_system.side_effect = wait_for_receipt
    first = asyncio.create_task(dispatch(manager))
    try:
        await asyncio.wait_for(posted.wait(), 1)
    finally:
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

    manager._post_to_task_system.side_effect = None
    replay = await dispatch(manager)
    assert manager._post_to_task_system.await_count == 1
    assert replay.output == TASK_TOOL_UNCERTAIN["en"]
    assert outcomes == [(DISPATCH_TOOL_NAME, "unknown")]


async def test_dispatch_cancelled_before_post_can_retry(manager, outcomes):
    manager._push_focus_thinking = AsyncMock(side_effect=[asyncio.CancelledError(), None])
    with pytest.raises(asyncio.CancelledError):
        await dispatch(manager)
    manager._post_to_task_system.assert_not_awaited()
    assert tool_action.get() is None
    assert (await dispatch(manager)).output == "filed"
    assert outcomes == [(DISPATCH_TOOL_NAME, "accepted")]


async def test_dispatch_confirmed_not_delivered_can_retry(manager, outcomes):
    manager._post_to_task_system.side_effect = [
        (None, False),
        ({"kind": "accepted", "text": "filed"}, True),
    ]
    assert (await dispatch(manager)).output != "filed"
    assert tool_action.get() is None
    assert (await dispatch(manager)).output == "filed"
    assert outcomes == [(DISPATCH_TOOL_NAME, "failed"), (DISPATCH_TOOL_NAME, "accepted")]


async def test_plugin_receipt_is_per_real_invocation_and_released_on_failure(manager, outcomes):
    handler = AsyncMock(side_effect=[asyncio.CancelledError(), {"is_error": True}, "ok", "second"])
    manager.tool_registry.register(ToolDefinition(
        name="score", description="Fixture", handler=handler, metadata={"source": "plugin:fixture"},
    ))

    def score(key="one"):
        return manager._on_tool_call(ToolCall("score", {}, key))

    with pytest.raises(asyncio.CancelledError):
        await score()
    assert (await score()).is_error
    assert (await score()).output == "ok"
    assert (await score()).is_error
    assert (await score("two")).output == "second"
    assert handler.await_count == 4
    assert [outcome for _, outcome in outcomes] == ["failed", "failed", "done", "done"]


async def test_main_and_post_turn_dispatch_share_the_active_commission(manager, tmp_path, monkeypatch):
    """The two routes have different source refs. Share TaskBrain's actual ledger."""
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, pick_plugin, wait_status
    from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin

    # This test exercises handoff, not tokenization. Never fetch an encoder.
    monkeypatch.setattr("utils.tokenize._get_encoder", lambda *args, **kwargs: None)
    release = asyncio.Event()

    async def slow(_):
        await release.wait()
        return finish({"reply": "sunny"})

    server = FakePluginServer.install(monkeypatch)
    server.add_plugin(plugin(
        "weather", "Weather", [entry("today", "Today's weather", llm_result_fields=[])], keywords=["天气", "weather"],
    ), today=slow)
    task = "查一下上海的天气"
    manager._latest_user_utterance = "上海天气"
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "task": task}],
        fine=[pick_plugin("weather", "today")],
    )
    host = make_host(tmp_path, server, decision_llm=llm)

    async def forward(path, body):
        assert path == "/nekopower/dispatch"
        receipt = await host.dispatch(
            body["text"], lanlan_name=body["lanlan_name"], user_text=body["user_text"],
            source_message_ref="conversation_input:" + "a" * 32,
        )
        return {"kind": receipt.kind, "text": receipt.commission_id}, True

    manager._post_to_task_system.side_effect = forward
    try:
        result = await dispatch(manager, task=task)
        await wait_status(host, result.output, "working")
        check = await host.check_turn(
            lanlan_name=manager.lanlan_name, user_text=manager._latest_user_utterance,
            reply_text="我去查一下", external_intent=0.8, source_message_ref="chat_original:" + "b" * 32,
        )
        assert check.receipt.kind == "duplicate"
        assert check.receipt.commission_id == result.output
        release.set()
        await wait_status(host, result.output, "done")
        assert len(await host.ledger.select()) == len(server.calls) == 1
    finally:
        release.set()
        await host.shutdown()
