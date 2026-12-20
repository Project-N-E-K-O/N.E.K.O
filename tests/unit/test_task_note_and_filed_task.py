"""She agreed to do it: the note that gets it done, and the record when it was done for her.

Two halves of one behaviour, over whole offline turns (only the provider
transport is faked, see ``tests.unit.test_offline_turn_cancellation_e2e``):

* the **task note** rides the requests of a turn the user started while the
  session carries the task tools, with or without anything looked up, also in
  the requests after a tool result, and is in no history and no later turn. It
  goes once she made such a call herself, and is back when one was made for her;
* a task the post-turn check **filed for her** shows up as her own call, with
  its receipt, in the reply she agreed in, whatever was said since, and
  nowhere at all when that turn cannot be told for certain.
"""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import main_logic.omni_offline_client._genai_support as _ofc_genai
from config.prompts.prompts_task_tools import DISPATCH_TOOL_NAME
from config.prompts.prompts_turn_context import TURN_CONTEXT_TASK_NOTE
from main_logic.core.turn_context import TurnContextMixin
from main_logic.omni_offline_client import TurnContext
from main_logic.tool_calling import ToolDefinition, ToolResult
from main_logic.turn_context import with_task_note
from tests.unit.test_offline_turn_cancellation_e2e import _client, _text, _tool_calls
from utils.llm_client import HumanMessage
from utils.llm_client.genai_support import (
    _thought_signature_from_extra_content, composed_tool_call_extra_content,
)
from utils.turn_check import user_turn_key

pytestmark = pytest.mark.unit

_NOTE = TURN_CONTEXT_TASK_NOTE["zh"]
_LOOKED_UP = "======以下为本轮参考======\n往事\n======以上为本轮参考======"


@pytest.fixture(autouse=True)
def _no_tracker(monkeypatch):
    monkeypatch.setattr(_ofc_genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)


async def _handler(call):
    return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})


def _tool(name=DISPATCH_TOOL_NAME, source="builtin"):
    return ToolDefinition(
        name=name, description=name, parameters={"type": "object", "properties": {}},
        metadata={"source": source},
    )


def _session(*replies, tools=(DISPATCH_TOOL_NAME, "lookup")):
    client = _client(handler=_handler)
    client._tool_definitions = [_tool(name) for name in tools]
    client.script = [[_text(reply), _text("", "stop")] if isinstance(reply, str) else [reply] for reply in replies]
    return client


def _manager(session, *, source="builtin", language="zh"):
    """The manager state the note and the record are taken from."""
    tools = {DISPATCH_TOOL_NAME: _tool(source=source)}
    manager = SimpleNamespace(
        session=session, user_language=language, is_active=True, lanlan_name="L",
        session_start_time=datetime(2026, 12, 20, tzinfo=timezone.utc),
        tool_registry=SimpleNamespace(get=tools.get),
        current_speech_id="s0", _user_turn_serial=0, _user_turn_serial_by_speech_id={},
    )
    manager.record_filed_task = lambda filed: TurnContextMixin.record_filed_task(manager, filed)
    return manager


async def _say(manager, text, context=None):
    """One turn of the user's, noted and sent as the text entry does."""
    manager._user_turn_serial += 1
    manager.current_speech_id = f"s{manager._user_turn_serial}"
    manager._user_turn_serial_by_speech_id[manager.current_speech_id] = manager._user_turn_serial
    context = with_task_note(manager, context, manager.session, text)
    await manager.session.stream_text(text, turn_context=context)
    return context.turn_key if context is not None else ""


def _seen(request):
    """``(role, text, calls)`` per message of a request."""
    out = []
    for item in request:
        if isinstance(item, dict):
            calls = tuple(
                (call["function"]["name"], json.loads(call["function"]["arguments"]))
                for call in item.get("tool_calls") or ()
            )
            out.append((item["role"], str(item.get("content") or ""), calls))
        else:
            out.append((item.type, item.content, ()))
    return out


def _history(client):
    return [m if isinstance(m, dict) else (m.type, m.content) for m in client._conversation_history]


def _filed(key, task="把音量调小一点", receipt="已受理：把音量调小一点"):
    return {"turn_key": key, "task": task, "receipt": receipt}


# ---- the note ----------------------------------------------------------------


async def test_the_note_closes_a_turn_with_nothing_looked_up_and_is_gone_from_the_next():
    manager = _manager(_session("好，这就调。", "嗯？"))
    await _say(manager, "音量调小点")
    await manager.session.stream_text("没事")

    first, second = (_seen(request) for request in manager.session.requests)
    assert first[-2:] == [("human", "音量调小点", ()), ("human", _NOTE, ())]
    assert all(_NOTE not in text for _role, text, _calls in second)
    assert _NOTE not in json.dumps(_history(manager.session), ensure_ascii=False)


async def test_the_note_comes_last_after_what_was_looked_up():
    manager = _manager(_session("好。"))
    await _say(manager, "音量调小点", TurnContext(ephemeral=HumanMessage(content=_LOOKED_UP)))

    assert _seen(manager.session.requests[0])[-1] == ("human", f"{_LOOKED_UP}\n{_NOTE}", ())


async def test_the_note_stays_in_front_of_the_turns_own_tool_round():
    manager = _manager(_session(_tool_calls("call_1", text="好，"), "交代下去啦。"))
    await _say(manager, "音量调小点")

    _first, after_receipt = (_seen(request) for request in manager.session.requests)
    assert [role for role, _text_, _calls in after_receipt[-4:]] == ["human", "human", "assistant", "tool"]
    assert after_receipt[-3][1] == _NOTE


async def test_the_note_goes_once_she_did_it_herself_and_returns_after_one_done_for_her():
    call = _tool_calls("call_1", text="好，")
    call.tool_call_deltas[0]["function"]["name"] = DISPATCH_TOOL_NAME
    manager = _manager(_session("在呢。", call, "交代下去啦。", "嗯嗯。", "行，这就调。", "都好。", "好。"))

    async def noted(text):
        sent = len(manager.session.requests)
        key = await _say(manager, text)
        return any(text_ == _NOTE for _role, text_, _calls in _seen(manager.session.requests[sent])), key

    assert (await noted("在吗"))[0] is True, "nothing was asked of her yet"
    assert (await noted("音量调小点"))[0] is True
    assert (await noted("今天好累"))[0] is False
    still_quiet, key = await noted("再小一点")
    assert still_quiet is False and key, "a turn without the note is named all the same"
    assert manager.record_filed_task(_filed(key)) is True
    assert (await noted("怎么样了"))[0] is True


async def test_another_tool_of_hers_does_not_count_as_a_task():
    manager = _manager(_session(_tool_calls("call_1", text="好，"), "看过啦。", "嗯。"))
    await _say(manager, "看看屏幕")
    await _say(manager, "音量调小点")
    assert _seen(manager.session.requests[-1])[-1][1] == _NOTE


@pytest.mark.parametrize("case", ["no_task_tool", "tools_refused", "no_handler", "plugin_tool", "no_words", "realtime"])
def test_no_note_where_it_could_not_be_followed(case):
    session = _session("好。", tools=("lookup",) if case == "no_task_tool" else (DISPATCH_TOOL_NAME,))
    manager = _manager(session, source="plugin" if case == "plugin_tool" else "builtin")
    if case == "tools_refused":
        session._openai_tools_unsupported = True
    if case == "no_handler":
        session.on_tool_call = None
    looked_up = TurnContext(ephemeral=HumanMessage(content=_LOOKED_UP))
    text = "  " if case == "no_words" else "音量调小点"
    target = object() if case == "realtime" else session

    assert with_task_note(manager, looked_up, target, text) is looked_up
    assert with_task_note(manager, None, target, text) is None


def _noted_requests(client, provider="openai"):
    """Per request of the turn, whether it carried the note."""
    def texts(item):
        if provider == "gemini":
            return [getattr(part, "text", None) or "" for part in item.parts or []]
        return [item.get("content") if isinstance(item, dict) else item.content]
    return [any(_NOTE in str(text) for item in request for text in texts(item)) for request in client.requests]


@pytest.mark.parametrize("refusal", [
    "400: tool use is not supported with images", "this model does not support tools",
])
async def test_a_request_resent_without_tools_goes_without_the_note(refusal):
    manager = _manager(_session("好。", "好。"))
    manager.session.script[0] = RuntimeError(refusal)
    await _say(manager, "看看这张图，再把音量调小")

    assert _noted_requests(manager.session) == [True, False]


async def test_a_request_with_images_carries_no_note_once_they_rule_out_tools():
    manager = _manager(_session("好。", "好。"))
    session = manager.session
    session._openai_tools_unsupported_with_images = True
    await _say(manager, "音量调小点")
    picture = HumanMessage(content=[
        {"type": "text", "text": "看"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
    ])
    session._conversation_history.append(picture)
    await _say(manager, "再小一点")

    assert _noted_requests(session) == [True, False]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_a_turn_whose_tools_went_away_before_it_was_sent_carries_no_note(provider):
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart

    client = _client(provider, handler=_handler)
    client._tool_definitions = [_tool()]
    client.script = [[_text("好。"), _text("", "stop")] if provider == "openai" else [_GenaiChunk([_GenaiPart(text="好。")])]]
    context = with_task_note(_manager(client), None, client, "音量调小点")
    assert context.task_note == _NOTE
    client._tool_definitions = []
    await client.stream_text("音量调小点", turn_context=context)

    assert _noted_requests(client, provider) == [False]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_the_closing_request_after_the_last_tool_round_carries_no_note(provider):
    from tests.unit.test_offline_turn_cancellation_e2e import _gemini_calls
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart

    client = _client(provider, handler=_handler, cap=1)
    client._tool_definitions = [_tool(), _tool("lookup")]
    client.script = (
        [[_tool_calls("call_1")], [_text("好。"), _text("", "stop")]] if provider == "openai"
        else [[_gemini_calls("call_1")], [_GenaiChunk([_GenaiPart(text="好。")])]]
    )
    await _say(_manager(client), "音量调小点")

    assert _noted_requests(client, provider) == [True, False]


def test_the_note_is_in_the_language_of_the_session_and_in_every_language():
    assert set(TURN_CONTEXT_TASK_NOTE) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for language, note in TURN_CONTEXT_TASK_NOTE.items():
        assert note.startswith("======[") and note.endswith("======") and note.count("======") == 2
        session = _session("ok")
        context = with_task_note(_manager(session, language=language), None, session, "x")
        assert context.request_ephemeral().content == note


# ---- a task filed for her ----------------------------------------------------


async def test_a_filed_task_shows_as_her_own_call_in_the_reply_she_agreed_in():
    manager = _manager(_session("好，这就调。", "在呢。", "都好。", "嗯。"))
    key = await _say(manager, "音量调小点")
    # The check takes its time: the user has said something else by then.
    await _say(manager, "你在吗")
    saved = _history(manager.session)

    assert manager.record_filed_task(_filed(key)) is True
    await _say(manager, "怎么样")

    request = _seen(manager.session.requests[-1])
    at = request.index(("human", "音量调小点", ()))
    assert request[at + 1:at + 4] == [
        ("assistant", "好，这就调。", ((DISPATCH_TOOL_NAME, {"task": "把音量调小一点"}),)),
        ("tool", "已受理：把音量调小一点", ()),
        ("human", "你在吗", ()),
    ]
    said, receipt = manager.session.requests[-1][at + 1:at + 3]
    assert said["tool_calls"][0]["id"] == receipt["tool_call_id"]
    assert "extra_content" not in said["tool_calls"][0]
    # Only what the model is shown: the saved history keeps the plain reply.
    assert _history(manager.session)[:len(saved)] == saved
    # The report may be delivered again: on record already, and shown once. Not
    # so another task under the same turn.
    assert manager.record_filed_task(_filed(key)) is True
    assert manager.record_filed_task(_filed(key, receipt="已受理：另一件")) is False
    assert manager.record_filed_task(_filed(key, task="另一件")) is False
    await _say(manager, "好")
    calls = [call for _role, _text_, calls in _seen(manager.session.requests[-1]) for call in calls]
    assert calls == [(DISPATCH_TOOL_NAME, {"task": "把音量调小一点"})]


@pytest.mark.parametrize("case", [
    "other_turn", "other_words", "unnamed", "wiped", "replaced_session", "called_herself", "cut_off", "task_cancelled",
    "tool_gone", "no_receipt",
])
async def test_a_turn_that_cannot_be_told_for_certain_gets_no_record(case):
    first = _tool_calls("call_1", text="好，") if case == "called_herself" else "好，这就调。"
    manager = _manager(_session(first, "在呢。", "都好。"))
    if case == "cut_off":
        async def cut():
            await manager.session.handle_interruption()
        manager.session.script[0] = [_text("好，"), cut, _text("这就调。"), _text("", "stop")]
    if case == "task_cancelled":
        async def cancel():
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        manager.session.script[0] = [_text("好，"), cancel, _text("这就调。"), _text("", "stop")]
        with pytest.raises(asyncio.CancelledError):
            await asyncio.ensure_future(_say(manager, "音量调小点"))
        key = with_task_note(manager, None, manager.session, "音量调小点").turn_key
        assert key and _history(manager.session)[-1] == ("ai", "好，"), "what she had said is kept"
    else:
        key = await _say(manager, "音量调小点")
    filed = _filed(key)
    if case == "other_turn":
        serial, digest = key.split(":")
        filed["turn_key"] = f"{int(serial) + 1}:{digest}"
    elif case == "other_words":
        # A reply that ended late: this turn's serial, the next turn's words.
        from main_logic.self_settings.turn_check import get_live_conversation_id

        filed["turn_key"] = user_turn_key(get_live_conversation_id(manager), 1, "你在吗")
        assert filed["turn_key"].startswith("1:")
    elif case == "unnamed":
        filed["turn_key"] = ""
    elif case == "wiped":
        manager.session._conversation_history = manager.session._conversation_history[:1]
    elif case == "replaced_session":
        manager.session = _session("在呢。")
    elif case == "tool_gone":
        manager.session._tool_definitions = []
    elif case == "no_receipt":
        filed["receipt"] = " "

    assert manager.record_filed_task(filed) is False
    await manager.session.stream_text("再说")
    assert all(call[0] != DISPATCH_TOOL_NAME for _r, _t, calls in _seen(manager.session.requests[-1]) for call in calls)


async def test_a_reply_under_an_id_whose_turn_is_not_known_is_not_named():
    manager = _manager(_session("好。"))
    manager.current_speech_id = "never-noted"
    context = with_task_note(manager, None, manager.session, "音量调小点")
    assert context.task_note == _NOTE and context.turn_key == ""


async def test_a_record_follows_its_user_message_when_that_is_replaced():
    manager = _manager(_session("好，这就调。", "在呢。"))
    key = await _say(manager, "音量调小点")
    history = manager.session._conversation_history
    old = next(message for message in history if getattr(message, "content", "") == "音量调小点")
    new = HumanMessage(content="音量调小点")
    history[history.index(old)] = new
    manager.session._rebind_resident_anchor(old, new)

    assert manager.record_filed_task(_filed(key)) is True


async def test_only_the_last_few_turns_stay_nameable_but_records_stay():
    manager = _manager(_session(*[f"好{i}。" for i in range(12)]))
    keys = [await _say(manager, "第0件")]
    assert manager.record_filed_task(_filed(keys[0])) is True
    for index in range(1, 12):
        keys.append(await _say(manager, f"第{index}件"))

    assert manager.record_filed_task(_filed(keys[1])) is False
    assert manager.record_filed_task(_filed(keys[-1])) is True
    shown = _seen(manager.session._dialog_messages_for_provider(manager.session._conversation_history))
    assert sum(bool(calls) for _role, _said, calls in shown) == 2


@pytest.mark.parametrize("ending", ["repetition", "close"])
async def test_a_history_that_is_gone_is_not_kept_alive_by_its_turns(ending):
    manager = _manager(_session("好，这就调。", "好，这就调。", "好，这就调。"))
    session = manager.session
    if ending == "repetition":
        for _ in range(3):
            await _say(manager, "音量调小点")
    else:
        await _say(manager, "音量调小点")
        assert session._spoken_turns()
        session.llm = None
        await session.close()
    assert not any(isinstance(message, HumanMessage) for message in session._conversation_history)
    assert session._spoken_turns() == []


# ---- Gemini wants its calls signed -------------------------------------------


@pytest.mark.parametrize("model, base_url, provider_type, dialect, signed", [
    ("gemini-3-flash", "https://generativelanguage.googleapis.com/v1beta/openai/", "gemini", "gemini", True),
    ("google/gemini-3-flash", "https://openrouter.ai/api/v1", "openrouter", "openrouter", True),
    ("free-model", "https://www.lanlan.app/text/v1", "free", "free", True),
    ("free-model", "https://www.lanlan.tech/text/v1", "free", "free", False),
    ("qwen3.8-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen", "qwen", False),
    ("deepseek-flash", "https://api.deepseek.com/v1", "deepseek", "deepseek", False),
    ("x", "https://www.lanlan.app/text/v1", "custom", "openai", False),
])
async def test_a_call_put_in_for_her_is_marked_as_unsigned_by_design_only_for_gemini(
    model, base_url, provider_type, dialect, signed,
):
    extra = composed_tool_call_extra_content(model, base_url, provider_type=provider_type, dialect=dialect)
    assert (extra is not None) is signed
    if signed:
        assert _thought_signature_from_extra_content(extra) == b"skip_thought_signature_validator"

    manager = _manager(_session("好，这就调。", "在呢。"))
    key = await _say(manager, "音量调小点")
    session = manager.session
    session.model, session.base_url = model, base_url
    session.provider_type, session.api_protocol = provider_type, dialect
    assert manager.record_filed_task(_filed(key)) is True
    for _ in range(2):  # asked again for every request, and never written back
        view = session._dialog_messages_for_provider(session._conversation_history)
        call = next(m for m in view if isinstance(m, dict) and m.get("tool_calls"))["tool_calls"][0]
        assert call.get("extra_content") == extra


# ---- naming a turn -----------------------------------------------------------


def test_a_turn_key_is_the_same_on_both_sides_and_different_for_anything_else():
    key = user_turn_key("conv:1", 3, "帮我  把音量\n调小")
    assert key == user_turn_key("conv:1", 3, " 帮我 把音量 调小 ")
    assert len({key, user_turn_key("conv:2", 3, "帮我 把音量 调小"), user_turn_key("conv:1", 4, "帮我 把音量 调小"),
                user_turn_key("conv:1", 3, "帮我 把音量 调大")}) == 4
    assert "音量" not in key
    for unknown in (("", 3, "x"), (None, 3, "x"), ("conv:1", None, "x"), ("conv:1", True, "x"), ("conv:1", 3, "  ")):
        assert user_turn_key(*unknown) == ""


# ---- main_server: recorded, or told ------------------------------------------


@pytest.mark.parametrize("recorded", [True, False])
async def test_the_notice_is_queued_and_says_whether_the_task_is_on_record(monkeypatch, recorded):
    from app.main_server import character_runtime as runtime

    asked, told = [], []
    manager = SimpleNamespace(
        lanlan_name="L", session=None, websocket=None,
        record_filed_task=lambda filed: asked.append(filed) or recorded,
        enqueue_agent_callback=told.append,
    )
    monkeypatch.setattr(runtime, "_get_session_manager", lambda _name: manager)
    filed = _filed("1:abc")
    await runtime._handle_agent_event({
        "event_type": "proactive_message", "channel": "nekopower", "lanlan_name": "L",
        "text": "你刚才答应的事已经替你派发了。", "delivery_mode": "passive", "visibility": [],
        "status": "completed", "source_kind": "system", "filed_task": filed,
    })

    assert asked == [filed]
    assert [callback.get("filed_task_key") for callback in told] == ["1:abc" if recorded else None]


@pytest.mark.parametrize("session_now", ["same", "replaced", "replaced_before_sending"])
async def test_the_notice_goes_only_to_a_session_that_does_not_show_the_record(monkeypatch, session_now):
    from main_logic import core as core_module

    def ready(session):
        session._pending_images = []
        session.update_max_response_length = lambda *_args, **_kwargs: None
        # The turn reaches the history, or what was taken for it is queued again.
        session.stream_text = AsyncMock(
            side_effect=lambda _text, *, on_turn_committed=None, **_kwargs: on_turn_committed and on_turn_committed(),
        )
        return session

    def told(session):
        return session.stream_text.await_args.kwargs["system_prefix"] or ""

    recording = _manager(_session("好，这就调。"))
    key = await _say(recording, "音量调小点")
    assert recording.record_filed_task(_filed(key)) is True
    shows, other = ready(recording.session), ready(_session("在呢。"))
    assert (shows.shows_filed_task(key), other.shows_filed_task(key)) == (True, False)
    manager = _entry_manager(other if session_now == "replaced" else shows)
    monkeypatch.setattr(core_module, "dispatch_text_user_message", lambda *_: None)
    for text, name in (("替你派发了", key), ("另一条通知", None)):
        manager.enqueue_agent_callback({
            "origin": "event", "source_kind": "system", "channel": "nekopower", "status": "completed",
            "summary": text, "delivery_mode": "passive", **({"filed_task_key": name} if name else {}),
        })
    if session_now == "replaced_before_sending":
        async def swap(_text):
            # One of the waits between taking the queue and handing the turn over.
            manager.session = other
            return False
        manager._focus_inline_decision = swap
    await manager._process_stream_data_internal({"input_type": "text", "data": "在吗"})

    if session_now == "replaced":
        assert "替你派发了" in told(other) and "另一条通知" in told(other)
    elif session_now == "same":
        assert "替你派发了" not in told(shows) and "另一条通知" in told(shows)
    else:
        assert "替你派发了" not in told(other) and "另一条通知" in told(other)
        # Not told this time, but not lost either: the next turn brings it.
        await manager._process_stream_data_internal({"input_type": "text", "data": "还在吗"})
        assert "替你派发了" in told(other)
    assert manager.pending_agent_callbacks == []


async def test_what_a_plugin_says_is_never_taken_for_a_filed_task(monkeypatch):
    from app.main_server import character_runtime as runtime

    asked = []
    manager = SimpleNamespace(
        lanlan_name="L", session=None, websocket=None,
        record_filed_task=lambda filed: asked.append(filed) or True,
        enqueue_agent_callback=lambda _callback: None,
    )
    monkeypatch.setattr(runtime, "_get_session_manager", lambda _name: manager)
    await runtime._handle_agent_event({
        "event_type": "proactive_message", "channel": "user_plugin", "lanlan_name": "L", "text": "hi",
        "delivery_mode": "passive", "visibility": [], "source_kind": "plugin", "filed_task": _filed("1:abc"),
    })
    await asyncio.sleep(0)
    assert asked == []


# ---- every way a turn of the user's is handed to the offline client ----------


def _entry_manager(session):
    """A manager that runs the real text entry over ``session``."""
    from tests.unit.test_core_game_route_memory_contract import _make_callback_media_manager

    manager = _make_callback_media_manager(session)
    tools = {DISPATCH_TOOL_NAME: _tool()}
    manager.tool_registry = SimpleNamespace(get=tools.get)
    manager._normalize_context_text_for_source = lambda _source, text: text
    manager.session_start_time = datetime(2026, 12, 20, tzinfo=timezone.utc)
    return manager


@pytest.mark.parametrize("source, noted", [("react-chat-window", True), ("", True), ("avatar-drop", False)])
async def test_typed_words_carry_the_note_and_a_drop_prompt_does_not(monkeypatch, source, noted):
    from main_logic import core as core_module

    session = _session("好。")
    session._pending_images = []
    session.update_max_response_length = lambda *_args, **_kwargs: None
    session.stream_text = AsyncMock()
    manager = _entry_manager(session)
    monkeypatch.setattr(core_module, "dispatch_text_user_message", lambda *_: None)
    await manager._process_stream_data_internal({"input_type": "text", "data": " 音量调小点\n", "source": source})

    context = session.stream_text.await_args.kwargs.get("turn_context")
    assert getattr(context, "task_note", None) == (_NOTE if noted else None)
    if noted:
        # The check names the turn from what the sync queue carries: the words
        # put on record for this turn, and the serial its turn end goes out with.
        from main_logic.self_settings.turn_check import get_live_conversation_id

        queued = []
        manager.sync_message_queue = SimpleNamespace(put=queued.append)
        await session.stream_text.await_args.kwargs["input_transcript_callback"]("音量调小点")
        manager._queue_turn_end(None)
        words = next(item["data"]["data"] for item in queued if item["type"] == "user")
        serial = next(item["user_turn_serial"] for item in queued if item.get("data") == "turn end")
        assert context.turn_key == user_turn_key(get_live_conversation_id(manager), serial, words) != ""


def _handoff_manager(session):
    from main_logic.core import LLMSessionManager

    manager = LLMSessionManager.__new__(LLMSessionManager)
    manager.lanlan_name, manager.input_mode, manager.response_backend = "L", "audio", "offline_vlm"
    manager._asr_route_mode, manager._independent_asr_provider = "independent", "qwen"
    manager._multimodal_handoff_lock = asyncio.Lock()
    manager._core_voice_session_swap_lock = asyncio.Lock()
    manager._core_voice_session_swap_barrier_timeout_s = 1.0
    manager.lock = asyncio.Lock()
    manager.ensure_tts_pipeline_alive = AsyncMock()
    manager.user_language = "zh"
    manager.tool_registry = SimpleNamespace(get={DISPATCH_TOOL_NAME: _tool()}.get)
    manager.session = session
    return manager


def _spoken_session():
    session = _session("好。")
    session.submit_external_voice_turn = AsyncMock()
    session.submit_multimodal_turn = AsyncMock()
    return session


async def test_transcribed_words_carry_the_note():
    session = _spoken_session()
    await _handoff_manager(session)._submit_core_voice_turn("音量调小点", turn_id="t1", session_ref=session)
    assert session.submit_external_voice_turn.await_args.kwargs["turn_context"].task_note == _NOTE


@pytest.mark.parametrize("frames_lost", [False, True])
@pytest.mark.parametrize("promoted", [False, True])
async def test_transcribed_words_with_frames_carry_the_note(promoted, frames_lost):
    """Both hand-over paths: a session that is offline already, and one just promoted."""
    session = _spoken_session()
    old = SimpleNamespace(base_url="wss://x", close=AsyncMock()) if promoted else session
    manager = _handoff_manager(old)
    if promoted:
        session.handle_messages = AsyncMock()
        session.close = AsyncMock()
        manager.response_backend = "realtime"
        manager.message_cache_for_new_session, manager.is_preparing_new_session = [], True
        manager.summary_triggered_time, manager.message_handler_task = object(), None
        for name in ("_reset_preparation_state", "_cleanup_pending_session_resources", "_sync_tools_to_active_session"):
            setattr(manager, name, AsyncMock())
        manager._consume_next_session_context_messages = lambda *_args: None
        manager._create_offline_vlm_handoff_candidate = AsyncMock(return_value=(session, 0))
    turn = SimpleNamespace(transcript="音量调小点", source="screen", images=("frame",), turn_id="t1")

    assert await manager._handoff_to_offline_vlm_and_submit(
        turn, expected_session=old, prepared_session=old, operation_is_current=lambda: True,
        cached_turns_before_final=[], visual_still_owned=lambda: not frames_lost,
    ) is True
    submit = session.submit_external_voice_turn if frames_lost else session.submit_multimodal_turn
    assert submit.await_args.kwargs["turn_context"].task_note == _NOTE


async def test_words_handed_to_a_session_swapped_in_meanwhile_are_still_named():
    """Their reply gets an id of its own there, after they were put on record."""
    from main_logic.self_settings.turn_check import get_live_conversation_id

    session = _spoken_session()
    session.prepare_external_voice_turn = AsyncMock(return_value=False)
    manager = _handoff_manager(session)
    manager.is_active, manager.session_start_time = True, datetime(2026, 12, 20, tzinfo=timezone.utc)
    manager.current_speech_id, manager._user_turn_serial = "s3", 3
    manager._user_turn_serial_by_speech_id = {"s3": 3}

    async def rotate():
        manager.current_speech_id = "fresh"

    manager.handle_new_message = rotate
    turn = SimpleNamespace(transcript="音量调小点", source="screen", images=("frame",), turn_id="t1")
    assert await manager._handoff_to_offline_vlm_and_submit(
        turn, expected_session=session, prepared_session=object(), operation_is_current=lambda: True,
        cached_turns_before_final=[], visual_still_owned=lambda: True,
    ) is True

    context = session.submit_multimodal_turn.await_args.kwargs["turn_context"]
    assert context.turn_key == user_turn_key(get_live_conversation_id(manager), 3, "音量调小点") != ""


async def test_a_turn_she_starts_herself_carries_no_note():
    session = _session("来啦。")
    _manager(session)
    await session.prompt_ephemeral("======[系统通知] 有新弹幕======")
    assert all(_NOTE not in text for _role, text, _calls in _seen(session.requests[0]))
