"""Exercise role-local expression with work, game and viewing installed together."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config.prompts import prompts_turn_context as markers
from main_logic import core, public_knowledge
from main_logic.omni_offline_client import TurnContext
from main_logic.role_runtime import expression, runtime
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)
from utils import game_route_state
from utils.llm_client import HumanMessage

pytestmark = pytest.mark.unit


@pytest.fixture
async def topic_role(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "0")
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    session = _make_offline_session_for_callback_media()
    session.stream_text = AsyncMock()
    manager = _make_callback_media_manager(session)
    manager.user_language = "zh-CN"
    profile = {"_reserved": {"character_uid": "a" * 32}}
    manager.character_basic_config = {manager.lanlan_name: profile}
    manager._start_turn_context = lambda *args, **kwargs: SimpleNamespace(session=session)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    base = TurnContext(ephemeral=HumanMessage(content="recall"), memory_ids=("original",))
    manager._collect_turn_context = AsyncMock(return_value=base)
    state = {
        "game_type": "badminton", "_route_activation_id": "round-1",
        "game_route_active": True, "game_started": True, "mode": "duel",
        "last_heartbeat_at": time.time(),
        "last_state": {"score": {"player": 9, "ai": 6}},
    }
    route = game_route_state._route_state_key(manager.lanlan_name, "badminton")
    monkeypatch.setattr(game_route_state, "_game_route_states", {route: state})
    owner = runtime.get_runtime(manager)
    # Exercise the normal composition root, including the order of the readers.
    desk = owner.component("work")
    desk.select("work")
    desk.control("length", "brief")
    view = owner.component("viewing")
    view.selected("clip")
    view.record("clip", "progress", 32, time.monotonic())
    try:
        yield owner, base
    finally:
        await owner.aclose()


def _brief_topic(context, base):
    """Inspect the actual request, keeping recall and its receipt unmodified."""
    assert context.memory_ids == base.memory_ids == ("original",)
    assert context.ephemeral is base.ephemeral and base.ephemeral.content == "recall"
    content = context.request_ephemeral().content
    assert content.endswith("\nrecall")
    lines = content.splitlines()
    start = lines.index(markers.TURN_CONTEXT_ROLE_HEADER["zh"]) + 1
    end = lines.index(markers.TURN_CONTEXT_TURN_END["zh"])
    fact, style = map(json.loads, lines[start:end])
    assert style == {"reply_length": "brief", "prefer": "one sentence unless asked for more"}
    return fact


@pytest.mark.parametrize("question, key", [
    ("这局比分多少？", "game_observation"),
    ("我们看到哪了？", "character_activity"),
    ("还在工作吗？", "role_observation"),
])
async def test_typed_question_keeps_its_subject_and_the_roles_brief_setting(topic_role, question, key):
    owner, base = topic_role
    manager = owner.manager
    session = manager.session

    await core.LLMSessionManager._process_stream_data_internal(
        manager, {"input_type": "text", "source": "react-chat-window", "data": question},
    )
    session.stream_text.assert_awaited_once()
    call = session.stream_text.await_args
    assert call.args[0] == question
    context = call.kwargs["turn_context"]
    topic = _brief_topic(context, base)
    assert set(topic) == {key}
    if key == "game_observation":
        assert topic[key]["score"] == {"player": 9, "ai": 6}
    elif key == "character_activity":
        assert topic[key]["last_reported_video_position_s"] == 32
    else:
        assert topic[key]["mode"] == "work"
    runtime.interrupt(manager)
    assert context.request_ephemeral() is base.ephemeral


async def test_transcribed_score_yields_to_the_next_typed_work_question(topic_role):
    owner, base = topic_role
    manager = owner.manager
    question = "这局比分多少？"
    readers = []
    expression.observe_voice(manager, question, on_role_advice=readers.append)
    [reader] = readers
    transcript = expression.with_advice(base, reader)
    assert transcript.request_ephemeral() is base.ephemeral
    await asyncio.sleep(0)
    manager.session.stream_text.assert_not_called()
    topic = _brief_topic(transcript, base)
    assert set(topic) == {"game_observation"}
    assert topic["game_observation"]["score"] == {"player": 9, "ai": 6}

    await core.LLMSessionManager._process_stream_data_internal(
        manager, {"input_type": "text", "source": "react-chat-window", "data": "还在工作吗？"},
    )
    assert transcript.request_ephemeral() is base.ephemeral
    manager.session.stream_text.assert_awaited_once()
    typed = manager.session.stream_text.await_args.kwargs["turn_context"]
    topic = _brief_topic(typed, base)
    assert set(topic) == {"role_observation"}
    assert topic["role_observation"]["mode"] == "work"
