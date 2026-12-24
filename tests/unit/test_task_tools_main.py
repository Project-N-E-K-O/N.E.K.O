"""Main-service side of NekoPower: the two task tools and the check of a turn.

The agent process is stood in for by an ``httpx.MockTransport`` (the task
tools) and by a recorded call (the turn check). Nothing here calls a model:
a task tool is one request to the agent process, and whether a turn is worth
a model call is decided over there.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
from queue import Queue
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from config import TOOL_SERVER_PORT
from config.nekopower_settings import ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS, TASK_TOOL_TIMEOUT_SECONDS
from config.prompts.prompts_nekopower_enable import ENABLE_NEKOPOWER_TOOL_NAME
from config.prompts.prompts_task_tools import (
    ASK_TOOL_DESCRIPTION,
    ASK_TOOL_DISPATCH_HELD,
    ASK_TOOL_NAME,
    ASK_TOOL_NO_ANSWER_IN_TIME,
    ASK_TOOL_UNREACHABLE,
    DISPATCH_TOOL_DESCRIPTION,
    DISPATCH_TOOL_NAME,
    QUERY_TOOL_DESCRIPTION,
    QUERY_TOOL_NAME,
    TASK_TOOL_EMPTY,
    TASK_TOOL_QUERY_UNREACHABLE,
    TASK_TOOL_UNCERTAIN,
    TASK_TOOL_UNREACHABLE,
)
from main_logic import cross_server, public_knowledge
from main_logic.core._shared import logger as core_logger
from main_logic.core.notify import NotifyMixin
from main_logic.core.proactive import ProactiveMixin
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.core.turn import TurnMixin
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry

pytestmark = pytest.mark.unit


class _Manager(ToolCallingMixin, TurnMixin, NotifyMixin):
    """The mixins under test, without the session manager's ``__init__``."""

    update_agent_flags = ProactiveMixin.update_agent_flags


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    # The dispatch hold compares when she last said something with when the answer came back,
    # strictly: on a coarse clock two readings in a row can be equal. The two modules that read
    # it get a clock that never gives the same reading twice (the real one, nudged forward).
    import time as real_time

    class _Clock:
        last = 0.0

        def __getattr__(self, name):
            return getattr(real_time, name)

        def monotonic(self) -> float:
            _Clock.last = max(real_time.monotonic(), _Clock.last + 1e-6)
            return _Clock.last

    monkeypatch.setattr("main_logic.core.tool_calling.time", _Clock())
    monkeypatch.setattr("main_logic.core.turn.time", _Clock())
    public_knowledge.reset_for_tests()
    monkeypatch.setattr(public_knowledge, "_next_check_at", float("inf"))
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    yield
    public_knowledge.reset_for_tests()


def _manager(*, lang: str = "zh", **flags: bool) -> _Manager:
    manager = object.__new__(_Manager)
    manager.user_language = lang
    manager.lanlan_name = "Lan"
    manager.input_mode = "text"
    manager.memory_server_port = 48912
    manager.current_speech_id = "speech-1"
    manager.tool_registry = ToolRegistry()
    manager.agent_flags = {
        "agent_enabled": True,
        "computer_use_enabled": False,
        "browser_use_enabled": False,
        "user_plugin_enabled": True,
        **flags,
    }
    manager.sync_message_queue = Queue()
    manager.fired = []
    manager._fire_task = lambda coro: (manager.fired.append(coro.__qualname__), coro.close())
    manager.synced = 0

    async def _sync(**_kwargs):
        manager.synced += 1

    manager._sync_tools_to_active_session = _sync
    manager.bubble = []

    async def _bubble(active, **_kwargs):
        manager.bubble.append(active)

    manager._push_focus_thinking = _bubble
    return manager


class _AgentProcess:
    """Stands in for the agent process behind the shared internal client."""

    def __init__(self, handler):
        self.requests: list[dict] = []
        self.timeouts: list[float] = []

        def record(request: httpx.Request) -> httpx.Response:
            request.read()
            self.requests.append({"url": str(request.url), "body": json.loads(request.content)})
            return handler(request)

        self._client = httpx.AsyncClient(transport=httpx.MockTransport(record))

    async def post(self, url, **kwargs):
        self.timeouts.append(kwargs.get("timeout"))
        return await self._client.post(url, **kwargs)


@pytest.fixture
def logged():
    """Messages the session manager's own logger wrote (it does not reach caplog)."""
    messages: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(record.getMessage())

    handler = _Collect(level=logging.DEBUG)
    core_logger.addHandler(handler)
    try:
        yield messages
    finally:
        core_logger.removeHandler(handler)


@pytest.fixture
def agent_process(monkeypatch):
    def install(handler):
        process = _AgentProcess(handler)
        monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: process)
        return process

    return install


# ---------------------------------------------------------------------------
# Whether NekoPower is on for a session
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({"agent_enabled": True, "user_plugin_enabled": True}, True),
        ({"agent_enabled": True, "user_plugin_enabled": False, "computer_use_enabled": True}, True),
        ({"agent_enabled": True, "user_plugin_enabled": False, "browser_use_enabled": True}, True),
        # The master switch alone is enough: the task agent starts with it.
        ({"agent_enabled": True, "user_plugin_enabled": False}, True),
        ({"agent_enabled": True, "user_plugin_enabled": False, "computer_use_enabled": False, "browser_use_enabled": False}, True),
        # A capability switch left on under a master switch that is off.
        ({"agent_enabled": False, "user_plugin_enabled": True, "computer_use_enabled": True}, False),
    ],
)
def test_nekopower_is_on_with_the_master_switch_alone(flags, expected):
    assert _manager(**flags)._is_agent_enabled() is expected


# ---------------------------------------------------------------------------
# Registering the two tools
# ---------------------------------------------------------------------------


def test_both_tools_are_registered_in_the_session_language_while_nekopower_is_on():
    manager = _manager(lang="zh-TW")

    manager._register_builtin_tools()

    dispatch = manager.tool_registry.get(DISPATCH_TOOL_NAME)
    query = manager.tool_registry.get(QUERY_TOOL_NAME)
    ask = manager.tool_registry.get(ASK_TOOL_NAME)
    assert dispatch.description == DISPATCH_TOOL_DESCRIPTION["zh-TW"] != DISPATCH_TOOL_DESCRIPTION["zh"]
    assert query.description == QUERY_TOOL_DESCRIPTION["zh-TW"]
    assert ask.description == ASK_TOOL_DESCRIPTION["zh-TW"] != ASK_TOOL_DESCRIPTION["zh"]
    assert dispatch.metadata == query.metadata == ask.metadata == {"source": "builtin"}
    assert manager.tool_registry.get("recall_memory") is not None


def test_a_session_without_nekopower_does_not_carry_the_tools():
    manager = _manager(agent_enabled=False)

    manager._register_builtin_tools()

    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is None
    assert manager.tool_registry.get(QUERY_TOOL_NAME) is None
    assert manager.tool_registry.get(ASK_TOOL_NAME) is None
    # The other built-in tool is not affected by the switch.
    assert manager.tool_registry.get("recall_memory") is not None


def test_registering_reports_a_change_only_when_there_is_one():
    manager = _manager()

    assert manager._register_task_tools() is True
    assert manager._register_task_tools() is False
    manager.user_language = "en"
    assert manager._register_task_tools() is True
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME).description == DISPATCH_TOOL_DESCRIPTION["en"]
    manager.agent_flags["agent_enabled"] = False
    assert manager._register_task_tools() is True
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is None
    assert manager._register_task_tools() is False


def test_a_tool_of_another_source_holding_the_name_is_left_alone():
    manager = _manager()
    theirs = ToolDefinition(name=DISPATCH_TOOL_NAME, description="a plugin's own", parameters={}, metadata={"source": "plugin"})
    manager.tool_registry.register(theirs, replace=True)

    manager._register_task_tools()
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is theirs
    assert manager.tool_registry.get(QUERY_TOOL_NAME).metadata == {"source": "builtin"}

    manager.agent_flags["agent_enabled"] = False
    manager._register_task_tools()
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is theirs
    assert manager.tool_registry.get(QUERY_TOOL_NAME) is None


def test_a_switch_change_reaches_the_live_session_once():
    manager = _manager(agent_enabled=False)
    manager._register_builtin_tools()

    manager.update_agent_flags({"agent_enabled": True})
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is not None
    assert manager.fired == ["_manager.<locals>._sync"]

    # The same switches again: nothing to send to the session.
    manager.update_agent_flags({"agent_enabled": True})
    assert len(manager.fired) == 1

    # With the master switch on, a capability switch going off changes nothing for the session.
    manager.update_agent_flags({"user_plugin_enabled": False})
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is not None
    assert len(manager.fired) == 1

    manager.update_agent_flags({"agent_enabled": False})
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is None
    assert manager.tool_registry.get(ASK_TOOL_NAME) is None
    assert len(manager.fired) == 2


def test_the_switch_that_disables_every_built_in_tool_covers_these_two(monkeypatch):
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")
    manager = _manager()

    manager._register_builtin_tools()

    assert manager.tool_registry.names() == []


def test_that_switch_holds_when_a_switch_update_registers_them_directly(monkeypatch):
    manager = _manager(agent_enabled=False)
    manager._register_builtin_tools()
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")

    manager.update_agent_flags({"agent_enabled": True})

    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is None
    assert manager.tool_registry.get(QUERY_TOOL_NAME) is None
    # The one change synced is enable_nekopower going away, offered while the master
    # switch was off (#4155): not a task tool coming in.
    assert manager.tool_registry.get(ENABLE_NEKOPOWER_TOOL_NAME) is None
    assert len(manager.fired) == 1


def test_the_switch_set_later_takes_the_two_tools_out_again(monkeypatch):
    manager = _manager()
    manager._register_builtin_tools()
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is not None
    assert manager.tool_registry.get(QUERY_TOOL_NAME) is not None
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")

    assert manager._register_task_tools() is True
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is None
    assert manager.tool_registry.get(QUERY_TOOL_NAME) is None


def test_a_status_push_that_changes_nothing_registers_nothing_again():
    manager = _manager()
    manager._register_builtin_tools()
    before = (manager.tool_registry.get(DISPATCH_TOOL_NAME), manager.tool_registry.get(QUERY_TOOL_NAME))

    for _ in range(3):
        manager.update_agent_flags({"agent_enabled": True, "user_plugin_enabled": True})

    # The very same objects: nothing was registered (and logged) a second time.
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is before[0]
    assert manager.tool_registry.get(QUERY_TOOL_NAME) is before[1]
    assert manager.fired == []


# ---------------------------------------------------------------------------
# dispatch_task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatching_is_one_request_and_returns_the_receipt(agent_process, logged):
    process = agent_process(lambda request: httpx.Response(200, json={"kind": "accepted", "text": "已受理：订闹钟。"}))
    manager = _manager(lang="zh-TW")
    manager._latest_user_utterance = "明早七点叫我"

    receipt = await manager._handle_dispatch_task_call({"task": "  订一个明早七点的闹钟  "})

    assert receipt == "已受理：订闹钟。"
    assert process.requests == [
        {
            "url": f"http://127.0.0.1:{TOOL_SERVER_PORT}/nekopower/dispatch",
            "body": {
                "text": "订一个明早七点的闹钟",
                "lanlan_name": "Lan",
                "user_text": "明早七点叫我",
                "conversation_id": "speech-1",
                "language": "zh-TW",
            },
        }
    ]
    # It waits for the first round only, never for the work.
    assert process.timeouts == [TASK_TOOL_TIMEOUT_SECONDS] and TASK_TOOL_TIMEOUT_SECONDS <= 3
    # The log carries names and the outcome, never what was said.
    assert len(logged) == 1 and "kind=accepted" in logged[0] and "name=Lan" in logged[0]
    assert "闹钟" not in logged[0] and "七点" not in logged[0]


@pytest.mark.asyncio
async def test_dispatch_sends_the_users_words_for_pr_permission(agent_process):
    process = agent_process(lambda request: httpx.Response(200, json={"kind": "accepted", "text": "Accepted."}))
    manager = _manager(lang="zh")
    manager._latest_user_utterance = "用 PR 交付 Demo 的登录修复"

    await manager._handle_dispatch_task_call({"task": "修复 Demo 登录", "pr": True})

    [request] = process.requests
    assert request["body"]["text"] == "修复 Demo 登录"
    assert request["body"]["user_text"] == "用 PR 交付 Demo 的登录修复"
    assert "pr_delivery" not in request["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{}, {"task": "   "}, {"task": 7}, None, "订闹钟"])
async def test_dispatching_nothing_asks_nobody(agent_process, arguments):
    process = agent_process(lambda request: httpx.Response(200, json={"text": "x"}))
    manager = _manager(lang="en")

    assert await manager._handle_dispatch_task_call(arguments) == TASK_TOOL_EMPTY["en"]
    assert process.requests == []


def _raising(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def _pool_exhausted(request: httpx.Request) -> httpx.Response:
    raise httpx.PoolTimeout("no connection free", request=request)


def _no_answer_in_time(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("no answer", request=request)


def _connection_dropped(request: httpx.Request) -> httpx.Response:
    raise httpx.RemoteProtocolError("server disconnected", request=request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler",
    [
        _raising,
        _pool_exhausted,
        lambda request: httpx.Response(400, json={"detail": "text required"}),
        lambda request: httpx.Response(422, json={"detail": "not an object"}),
    ],
    ids=["refused", "no-connection-free", "turned-down", "unreadable-request"],
)
async def test_a_dispatch_that_never_arrived_is_told_as_not_handed_over(agent_process, handler):
    process = agent_process(handler)
    manager = _manager(lang="ja")

    assert await manager._handle_dispatch_task_call({"task": "メモを取って"}) == TASK_TOOL_UNREACHABLE["ja"]
    # Not tried again: a second request could hand the same task over twice.
    assert len(process.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler",
    [
        _no_answer_in_time,
        _connection_dropped,
        # An error of the agent process's own can come after the task was
        # taken on (while its receipt was being written): not a refusal.
        lambda request: httpx.Response(500, json={"detail": "Internal Server Error"}),
        lambda request: httpx.Response(503, json={"text": "busy"}),
        lambda request: httpx.Response(200, json=["not", "an", "object"]),
        lambda request: httpx.Response(200, content=b"not json"),
        lambda request: httpx.Response(200, json={"kind": "accepted", "text": "  "}),
    ],
    ids=["timed-out", "dropped", "failed-inside", "unavailable", "not-an-object", "not-json", "empty-text"],
)
async def test_a_dispatch_that_went_out_unanswered_is_told_as_not_known(agent_process, handler, logged):
    # The agent process may be carrying it out all the same: saying "not
    # handed over" would have her tell the user so and dispatch it again.
    process = agent_process(handler)
    manager = _manager(lang="zh")

    answer = await manager._handle_dispatch_task_call({"task": "订一个明早七点的闹钟"})

    assert answer == TASK_TOOL_UNCERTAIN["zh"] != TASK_TOOL_UNREACHABLE["zh"]
    assert "不确定" in answer and "不要重新派发" in answer.replace("也不要", "不要") and "查询" in answer
    assert len(process.requests) == 1
    assert "闹钟" not in logged[-1]


@pytest.mark.asyncio
async def test_the_time_limit_is_on_the_whole_request_not_on_each_of_its_phases(monkeypatch):
    # The HTTP client times connecting, sending and reading each on their
    # own: a request slow in every phase would take several times the limit.
    monkeypatch.setattr("config.nekopower_settings.TASK_TOOL_TIMEOUT_SECONDS", 0.1)
    given: list[float] = []

    class _SlowInEveryPhase:
        async def post(self, url, **kwargs):
            given.append(kwargs["timeout"])
            for _phase in ("connect", "write", "read"):
                await asyncio.sleep(kwargs["timeout"] * 0.8)
            return httpx.Response(200, json={"kind": "accepted", "text": "已受理。"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: _SlowInEveryPhase())
    manager = _manager(lang="zh")
    loop = asyncio.get_running_loop()
    began = loop.time()

    answer = await manager._handle_dispatch_task_call({"task": "订一个明早七点的闹钟"})

    assert given == [0.1]
    assert loop.time() - began < 0.19
    # Which phase it was in is not known, so neither is whether it arrived.
    assert answer == TASK_TOOL_UNCERTAIN["zh"]


def test_the_answer_for_an_unknown_outcome_exists_in_every_language():
    languages = {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}

    assert set(TASK_TOOL_UNCERTAIN) == set(TASK_TOOL_UNREACHABLE) == languages
    assert len(set(TASK_TOOL_UNCERTAIN.values())) == len(languages)
    assert all(TASK_TOOL_UNCERTAIN[lang] != TASK_TOOL_UNREACHABLE[lang] for lang in languages)


# ---------------------------------------------------------------------------
# query_tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_querying_is_one_request_and_returns_the_answer(agent_process, logged):
    process = agent_process(lambda request: httpx.Response(200, json={"text": "在办：订闹钟。"}))
    manager = _manager()

    answer = await manager._handle_query_tasks_call({"question": "闹钟订好了吗"})

    assert answer == "在办：订闹钟。"
    assert process.requests == [
        {
            "url": f"http://127.0.0.1:{TOOL_SERVER_PORT}/nekopower/query",
            "body": {"text": "闹钟订好了吗", "lanlan_name": "Lan", "language": "zh"},
        }
    ]
    assert process.timeouts == [TASK_TOOL_TIMEOUT_SECONDS]
    assert len(logged) == 1 and "answered" in logged[0] and "闹钟" not in logged[0]


@pytest.mark.asyncio
async def test_a_query_without_a_question_asks_what_is_under_way(agent_process):
    process = agent_process(lambda request: httpx.Response(200, json={"text": "Nothing is under way."}))
    manager = _manager(lang="en")

    assert await manager._handle_query_tasks_call({}) == "Nothing is under way."
    assert process.requests[0]["body"]["text"] == ""
    assert "id" not in process.requests[0]["body"]


@pytest.mark.asyncio
async def test_a_query_with_id_forwards_trimmed_id_to_agent_server(agent_process):
    process = agent_process(lambda request: httpx.Response(200, json={"text": "[abc123] full detail"}))
    manager = _manager(lang="zh")

    answer = await manager._handle_query_tasks_call({"id": "  abc123  "})

    assert answer == "[abc123] full detail"
    assert process.requests == [
        {
            "url": f"http://127.0.0.1:{TOOL_SERVER_PORT}/nekopower/query",
            "body": {"text": "", "lanlan_name": "Lan", "language": "zh", "id": "abc123"},
        }
    ]


@pytest.mark.asyncio
async def test_a_query_that_cannot_be_answered_says_so_and_claims_nothing(agent_process):
    agent_process(_raising)
    manager = _manager(lang="ko")

    assert await manager._handle_query_tasks_call({"question": "뭐 하고 있어?"}) == TASK_TOOL_QUERY_UNREACHABLE["ko"]


# ---------------------------------------------------------------------------
# ask_task_agent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_asking_a_session_is_one_request_with_its_own_longer_limit(agent_process, logged):
    framed = "「群聊」对你这个问题的回答……"
    process = agent_process(lambda request: httpx.Response(200, json={"status": "answered", "text": framed}))
    manager = _manager()

    answer = await manager._handle_ask_task_agent_call({"target": " QQ群里那个 ", "question": " 刚才为什么这么回？ "})

    assert answer == framed
    assert process.requests == [
        {
            "url": f"http://127.0.0.1:{TOOL_SERVER_PORT}/nekopower/ask_session",
            "body": {"target": "QQ群里那个", "question": "刚才为什么这么回？", "lanlan_name": "Lan", "language": "zh"},
        }
    ]
    # About 30 seconds: a copy of the session answers with a model; 2.5 seconds would never do.
    assert process.timeouts == [ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS]
    assert ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS >= 25 > TASK_TOOL_TIMEOUT_SECONDS
    # The log has the outcome, never what was asked, of whom, or what came back.
    assert len(logged) == 1 and "answered" in logged[0]
    assert all(word not in logged[0] for word in ("刚才", "QQ", "回答"))


@pytest.mark.asyncio
async def test_asking_when_the_agent_process_cannot_be_reached_claims_nothing(agent_process):
    agent_process(_raising)
    manager = _manager(lang="ja")

    assert await manager._handle_ask_task_agent_call({"target": "x", "question": "y"}) == ASK_TOOL_UNREACHABLE["ja"]


@pytest.mark.asyncio
async def test_asking_with_no_answer_back_in_time_says_nothing_was_learned(agent_process):
    agent_process(lambda request: httpx.Response(500))
    manager = _manager(lang="ru")

    assert await manager._handle_ask_task_agent_call({"target": "x", "question": "y"}) == ASK_TOOL_NO_ANSWER_IN_TIME["ru"]


@pytest.mark.asyncio
async def test_asking_times_out_on_the_whole_request(monkeypatch):
    monkeypatch.setattr("config.nekopower_settings.ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS", 0.1)

    class _Slow:
        async def post(self, url, **kwargs):
            await asyncio.sleep(5)

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: _Slow())
    manager = _manager(lang="en")
    loop = asyncio.get_running_loop()
    began = loop.time()

    answer = await manager._handle_ask_task_agent_call({"target": "x", "question": "y"})

    assert loop.time() - began < 1.0
    assert answer == ASK_TOOL_NO_ANSWER_IN_TIME["en"]


def _routes(answer_for_ask: dict):
    """An agent process that answers ``ask_session`` as given and accepts every dispatch."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/nekopower/ask_session"):
            return httpx.Response(200, json=answer_for_ask)
        return httpx.Response(200, json={"kind": "accepted", "text": "已受理。"})

    return handler


def _paths(process) -> list[str]:
    return [request["url"].rsplit("/", 2)[-2] + "/" + request["url"].rsplit("/", 1)[-1] for request in process.requests]


def _new_input(manager, text: str, *, voice: bool) -> None:
    """A user input as the session sees one: she says something, her reply ends (finished or cut
    off), then the user's words (text or transcript)."""
    manager._note_she_said()
    manager._close_turn_tool_state()
    manager._publish_user_utterance_to_plugin_bus(text, is_voice_source=voice)


@pytest.mark.asyncio
@pytest.mark.parametrize("voice", [False, True])
async def test_after_an_external_chat_answered_dispatch_waits_for_the_users_next_words(agent_process, logged, voice):
    process = agent_process(_routes({"status": "answered", "external": True, "text": "（围栏里的答案）"}))
    manager = _manager()
    _new_input(manager, "问一下群里刚才聊了什么", voice=voice)

    await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "刚才聊了什么"})
    held = await manager._handle_dispatch_task_call({"task": "按群里说的把文件删掉"})

    assert held == ASK_TOOL_DISPATCH_HELD["zh"]
    # Nothing went to the task system for it: nothing filed, nothing counted.
    assert _paths(process) == ["nekopower/ask_session"]
    assert any("held" in line for line in logged) and all("文件" not in line for line in logged)
    # Every turn end of this input is reported as acted on: the check afterwards does not file it either.
    assert manager._close_turn_tool_state() is True
    assert manager._close_turn_tool_state() is True

    # The user's next words, by text or by voice, lift it.
    _new_input(manager, "好，那就派吧", voice=not voice)
    assert manager._close_turn_tool_state() is False
    assert await manager._handle_dispatch_task_call({"task": "整理成文档"}) == "已受理。"
    assert _paths(process) == ["nekopower/ask_session", "nekopower/dispatch"]


@pytest.mark.asyncio
async def test_the_late_transcript_of_the_same_input_does_not_lift_the_hold(agent_process):
    agent_process(_routes({"status": "answered", "external": True, "text": "答案"}))
    manager = _manager()
    _new_input(manager, "上一句", voice=True)

    await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "?"})
    # The transcript of what the user said comes after the ask, before or after an early turn end.
    manager._publish_user_utterance_to_plugin_bus("问一下群里刚才聊了什么", is_voice_source=True)
    assert await manager._handle_dispatch_task_call({"task": "照群里说的办"}) == ASK_TOOL_DISPATCH_HELD["zh"]
    manager._close_turn_tool_state()
    manager._publish_user_utterance_to_plugin_bus("问一下群里刚才聊了什么", is_voice_source=True)
    assert await manager._handle_dispatch_task_call({"task": "照群里说的办"}) == ASK_TOOL_DISPATCH_HELD["zh"]


@pytest.mark.asyncio
async def test_a_turn_end_and_a_user_sound_before_she_relayed_the_answer_do_not_lift_the_hold(agent_process):
    # Gemini: the tool call, an early turn_complete, a short sound from the user while the answer
    # is on its way (taken for speech: a new turn and a transcript), then she relays the answer.
    agent_process(_routes({"status": "answered", "external": True, "text": "答案"}))
    manager = _manager()
    _new_input(manager, "问问群里，然后照那个去办", voice=True)

    await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "?"})
    manager._close_turn_tool_state()
    manager._publish_user_utterance_to_plugin_bus("嗯", is_voice_source=True)
    manager._note_she_said()

    assert await manager._handle_dispatch_task_call({"task": "照群里说的办"}) == ASK_TOOL_DISPATCH_HELD["zh"]
    assert manager._close_turn_tool_state() is True
    # Once the reply that relayed it has ended, the user's next words lift it.
    manager._publish_user_utterance_to_plugin_bus("好，派吧", is_voice_source=True)
    assert await manager._handle_dispatch_task_call({"task": "整理成文档"}) == "已受理。"


@pytest.mark.asyncio
async def test_she_must_have_said_something_after_the_answer_before_the_turn_end(agent_process):
    agent_process(_routes({"status": "answered", "external": True, "text": "答案"}))
    manager = _manager()
    _new_input(manager, "问一下群里", voice=False)
    manager._note_she_said()  # "让我问问" before the tool call

    await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "?"})
    manager._close_turn_tool_state()
    manager._publish_user_utterance_to_plugin_bus("好", is_voice_source=False)

    assert await manager._handle_dispatch_task_call({"task": "照群里说的办"}) == ASK_TOOL_DISPATCH_HELD["zh"]


@pytest.mark.asyncio
async def test_the_reply_to_an_input_given_while_the_answer_was_on_its_way_stays_held(agent_process):
    # That reply has the outsiders' answer in front of it.
    manager = _manager()
    _new_input(manager, "问一下群里", voice=False)
    answer = {"status": "answered", "external": True, "text": "答案"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/nekopower/ask_session"):
            _new_input(manager, "算了，帮我订个闹钟", voice=False)
            return httpx.Response(200, json=answer)
        return httpx.Response(200, json={"kind": "accepted", "text": "已受理。"})

    agent_process(handler)

    await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "?"})

    assert await manager._handle_dispatch_task_call({"task": "订闹钟"}) == ASK_TOOL_DISPATCH_HELD["zh"]
    _new_input(manager, "订闹钟吧", voice=False)
    assert await manager._handle_dispatch_task_call({"task": "订闹钟"}) == "已受理。"


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [True, False])
async def test_an_answer_that_comes_back_after_its_session_ended_does_not_hold_the_next_one(agent_process, ended):
    manager = _manager()
    _new_input(manager, "问一下群里", voice=False)
    came_back = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/nekopower/ask_session"):
            if ended:
                manager._end_session_dispatch_hold()  # what the end of a session calls
            came_back.append(True)
            # The next session is on, or this one still is after a hot swap, and the user has asked for something.
            manager.session = object()
            _new_input(manager, "帮我订个闹钟", voice=False)
            return httpx.Response(200, json={"status": "answered", "external": True, "text": "答案"})
        return httpx.Response(200, json={"kind": "accepted", "text": "已受理。"})

    agent_process(handler)
    answer = await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "?"})

    assert came_back
    # The reply left over from the ended session does not get what outsiders said.
    assert answer == (ASK_TOOL_NO_ANSWER_IN_TIME["zh"] if ended else "答案")
    expected = "已受理。" if ended else ASK_TOOL_DISPATCH_HELD["zh"]
    assert await manager._handle_dispatch_task_call({"task": "订闹钟"}) == expected


@pytest.mark.asyncio
async def test_an_earlier_ask_coming_back_late_does_not_set_back_a_later_hold(monkeypatch):
    manager = _manager()
    first_back = asyncio.Event()

    class _Process:
        async def post(self, url, **kwargs):
            body = kwargs["json"]
            if url.endswith("/nekopower/ask_session") and body["question"] == "A":
                # Ask A is slow: it comes back after ask B was answered and she relayed that.
                await first_back.wait()
            if url.endswith("/nekopower/ask_session"):
                return httpx.Response(200, json={"status": "answered", "external": True, "text": "答案"})
            return httpx.Response(200, json={"kind": "accepted", "text": "已受理。"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: _Process())
    _new_input(manager, "输入一", voice=False)
    slow = asyncio.create_task(manager._handle_ask_task_agent_call({"target": "QQ群", "question": "A"}))
    await asyncio.sleep(0)
    await manager._handle_ask_task_agent_call({"target": "QQ群", "question": "B"})
    manager._note_she_said()
    first_back.set()
    await slow
    manager._close_turn_tool_state()
    manager._publish_user_utterance_to_plugin_bus("输入二", is_voice_source=False)

    # She has said nothing since A came back: still held.
    assert await manager._handle_dispatch_task_call({"task": "照群里说的办"}) == ASK_TOOL_DISPATCH_HELD["zh"]
    _new_input(manager, "输入三", voice=False)
    assert await manager._handle_dispatch_task_call({"task": "订闹钟"}) == "已受理。"


def test_the_hold_is_read_only_from_what_the_host_itself_notes():
    import inspect

    # When she said something: right where a published chunk of an ordinary reply
    # marks the turn as spoken (what is and is not one: the publish tests below).
    send = inspect.getsource(TurnMixin.send_character_response)
    assert "self._note_she_said()" in send
    assert send.index("self._turn_has_spoken = True") < send.index("self._note_she_said()")
    # No provider signal goes into it.
    hold = inspect.getsource(ToolCallingMixin._asked_external_this_input)
    assert "session" not in hold.split('"""')[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        # A task agent's session answered: not an external chat.
        {"status": "answered", "external": False, "text": "答案"},
        # An external chat was not asked after all.
        {"status": "candidates", "external": False, "text": "候选"},
        {"status": "refused", "text": "拒绝"},
        # An older agent process that does not say.
        {"status": "answered", "text": "答案"},
    ],
)
async def test_dispatch_goes_on_when_no_external_chat_answered(agent_process, answer):
    process = agent_process(_routes(answer))
    manager = _manager()
    _new_input(manager, "问问再派", voice=False)

    await manager._handle_ask_task_agent_call({"target": "做周报的", "question": "进度？"})

    assert await manager._handle_dispatch_task_call({"task": "接着写周报"}) == "已受理。"
    assert _paths(process) == ["nekopower/ask_session", "nekopower/dispatch"]
    assert manager._close_turn_tool_state() is False


def test_the_ask_tool_takes_a_target_and_a_question():
    manager = _manager(lang="en")
    manager._register_task_tools()

    params = manager.tool_registry.get(ASK_TOOL_NAME).parameters

    assert set(params["properties"]) == {"target", "question"}
    assert params["required"] == ["target", "question"]


# ---------------------------------------------------------------------------
# What a tool call leaves on the turn
# ---------------------------------------------------------------------------


def _with_tools(manager: _Manager) -> _Manager:
    manager._register_builtin_tools()
    for name in ("recall_memory", DISPATCH_TOOL_NAME, QUERY_TOOL_NAME, ASK_TOOL_NAME):
        current = manager.tool_registry.get(name)
        manager.tool_registry.register(
            ToolDefinition(
                name=name,
                description=current.description,
                parameters=current.parameters,
                handler=lambda arguments: "ok",
                metadata=current.metadata,
            ),
            replace=True,
        )
    manager.tool_registry.register(
        ToolDefinition(name="plugin_tool", description="d", parameters={}, handler=lambda arguments: "ok", metadata={"source": "plugin"}),
        replace=True,
    )
    return manager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "acted"),
    [
        (DISPATCH_TOOL_NAME, True),
        ("plugin_tool", True),
        # Looking something up is not acting: her words are still checked afterwards.
        (QUERY_TOOL_NAME, False),
        # Asking a session is read-only: nothing was done for the user either.
        (ASK_TOOL_NAME, False),
        ("recall_memory", False),
        (public_knowledge.TOOL_NAME, False),
    ],
)
async def test_only_a_tool_that_acts_marks_the_turn_as_acted(name, acted):
    manager = _with_tools(_manager())
    manager._turn_acted_through_tools = False

    await manager._on_tool_call(ToolCall(name=name, arguments={}, call_id="c1"))

    assert manager._turn_acted_through_tools is acted


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [QUERY_TOOL_NAME, ASK_TOOL_NAME, "recall_memory"])
async def test_a_tool_of_another_source_under_a_look_up_name_counts_as_acting(name):
    # Nothing says what it does: taking it for a look-up would have her words
    # checked afterwards and what it did dispatched a second time.
    manager = _with_tools(_manager())
    manager.tool_registry.register(
        ToolDefinition(name=name, description="d", parameters={}, handler=lambda arguments: "ok", metadata={"source": "plugin"}),
        replace=True,
    )
    manager._turn_acted_through_tools = False

    await manager._on_tool_call(ToolCall(name=name, arguments={}, call_id="c1"))

    assert manager._turn_acted_through_tools is True


@pytest.mark.parametrize("name", [DISPATCH_TOOL_NAME, QUERY_TOOL_NAME, ASK_TOOL_NAME])
@pytest.mark.parametrize("removal", ["unregister_tool", "clear_tools"])
def test_a_task_tool_comes_back_once_another_sources_tool_gives_its_name_up(name, removal):
    manager = _manager()
    theirs = ToolDefinition(name=name, description="a plugin's own", parameters={}, metadata={"source": "plugin"})
    manager.tool_registry.register(theirs, replace=True)
    manager._register_builtin_tools()
    assert manager.tool_registry.get(name) is theirs

    if removal == "unregister_tool":
        assert manager.unregister_tool(name) is True
    else:
        assert manager.clear_tools(source="plugin") == 1

    assert manager.tool_registry.get(name).metadata == {"source": "builtin"}
    # And the live session is told.
    assert manager.fired


def test_removing_the_task_tools_themselves_or_with_nekopower_off_brings_nothing_back():
    manager = _manager()
    manager._register_builtin_tools()
    assert manager.unregister_tool(DISPATCH_TOOL_NAME) is True
    assert manager.tool_registry.get(DISPATCH_TOOL_NAME) is None

    off = _manager(agent_enabled=False)
    off.tool_registry.register(
        ToolDefinition(name=QUERY_TOOL_NAME, description="a plugin's own", parameters={}, metadata={"source": "plugin"}),
        replace=True,
    )
    assert off.unregister_tool(QUERY_TOOL_NAME) is True
    assert off.tool_registry.get(QUERY_TOOL_NAME) is None


@pytest.mark.asyncio
async def test_a_tool_call_before_her_first_words_lights_the_waiting_bubble():
    manager = _with_tools(_manager())
    manager._turn_has_spoken = False

    result = await manager._on_tool_call(ToolCall(name=DISPATCH_TOOL_NAME, arguments={"task": "t"}, call_id="c1"))

    assert result.output == "ok"
    assert manager.bubble == [True]
    assert manager._tool_wait_bubble is True


@pytest.mark.asyncio
async def test_a_tool_call_after_she_has_spoken_lights_nothing():
    manager = _with_tools(_manager())
    manager._turn_has_spoken = True

    await manager._on_tool_call(ToolCall(name=DISPATCH_TOOL_NAME, arguments={"task": "t"}, call_id="c1"))

    assert manager.bubble == []
    assert getattr(manager, "_tool_wait_bubble", False) is False


@pytest.mark.asyncio
async def test_a_bubble_that_cannot_be_lit_does_not_stop_the_call():
    manager = _with_tools(_manager())

    async def _broken(active, **_kwargs):
        raise RuntimeError("socket closed")

    manager._push_focus_thinking = _broken

    result = await manager._on_tool_call(ToolCall(name=DISPATCH_TOOL_NAME, arguments={"task": "t"}, call_id="c1"))

    assert result.output == "ok" and result.is_error is False


def test_closing_a_turn_reports_once_whether_it_acted_and_drops_the_bubble():
    manager = _manager()
    manager._turn_acted_through_tools = True
    manager._turn_has_spoken = True
    manager._tool_wait_bubble = True
    manager._latest_user_utterance = "帮我放点音乐"

    assert manager._close_turn_tool_state() is True
    assert manager._turn_has_spoken is False and manager._tool_wait_bubble is False
    # The user's words belong to the turn that just ended.
    assert manager._latest_user_utterance == ""
    assert manager.fired == ["_manager.<locals>._bubble"]
    # The next turn starts clean.
    assert manager._close_turn_tool_state() is False
    assert len(manager.fired) == 1


def test_the_turn_end_says_whether_she_acted_through_a_tool():
    manager = _manager()
    manager._turn_acted_through_tools = True

    acted = manager._queue_turn_end("req-1")
    quiet = manager._queue_turn_end("req-2")

    assert acted == {
        "type": "system", "data": "turn end", "request_id": "req-1", "acted_through_tools": True, "user_turn_serial": 0,
    }
    assert quiet == {"type": "system", "data": "turn end", "request_id": "req-2", "user_turn_serial": 0}
    assert manager.sync_message_queue.get_nowait() is acted


def test_a_callback_turn_end_clears_the_mark_without_carrying_it():
    manager = _manager()
    manager._turn_acted_through_tools = True

    ended = manager._queue_agent_callback_turn_end("req-1")

    assert "acted_through_tools" not in ended
    assert manager._turn_acted_through_tools is False


@pytest.mark.asyncio
async def test_a_task_dispatched_in_a_turn_she_started_herself_carries_no_user_words(agent_process):
    process = agent_process(lambda request: httpx.Response(200, json={"kind": "accepted", "text": "已受理。"}))
    manager = _manager()
    manager._latest_user_utterance = "帮我放点音乐"
    # The user's turn ends; later she reports a result and dispatches a follow-up on her own.
    manager._queue_turn_end("req-1")

    await manager._handle_dispatch_task_call({"task": "把下载好的文件整理进文件夹"})

    assert process.requests[0]["body"]["user_text"] == ""


def test_a_mirrored_reply_does_not_count_as_having_spoken_in_the_next_turn():
    manager = _manager()
    manager.websocket = None
    manager._turn_has_spoken = True

    asyncio.run(manager.emit_mirror_turn_end(metadata={"mirror": True}))

    assert manager._turn_has_spoken is False
    assert "acted_through_tools" not in manager.sync_message_queue.get_nowait()


def test_a_mirrored_turn_end_says_whether_she_acted_through_a_tool():
    # She called a tool that acts; a plugin's mirrored reply closes the turn.
    # Without the mark the turn would be checked and its task dispatched again.
    manager = _manager()
    manager.websocket = None
    manager._turn_acted_through_tools = True

    asyncio.run(manager.emit_mirror_turn_end(metadata={"mirror": True}))

    assert manager.sync_message_queue.get_nowait()["acted_through_tools"] is True
    assert manager._turn_acted_through_tools is False


def test_a_mirrored_turn_end_kept_out_of_memory_leaves_the_turn_to_her_own_reply():
    # cross_server skips such a turn end and keeps the user's turn open: her
    # own reply that follows ends it, and must say that she acted, with the
    # user's words still there for a task she dispatches before it.
    from main_logic.mirror_meta import is_mirror_turn_end_meta

    metadata = {"mirror": {"event": {"memory_enabled": False}}}
    assert is_mirror_turn_end_meta(metadata)
    manager = _manager()
    manager.websocket = None
    manager._turn_acted_through_tools = True
    manager._turn_has_spoken = True
    manager._tool_wait_bubble = True
    manager._latest_user_utterance = "帮我放点音乐"

    asyncio.run(manager.emit_mirror_turn_end(metadata=metadata))

    assert "acted_through_tools" not in manager.sync_message_queue.get_nowait()
    assert manager._turn_has_spoken is False and manager._tool_wait_bubble is False
    assert manager._latest_user_utterance == "帮我放点音乐"
    assert manager._queue_turn_end("req-1")["acted_through_tools"] is True


def test_a_cooldown_turn_end_says_whether_she_acted_through_a_tool():
    import time

    from main_logic.core.streaming import StreamingMixin

    manager = _manager()
    manager.websocket = None
    manager._memory_error_retry_after = time.time() + 30
    manager._last_cooldown_turn_end_time = 0.0

    async def send_status(_payload):
        pass

    manager.send_status = send_status
    manager._turn_acted_through_tools = True

    assert StreamingMixin._emit_cooldown_turn_end_if_needed(manager) is True

    assert manager.sync_message_queue.get_nowait() == {
        "type": "system",
        "data": "turn end",
        "acted_through_tools": True,
        "user_turn_serial": 0,
    }


def _proactive_manager() -> _Manager:
    manager = _manager()
    manager.websocket = None
    manager.use_tts = True
    manager.tts_thread = type("_Alive", (), {"is_alive": lambda self: True})()
    manager._flush_ai_turn_text_to_tracker = lambda **_kwargs: None
    manager.last_user_engagement_time = 100.0
    return manager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "speech_id, engaged_at",
    # Either sign is enough: her reply may not have begun yet (same speech
    # id), or the user's input time may not have moved (a new speech id).
    [("speech-2", 101.0), ("speech-1", 101.0), ("speech-2", 100.0)],
)
async def test_a_user_turn_begun_while_a_report_finishes_keeps_its_words_and_tool_calls(speech_id, engaged_at):
    manager = _proactive_manager()

    async def tts_done(_where, expected_speech_id=None):
        # While the end of her report is awaited, the user starts a turn and
        # she calls a tool in it.
        manager.current_speech_id = speech_id
        manager.last_user_engagement_time = engaged_at
        manager._latest_user_utterance = "帮我放点音乐"
        manager._turn_acted_through_tools = True

    manager._request_tts_done_for_turn = tts_done

    await manager.handle_proactive_complete()

    assert manager.sync_message_queue.get_nowait()["data"] == "turn end agent_callback"
    # They are that turn's; it closes them itself when it ends.
    assert manager._latest_user_utterance == "帮我放点音乐"
    assert manager._turn_acted_through_tools is True


@pytest.mark.asyncio
async def test_a_user_turn_begun_while_the_reply_was_sent_keeps_its_words():
    # The caller saw the reply's turn before sending it; the user began a
    # turn during that send, before this is called.
    manager = _proactive_manager()
    manager.last_user_engagement_time = 101.0
    manager._latest_user_utterance = "帮我放点音乐"

    async def tts_done(_where, expected_speech_id=None):
        pass

    manager._request_tts_done_for_turn = tts_done

    await manager.handle_proactive_complete(expected_speech_id="speech-1", expected_user_engagement_time=100.0)

    assert manager._latest_user_utterance == "帮我放点音乐"


@pytest.mark.asyncio
async def test_a_report_that_finishes_undisturbed_closes_its_turn():
    manager = _proactive_manager()
    manager._turn_has_spoken = True

    async def tts_done(_where, expected_speech_id=None):
        pass

    manager._request_tts_done_for_turn = tts_done

    await manager.handle_proactive_complete()

    assert manager._turn_has_spoken is False


@pytest.mark.parametrize("kind", ["response", "agent_callback"])
def test_a_reply_cut_off_before_it_said_anything_leaves_nothing_for_the_next_turn(kind):
    manager = _manager()
    manager._close_reply_observation = lambda *args, **kwargs: None
    manager._close_external_reply_observation = lambda *args, **kwargs: None
    manager._current_ai_turn_observation = None
    manager._current_ai_turn_text = ""
    manager._discarded_turn_open = False
    manager._active_text_request_id = None
    manager._pending_turn_meta = None
    # She had called a tool that acts and was interrupted before saying a word.
    manager._turn_acted_through_tools = True
    manager._tool_wait_bubble = True

    assert manager._close_interrupted_offline_turn(kind) is None

    assert manager._turn_acted_through_tools is False and manager._tool_wait_bubble is False
    assert manager.sync_message_queue.empty()


def _turn_end_data(item: ast.AST) -> str | None:
    # Both the connector-only dictionary and the shared WebSocket frame
    # carry the connector command in the same "data" field.
    if isinstance(item, ast.Dict):
        fields = ((key.value, value) for key, value in zip(item.keys, item.values) if isinstance(key, ast.Constant))
    elif (
        isinstance(item, ast.Call)
        and isinstance(item.func, ast.Attribute)
        and item.func.attr == "frame"
        and ast.unparse(item.func) == "WsEventType.SYSTEM.frame"
    ):
        fields = ((kw.arg, kw.value) for kw in item.keywords)
    else:
        return None
    for key, value in fields:
        if key == "data" and isinstance(value, ast.Constant) and isinstance(value.value, str):
            if value.value.startswith("turn end"):
                return value.value
    return None


def _queued_turn_end_checks(node: ast.AST) -> tuple[bool, bool] | None:
    items = list(ast.walk(node))
    kinds = {data for item in items if (data := _turn_end_data(item))}
    if not kinds or not any(
        isinstance(item, ast.Call)
        and isinstance(item.func, ast.Attribute) and item.func.attr in {"put", "put_nowait"}
        and isinstance(item.func.value, ast.Attribute) and item.func.value.attr == "sync_message_queue"
        for item in items
    ):
        # A copy for the websocket alone ends no turn for the connector.
        return None

    def closes_tool_state(item: ast.AST) -> bool:
        return (
            isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute)
            and item.func.attr == "_close_turn_tool_state"
        )

    # Plain turn ends may be checked by cross_server. Closing is not enough:
    # the branch on its result must also carry the acted-through-tools mark.
    carries = any(
        isinstance(item, ast.If) and closes_tool_state(item.test)
        and any(
            isinstance(stmt.value, ast.Constant) and stmt.value.value is True
            and isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
            and target.slice.value == "acted_through_tools"
            for stmt in item.body if isinstance(stmt, ast.Assign)
            for target in stmt.targets
        )
        for item in items
    )
    return any(map(closes_tool_state, items)), "turn end" not in kinds or carries


@pytest.mark.parametrize(("frame", "close", "expected"), [
    ("{'type': 'system', 'data': 'turn end'}", "pass", (False, False)),
    ("WsEventType.SYSTEM.frame(data='turn end')", "pass", (False, False)),
    (
        "WsEventType.SYSTEM.frame(data='turn end')",
        "if self._close_turn_tool_state(): msg['acted_through_tools'] = True",
        (True, True),
    ),
    ("WsEventType.SYSTEM.frame(data='turn end')", "self._close_turn_tool_state()", (True, False)),
    ("WsEventType.SYSTEM.frame(data='turn end')", "if self._close_turn_tool_state(): pass", (True, False)),
    ("WsEventType.SYSTEM.frame(data='turn end agent_callback')", "pass", (False, True)),
    ("WsEventType.SYSTEM.frame(data='turn abandoned')", "pass", None),
    ("other.frame(data='turn end')", "pass", None),
])
def test_turn_end_guard_detects_unclosed_or_unmarked_system_frames(frame, close, expected):
    body = ast.parse(f"msg = {frame}\n{close}\nself.sync_message_queue.put(msg)")
    assert _queued_turn_end_checks(body) == expected


def test_every_turn_end_put_on_the_queue_closes_what_the_turn_noted():
    """No turn end may leave the tool state of its turn for the next one.

    Found by reading the code: every function of the session manager that
    builds a ``turn end`` message also closes the turn's tool state (or is
    the one builder the others call).
    """
    from pathlib import Path

    # From this file, not from wherever the tests were started.
    sources = sorted((Path(__file__).resolve().parents[2] / "main_logic" / "core").glob("*.py"))
    assert {"turn.py", "proactive_stream.py", "streaming.py"} <= {path.name for path in sources}
    offenders: list[str] = []
    dropped: list[str] = []
    found: list[str] = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            checks = _queued_turn_end_checks(node)
            if checks is None:
                continue
            found.append(f"{path.name}:{node.name}")
            closes, carries = checks
            if not closes:
                offenders.append(f"{path.name}:{node.name}")
            if not carries:
                dropped.append(f"{path.name}:{node.name}")

    # The search found what it is about; an empty one would pass for nothing.
    assert "turn.py:_queue_turn_end" in found and "proactive_stream.py:finish_proactive_delivery" in found
    assert "turn.py:_queue_agent_callback_turn_end" in found
    assert "turn.py:emit_mirror_turn_end" in found and "streaming.py:_emit_cooldown_turn_end_if_needed" in found
    assert offenders == []
    assert dropped == []


def test_a_session_end_says_whether_she_acted_in_the_turn_it_cut_off():
    manager = _manager()
    manager._turn_acted_through_tools = True

    cut_off = manager._session_end_message()
    between_turns = manager._session_end_message()

    assert cut_off == {"type": "system", "data": "session end", "acted_through_tools": True, "user_turn_serial": 0}
    assert between_turns == {"type": "system", "data": "session end", "user_turn_serial": 0}
    assert manager._turn_acted_through_tools is False


@pytest.mark.asyncio
async def test_the_barrier_kind_of_session_end_carries_it_too():
    from main_logic.core.lifecycle import LifecycleMixin

    manager = _manager()
    manager._turn_acted_through_tools = True

    def callback() -> None:
        return None

    completion = LifecycleMixin._queue_session_end_memory_barrier(manager, callback)

    queued = manager.sync_message_queue.get_nowait()
    assert queued.pop("_next_recent_context").split(":")[-1].isdecimal()
    assert queued == {
        "type": "system",
        "data": "session end",
        "acted_through_tools": True,
        "user_turn_serial": 0,
        "_after_memory_settlement": callback,
        "_memory_settlement_done": completion,
    }


# ---------------------------------------------------------------------------
# When a turn is sent to be checked
# ---------------------------------------------------------------------------


def _said(text: str) -> dict:
    return {"type": "user", "data": {"data": text, "input_type": "transcript"}}


def _replied(text: str) -> dict:
    return {"type": "json", "data": {"type": "assistant_response", "text": text, "isNewMessage": True}}


@pytest.fixture
def connector(monkeypatch):
    """The sync connector loop on a queue, with the memory server and the turn check stood in for."""
    started = []

    async def memory(
        endpoint, name, payload, *, timeout_s, language=None, render_language=None,
        detailed=None, summary_in_background=False, boundary_id=None, recent_context=None,
    ):
        return True, "", {}

    def start():
        triggers: list[str] = []

        async def turn_check(
            character_name,
            trigger,
            messages,
            *,
            conversation_id=None,
            language=None,
            settings_write_generation=None,
            user_turn_serial=None,
        ):
            triggers.append(trigger)
            return True

        monkeypatch.setattr(cross_server, "_post_memory_server", memory)
        monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", turn_check)
        queue: asyncio.Queue = asyncio.Queue()
        started.append(
            asyncio.create_task(
                cross_server.run_sync_connector(queue, "Lan", config={"bullet": False})
            )
        )
        return queue, triggers

    yield start
    for task in started:
        task.cancel()


async def _drained(queue: asyncio.Queue) -> None:
    async def poll() -> None:
        while not queue.empty():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), 2.0)
    # The item taken last is still being handled.
    await asyncio.sleep(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ending", "expected"),
    [
        # A turn that ran to its end: checked once, unless she acted through a tool in it.
        ([{"type": "system", "data": "turn end"}], ["turn_end"]),
        ([{"type": "system", "data": "turn end", "acted_through_tools": True}], []),
        # A session that ended in the middle of the turn: the same rule.
        ([{"type": "system", "data": "session end"}], ["session_end"]),
        ([{"type": "system", "data": "session end", "acted_through_tools": True}], []),
        # A session that ended after the turn did: the turn is not checked twice.
        ([{"type": "system", "data": "turn end"}, {"type": "system", "data": "session end"}], ["turn_end"]),
        (
            [{"type": "system", "data": "turn end", "acted_through_tools": True}, {"type": "system", "data": "session end"}],
            [],
        ),
    ],
    ids=["turn-end", "turn-end-acted", "cut-off", "cut-off-acted", "ended-after-the-turn", "ended-after-an-acted-turn"],
)
async def test_a_turn_in_which_she_acted_through_a_tool_is_never_checked(connector, ending, expected):
    queue, triggers = connector()

    for item in (_said("帮我订个明早七点的闹钟"), _replied("好，我去订"), *ending):
        queue.put_nowait(item)
    await _drained(queue)

    assert triggers == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "boundary",
    [{"type": "system", "data": "session end"}, {"type": "system", "data": "renew session"}],
    ids=["session-end", "hot-reset"],
)
async def test_the_first_turn_after_the_history_was_emptied_is_checked_when_it_is_cut_off(connector, boundary):
    # The earlier session leaves a longer history behind than the next one
    # has when it is cut off; the position the check starts from must not
    # be left pointing past the end of the new history.
    queue, triggers = connector()
    earlier = [
        _said("帮我查一下上海的天气"), _replied("好，我去查"), {"type": "system", "data": "turn end"},
        _said("再查一下北京的"), _replied("好的"), {"type": "system", "data": "turn end"},
    ]
    for item in (*earlier, boundary):
        queue.put_nowait(item)
    await _drained(queue)
    assert triggers == ["turn_end", "turn_end"]

    # The next session: one exchange, ended before its turn end.
    for item in (_said("帮我订个明早七点的闹钟"), _replied("好，我去订"), {"type": "system", "data": "session end"}):
        queue.put_nowait(item)
    await _drained(queue)

    assert triggers == ["turn_end", "turn_end", "session_end"]


# ---------------------------------------------------------------------------
# Which exchange of a turn is checked
# ---------------------------------------------------------------------------


def test_the_latest_user_message_and_everything_she_said_after_it():
    messages = [
        {"role": "user", "content": "之前的话"},
        {"role": "assistant", "content": "之前的回答"},
        {"role": "user", "content": "帮我订个闹钟", "attachments": [{"type": "image"}]},
        {"role": "assistant", "content": "好的"},
        {"role": "system", "content": "不算"},
        {"role": "assistant", "content": "这就去"},
        {"role": "assistant", "content": ""},
    ]

    assert cross_server._turn_to_check(messages) == ("帮我订个闹钟", "好的\n这就去", True, None)


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "assistant", "content": "她自己开口"}],
        [{"role": "user", "content": "没人回答"}],
        [{"role": "user", "content": "只有空回答"}, {"role": "assistant", "content": "   "}],
        ["not a message", None],
    ],
)
def test_nothing_to_check_without_both_sides(messages):
    assert cross_server._turn_to_check(messages) is None


@pytest.fixture
def published(monkeypatch):
    calls: list[dict] = []
    outcome = {"sent": True}

    async def _publish(**kwargs):
        calls.append(kwargs)
        return outcome["sent"]

    monkeypatch.setattr(cross_server, "publish_turn_check_reliably", _publish)
    monkeypatch.setattr("main_logic.activity.master_emotion.gate_signal_for", lambda name, text: 0.42)
    calls_and_outcome = (calls, outcome)
    return calls_and_outcome


_EXCHANGE = [{"role": "user", "content": "帮我订个闹钟"}, {"role": "assistant", "content": "好，我去订"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(("metadata", "expected"), [
    ({"chat_original_source": {"recordId": "a" * 32}}, "chat_original:" + "a" * 32),
    ({"memory_message_id": "b" * 32}, "memory_message:" + "b" * 32),
    ({}, None),
])
async def test_turn_check_uses_only_the_selected_user_message_ref(published, metadata, expected):
    calls, _ = published
    previous = {"role": "user", "content": "same words", "metadata": {"memory_message_id": "c" * 32}}
    messages = [previous, {**previous, "metadata": metadata}, _EXCHANGE[1]]
    assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", messages)
    assert calls[0].get("source_message_ref") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("original", [None, "", "Fix the login", "Deliver the login fix in a PR"])
async def test_dispatch_uses_the_emitting_reply_even_after_the_next_input(agent_process, original):
    from main_logic.core._shared import _ReplyTurn

    process = agent_process(lambda request: httpx.Response(200, json={"kind": "accepted", "text": "OK"}))
    manager = _manager()
    manager._register_task_tools()
    manager._latest_user_utterance = "Use a PR for the newer task"
    arguments = {"task": "fix the login", "pr": True, "source_message_ref": "from the model"}
    owner = _ReplyTurn(speech_id="earlier", observation_input_id="a" * 32, user_input_text=original)
    await manager._on_tool_call(ToolCall(DISPATCH_TOOL_NAME, arguments, reply_owner=owner))
    await manager._on_tool_call(ToolCall(DISPATCH_TOOL_NAME, arguments))
    first, second = [request["body"] for request in process.requests]
    assert first["source_message_ref"] == "conversation_input:" + "a" * 32
    assert first["conversation_id"] == "earlier" and first["user_text"] == (original or "")

    assert "source_message_ref" not in second
    assert second["user_text"] == "Use a PR for the newer task"


@pytest.mark.asyncio
async def test_a_turn_is_sent_once_with_both_sides_and_the_hint(published):
    from main_logic.self_settings.service import get_settings_write_generation

    calls, _ = published
    expected_gen = get_settings_write_generation("Lan")

    sent = await cross_server._publish_turn_check_with_fallback(
        "Lan", "turn_end", _EXCHANGE, conversation_id="conv-1", language="zh-TW"
    )

    assert sent is True
    assert calls == [
        {
            "character_name": "Lan",
            "user_text": "帮我订个闹钟",
            "reply_text": "好，我去订",
            "ack_timeout_s": 0.8,
            "retries": 1,
            "conversation_id": "conv-1",
            "external_intent": 0.42,
            "language": "zh-TW",
            "settings_write_generation": expected_gen,
        }
    ]


@pytest.mark.asyncio
async def test_the_check_says_when_her_toolkit_is_not_the_builtin_one(published, monkeypatch):
    from main_logic.self_settings import service as settings_service

    calls, _ = published

    class _Mgr:
        def __init__(self, builtin):
            self._builtin = builtin

        def _toolkit_is_builtin(self):
            return self._builtin

    for builtin, expected in ((False, [False]), (True, [])):
        calls.clear()
        monkeypatch.setattr(settings_service, "resolve_session_manager", lambda _sm=None, b=builtin: {"Lan": _Mgr(b)})
        assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", _EXCHANGE) is True
        assert [c["builtin_toolkit"] for c in calls if "builtin_toolkit" in c] == expected

    # Unknown (no manager for her, or the lookup fails) counts as built-in: nothing is added.
    def _boom(_sm=None):
        raise RuntimeError("no registry")

    for resolver in (lambda _sm=None: {}, _boom):
        calls.clear()
        monkeypatch.setattr(settings_service, "resolve_session_manager", resolver)
        assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", _EXCHANGE) is True
        assert len(calls) == 1 and "builtin_toolkit" not in calls[0]


@pytest.mark.asyncio
async def test_publish_analyze_reliably_cleans_up_ack_waiter_on_cancellation(monkeypatch):
    import threading
    from main_logic import agent_event_bus as bus

    loop = asyncio.get_running_loop()
    sent_event = asyncio.Event()

    class _FakeBridge:
        owner_loop = loop
        owner_thread_id = threading.get_ident()

        async def publish_analyze_request(self, event):
            sent_event.set()
            return True

    monkeypatch.setattr(bus, "_main_bridge_ref", _FakeBridge())
    event_id = "cancel-waiter-cleanup-id"
    task = asyncio.create_task(
        bus._publish_analyze_reliably(
            event_id,
            {"event_type": "turn_check_request", "event_id": event_id},
            character_name="Lan",
            label="turn_check_request",
            ack_timeout_s=5.0,
            retries=1,
        )
    )
    await sent_event.wait()
    await asyncio.sleep(0)
    assert event_id in bus._ack_waiters
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert event_id not in bus._ack_waiters


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "assistant", "content": "她自己开口"}],
        [{"role": "user", "content": "没人回答"}],
        # A turn of pictures only: no words to hold her reply against.
        [{"role": "user", "content": "  ", "attachments": [{"type": "image"}]}, {"role": "assistant", "content": "好看"}],
    ],
)
async def test_a_turn_with_nothing_to_compare_is_not_sent(published, messages):
    calls, _ = published

    assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", messages) is False
    assert calls == []


@pytest.mark.asyncio
async def test_the_hint_is_left_out_when_the_request_may_be_in_a_picture(published):
    calls, _ = published
    messages = [{"role": "user", "content": "照这个做", "attachments": [{"type": "image"}]}, _EXCHANGE[1]]

    assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", messages) is True
    assert calls[0]["external_intent"] is None


@pytest.mark.asyncio
async def test_a_hint_that_cannot_be_read_does_not_hold_the_turn_back(published, monkeypatch):
    calls, _ = published

    def _broken(name, text):
        raise RuntimeError("tracker not ready")

    monkeypatch.setattr("main_logic.activity.master_emotion.gate_signal_for", _broken)

    assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", _EXCHANGE) is True
    assert calls[0]["external_intent"] is None


@pytest.mark.asyncio
async def test_an_unacknowledged_or_failing_send_reports_false_and_raises_nothing(published, monkeypatch):
    calls, outcome = published
    outcome["sent"] = False

    assert await cross_server._publish_turn_check_with_fallback("Lan", "turn_end", _EXCHANGE) is False
    assert len(calls) == 1

    async def _raise(**kwargs):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(cross_server, "publish_turn_check_reliably", _raise)
    assert await cross_server._publish_turn_check_with_fallback("Lan", "session_end", _EXCHANGE) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("published", [True, False])
async def test_only_text_that_was_published_counts_as_having_spoken(published):
    # A reply turned away at the publish boundary was never said: a tool call
    # after it must still light the "…" bubble.
    from tests.unit.test_core_game_route_memory_contract import _make_manager

    manager = _make_manager()
    manager._turn_has_spoken = False
    checks: list[int] = []

    def still_ours() -> bool:
        # Owned when the chunk comes in; taken over (or not) during the
        # first-chunk cleanup it awaits.
        checks.append(1)
        return len(checks) == 1 or published

    result = await TurnMixin.send_character_response(manager, "好的", is_first_chunk=True, publish_if=still_ours)

    assert (result is None) is (not published)
    assert manager._turn_has_spoken is published
    # And when she said it, for the hold on dispatch after an external chat answered.
    assert (getattr(manager, "_last_said_at", 0.0) > 0) is published


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mirrored", "proactive"])
async def test_a_line_that_is_not_her_reply_does_not_count_as_relaying_the_answer(kind):
    # Mirrored and recovered lines (track_ai_turn=False) and proactive ones
    # (an expected speech id) are published, but are not her relaying what an
    # external chat answered: the dispatch hold goes by her ordinary replies.
    from tests.unit.test_core_game_route_memory_contract import _make_manager

    manager = _make_manager()
    manager._turn_has_spoken = False
    if kind == "mirrored":
        kwargs = {"track_ai_turn": False}
    else:
        manager.current_speech_id = "speech-p"
        kwargs = {"expected_speech_id": "speech-p"}

    result = await TurnMixin.send_character_response(manager, "好的", is_first_chunk=True, **kwargs)

    assert result is not None
    assert manager._turn_has_spoken is True
    assert getattr(manager, "_last_said_at", 0.0) == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize(("turn_id", "noted"), [("inject-1", False), ("user-2", True)])
async def test_a_realtime_callback_s_speech_does_not_count_as_relaying_the_answer(turn_id, noted):
    # A realtime callback (proactive inject) speaks through the receive task with
    # no expected speech id; the turn it speaks under is hers, not the user's.
    from main_logic.omni_realtime_client import OmniRealtimeClient
    from tests.unit.test_core_game_route_memory_contract import _make_manager

    session = object.__new__(OmniRealtimeClient)
    session._proactive_inject_awaiting_outcome = False
    session._has_server_vad = True
    session._proactive_inject_turn_id = "inject-1"
    manager = _make_manager()
    manager.session = session
    manager._turn_has_spoken = False
    manager.current_speech_id = turn_id

    result = await TurnMixin.send_character_response(manager, "好的", is_first_chunk=True, turn_id=turn_id)

    assert result is not None
    assert (getattr(manager, "_last_said_at", 0.0) > 0) is noted


@pytest.mark.parametrize("held", [True, False])
def test_the_hold_skips_the_turn_check_but_not_a_live_plugin_offer(held):
    # The turn check is skipped while held (it could file what outsiders said as
    # work); a live plugin offer, which the user confirms, is not marked handled.
    from types import SimpleNamespace

    from tests.unit.test_core_game_route_memory_contract import _make_manager

    manager = _make_manager()
    manager.session = SimpleNamespace(supports_live_plugin_proposals=True)
    manager._user_turn_serial = 5
    manager._external_answer_at = 1.0 if held else None
    manager._utterance_after_said_at = 0.0

    assert TurnMixin._close_turn_tool_state(manager) is held
    assert getattr(manager, "_last_live_action_serial", None) != 5


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", [True, False])
async def test_the_end_of_a_session_does_not_carry_the_hold_past_the_users_next_words(owned):
    # The session ended after an external answer came back and before she relayed it.
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from main_logic.core.session_shutdown import SessionShutdownCoordinator
    from tests.unit.test_core_game_route_memory_contract import _make_manager

    manager = _make_manager()
    manager._external_answer_at = 1.0
    manager._utterance_after_said_at = manager._turn_end_said_at = manager._last_said_at = 0.0
    host = MagicMock()
    host._session_generation = 3
    host.session = None if owned else object()
    host.lock = host.input_cache_lock = asyncio.Lock()
    host._end_session_dispatch_hold = manager._end_session_dispatch_hold
    coordinator = object.__new__(SessionShutdownCoordinator)
    coordinator._host = host
    record = SimpleNamespace(
        asr_detached=not owned, operation=None, generation=3, was_active=False, renewal_complete=False,
        stream_state_cleared=not owned, pending_inputs=[], handoff_error=None,
    )
    host._close_independent_asr = AsyncMock()

    await coordinator._clear_retired_state(record, reset_starting_count=False, preserve_pending_input=False)

    # An ask still on its way will know that its session ended.
    assert (getattr(manager, "_session_end_mark", None) is not None) is owned
    # Still held until the user speaks; then not, in the next session.
    assert manager._asked_external_this_input() is True
    # She greets first there: a turn ends before the user has said anything.
    TurnMixin._close_turn_tool_state(manager)
    assert manager._asked_external_this_input() is True
    TurnMixin._publish_user_utterance_to_plugin_bus(manager, "帮我订个闹钟", is_voice_source=False)
    assert manager._asked_external_this_input() is (not owned)


@pytest.mark.asyncio
@pytest.mark.parametrize("given", [None, "speech-0"])
async def test_the_end_of_a_reports_speech_is_only_for_its_own_turn(given):
    # A user turn begun meanwhile has its own speech, which an unchecked end
    # signal would cut off.
    manager = _proactive_manager()
    asked: list[object] = []

    async def tts_done(_where, expected_speech_id=None):
        asked.append(expected_speech_id)

    manager._request_tts_done_for_turn = tts_done
    if given is None:
        await manager.handle_proactive_complete()
    else:
        await manager.handle_proactive_complete(expected_speech_id=given, expected_user_engagement_time=100.0)

    assert asked == ["speech-1" if given is None else given]


# ---------------------------------------------------------------------------
# PR 4: Fable §8.2 self_settings definitive status & cross_server ON/OFF split
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "status", "acted", "expected"),
    [
        ("set", "applied", True, True),
        ("set", "card_sent", True, True),
        ("undo", "rolled_back", True, True),
        ("set", "unchanged", False, True),
        ("set", "denied", False, True),
        ("set", "guided", False, True),
        ("set", "blocked", False, True),
        ("undo", "denied", False, True),
        # Read-only queries and error outcomes must NOT suppress turn-check.
        ("list", "listed", False, False),
        ("get", "got", False, False),
        ("get", "denied", False, False),
        ("set", "invalid", False, False),
        ("set", "unavailable", False, False),
        ("set", "failed", False, False),
        ("undo", "nothing_to_undo", False, False),
    ],
)
async def test_self_settings_tool_marks_acted_on_definitive_write_outcomes_only(
    monkeypatch, action, status, acted, expected
):
    from main_logic.self_settings import service as self_settings_service

    manager = _manager()
    manager._register_builtin_tools()
    manager._latest_user_utterance = "帮我打开字幕"
    manager.current_speech_id = "speech-def"
    manager._turn_acted_through_tools = False

    async def _fake_exec(**kwargs):
        if kwargs.get("return_result"):
            return {"status": status, "text": "ok", "acted": acted}
        return ("ok", acted)

    monkeypatch.setattr(self_settings_service, "execute_tool_call", _fake_exec)
    await manager._on_tool_call(
        ToolCall(
            call_id="ss-1",
            name="self_settings",
            arguments={"action": action, "request": "字幕"},
            reply_owner=SimpleNamespace(speech_id="speech-def"),
        )
    )
    assert manager._turn_acted_through_tools is expected

    # Stale turn NEVER marks _turn_acted_through_tools even for definitive statuses.
    manager._turn_acted_through_tools = False
    await manager._on_tool_call(
        ToolCall(
            call_id="ss-stale",
            name="self_settings",
            arguments={"action": "set", "request": "字幕"},
            reply_owner=SimpleNamespace(speech_id="older-speech"),
        )
    )
    assert manager._turn_acted_through_tools is False


@pytest.mark.asyncio
async def test_sync_connector_nekopower_off_mutual_exclusion_and_single_inflight_supersession(monkeypatch):
    async def memory(
        endpoint, name, payload, *, timeout_s, language=None, render_language=None,
        detailed=None, summary_in_background=False, boundary_id=None, recent_context=None,
    ):
        return True, "", {}

    on_calls: list[str] = []
    off_calls: list[dict] = []
    started_events: list[asyncio.Event] = []
    cancelled_events: list[asyncio.Event] = []
    allow_finish = asyncio.Event()

    async def fake_on(
        character_name,
        trigger,
        messages,
        *,
        conversation_id=None,
        language=None,
        settings_write_generation=None,
        user_turn_serial=None,
    ):
        on_calls.append(trigger)
        return True

    async def fake_off(
        character_name,
        *,
        user_text,
        reply_text,
        conversation_id=None,
        language=None,
        source_message_ref=None,
        initial_write_generation=None,
        builtin_turn_serial=None,
    ):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        started_events.append(started)
        cancelled_events.append(cancelled)
        off_calls.append(
            {
                "user_text": user_text,
                "conversation_id": conversation_id,
                "initial_write_generation": initial_write_generation,
            }
        )
        started.set()
        try:
            await allow_finish.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", fake_on)
    monkeypatch.setattr(cross_server, "_run_local_self_settings_turn_check", fake_off)

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            agent_enabled_provider=lambda: False,
            conversation_id_provider=lambda: "conv-off-1",
        )
    )
    try:
        # 1. Ordinary chitchat while OFF: 0 calls to ON or OFF sidecar.
        for item in (_said("今天好累啊"), _replied("辛苦啦"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        assert on_calls == []
        assert off_calls == []

        # 2. Setting cue while OFF: spawns local sidecar ONLY (strictly mutually exclusive with ON).
        for item in (_said("帮我打开悬浮字幕"), _replied("好，这就开"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        assert len(started_events) == 1
        await asyncio.wait_for(started_events[0].wait(), timeout=2.0)
        assert on_calls == []
        assert len(off_calls) == 1 and off_calls[0]["conversation_id"] == "conv-off-1"

        # 3. R2-2: Follow-up user transcript ("谢谢") MUST NOT cancel the in-flight local turn check.
        queue.put_nowait(_said("谢谢"))
        await _drained(queue)
        await asyncio.sleep(0.02)
        assert cancelled_events[0].is_set() is False

        # 4. R3-2 & R3-16: Completing a polite chitchat turn ("谢谢" / "不客气") MUST NOT cancel slot #0;
        # only a subsequent settings-like turn supersedes and cancels slot #0, spawning slot #1.
        for item in (_replied("不客气"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        await asyncio.sleep(0.02)
        assert not cancelled_events[0].is_set()
        for item in (_said("把反套话关掉"), _replied("好，关掉"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        await asyncio.wait_for(cancelled_events[0].wait(), timeout=2.0)
        assert len(started_events) == 2
        await asyncio.wait_for(started_events[1].wait(), timeout=2.0)

        # 5. renew session MUST NOT cancel the in-flight local turn check (#1).
        queue.put_nowait({"type": "system", "data": "renew session"})
        await _drained(queue)
        await asyncio.sleep(0.02)
        assert not cancelled_events[1].is_set()

        # 6. session end without acted_through_tools MUST NOT cancel #1, while
        # session end with acted_through_tools DOES cancel it cleanly; connector teardown
        # cancels any subsequently spawned local turn check (#2).
        queue.put_nowait({"type": "system", "data": "session end"})
        await _drained(queue)
        await asyncio.sleep(0.02)
        assert not cancelled_events[1].is_set()

        queue.put_nowait({"type": "system", "data": "session end", "acted_through_tools": True})
        await _drained(queue)
        await asyncio.wait_for(cancelled_events[1].wait(), timeout=2.0)

        for item in (_said("帮我打开悬浮字幕"), _replied("马上"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        assert len(started_events) == 3
        await asyncio.wait_for(started_events[2].wait(), timeout=2.0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(cancelled_events[2].wait(), timeout=2.0)
    finally:
        allow_finish.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_on", [False, True], ids=["nekopower-off", "nekopower-on"])
async def test_sync_connector_builtin_gate_needs_a_turn_without_a_toolkit_call(monkeypatch, agent_on):
    async def memory(
        endpoint, name, payload, *, timeout_s, language=None, render_language=None,
        detailed=None, summary_in_background=False, boundary_id=None, recent_context=None,
    ):
        return True, "", {}

    on_calls: list[dict] = []
    off_calls: list[dict] = []
    off_started: list[asyncio.Event] = []
    off_cancelled: list[asyncio.Event] = []
    allow_finish = asyncio.Event()

    async def fake_on(character_name, trigger, messages, *, conversation_id=None, language=None,
                      settings_write_generation=None, user_turn_serial=None):
        on_calls.append({"trigger": trigger, "user_turn_serial": user_turn_serial})
        return True

    async def fake_off(character_name, *, user_text, reply_text, conversation_id=None, language=None,
                       source_message_ref=None, initial_write_generation=None, builtin_turn_serial=None,
                       settings_gate=True):
        started, cancelled = asyncio.Event(), asyncio.Event()
        off_started.append(started)
        off_cancelled.append(cancelled)
        off_calls.append({"user_text": user_text, "builtin_turn_serial": builtin_turn_serial, "settings_gate": settings_gate})
        started.set()
        try:
            await allow_finish.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", fake_on)
    monkeypatch.setattr(cross_server, "_run_local_self_settings_turn_check", fake_off)
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue, "Lan", config={"bullet": False},
            agent_enabled_provider=lambda: agent_on,
            conversation_id_provider=lambda: "conv-b",
        )
    )

    def turn_end(serial, called=False):
        msg = {"type": "system", "data": "turn end", "user_turn_serial": serial}
        if called:
            msg["toolkit_called"] = True
        return msg

    try:
        # She called the toolkit (it found nothing): no builtin follow-up for this turn.
        for item in (_said("放一首晴天"), _replied("没找到这首歌"), turn_end(1, called=True)):
            queue.put_nowait(item)
        await _drained(queue)
        # She did not: the turn is checked with its serial.
        for item in (_said("放一首晴天"), _replied("我放不了歌"), turn_end(2)):
            queue.put_nowait(item)
        await _drained(queue)
        if agent_on:
            assert on_calls == [
                {"trigger": "turn_end", "user_turn_serial": None},
                {"trigger": "turn_end", "user_turn_serial": 2},
            ]
            assert off_calls == []
            return
        assert on_calls == []
        assert [c["builtin_turn_serial"] for c in off_calls] == [2]
        # Only the builtin gate let it in: a settings verdict will be left alone.
        assert [c["settings_gate"] for c in off_calls] == [False]
        allow_finish.set()
        await asyncio.sleep(0.02)
        allow_finish.clear()

        # A settings check in flight is not cut short by a turn that only looks musical.
        for item in (_said("帮我打开悬浮字幕"), _replied("好，这就开"), turn_end(3)):
            queue.put_nowait(item)
        await _drained(queue)
        assert len(off_started) == 2
        await asyncio.wait_for(off_started[1].wait(), timeout=2.0)
        for item in (_said("放一首晴天"), _replied("我放不了歌"), turn_end(4)):
            queue.put_nowait(item)
        await _drained(queue)
        await asyncio.sleep(0.02)
        assert not off_cancelled[1].is_set()
        assert len(off_calls) == 2
        allow_finish.set()
        await asyncio.sleep(0.02)
        allow_finish.clear()

        # An earlier builtin-only check is superseded by the next one.
        for item in (_said("放一首晴天"), _replied("我放不了歌"), turn_end(5)):
            queue.put_nowait(item)
        await _drained(queue)
        await asyncio.wait_for(off_started[2].wait(), timeout=2.0)
        for item in (_said("那放首稻香"), _replied("好的"), turn_end(6)):
            queue.put_nowait(item)
        await _drained(queue)
        await asyncio.wait_for(off_cancelled[2].wait(), timeout=2.0)
        assert [c["builtin_turn_serial"] for c in off_calls][-2:] == [5, 6]
    finally:
        allow_finish.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_r2_4_snapshot_settings_write_generation_before_original_output_finish(monkeypatch):
    from main_logic.self_settings import service as ss_service, turn_check as ss_turn_check

    async def memory(
        endpoint, name, payload, *, timeout_s, language=None, render_language=None,
        detailed=None, summary_in_background=False, boundary_id=None, recent_context=None,
    ):
        return True, "", {}

    on_captured: list[dict] = []
    off_captured: list[dict] = []
    off_done = asyncio.Event()
    agent_enabled = [True]
    conv_seq = [1]

    async def fake_on(
        character_name,
        trigger,
        messages,
        *,
        conversation_id=None,
        language=None,
        settings_write_generation=None,
        user_turn_serial=None,
    ):
        on_captured.append(
            {
                "trigger": trigger,
                "conversation_id": conversation_id,
                "settings_write_generation": settings_write_generation,
                "current_gen": ss_service.get_settings_write_generation(character_name),
            }
        )
        return True

    async def fake_off(
        character_name,
        *,
        user_text,
        reply_text,
        conversation_id=None,
        language=None,
        source_message_ref=None,
        initial_write_generation=None,
        builtin_turn_serial=None,
    ):
        off_captured.append(
            {
                "conversation_id": conversation_id,
                "initial_write_generation": initial_write_generation,
                "current_gen": ss_service.get_settings_write_generation(character_name),
            }
        )
        off_done.set()

    orig_finish = cross_server.AssistantOriginalBuffer.finish

    async def finish_with_concurrent_write(self, name, *args, **kwargs):
        # Simulate both a setting write AND a conversation switch occurring while finish() awaits.
        ss_service.bump_settings_write_generation(name, scope="global")
        conv_seq[0] += 1
        return await orig_finish(self, name, *args, **kwargs)

    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", fake_on)
    monkeypatch.setattr(cross_server, "_run_local_self_settings_turn_check", fake_off)
    monkeypatch.setattr(cross_server.AssistantOriginalBuffer, "finish", finish_with_concurrent_write)

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            agent_enabled_provider=lambda: agent_enabled[0],
            conversation_id_provider=lambda: f"conv-r2-4-{conv_seq[0]}",
        )
    )
    try:
        # 1. NekoPower ON turn_end captures generation AND conversation_id BEFORE finish() runs.
        gen_before_on = ss_service.get_settings_write_generation("Lan")
        cid_before_on = f"conv-r2-4-{conv_seq[0]}"
        for item in (_said("帮我打开悬浮字幕"), _replied("好的"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        assert len(on_captured) == 1
        assert on_captured[0]["trigger"] == "turn_end"
        assert on_captured[0]["conversation_id"] == cid_before_on
        assert on_captured[0]["settings_write_generation"] == gen_before_on
        assert on_captured[0]["current_gen"] > gen_before_on

        # 2. NekoPower OFF turn_end captures generation AND conversation_id BEFORE finish() runs.
        agent_enabled[0] = False
        gen_before_off = ss_service.get_settings_write_generation("Lan")
        cid_before_off = f"conv-r2-4-{conv_seq[0]}"
        for item in (_said("帮我打开悬浮字幕"), _replied("好的"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        await _drained(queue)
        await asyncio.wait_for(off_done.wait(), timeout=2.0)
        assert len(off_captured) == 1
        assert off_captured[0]["conversation_id"] == cid_before_off
        assert off_captured[0]["initial_write_generation"] == gen_before_off
        assert off_captured[0]["current_gen"] > gen_before_off

        # Passing that pre-finish generation into run_local_self_settings_turn_check aborts as stale BEFORE calling LLM.
        llm_called = False

        class _FailLLM:
            async def complete(self, *args, **kwargs):
                nonlocal llm_called
                llm_called = True
                raise AssertionError("stale local turn check must abort before Stage 1 LLM")

        stale_out = await ss_turn_check.run_local_self_settings_turn_check(
            character_name="Lan",
            user_text="帮我打开悬浮字幕",
            reply_text="好的",
            lang="zh",
            conversation_id=cid_before_off,
            llm=_FailLLM(),
            initial_write_generation=gen_before_off,
        )
        assert stale_out.aborted_stale is True
        assert stale_out.reason == "stale"
        assert llm_called is False

        # 3. NekoPower ON session_end (cut off mid-turn) also captures generation AND conversation_id BEFORE finish().
        agent_enabled[0] = True
        gen_before_se = ss_service.get_settings_write_generation("Lan")
        cid_before_se = f"conv-r2-4-{conv_seq[0]}"
        for item in (_said("帮我打开字幕"), _replied("好"), {"type": "system", "data": "session end"}):
            queue.put_nowait(item)
        await _drained(queue)
        assert len(on_captured) == 2
        assert on_captured[1]["trigger"] == "session_end"
        assert on_captured[1]["conversation_id"] == cid_before_se
        assert on_captured[1]["settings_write_generation"] == gen_before_se
        assert on_captured[1]["current_gen"] > gen_before_se
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_r3_3_local_turn_check_drain_wait_does_not_hang_on_uncancellable_cleanup(monkeypatch):
    async def memory(
        endpoint, name, payload, *, timeout_s, language=None, render_language=None,
        detailed=None, summary_in_background=False, boundary_id=None, recent_context=None,
    ):
        remembered.set()
        return True, "", {}

    remembered = asyncio.Event()
    started = asyncio.Event()
    release_cleanup = asyncio.Event()
    checks = []

    async def stubborn_local_check(*args, **kwargs):
        checks.append(asyncio.current_task())
        started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            # Simulate slow async cleanup inside a cancelled task that exceeds drain budget.
            await release_cleanup.wait()
            raise

    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_run_local_self_settings_turn_check", stubborn_local_check)

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            agent_enabled_provider=lambda: False,
            conversation_id_provider=lambda: "conv-r3-3",
        )
    )
    try:
        for item in (_said("帮我打开悬浮字幕"), _replied("好的"), {"type": "system", "data": "turn end"}):
            queue.put_nowait(item)
        # Not a deadline under test, only a guard against waiting forever.
        await asyncio.wait_for(asyncio.gather(started.wait(), remembered.wait()), timeout=30.0)

        # Measure the stop in loop time that only this test moves. A real clock also counts
        # however long the machine froze, which is not a wait the connector chose.
        loop = asyncio.get_running_loop()
        began = now = loop.time()
        with monkeypatch.context() as clock:
            clock.setattr(loop, "time", lambda: now)
            task.cancel()
            while not task.done() and now - began < 5.0:
                now += 0.01
                for _ in range(10):
                    await asyncio.sleep(0)
        assert task.cancelled()
        # It gave up on the check rather than seeing it end, and within that check's own budget.
        assert not checks[0].done()
        assert now - began < cross_server.LOCAL_TURN_CHECK_DRAIN_TIMEOUT_S + 0.05
    finally:
        release_cleanup.set()
        task.cancel()
        await asyncio.gather(task, *checks, return_exceptions=True)
