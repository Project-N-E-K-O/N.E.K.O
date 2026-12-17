"""The toolkit's music.status through the real stream_text tool loop.

Only the provider transport is faked (``test_offline_turn_cancellation_e2e``'s
client); the request view, the tool loop, the executor and the turn's cleanup
are production code.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import main_logic.omni_offline_client._genai_support as _ofc_genai
from main_logic.music_playback import handle_music_playback_state
from main_logic.tool_calling import ToolDefinition, ToolResult
from main_logic.toolkit import music as toolkit_music
from main_logic.omni_offline_client._turn_context import CONTEXT_TOOL_EXPIRED
from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
from tests.unit.test_tool_calling import _GenaiChunk, _GenaiFunctionCall, _GenaiPart
from utils.llm_client import LLMStreamChunk

pytestmark = pytest.mark.unit
STATUS_ARGS = '{"component": "music", "action": "status"}'


@pytest.fixture(autouse=True)
def _genai_available(monkeypatch):
    monkeypatch.setattr(_ofc_genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)


class _Manager:
    lanlan_name = "L"
    user_language = "zh-CN"

    def enqueue_agent_callback(self, callback):
        raise AssertionError("a routine receipt must not be queued")

    def _toolkit_is_builtin(self):
        return True


def _playing_manager():
    manager = _Manager()
    handle_music_playback_state(manager, {
        "state": "playing", "playback_id": "pb-1", "playback_window_id": "w-1",
        "playback_started_at": 1000.0, "track": {"name": "晴天", "artist": "周杰伦"},
    })
    return manager


def _music_client(provider, manager):
    async def handler(call):
        # What LLMSessionManager._on_tool_call hands back for music.status.
        outcome = await toolkit_music.status(manager, {}, lambda: False)
        return ToolResult(call_id=call.call_id, name=call.name, output=outcome.output, expires_with_reply=True)

    client = _client(provider, handler=handler)
    client._tool_definitions = [ToolDefinition(
        name="toolkit", description="toolkit",
        parameters={"type": "object", "properties": {"component": {"type": "string"}, "action": {"type": "string"}}},
    )]
    client.sent_tools = []
    # What each request carried, frozen when it was sent (history dicts are
    # mutated in place when the reply ends).
    client.bodies = []
    if provider == "openai":
        astream = client.llm.astream

        def recording(messages, **kwargs):
            client.sent_tools.append({t["function"]["name"] for t in kwargs.get("tools") or ()})
            client.bodies.append(json.dumps(list(messages), ensure_ascii=False, default=str))
            return astream(messages, **kwargs)

        client.llm = SimpleNamespace(astream=recording, max_completion_tokens=100)
    else:
        models = client._genai_client.aio.models

        class _Models:
            @staticmethod
            async def generate_content_stream(**kwargs):
                tools = getattr(kwargs["config"], "tools", None) or ()
                client.sent_tools.append({
                    decl.name for tool in tools for decl in (tool.function_declarations or ())
                })
                client.bodies.append(json.dumps(kwargs["contents"], ensure_ascii=False, default=str))
                return await models.generate_content_stream(**kwargs)

        client._genai_client = SimpleNamespace(aio=SimpleNamespace(models=_Models()))
    return client


def _call_step(provider, name):
    if provider == "gemini":
        return [_GenaiChunk([_GenaiPart(function_call=_GenaiFunctionCall(
            name, args=json.loads(STATUS_ARGS), id_="c1",
        ))])]
    return [LLMStreamChunk(content="", finish_reason="tool_calls", tool_call_deltas=[
        {"index": 0, "id": "c1", "type": "function", "function": {"name": name, "arguments": STATUS_ARGS}},
    ])]


def _text_step(provider, text):
    if provider == "gemini":
        return [_GenaiChunk([_GenaiPart(text=text)])]
    return [_text(text), _text("", "stop")]


def _tool_replies(client):
    return [m for m in client._conversation_history if isinstance(m, dict) and m.get("role") == "tool"]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_the_toolkit_rides_every_request_with_or_without_playback(provider):
    client = _music_client(provider, _Manager())
    client.script = [_text_step(provider, "好呀")]
    await client.stream_text("今天吃什么")
    assert client.sent_tools and all(names == {"toolkit"} for names in client.sent_tools)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_status_answers_in_the_turn_and_expires_after_it(provider):
    client = _music_client(provider, _playing_manager())
    client.script = [_call_step(provider, "toolkit"), _text_step(provider, "在放晴天")]
    await client.stream_text("现在放的是什么歌")

    assert client.sent_tools[0] == {"toolkit"}
    assert "晴天" in client.bodies[1]
    replies = _tool_replies(client)
    assert len(replies) == 1
    assert replies[0]["content"] == CONTEXT_TOOL_EXPIRED
    assert not any(
        not isinstance(m, dict) and "context_expired" in str(getattr(m, "content", ""))
        for m in client._conversation_history
    )


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_the_next_turn_sees_only_the_expired_receipt(provider):
    manager = _playing_manager()
    client = _music_client(provider, manager)
    client.script = [_call_step(provider, "toolkit"), _text_step(provider, "在放晴天")]
    await client.stream_text("现在放的是什么歌")
    sent = len(client.bodies)
    client.script = [_text_step(provider, "好呀")]
    client.requests.clear()
    await client.stream_text("那晚饭吃什么")
    later = client.bodies[sent]
    assert "周杰伦" not in later
    assert "context_expired" in later
