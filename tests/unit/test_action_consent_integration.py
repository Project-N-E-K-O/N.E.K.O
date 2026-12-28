"""NekoPower refusal through text and voice tool dispatch and the local answer route."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from config.prompts.prompts_nekopower_enable import ENABLE_ASKED, ENABLE_NEKOPOWER_TOOL_NAME as ENABLE
from main_logic import nekopower_enable as cards
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.core.turn import TurnMixin
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.role_runtime import runtime
from main_logic.tool_calling import ToolCall, ToolRegistry
from main_routers import agent_router

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]
STOP = {"component": "music", "action": "stop"}


class Desktop(ToolCallingMixin, TurnMixin):
    def __init__(self, name, client):
        self.lanlan_name = name
        self.character_basic_config = {name: {"_reserved": {"character_uid": name.lower() * 32}}}
        self.user_language = "en"
        self.agent_flags = {"agent_enabled": False}
        self._activity_tracker = Mock()
        self.frames, self.tasks, self.reports = [], [], []
        self.submit_proactive_callback = self.reports.append
        self.websocket = SimpleNamespace(send_json=self.send)
        self.tool_registry = ToolRegistry()
        self._register_enable_nekopower_tool()
        self._register_toolkit_tool()
        self.session = object.__new__(client)
        self.session.on_tool_call = self._make_tool_call_handler(self.session)
        if isinstance(self.session, OmniRealtimeClient):
            self.session._recent_tool_call_times = []
        self.new_input("one")

    def new_input(self, speech_id):
        self.current_speech_id = speech_id
        runtime.interrupt(self)
        self._note_user_turn(text="synthetic")
        if isinstance(self.session, OmniOfflineClient):
            self.session._begin_response_generation(owner=SimpleNamespace(speech_id=speech_id))

    def _fire_task(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task

    async def send(self, frame):
        self.frames.append(frame)

    async def round(self, *calls):
        if isinstance(self.session, OmniRealtimeClient):
            results = []
            for call_id, name, args in calls:
                result = await self.session._execute_tool_call(ToolCall(name, args, call_id))
                assert result.call_id == call_id
                results.append(result.output_as_json_string())
            return results
        history = []
        batch = [SimpleNamespace(id=i, name=name, arguments=json.dumps(args)) for i, name, args in calls]
        generation = self.session._active_response_generation
        count = await self.session._execute_and_append_openai_tool_calls(
            history, batch, generation_is_active=lambda: self.session._response_generation_is_active(generation),
        )
        assert count == len(batch)
        assert [m["role"] for m in history] == ["assistant"] + ["tool"] * count
        assert [m["tool_call_id"] for m in history[1:]] == [c.id for c in batch]
        return [m["content"] for m in history[1:]]


@pytest.fixture
async def roles(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    monkeypatch.setattr("main_logic.core.tool_calling.is_remote_backend_deployment", lambda: False)
    managers = {}
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: managers)
    monkeypatch.setattr(agent_router, "_get_http_client", lambda: pytest.fail("Unexpected agent request"))
    cards.reset_for_tests()

    def create(name, client):
        managers[name] = Desktop(name, client)
        return managers[name]

    try:
        yield create
    finally:
        tasks = [task for manager in managers.values() for task in manager.tasks]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runtime.close_all(list(managers.values()))
        cards.reset_for_tests()


async def decline(frame):
    return await agent_router.proxy_commission_answer(
        frame["task_id"], {"question_id": frame["question_id"], "choice": "no"},
    )


@pytest.mark.parametrize("client", [OmniOfflineClient, OmniRealtimeClient], ids=["text", "voice"])
async def test_rejected_enable_does_not_reopen_on_tool_continuation(roles, client):
    a, b = roles("A", client), roles("B", client)
    asked = ENABLE_ASKED["en"]
    assert await a.round(("ask", ENABLE, {})) == [asked]
    first = a.frames[0]
    assert await decline(first) == {"success": True, "outcome": cards.DECLINED}
    if client is OmniRealtimeClient:
        # A response.done rotation in a voice tool loop is not new user input.
        a.current_speech_id = "continued"
        a._link_tool_continuation("one", "continued")
    retry, stop = await a.round(("retry", ENABLE, {}), ("stop", "toolkit", STOP))
    assert json.loads(stop)["status"] == "nothing_playing"
    assert [frame["type"] for frame in a.frames] == ["nekopower_question", "nekopower_question", "music_command"]
    assert a.frames[1]["question"] is None and a.frames[2]["op"] == "stop"
    assert json.loads(retry) == {"error": cards.DECLINED, "retry": False}
    assert not cards.waiting_card("A")
    assert len(a.reports) == 1 and not a.agent_flags["agent_enabled"]
    assert await b.round(("ask", ENABLE, {})) == [asked]
    a.new_input("two")
    assert await a.round(("fresh", ENABLE, {})) == [asked]
    assert (await decline(first)).status_code == 409
    assert cards.waiting_card("A") == a.frames[-1]["question_id"] != first["question_id"]
    assert cards.waiting_card("B") == b.frames[0]["question_id"]
