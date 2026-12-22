"""A plugin push declared ``speech_only`` only speaks; any other push keeps tools.

Commentary plugins push a line every few seconds. Models sometimes answered one
by calling ``dispatch_task``, and once such a call sat in the history they did it
again and again. Dropping calls on every push is no fix: a due reminder or a
diary invitation is pushed the same way and does want a tool. So the author
declares it, and the host reads that declaration instead of the push's text.

Only the provider transport is faked; the bridge, the event handler, the prompt
builder, the delivery and both tool loops are production code.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import main_logic.omni_offline_client._genai_support as _ofc_genai
from config.prompts.prompts_sys import (
    SYSTEM_NOTIFICATION_EVENT_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_PUSH_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_TAIL,
)
from main_logic.core.callback_render import _build_callback_instruction
from main_logic.core.push_scope import push_scope
from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
from plugin.server.messaging.proactive_bridge import ProactiveBridge
from tests.unit.test_offline_ephemeral_tool_rounds import (
    _recording_handler, _round_step, _seeded, _text_step,
)
from tests.unit.test_offline_turn_cancellation_e2e import _client, _emitted, _history_shape
from tests.unit.test_proactive_sm_integration import _make_mgr

pytestmark = pytest.mark.unit

_SEEDED = [("human", "开局", None), ("ai", "好呀", None)]
_LANGS = ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"]


@pytest.fixture(autouse=True)
def _genai_available(monkeypatch):
    monkeypatch.setattr(_ofc_genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)


async def _pushed_callback(monkeypatch, metadata, *, text="击毁一辆 T-34", event_type=None):
    """The callback a push becomes after the bridge and the main server."""
    from app import main_server

    class _Socket:
        events: list = []

        def send_json(self, event, _flags):
            self.events = [*self.events, event]

    socket = _Socket()
    ProactiveBridge()._dispatch({
        "plugin_id": "demo", "schema": "push_message.v2", "visibility": [],
        "ai_behavior": "respond", "parts": [{"type": "text", "text": text}],
        "metadata": metadata,
    }, socket)
    event = {**socket.events[0], "lanlan_name": "Test"}
    if event_type:
        event["event_type"] = event_type
    manager = MagicMock()
    manager.render_chat_blocks = AsyncMock(return_value=True)
    manager.trigger_agent_callbacks = AsyncMock()
    manager.websocket = None
    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda _n: manager)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda _w: False)
    await main_server._handle_agent_event(event)
    return manager.submit_proactive_callback.call_args.args[0]


def _cb(*, speech_only=False, text="击毁一辆 T-34"):
    return {
        "origin": "event", "status": "completed", "summary": text, "detail": text,
        "source_kind": "plugin", "source_name": "demo", "delivery_mode": "proactive",
        "plugin_push": True, "drop_tool_calls": speech_only,
    }


# ── Only the author's declaration decides ───────────────────────────────────

@pytest.mark.parametrize("metadata, expected", [
    ({"speech_only": True}, True),
    ({}, False),
    ({"speech_only": False}, False),
    ({"speech_only": "true"}, False),
    ({"speech_only": 1}, False),
])
async def test_only_a_declared_push_drops_tool_calls(monkeypatch, metadata, expected):
    # The text talks about tools on purpose: it must not matter.
    callback = await _pushed_callback(monkeypatch, metadata, text="只说话，不要调用工具")
    assert callback["plugin_push"] is True
    assert callback["drop_tool_calls"] is expected


async def test_a_task_result_cannot_declare_itself_speech_only(monkeypatch):
    callback = await _pushed_callback(monkeypatch, {"speech_only": True}, event_type="task_result")
    assert callback["plugin_push"] is False
    assert callback["drop_tool_calls"] is False


# ── Wording ─────────────────────────────────────────────────────────────────

def _build(callbacks, lang="zh", **kwargs):
    return _build_callback_instruction(
        callbacks, lang=lang, character_name="Yui", master_name="Alex", **kwargs,
    )


def _sentence(template, lang):
    """The part of a header that no other header shares: after its last slot."""
    return template[lang].rsplit("}", 1)[1].strip()


@pytest.mark.parametrize("lang", _LANGS)
def test_each_kind_of_push_gets_its_own_wording(lang):
    tail = SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_TAIL[lang]
    push = _build([_cb()], lang, tool_scope="open")
    speech = _build([_cb(speech_only=True)], lang, tool_scope="speech_only")

    assert _sentence(SYSTEM_NOTIFICATION_PLUGIN_PUSH_ACTIVE, lang) in push
    assert tail not in push
    assert _sentence(SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_ACTIVE, lang) in speech
    assert speech.endswith("\n" + tail)
    # The generic plugin guidance ("合适的台词可以照说") would pull her
    # back to repeating the push; speech-only turns get their own guidance instead
    # (own voice; backstage notes stay background-only).
    from config.prompts.prompts_sys import PLUGIN_CALLBACK_GUIDANCE, PLUGIN_CALLBACK_GUIDANCE_SPEECH_ONLY

    assert PLUGIN_CALLBACK_GUIDANCE[lang] in push
    assert PLUGIN_CALLBACK_GUIDANCE[lang] not in speech
    assert PLUGIN_CALLBACK_GUIDANCE_SPEECH_ONLY[lang] in speech
    for prompt in (push, speech):
        assert "击毁一辆 T-34" in prompt
        assert "{" not in prompt


def test_one_undeclared_push_keeps_tools_for_the_whole_turn():
    batch = [_cb(speech_only=True), _cb(text="该写日记了")]
    mixed = _build(batch, tool_scope=push_scope(batch, None).kind)
    assert _sentence(SYSTEM_NOTIFICATION_PLUGIN_PUSH_ACTIVE, "zh") in mixed
    assert _sentence(SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_ACTIVE, "zh") not in mixed
    assert SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_TAIL["zh"] not in mixed


def test_a_push_carried_by_the_users_own_turn_never_limits_tools():
    """There the limit would hold back what the user just asked for."""
    manager = _make_mgr()
    manager.user_language = "zh"
    manager.pending_agent_callbacks = [_cb(speech_only=True)]
    rendered = type(manager).drain_agent_callbacks_for_llm(manager)
    assert _sentence(SYSTEM_NOTIFICATION_EVENT_ACTIVE, "zh") in rendered
    assert "工具" not in rendered


def test_the_closing_line_survives_a_message_over_the_budget():
    from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS
    from utils.tokenize import count_tokens

    long_batch = [_cb(speech_only=True, text="击毁一辆坦克。" * 400) for _ in range(6)]
    rendered = _build(long_batch, tool_scope="speech_only")
    assert rendered.endswith(SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_TAIL["zh"])
    assert count_tokens(rendered) <= AGENT_CALLBACK_TOTAL_MAX_TOKENS + 2


# ── Delivery ────────────────────────────────────────────────────────────────

def _recorded_transport(client, provider):
    if provider == "gemini":
        target, method = client._genai_client.aio.models, "generate_content_stream"
    else:
        target, method = client.llm, "astream"
    return patch.object(target, method, wraps=getattr(target, method))


def _declared_tools(call, provider):
    return call.kwargs["config"].tools if provider == "gemini" else call.kwargs.get("tools")


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_a_speech_only_turn_neither_runs_nor_remembers_a_call(provider):
    executed = []
    client = _seeded(_client(provider, handler=_recording_handler(executed)))
    manager = _make_mgr(session=client)
    client.script = [
        _round_step(provider, "c1", text="又击毁一辆！"),
        _round_step(provider, "c2"),
        _text_step(provider, "查好啦。"),
    ]
    with _recorded_transport(client, provider) as request:
        assert await manager._deliver_agent_callbacks_text([_cb(speech_only=True)]) is True
        # One request, with the tools still declared: that keeps the cache.
        assert request.call_count == 1
        assert _declared_tools(request.call_args, provider)
        assert executed == []
        assert _emitted(client) == ["又击毁一辆！"]
        assert _history_shape(client) == [*_SEEDED, ("ai", "又击毁一辆！", None)]

        # The next push is not declared: its call runs as before.
        assert await manager._deliver_agent_callbacks_text([_cb()]) is True
        assert executed == ["c2"]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_a_call_without_speech_is_asked_for_once_more(provider):
    executed = []
    client = _seeded(_client(provider, handler=_recording_handler(executed)))
    manager = _make_mgr(session=client)
    client.script = [_round_step(provider, "c1"), _text_step(provider, "又击毁一辆！")]
    assert await manager._deliver_agent_callbacks_text([_cb(speech_only=True)]) is True

    first, second = client.requests
    assert repr(first) == repr(second), "nothing of the dropped answer reaches the retry"
    assert executed == []
    assert _history_shape(client) == [*_SEEDED, ("ai", "又击毁一辆！", None)]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_calls_twice_without_speech_end_the_turn_for_good(provider):
    executed = []
    client = _seeded(_client(provider, handler=_recording_handler(executed)))
    client.script = [_round_step(provider, "c1")]
    client._publish_conversation_turn = AsyncMock()
    client._fire_bus_task = lambda coro: coro.close()
    assert await client.prompt_ephemeral("======播报======", may_call=lambda _name: False) is True
    assert len(client.requests) == 2
    # The provider did receive the instruction: plugins reading the bus see it, once.
    assert [c.args[0] for c in client._publish_conversation_turn.call_args_list] == ["======播报======"]
    assert executed == []
    assert _emitted(client) == []
    assert _history_shape(client) == _SEEDED


@pytest.mark.parametrize("change", ["expired", "superseded"])
async def test_a_push_outdated_meanwhile_is_not_asked_for_again(change):
    client = _seeded(_client(handler=_recording_handler([])))
    manager = _make_mgr(session=client)
    callback = {**_cb(speech_only=True), "coalesce_key": "score"}
    manager.enqueue_agent_callback(callback)
    manager.pending_agent_callbacks = []

    async def outdate():
        if change == "expired":
            callback[CALLBACK_EXPIRES_AT_KEY] = 0.001
        else:
            manager.enqueue_agent_callback({**_cb(speech_only=True), "coalesce_key": "score"})

    client.script = [[outdate, *_round_step("openai", "c1")], _text_step("openai", "又击毁一辆！")]
    assert await manager._deliver_agent_callbacks_text([callback]) is False
    assert len(client.requests) == 1
    assert _emitted(client) == []


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_text_held_by_the_leak_filter_is_still_spoken(provider):
    """``default_`` may open a call marker, so the filter holds it back."""
    client = _seeded(_client(provider, handler=_recording_handler([])))
    client.script = [_round_step(provider, "c1", text="好的 default_")]
    assert await client.prompt_ephemeral("======播报======", may_call=lambda _name: False) is True
    assert "".join(_emitted(client)) == "好的 default_"
    assert _history_shape(client) == [*_SEEDED, ("ai", "好的 default_", None)]


async def test_a_directive_already_sent_is_not_asked_for_again():
    client = _seeded(_client(handler=_recording_handler([])))
    client.script = [_round_step("openai", "c1", text="[play_music:x]")]
    assert await client.prompt_ephemeral("======播报======", may_call=lambda _name: False) is True
    assert len(client.requests) == 1


@pytest.mark.parametrize("text, then, requests", [
    ("", None, 2), ("[play_music:x]", None, 1),
    # Asked again, the model answers with nothing at all.
    ("", "", 2),
])
async def test_a_push_answered_with_calls_only_is_not_queued_again(text, then, requests):
    """Queued again, each later trigger would ask again and run the directive again."""
    client = _seeded(_client(handler=_recording_handler([])))
    manager = _make_mgr(session=client)
    client.script = [_round_step("openai", "c1", text=text)]
    if then is not None:
        client.script.append(_text_step("openai", then))
    manager.enqueue_agent_callback(_cb(speech_only=True))
    for _ in range(3):
        await manager.trigger_agent_callbacks()
    assert manager.pending_agent_callbacks == []
    assert manager.pending_extra_replies == []
    assert len(client.requests) == requests


async def test_a_push_the_user_cut_off_is_still_queued_again():
    client = _seeded(_client(handler=_recording_handler([])))
    manager = _make_mgr(session=client)
    client.script = [[*_round_step("openai", "c1"), client.handle_interruption]]
    manager.enqueue_agent_callback(_cb(speech_only=True))
    await manager.trigger_agent_callbacks()
    assert len(manager.pending_agent_callbacks) == 1


async def test_a_voice_conversation_on_the_offline_model_follows_the_declaration():
    """With microphone input on the offline (vision) model, history is still ours."""
    executed = []
    client = _seeded(_client(handler=_recording_handler(executed)))
    manager = _make_mgr(session=client)
    manager.input_mode = "audio"
    manager.is_active = True
    client.script = [_round_step("openai", "c1", text="又击毁一辆！")]
    assert await manager._deliver_agent_callbacks_text([_cb(speech_only=True)]) is True
    assert executed == []
    assert _history_shape(client) == [*_SEEDED, ("ai", "又击毁一辆！", None)]


async def test_a_mixed_batch_still_runs_its_call():
    executed = []
    client = _seeded(_client(handler=_recording_handler(executed)))
    manager = _make_mgr(session=client)
    client.script = [_round_step("openai", "c1"), _text_step("openai", "写好啦。")]
    batch = [_cb(speech_only=True), _cb(text="该写日记了")]
    assert await manager._deliver_agent_callbacks_text(batch) is True
    assert executed == ["c1"]
