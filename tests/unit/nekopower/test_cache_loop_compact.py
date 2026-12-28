# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for PR 1: prompt-cache infrastructure, stream/loop recovery, and compaction."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.prompts import prompts_nekopower as texts
from config.providers import get_cache_kwargs
from nekopower.host.task_agents import TaskAgentManager
from nekopower.runtime.context import (
    SUMMARY_FALLBACK,
    ContextManager,
    ContextPolicy,
    Row,
    SummaryCutShort,
    SummaryUsedToolError,
    Transcript,
    cap_parallel_batch_results,
    estimate_tokens,
    extract_compaction_summary,
    frame_summary,
    kind_of,
    retain_recent_images,
)
from nekopower.runtime.loop.harness import AgentHarness, AgentHarnessConfig, SimpleCancellationToken
from nekopower.runtime.loop.messages import (
    AssistantMessage,
    ImageContent,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)
from nekopower.runtime.loop.provider_events import AssistantDoneEvent, AssistantErrorEvent
from nekopower.runtime.loop.tool_history import (
    INTERRUPTED_TOOL_RUNNING,
    INTERRUPTED_TOOL_SKIPPED,
    INTERRUPTED_TOOL_UNKNOWN,
    repair_tool_history,
)
from nekopower.runtime.model import (
    ContextOverflowError,
    LLMClientProvider,
    parse_combined_overflow,
)
from nekopower.runtime.protocol import ModelConfig
from nekopower.runtime.tools.base import SpillStore
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, make_spec, open_session, say, think
from tests.support.cut_off_work import until_cut_off
from utils.llm_client.anthropic_client import ChatAnthropic, _replay_context_key
from utils.llm_client.cache_control import (
    _apply_anthropic_cache_control,
    _inject_cache_control,
    _is_cache_control_rejection,
    _strip_anthropic_cache_control,
)
from utils.llm_client.messages import LLMStreamChunk


# ---------------------------------------------------------------------------
# Batch 1: Prompt cache breakpoints (Anthropic & OpenAI-compat)
# ---------------------------------------------------------------------------


def test_anthropic_provider_registers_body_cache_control() -> None:
    kw = get_cache_kwargs("claude")
    assert kw["enable_cache_control"] is True


def test_anthropic_cache_control_marks_system_tools_and_rolling_tail() -> None:
    payload = {
        "model": "claude-sonnet-4-5",
        "system": "You are an assistant.",
        "tools": [{"name": "read", "input_schema": {}}, {"name": "edit", "input_schema": {}}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hello"}]},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "hmm", "signature": "sig"},
                    {"type": "text", "text": "world"},
                ],
            },
            {"role": "user", "content": [{"type": "text", "text": "next"}]},
        ],
    }
    marked = _apply_anthropic_cache_control(payload, skip_cache_write=False)
    assert marked["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in marked["tools"][0]
    assert marked["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert marked["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    # Original payload is not mutated.
    assert isinstance(payload["system"], str)

    # skip_cache_write marks the penultimate message instead of the final one.
    skipped = _apply_anthropic_cache_control(payload, skip_cache_write=True)
    assert "cache_control" not in skipped["messages"][-1]["content"][-1]
    assert skipped["messages"][-2]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in skipped["messages"][-2]["content"][0]  # thinking never marked

    # Stripping removes all cache_control markers cleanly.
    stripped = _strip_anthropic_cache_control(marked)
    assert "cache_control" not in json.dumps(stripped)


def test_replay_context_key_ignores_moving_cache_control_markers() -> None:
    base_payload = {
        "model": "claude-sonnet-4-5",
        "system": "System",
        "tools": [{"name": "read", "input_schema": {}}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "step 1"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
        ],
    }
    marked_a = _apply_anthropic_cache_control(base_payload, skip_cache_write=False)
    marked_b = _apply_anthropic_cache_control(base_payload, skip_cache_write=True)
    assert _replay_context_key(marked_a, marked_a["messages"]) == _replay_context_key(
        marked_b, marked_b["messages"]
    )
    assert _replay_context_key(base_payload, base_payload["messages"]) == _replay_context_key(
        marked_a, marked_a["messages"]
    )


def test_openai_inject_cache_control_rolling_tail_and_skip_cache_write() -> None:
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    normal = _inject_cache_control(messages, rolling_tail=True, skip_cache_write=False)
    assert normal[0]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert normal[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(normal[2]["content"], str)

    skipped = _inject_cache_control(messages, rolling_tail=True, skip_cache_write=True)
    assert skipped[0]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert skipped[2]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(skipped[-1]["content"], str)


async def test_anthropic_client_downgrades_cache_control_on_400_rejection() -> None:
    class _BadRequest(RuntimeError):
        status_code = 400

    assert _is_cache_control_rejection(_BadRequest("Unknown field: cache_control"))
    assert not _is_cache_control_rejection(_BadRequest("Invalid API key"))

    seen_payloads: list[dict[str, Any]] = []

    class _FakeMessagesAPI:
        async def create(self, **kwargs: Any) -> Any:
            seen_payloads.append(kwargs)
            if len(seen_payloads) == 1:
                raise _BadRequest("cache_control is not supported by this proxy")
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="ok")],
                stop_reason="end_turn",
                usage=SimpleNamespace(
                    input_tokens=10,
                    output_tokens=2,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=0,
                ),
            )

    client = object.__new__(ChatAnthropic)
    client.model = "claude-sonnet-4-5"
    client.max_tokens = 128
    client.extra_body = None
    client.tools = None
    client.tool_choice = None
    client.enable_cache_control = True
    client._cache_control_rejected = False
    client._aclient = SimpleNamespace(messages=_FakeMessagesAPI())

    resp = await client.ainvoke([{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}])
    assert resp.content == "ok"
    assert client._cache_control_rejected is True
    assert len(seen_payloads) == 2
    assert "cache_control" in json.dumps(seen_payloads[0])
    assert "cache_control" not in json.dumps(seen_payloads[1])


async def test_static_dynamic_system_boundary_anthropic_global_cache_and_scope_fallback() -> None:
    from nekopower.runtime.model import to_wire_messages
    from nekopower.runtime.prompt import build_system_prompt
    from utils.llm_client.cache_control import (
        _has_anthropic_cache_scope,
        _is_cache_scope_rejection,
        _strip_anthropic_cache_scope,
    )

    sys_a = build_system_prompt(
        tool_names=("read", "edit", "report"),
        workdir="D:\\projects\\alpha",
        platform="win32",
        instructions=f"Shared gateway.\n\n{texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY}\n\nYou work for Lan.",
        instructions_encoded=True,
    )
    sys_b = build_system_prompt(
        tool_names=("read", "edit", "report"),
        workdir="D:\\projects\\beta",
        platform="win32",
        instructions=f"Shared gateway.\n\n{texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY}\n\nYou work for Nova.",
        instructions_encoded=True,
    )

    wire_a = to_wire_messages(sys_a, [UserMessage(content="go")], anthropic=True, supports_images=False, part_max_tokens=4096)
    wire_b = to_wire_messages(sys_b, [UserMessage(content="go")], anthropic=True, supports_images=False, part_max_tokens=4096)
    assert isinstance(wire_a[0]["content"], list) and len(wire_a[0]["content"]) == 2
    assert wire_a[0]["content"][0]["cache_control"] == {"type": "ephemeral", "scope": "global"}
    assert "cache_control" not in wire_a[0]["content"][1]
    # Cross-companion / cross-workdir sessions share the exact byte-identical global static block.
    assert wire_a[0]["content"][0]["text"] == wire_b[0]["content"][0]["text"]
    assert "You work for Lan." in wire_a[0]["content"][1]["text"]
    assert "You work for Nova." in wire_b[0]["content"][1]["text"]

    # Non-Anthropic wire degrades gracefully to plain concatenated string without the sentinel.
    wire_openai = to_wire_messages(sys_a, [UserMessage(content="go")], anthropic=False, supports_images=False, part_max_tokens=4096)
    assert isinstance(wire_openai[0]["content"], str)
    assert texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY not in wire_openai[0]["content"]
    assert "Shared gateway.\n\nYou work for Lan." in wire_openai[0]["content"]

    # ChatAnthropic marks dynamic system[1], tools[-1], and messages[-1] alongside static system[0](scope=global) = 4 breakpoints.
    seen_payloads: list[dict[str, Any]] = []

    class _ScopeRejectingBadRequest(RuntimeError):
        status_code = 400
        body = {"error": {"message": "system.0.cache_control.scope: Extra inputs are not permitted", "type": "invalid_request_error"}}

    class _ScopeAPI:
        async def create(self, **kwargs: Any) -> Any:
            seen_payloads.append(kwargs)
            if len(seen_payloads) == 1:
                raise _ScopeRejectingBadRequest("system.0.cache_control.scope: Extra inputs are not permitted")
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="ok")],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=10, output_tokens=2, cache_read_input_tokens=0, cache_creation_input_tokens=0),
            )

    anth = object.__new__(ChatAnthropic)
    anth.model = "claude-sonnet-4-5"
    anth.max_tokens = 128
    anth.extra_body = None
    anth.tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
    anth.tool_choice = None
    anth.enable_cache_control = True
    anth._cache_control_rejected = False
    anth._cache_scope_rejected = False
    anth._aclient = SimpleNamespace(messages=_ScopeAPI())

    built = anth._build_payload_for_call(wire_a, {})
    assert isinstance(built["system"], list) and len(built["system"]) == 2
    assert built["system"][0]["cache_control"] == {"type": "ephemeral", "scope": "global"}
    assert built["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert built["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert built["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert _replay_context_key(built, built["messages"]) == _replay_context_key(_strip_anthropic_cache_control(built), built["messages"])

    assert _is_cache_scope_rejection(_ScopeRejectingBadRequest("scope"))
    assert _has_anthropic_cache_scope(built)
    assert not _has_anthropic_cache_scope(_strip_anthropic_cache_scope(built))

    resp = await anth.ainvoke(wire_a)
    assert resp.content == "ok"
    assert anth._cache_scope_rejected is True and anth._cache_control_rejected is False
    assert seen_payloads[1]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert seen_payloads[1]["system"][1]["cache_control"] == {"type": "ephemeral"}

    # enable_cache_control=False strips all pre-attached markers cleanly.
    anth.enable_cache_control = False
    disabled_payload = anth._build_payload_for_call(wire_a, {})
    assert "cache_control" not in json.dumps(disabled_payload["system"])


# ---------------------------------------------------------------------------
# Batch 1: Screenshot hysteresis + unseen placeholder + repeated image notice
# ---------------------------------------------------------------------------


def test_screenshot_hysteresis_preserves_prefix_until_threshold_then_batch_evicts() -> None:
    def _shot(i: int) -> list[Any]:
        return [
            AssistantMessage(content=[ToolCall(id=f"c{i}", name="computer", arguments={"action": "screenshot"})]),
            ToolResultMessage(
                tool_call_id=f"c{i}",
                tool_name="computer",
                content=[TextContent(text=f"shot {i}"), ImageContent(data=f"IMG{i}", mime_type="image/jpeg")],
            ),
        ]

    # 6 screenshots stay untouched when keep=3 and evict_at=7.
    msgs_6 = [UserMessage(content="watch"), *[m for i in range(1, 7) for m in _shot(i)]]
    rows_6 = [Row(f"e{idx}", kind_of(m), m) for idx, m in enumerate(msgs_6)]
    assert retain_recent_images(rows_6, {"computer": 3}, {"computer": "shots"}, evict_at={"computer": 7}) is None

    # Adding the 7th screenshot triggers batch eviction down to 3.
    msgs_7 = [*msgs_6, *_shot(7)]
    rows_7 = [Row(f"e{idx}", kind_of(m), m) for idx, m in enumerate(msgs_7)]
    evicted = retain_recent_images(rows_7, {"computer": 3}, {"computer": "shots"}, evict_at={"computer": 7})
    assert evicted is not None
    tool_rows = [r for r in evicted if isinstance(r.message, ToolResultMessage)]
    has_img = [any(isinstance(b, ImageContent) for b in r.message.content) for r in tool_rows]
    assert has_img == [False, False, False, False, True, True, True]
    assert tool_rows[0].message.content[1].text == texts.IMAGE_OMITTED_PLACEHOLDER


def test_unseen_evicted_images_after_last_assistant_get_distinct_placeholder() -> None:
    rows = [
        Row("e0", "human", UserMessage(content="look")),
        Row(
            "e1",
            "assistant",
            AssistantMessage(
                content=[
                    ToolCall(id="c1", name="computer", arguments={}),
                    ToolCall(id="c2", name="computer", arguments={}),
                ]
            ),
        ),
        Row(
            "e2",
            "tool",
            ToolResultMessage(
                tool_call_id="c1",
                tool_name="computer",
                content=[TextContent(text="first"), ImageContent(data="AAA", mime_type="image/jpeg")],
            ),
        ),
        Row(
            "e3",
            "tool",
            ToolResultMessage(
                tool_call_id="c2",
                tool_name="computer",
                content=[TextContent(text="second"), ImageContent(data="BBB", mime_type="image/jpeg")],
            ),
        ),
    ]
    evicted = retain_recent_images(rows, {"computer": 1})
    assert evicted is not None
    assert evicted[2].message.content[1].text == texts.IMAGE_OMITTED_UNSEEN_PLACEHOLDER


def test_image_evict_at_respects_single_image_cap_and_default_hysteresis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_SCREENSHOTS_EVICT_AT", 7)
    assert TaskAgentManager._image_evict_at({"computer": 3}) == {"computer": 7}
    assert TaskAgentManager._image_evict_at({"computer": 1}) == {"computer": 2}


def test_wake_min_delay_and_late_notice_constants() -> None:
    assert settings.WAKE_MIN_DELAY_SECONDS == 120.0
    assert settings.WAKE_LATE_NOTICE_SECONDS == 120.0


# ---------------------------------------------------------------------------
# Batch 2A: 5-state stream recovery, 529 retry, 404 fallback, combined overflow
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        ("input length and max_tokens exceed context limit: 195000 + 8192 > 200000", (195000, 200000)),
        (
            "This model's maximum context length is 128000 tokens. However, you requested 130000 tokens "
            "(122000 in the messages, 8000 in the completion).",
            (122000, 128000),
        ),
        ("prompt is too long: 210000 tokens > 200000 maximum", None),
        ("input length and max_tokens exceed context limit: 205000 + 8192 > 200000", None),
    ],
)
def test_parse_combined_overflow(msg: str, expected: tuple[int, int] | None) -> None:
    assert parse_combined_overflow(msg) == expected


async def test_mid_stream_drop_salvages_complete_tool_calls_and_text_and_retries_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    async def _run(turns: list[list[Any]]) -> tuple[list[Any], ScriptedLLM]:
        llm = ScriptedLLM(turns)

        async def factory() -> ScriptedLLM:
            return llm

        provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=factory)
        events = [
            e
            async for e in provider.stream_response(
                model="fake-model", system="S", messages=[UserMessage(content="go")], tools=[]
            )
        ]
        return events, llm

    # 1. Drop after complete tool call -> salvage as toolUse.
    events_tool, llm_tool = await _run(
        [[call("read", {"file_path": "a.py"}, "c1"), ConnectionResetError("peer reset")]]
    )
    assert isinstance(events_tool[-1], AssistantDoneEvent)
    assert events_tool[-1].reason == "toolUse"
    assert events_tool[-1].message.tool_calls[0].name == "read"
    assert len(llm_tool.requests) == 1

    # 2. Drop after visible text -> salvage as length cutoff.
    events_text, llm_text = await _run([[say("partial answer"), ConnectionResetError("eof")]])
    assert isinstance(events_text[-1], AssistantDoneEvent)
    assert events_text[-1].reason == "length"
    assert events_text[-1].message.text == "partial answer"
    assert len(llm_text.requests) == 1

    # 3. Drop during reasoning-only -> clean reset & retry.
    events_think, llm_think = await _run(
        [[think("thinking..."), ConnectionResetError("reset")], [say("recovered"), finish()]]
    )
    assert isinstance(events_think[-1], AssistantDoneEvent)
    assert events_think[-1].reason == "stop"
    assert events_think[-1].message.text == "recovered"
    assert len(llm_think.requests) == 2


async def test_stream_idle_watchdog_triggers_retry_and_404_falls_back_to_non_streaming(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS", 0.15)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    async def stall() -> None:
        await until_cut_off()

    # Mid-stream stall (after first chunk) trips the idle watchdog and retries cleanly.
    llm = ScriptedLLM([[think("started"), stall], [say("after stall"), finish()]])

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=factory)
    events = [
        e
        async for e in provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="go")], tools=[]
        )
    ]
    assert isinstance(events[-1], AssistantDoneEvent)
    assert events[-1].message.text == "after stall"
    assert len(llm.requests) == 2

    # Slow pre-first-chunk prefill (> idle_timeout but < request_timeout_seconds) must NOT retry.
    async def slow_prefill() -> None:
        await asyncio.sleep(0.25)

    prefill_llm = ScriptedLLM([[slow_prefill, say("prefill ok"), finish()]])

    async def prefill_factory() -> ScriptedLLM:
        return prefill_llm

    prefill_provider = LLMClientProvider(
        ModelConfig(model="fake-model", request_timeout_seconds=2.0), client_factory=prefill_factory
    )
    prefill_events = [
        e
        async for e in prefill_provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="go")], tools=[]
        )
    ]
    assert isinstance(prefill_events[-1], AssistantDoneEvent)
    assert prefill_events[-1].message.text == "prefill ok"
    assert len(prefill_llm.requests) == 1

    # Streaming 404 falls back once to ainvoke_raw.
    class _NotFound(RuntimeError):
        status_code = 404

    class _FallbackClient:
        def __init__(self) -> None:
            self.raw_calls = 0

        async def astream(self, messages: list[dict[str, Any]], **overrides: Any):  # noqa: ANN201
            del messages, overrides
            if False:
                yield LLMStreamChunk(content="")
            raise _NotFound("stream endpoint not found")

        async def ainvoke_raw(self, messages: list[dict[str, Any]], **overrides: Any) -> Any:
            del messages, overrides
            self.raw_calls += 1
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="non-stream ok", reasoning_content=None, tool_calls=[]),
                        finish_reason="stop",
                    )
                ],
                usage={"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            )

    fb = _FallbackClient()

    async def fb_factory() -> _FallbackClient:
        return fb

    fb_provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=fb_factory)
    fb_events = [
        e
        async for e in fb_provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="go")], tools=[]
        )
    ]
    assert isinstance(fb_events[-1], AssistantDoneEvent)
    assert fb_events[-1].message.text == "non-stream ok"
    assert fb.raw_calls == 1


async def test_overloaded_529_retries_before_succeeding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    class _Overloaded(RuntimeError):
        status_code = 529

    llm = ScriptedLLM([[_Overloaded("overloaded_error")], [say("ok now"), finish()]])

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=factory)
    events = [
        e
        async for e in provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="hi")], tools=[]
        )
    ]
    assert isinstance(events[-1], AssistantDoneEvent)
    assert events[-1].message.text == "ok now"
    assert len(llm.requests) == 2


# ---------------------------------------------------------------------------
# Batch 2A: Combined overflow clamp, 4-state interrupts, cutoff & empty nudges
# ---------------------------------------------------------------------------


async def test_combined_overflow_clamps_max_tokens_without_compacting(tmp_path: Path) -> None:
    model = ModelConfig(model="fake-model", api_key="k", context_window=200_000, max_output_tokens=16_000)
    llm = ScriptedLLM(
        [
            [RuntimeError("input length and max_tokens exceed context limit: 192000 + 16000 > 200000")],
            [say("Clamped and succeeded."), finish()],
        ]
    )
    session, events = await open_session(make_spec(tmp_path, model=model), llm)
    try:
        mark = len(events.events)
        session.prompt("Run task.")
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        assert ended["text"] == "Clamped and succeeded."
        # No compaction happened and session window was not shrunk.
        assert events.of("compacted") == []
        assert session._window == 200_000
        assert len(llm.requests) == 2
        assert llm.overrides[1]["max_completion_tokens"] == 7_000
    finally:
        await session.close()


async def test_cutoff_nudges_by_scenario_and_exhaustion_fails_explicitly(tmp_path: Path) -> None:
    # Truncated tool call triggers tool-specific nudge.
    truncated_tool_chunk = LLMStreamChunk(
        content="",
        tool_call_deltas=[
            {"index": 0, "id": "c1", "type": "function", "function": {"name": "write", "arguments": '{"path": "a'}}
        ],
    )
    llm = ScriptedLLM(
        [
            [truncated_tool_chunk, finish("length")],
            [say("Done cleanly."), finish()],
        ]
    )
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        mark = len(events.events)
        session.prompt("Write a file.")
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        assert "write" in json.dumps(llm.requests[1])
        assert "call did not run and nothing of it was kept" in json.dumps(llm.requests[1])
    finally:
        await session.close()

    # Thinking-only cutoff triggers thinking-specific nudge; exhausting 3 nudges fails explicitly.
    llm_fail = ScriptedLLM(
        [
            [think("long thoughts"), finish("length")],
            [say("part 1"), finish("length")],
            [say("part 2"), finish("length")],
            [say("part 3"), finish("length")],
        ]
    )
    s2_dir = tmp_path / "s2"
    s2_dir.mkdir()
    session2, events2 = await open_session(make_spec(s2_dir, session_id="s2"), llm_fail)
    try:
        mark = len(events2.events)
        session2.prompt("Think hard.")
        ended2 = await events2.wait_ended(start=mark)
        assert "while you were still reasoning" in json.dumps(llm_fail.requests[1])
        assert ended2["reason"] == "error"
        assert "output token limit repeatedly" in (ended2.get("error") or "")
    finally:
        await session2.close()


async def test_empty_thinking_only_turn_and_unnamed_tool_turn_trigger_recovery_nudges(tmp_path: Path) -> None:
    unnamed_tool = LLMStreamChunk(
        content="",
        tool_call_deltas=[{"index": 0, "id": "c1", "type": "function", "function": {"name": "", "arguments": "{}"}}],
    )
    llm = ScriptedLLM(
        [
            [unnamed_tool, finish("tool_calls")],
            [think("forgot to speak"), finish("stop")],
            [say("Actual answer."), finish()],
        ]
    )
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        mark = len(events.events)
        session.prompt("Do something.")
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        assert ended["text"] == "Actual answer."
        assert texts.INVALID_TOOL_TURN_NUDGE in json.dumps(llm.requests[1])
        assert texts.EMPTY_COMPLETION_NUDGE in json.dumps(llm.requests[2])
    finally:
        await session.close()


def test_four_state_interrupted_tool_history_and_legacy_dedup() -> None:
    c = ToolCall(id="c1", name="bash", arguments={"command": "echo hi"})
    assistant = AssistantMessage(content=[c])
    legacy = ToolResultMessage(
        tool_call_id="c1", tool_name="bash", content="Tool call interrupted by user", is_error=True
    )
    skipped = ToolResultMessage(
        tool_call_id="c1", tool_name="bash", content=INTERRUPTED_TOOL_SKIPPED, is_error=True
    )
    running = ToolResultMessage(
        tool_call_id="c1", tool_name="bash", content=INTERRUPTED_TOOL_RUNNING, is_error=True
    )
    real = ToolResultMessage(tool_call_id="c1", tool_name="bash", content="hi", is_error=False)

    # All synthetic interruption texts (including legacy) yield to real results.
    for synthetic in (legacy, skipped, running):
        repaired = repair_tool_history((assistant, synthetic, real))
        assert repaired.messages == (assistant, real)

    # Missing result synthesizes outcome-unknown text.
    missing = repair_tool_history((assistant,))
    assert missing.messages[-1].text == INTERRUPTED_TOOL_UNKNOWN


# ---------------------------------------------------------------------------
# Batch 2B: Compaction XML stripping, 3-tier ladder, circuit breaker, batch cap
# ---------------------------------------------------------------------------


def test_extract_compaction_summary_and_frame_honesty_notes() -> None:
    raw = "<analysis>scratchpad thoughts</analysis>\n<summary>\n## Current Work\n- clean\n</summary>"
    extracted = extract_compaction_summary(raw)
    assert extracted == "## Current Work\n- clean"
    assert "scratchpad" not in extracted

    framed = frame_summary(extracted, head_truncated=True, has_retained_tail=True)
    assert framed.startswith(texts.CHECKPOINT_PREAMBLE)
    assert texts.CHECKPOINT_RETAINED_TAIL_NOTE in framed
    assert texts.CHECKPOINT_HEAD_TRUNCATED_NOTE in framed
    assert framed.rstrip().endswith(texts.SUMMARY_CLOSE_TAG)


async def test_compaction_three_tier_retry_ladder(tmp_path: Path) -> None:
    policy = ContextPolicy(window=8_000, max_output=1_000)
    calls: list[tuple[int, bool, str | None]] = []

    async def summarize(
        messages: list[Any], max_tokens: int, *, no_tools: bool = False, retry_note: str | None = None
    ) -> tuple[str, Usage | None]:
        del max_tokens
        calls.append((len(messages), no_tools, retry_note))
        if len(calls) == 1:
            raise SummaryUsedToolError("model called a tool")
        return "<analysis>verify</analysis><summary>## Current Work\n- recovered</summary>", Usage(input=10, output=5)

    seq = iter(range(1, 10_000))
    manager = ContextManager(
        policy=policy,
        spill=SpillStore(tmp_path / "outputs"),
        summarize=summarize,
        new_entry_id=lambda: f"sum-{next(seq)}",
    )
    prose = " ".join(f"detail{j}" for j in range(400))
    messages: list[Any] = [UserMessage(content="build it")]
    for i in range(1, 9):
        messages.append(AssistantMessage(content=f"Step {i}: {prose}"))
        messages.append(UserMessage(content=f"Continue step {i}."))
    transcript = Transcript(messages, lambda: f"m-{next(seq)}")
    compactions = await manager.fit(transcript, force=True)
    assert len(compactions) == 1
    assert calls[0][1] is False and calls[1][1] is True and calls[1][2] == texts.SUMMARY_NO_TOOLS_RETRY_PROMPT
    assert "## Current Work\n- recovered" in compactions[0].stored_summary
    assert "<analysis>" not in compactions[0].stored_summary


async def test_compaction_tier3_overflow_drops_oldest_and_notifies_window_learner(tmp_path: Path) -> None:
    policy = ContextPolicy(window=16_000, max_output=1_000)
    learned: list[tuple[str, int]] = []
    calls: list[int] = []

    async def summarize(
        messages: list[Any], max_tokens: int, *, no_tools: bool = False, retry_note: str | None = None
    ) -> tuple[str, Usage | None]:
        del max_tokens, no_tools, retry_note
        calls.append(len(messages))
        if len(calls) == 1:
            raise ContextOverflowError("prompt is too long: 17000 tokens > 16000 maximum")
        return "## Current Work\n- trimmed ok", Usage(input=5, output=5)

    seq = iter(range(1, 10_000))
    manager = ContextManager(
        policy=policy,
        spill=SpillStore(tmp_path / "outputs"),
        summarize=summarize,
        new_entry_id=lambda: f"sum-{next(seq)}",
        on_summary_overflow=lambda said, sent: learned.append((said, sent)),
    )
    prose = " ".join(f"analysis{j}" for j in range(600))
    messages: list[Any] = [UserMessage(content="go")]
    for i in range(1, 11):
        messages.append(AssistantMessage(content=f"Turn {i}: {prose}"))
        messages.append(UserMessage(content=f"Proceed {i}."))
    transcript = Transcript(messages, lambda: f"m-{next(seq)}")
    compactions = await manager.fit(transcript, force=True)
    assert len(compactions) == 1
    assert len(calls) == 2 and calls[1] < calls[0]
    assert len(learned) == 1
    assert texts.CHECKPOINT_HEAD_TRUNCATED_NOTE in compactions[0].stored_summary


def test_parallel_batch_tool_results_are_capped_together(tmp_path: Path) -> None:
    spill = SpillStore(tmp_path / "outputs")
    big = " ".join(f"item{i}" for i in range(4_000))
    rows = [
        Row("e0", "human", UserMessage(content="search all")),
        Row(
            "e1",
            "assistant",
            AssistantMessage(
                content=[
                    ToolCall(id="c1", name="grep", arguments={}),
                    ToolCall(id="c2", name="grep", arguments={}),
                    ToolCall(id="c3", name="grep", arguments={}),
                ]
            ),
        ),
        Row("e2", "tool", ToolResultMessage(tool_call_id="c1", tool_name="grep", content=big)),
        Row("e3", "tool", ToolResultMessage(tool_call_id="c2", tool_name="grep", content=big)),
        Row("e4", "tool", ToolResultMessage(tool_call_id="c3", tool_name="grep", content=big)),
    ]
    capped = cap_parallel_batch_results(rows, budget=4_000, spill=spill)
    assert capped is not None
    assert all("Full formatted result stored at:" in r.message.text for r in capped[2:])
    total_after = sum(estimate_tokens(r.message, image_tokens=0) for r in capped[2:])
    assert total_after <= 4_000
    spilled_files = list((tmp_path / "outputs").iterdir())
    assert len(spilled_files) == 3
    assert all(f.read_text(encoding="utf-8") == big for f in spilled_files)

    # Aggregate budget must take precedence over floor_tokens when n * floor_tokens > budget.
    medium = " ".join(f"tok{i}" for i in range(420))
    nine_rows = [
        Row("m0", "human", UserMessage(content="many")),
        Row(
            "m1",
            "assistant",
            AssistantMessage(content=[ToolCall(id=f"c{i}", name="grep", arguments={}) for i in range(9)]),
        ),
        *[
            Row(f"t{i}", "tool", ToolResultMessage(tool_call_id=f"c{i}", tool_name="grep", content=medium))
            for i in range(9)
        ],
    ]
    before_nine = sum(estimate_tokens(r.message, image_tokens=0) for r in nine_rows[2:])
    assert before_nine > 4_096
    capped_nine = cap_parallel_batch_results(nine_rows, budget=4_096, spill=spill, floor_tokens=512)
    assert capped_nine is not None
    after_nine = sum(estimate_tokens(r.message, image_tokens=0) for r in capped_nine[2:])
    assert after_nine <= 4_096


async def test_oversized_user_input_spills_with_anti_guess_notice(tmp_path: Path) -> None:
    model = ModelConfig(model="fake-model", api_key="k", context_window=16_000, max_output_tokens=1_000)
    llm = ScriptedLLM([[say("Got it."), finish()]])
    session, events = await open_session(make_spec(tmp_path, model=model), llm)
    try:
        huge = "BEGIN " + " ".join(f"word{i}" for i in range(15_000)) + " END"
        mark = len(events.events)
        session.prompt(huge)
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        sent = json.dumps(llm.requests[0], ensure_ascii=False)
        assert "Do NOT guess or fabricate the omitted middle" in sent
        assert list((Path(session.spec.session_dir) / "outputs").iterdir())
    finally:
        await session.close()


async def test_post_compaction_rearms_runtime_context_and_circuit_breaker_trips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ModelConfig(model="fake-model", api_key="k", context_window=32_000, max_output_tokens=2_000)
    session, _events = await open_session(make_spec(tmp_path, model=model), ScriptedLLM())
    try:
        session._context_due = False
        await session._after_compaction(tell=False)
        assert session._context_due is True

        # Two compactions inside a single _fit() call must count as ONE rapid compaction,
        # not prematurely tripping the breaker on the second attempt of fit().
        async def _two_compactions(_self: Any, _transcript: Any, **kw: Any):
            cb = kw["on_compaction"]
            for j in range(2):
                cb(
                    SimpleNamespace(
                        summary_row=Row(f"double-{j}", "summary", UserMessage(content="sum")),
                        stored_summary="sum",
                        replaced_entry_ids=[],
                        tokens_before=20_000,
                        usage=None,
                        complete=True,
                    )
                )
            return [object(), object()]

        with monkeypatch.context() as mp:
            mp.setattr(ContextManager, "fit", _two_compactions)
            await session._fit(force=False)
        assert session._rapid_compactions == 1
        assert session._compaction_breaker_tripped is False

        # Simulate consecutive rapid auto-compactions across separate _fit() calls -> trips breaker.
        for _ in range(settings.TASK_AGENT_AUTO_COMPACT_BREAKER_COUNT - 1):
            session._turns_since_last_compaction = 1
            session._note_fit_compacted(had_prior_compaction=True)
        assert session._compaction_breaker_tripped is True

        # Autonomous sessions without human input auto-reset after cooldown turns.
        for _ in range(settings.TASK_AGENT_AUTO_COMPACT_BREAKER_COOLDOWN_TURNS):
            session._on_message(AssistantMessage(content="autonomous progress"))
        assert session._compaction_breaker_tripped is False
        assert session._rapid_compactions == 0

        # A new human message also resets the circuit breaker immediately.
        session._compaction_breaker_tripped = True
        session._rapid_compactions = 3
        human = UserMessage(content="new instruction")
        session._on_message(human)
        assert session._compaction_breaker_tripped is False
        assert session._rapid_compactions == 0
    finally:
        await session.close()


async def test_model_switch_precompacts_with_previous_larger_window_model(tmp_path: Path) -> None:
    from nekopower.host.ledger import Session
    from nekopower.host.role_models import Choice
    from nekopower.host.task_agents.idle_compact import IdleCompactMixin
    from nekopower.runtime.protocol import ModelConfig

    compacted_calls: list[dict[str, Any]] = []

    class _FakeRuntime:
        async def start(self, spec: Any) -> None:
            compacted_calls.append({"action": "start", "model": spec.model.model, "window": spec.model.context_window})
            manager._service[spec.session_id].put_nowait({"type": "started", "session_id": spec.session_id})

        async def compact(self, session_id: str) -> None:
            compacted_calls.append({"action": "compact", "session_id": session_id})
            manager._service[session_id].put_nowait({"type": "compacted", "session_id": session_id, "count": 1})
            manager._service[session_id].put_nowait({"type": "ended", "session_id": session_id, "reason": "completed"})

        async def close(self, session_id: str) -> None:
            compacted_calls.append({"action": "close", "session_id": session_id})
            manager._service[session_id].put_nowait({"type": "ended", "session_id": session_id, "reason": "closed"})

    class _FakeLedger:
        def __init__(self) -> None:
            self.ended_compacting: list[tuple[str, bool]] = []

        async def end_compacting(self, session_id: str, *, compacted: bool) -> None:
            self.ended_compacting.append((session_id, compacted))

    class _FakeManager(IdleCompactMixin):
        def __init__(self) -> None:
            self._closed = False
            self._switched_on = None
            self._gateway = None
            self._pump = object()
            self._service: dict[str, asyncio.Queue[dict[str, Any]]] = {}
            self._compacting: dict[str, asyncio.Task[Any]] = {}
            self._idle_over: dict[str, asyncio.Task[Any]] = {}
            self._usage_locks: dict[str, asyncio.Lock] = {}
            self._usage_lock_refs: dict[str, int] = {}
            self._context_written: dict[str, int] = {}
            self._context_said = 0
            self._ledger = _FakeLedger()
            self._fake_runtime = _FakeRuntime()
            self._runtimes = SimpleNamespace(builtin=lambda: self._fake_runtime)

        async def _resolve_model_by_ident(self, target_ident: str) -> Any | None:
            if target_ident == "old-ident":
                return Choice(
                    slot="slot_big",
                    agent=False,
                    name="big-model",
                    ident="old-ident",
                    free=False,
                    config={"model": "big-model", "base_url": "https://api.example.com/v1", "api_key": "k"},
                )
            return None

        async def _model_of(self, config: dict[str, Any]) -> ModelConfig:
            return ModelConfig(model=config["model"], context_window=200_000)

        async def _spec(self, commission: Any, kept: Any, model: Any, **kwargs: Any) -> Any:
            del commission, kwargs
            return SimpleNamespace(session_id=kept.id, model=model)

        async def _charge(self, free: bool, key: str) -> bool:
            del free, key
            return True

        async def _note_usage(self, session_id: str, commission_id: Any, event: dict[str, Any]) -> None:
            del session_id, commission_id, event

        def _settle_usage_of(self, session_id: str) -> None:
            del session_id

    manager = _FakeManager()
    kept = Session(
        id="sess-1",
        name="demo",
        lanlan_name="Lan",
        kind="project",
        project="demo",
        workdir=str(tmp_path),
        session_dir=str(tmp_path),
        runtime="builtin",
        parent_id=None,
        forked_from=None,
        status="closed",
        created_at=0.0,
        last_active_at=0.0,
        compacted_at=None,
        context_tokens=28_000,
        model_ident="new-ident",
        model_was="old-ident",
    )
    new_choice = Choice(slot="slot_small", agent=False, name="small-model", ident="new-ident", free=False)
    new_model = ModelConfig(model="small-model", context_window=32_000)
    commission = SimpleNamespace(id="c-1")
    template = SimpleNamespace(calls_nothing=False)

    did_compact = await manager._maybe_precompact_for_model_switch(
        commission,
        kept,
        new_choice,
        new_model,
        workdir=str(tmp_path),
        session_path=str(tmp_path),
        template=template,
    )
    assert did_compact is True
    assert compacted_calls == [
        {"action": "start", "model": "big-model", "window": 200_000},
        {"action": "compact", "session_id": "sess-1"},
        {"action": "close", "session_id": "sess-1"},
    ]
    assert manager._ledger.ended_compacting == [("sess-1", True)]

    # Below threshold (context_tokens <= 80% of new_window): skipped with zero model calls.
    compacted_calls.clear()
    short_kept = dataclasses.replace(kept, context_tokens=10_000)
    assert (
        await manager._maybe_precompact_for_model_switch(
            commission,
            short_kept,
            new_choice,
            new_model,
            workdir=str(tmp_path),
            session_path=str(tmp_path),
            template=template,
        )
        is False
    )
    assert compacted_calls == []


# ---------------------------------------------------------------------------
# Review regression tests (Greptile + CodeRabbit findings)
# ---------------------------------------------------------------------------


def test_extract_compaction_summary_outer_envelope_and_truncated_analysis() -> None:
    # Unclosed <analysis> scratchpad must return empty, never leak into history.
    assert extract_compaction_summary("<analysis>Drafting scratchpad that hit max_tokens") == ""
    # Closed <analysis> with nothing after must return empty.
    assert extract_compaction_summary("<analysis>Only analysis here</analysis>") == ""
    # Truncated inside <summary> keeps the partial summary body.
    assert (
        extract_compaction_summary("<analysis>think</analysis>\n<summary>## Goal\nPartial")
        == "## Goal\nPartial"
    )
    # Literal <analysis> / </summary> code examples inside outer <summary> stay intact.
    raw = (
        "<analysis>scratch</analysis>\n"
        "<summary>Fixed parser for `<analysis>demo</analysis>` tags.\n"
        "Done.</summary>"
    )
    assert extract_compaction_summary(raw) == "Fixed parser for `<analysis>demo</analysis>` tags.\nDone."


async def test_cut_short_inside_analysis_uses_fallback_and_head_truncated_is_incomplete(tmp_path: Path) -> None:
    policy = ContextPolicy(window=8_000, max_output=512, summary_max_tokens=512)

    async def cut_in_analysis(_msgs: Any, _cap: int) -> tuple[str, Usage | None]:
        raise SummaryCutShort("<analysis>unclosed scratchpad")

    seq = iter(range(1, 10_000))
    mgr = ContextManager(
        policy=policy,
        spill=SpillStore(tmp_path / "outputs1"),
        summarize=cut_in_analysis,
        new_entry_id=lambda: f"s-{next(seq)}",
    )
    prose = " ".join(f"word{i}" for i in range(400))
    transcript = Transcript(
        [
            UserMessage(content="go"),
            AssistantMessage(content=f"t1 {prose}"),
            UserMessage(content="u1"),
            AssistantMessage(content=f"t2 {prose}"),
            UserMessage(content="u2"),
            AssistantMessage(content=f"t3 {prose}"),
            UserMessage(content="next"),
        ],
        lambda: f"m-{next(seq)}",
    )
    compactions = await mgr.fit(transcript, force=True)
    assert len(compactions) == 1
    assert SUMMARY_FALLBACK in compactions[0].stored_summary
    assert "unclosed scratchpad" not in compactions[0].stored_summary
    assert compactions[0].complete is False

    # Tier 3 overflow head-truncation saves checkpoint with complete=False so device tools do not fold.
    calls = 0

    async def overflow_then_ok(_msgs: Any, _cap: int, **_kw: Any) -> tuple[str, Usage | None]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ContextOverflowError("prompt is too long: 9000 tokens > 8000 maximum")
        return "<summary>Trimmed checkpoint</summary>", Usage(input=5, output=5)

    mgr2 = ContextManager(
        policy=ContextPolicy(window=32_000, max_output=512, summary_max_tokens=512),
        spill=SpillStore(tmp_path / "outputs2"),
        summarize=overflow_then_ok,
        new_entry_id=lambda: f"s-{next(seq)}",
    )
    prose = " ".join(f"w{i}" for i in range(400))
    msgs: list[Any] = [UserMessage(content="start")]
    for i in range(8):
        msgs.append(AssistantMessage(content=f"t{i} {prose}"))
        msgs.append(UserMessage(content=f"u{i}"))
    t2 = Transcript(msgs, lambda: f"m-{next(seq)}")
    c2 = await mgr2.fit(t2, force=True)
    assert len(c2) == 1
    assert c2[0].complete is False
    assert texts.CHECKPOINT_HEAD_TRUNCATED_NOTE in c2[0].stored_summary


async def test_fit_or_drop_false_without_summarize_restores_pruned_transcript(tmp_path: Path) -> None:
    policy = ContextPolicy(window=4_000, max_output=256, prune_threshold_tokens=50, prune_head_tokens=20, prune_tail_tokens=10)
    big_tool = " ".join(f"line{i}" for i in range(400))
    seq = iter(range(1, 100))

    calls = 0

    async def never_called(_msgs: Any, _cap: int) -> tuple[str, Usage | None]:
        nonlocal calls
        calls += 1
        raise AssertionError("summarize must not be called")

    mgr = ContextManager(
        policy=policy,
        spill=SpillStore(tmp_path / "outputs"),
        summarize=never_called,
        new_entry_id=lambda: f"s-{next(seq)}",
    )
    transcript = Transcript(
        [
            UserMessage(content="go"),
            AssistantMessage(content=[ToolCall(id="c1", name="read", arguments={})]),
            ToolResultMessage(tool_call_id="c1", tool_name="read", content=big_tool),
            AssistantMessage(content="done"),
        ],
        lambda: f"m-{next(seq)}",
    )
    res = await mgr.fit(transcript, force=True, or_drop=False, summarize=False)
    assert calls == 0
    assert res == []
    # Original unpruned tool output is restored when or_drop=False produces no summary.
    assert transcript.messages[2].text == big_tool


def test_retain_recent_images_marks_unseen_before_first_assistant() -> None:
    img = ImageContent(data="AA==", mime_type="image/png")
    rows = [
        Row("e0", "human", UserMessage(content=[TextContent(text="img1"), img])),
        Row("e1", "human", UserMessage(content=[TextContent(text="img2"), img])),
    ]
    trimmed = retain_recent_images(rows, {"__user__": 1}, include_user_images=True)
    assert trimmed is not None
    assert texts.IMAGE_OMITTED_UNSEEN_PLACEHOLDER in trimmed[0].message.text


async def test_model_empty_tool_args_and_anthropic_drop_retry_and_404_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from utils.llm_client.messages import LLMStreamChunk

    monkeypatch.setattr("config.nekopower_settings.TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.001)

    # 1) Empty tool arguments buffer on mid-stream drop must NOT salvage; it must retry.
    calls = 0

    class _EmptyArgDropClient:
        async def astream(self, _msgs: Any, **_kw: Any):
            nonlocal calls
            calls += 1
            if calls == 1:
                yield LLMStreamChunk(
                    content="",
                    tool_call_deltas=[
                        {"index": 0, "id": "call-1", "function": {"name": "read", "arguments": ""}}
                    ],
                )
                raise ConnectionResetError("dropped before args")
            yield LLMStreamChunk(
                content="",
                tool_call_deltas=[
                    {"index": 0, "id": "call-1", "function": {"name": "read", "arguments": '{"file_path":"a.txt"}'}}
                ],
                finish_reason="tool_calls",
            )

    async def _return_client(obj: Any) -> Any:
        return obj

    provider = LLMClientProvider(
        ModelConfig(model="m", api_key="k"),
        client_factory=lambda: _return_client(_EmptyArgDropClient()),
    )
    events = [ev async for ev in provider.stream_response(model="m", system="s", messages=[UserMessage(content="hi")], tools=[])]
    done = [ev for ev in events if isinstance(ev, AssistantDoneEvent)]
    assert calls == 2 and len(done) == 1
    assert done[0].message.tool_calls[0].arguments == {"file_path": "a.txt"}

    # 2) Anthropic mid-stream drop before message_delta must retry (do not salvage without signed thinking).
    anth_calls = 0

    class _AnthropicDropClient:
        wire_dialect = "anthropic"

        async def astream(self, _msgs: Any, **_kw: Any):
            nonlocal anth_calls
            anth_calls += 1
            if anth_calls == 1:
                yield LLMStreamChunk(
                    content="",
                    tool_call_deltas=[
                        {"index": 0, "id": "call-1", "function": {"name": "read", "arguments": '{"file_path":"a.txt"}'}}
                    ],
                )
                raise ConnectionResetError("dropped before message_delta")
            yield LLMStreamChunk(
                content="",
                tool_call_deltas=[
                    {"index": 0, "id": "call-1", "function": {"name": "read", "arguments": '{"file_path":"a.txt"}'}}
                ],
                finish_reason="tool_calls",
            )

    provider_anth = LLMClientProvider(
        ModelConfig(model="claude", api_key="k"),
        client_factory=lambda: _return_client(_AnthropicDropClient()),
    )
    events_anth = [
        ev async for ev in provider_anth.stream_response(model="claude", system="s", messages=[UserMessage(content="hi")], tools=[])
    ]
    assert anth_calls == 2
    assert any(isinstance(ev, AssistantDoneEvent) for ev in events_anth)

    # 3) Non-streaming 404 fallback honors cancellation while awaiting ainvoke_raw.
    class _Status404(RuntimeError):
        status_code = 404

    entered = asyncio.Event()

    class _Slow404Client:
        async def astream(self, _msgs: Any, **_kw: Any):
            raise _Status404("no stream")
            yield  # pragma: no cover

        async def ainvoke_raw(self, _msgs: Any, **_kw: Any):
            entered.set()
            await until_cut_off()
            return SimpleNamespace(choices=[])

    token = SimpleCancellationToken()
    provider_404 = LLMClientProvider(
        ModelConfig(model="m", api_key="k"),
        client_factory=lambda: _return_client(_Slow404Client()),
    )

    async def _run_404() -> list[Any]:
        return [
            ev
            async for ev in provider_404.stream_response(
                model="m", system="s", messages=[UserMessage(content="hi")], tools=[], signal=token
            )
        ]

    task = asyncio.create_task(_run_404())
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    token.cancel()
    res = await asyncio.wait_for(task, timeout=2.0)
    assert any(isinstance(ev, AssistantErrorEvent) and ev.reason == "aborted" for ev in res)


async def test_session_review_regressions_breaker_spill_nudges_images_and_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Reply language from opening prompt is present on the VERY FIRST model request.
    model = ModelConfig(model="fake-model", api_key="k", context_window=32_000, max_output_tokens=1_000)
    llm = ScriptedLLM([[say("好的。"), finish()]])
    s1_dir = tmp_path / "s1"
    s1_dir.mkdir()
    session, events = await open_session(make_spec(s1_dir, model=model), llm)
    try:
        mark = len(events.events)
        session.prompt(
            "Reply to the user, and write any questions with their options, in Chinese, whatever language the files use.\nDo X.",
            opening=True,
            human=True,
        )
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        first_req = json.dumps(llm.requests[0], ensure_ascii=False)
        assert "User reply language: Chinese" in first_req

        # 2) Overflow _fit(force=True) respects tripped compaction breaker; only manual compact() bypasses it.
        session._compaction_breaker_tripped = True
        seen_summarize: list[bool] = []

        async def _spy_fit(*_a: Any, **kw: Any):
            seen_summarize.append(bool(kw.get("summarize")))
            return []

        monkeypatch.setattr(ContextManager, "fit", _spy_fit)
        await session._fit(force=True)
        assert seen_summarize == [False]
        session._compacting = True
        try:
            await session._fit(force=True)
        finally:
            session._compacting = False
        assert seen_summarize == [False, True]

        # 3) Failed SpillStore.save() keeps original user message intact.
        monkeypatch.setattr(SpillStore, "save", lambda *_a, **_kw: None)
        huge_text = "KEEP_ME_START " + " ".join(f"w{i}" for i in range(10_000)) + " KEEP_ME_END"
        u_msg = UserMessage(content=huge_text)
        session.harness.message_list.append(u_msg)
        session._record(u_msg)
        await session._spill_oversized_user_messages()
        assert session.harness.message_list[-1].text == huge_text

        # 4) Consecutive identical image hash: A, B, A, B, A does NOT trigger; A, A, A DOES trigger.
        from nekopower.runtime.loop.tools import AgentToolResult

        img_a = AgentToolResult(content=[ImageContent(data="AAAA", mime_type="image/png")])
        img_b = AgentToolResult(content=[ImageContent(data="BBBB", mime_type="image/png")])
        call_img = ToolCall(id="i1", name="read_image", arguments={})
        notices: list[str] = []
        monkeypatch.setattr(session, "deliver_notice", lambda kind, text: notices.append(kind))
        for res in (img_a, img_b, img_a, img_b, img_a):
            await session._after_tool_call(call_img, res, False)
        assert "repeated_image" not in notices
        for res in (img_a, img_a):
            await session._after_tool_call(call_img, res, False)
        assert "repeated_image" in notices

        # 5) Alternating length + invalid-tool stop hits shared recovery cap; normal stop resets counters.
        from nekopower.runtime.loop.turns import AgentTurnContext

        session._reset_recovery_nudges()
        steered = 0
        monkeypatch.setattr(session.harness, "steer_message", lambda _m: None)
        for i in range(8):
            if i % 2 == 0:
                session._model.last_dropped_unnamed_tool_calls = False
                msg = AssistantMessage(content="cut", stop_reason="length")
            else:
                session._model.last_dropped_unnamed_tool_calls = True
                msg = AssistantMessage(content="", stop_reason="stop")
            before_rec = session._recovery_nudges
            session._finish_turn(AgentTurnContext(message=msg, tool_results=(), messages=(msg,), new_messages=(msg,)), None)
            if session._recovery_nudges > before_rec:
                steered += 1
        assert steered == 4
        # Normal non-empty stop resets all counters cleanly.
        session._model.last_dropped_unnamed_tool_calls = False
        ok_msg = AssistantMessage(content="All done.", stop_reason="stop")
        session._finish_turn(AgentTurnContext(message=ok_msg, tool_results=(), messages=(ok_msg,), new_messages=(ok_msg,)), None)
        assert session._recovery_nudges == 0
        assert session._empty_nudges == 0
        assert session._output_nudges == 0
        assert session._invalid_tool_nudges == 0
    finally:
        await session.close()


async def test_small_window_oversized_user_input_spills_within_input_budget(tmp_path: Path) -> None:
    from utils.tokenize import count_tokens

    model = ModelConfig(model="fake-model", api_key="k", context_window=8_000, max_output_tokens=1_000)
    llm = ScriptedLLM([[say("OK."), finish()]])
    session, events = await open_session(make_spec(tmp_path, model=model), llm)
    try:
        big_10k = "START " + " ".join(f"token{i}" for i in range(9_500)) + " FINISH"
        mark = len(events.events)
        session.prompt(big_10k)
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        sent = json.dumps(llm.requests[0], ensure_ascii=False)
        assert "Do NOT guess or fabricate the omitted middle" in sent
        user_msgs = [m for m in session.harness.message_list if isinstance(m, UserMessage)]
        assert user_msgs
        input_budget = max(128, session.context.policy.threshold - session.context.fixed_tokens - 256)
        assert count_tokens(user_msgs[-1].text) <= input_budget

        # Edge case: remaining budget below 512 must not inflate cap to 512.
        session.context.fixed_tokens = session.context.policy.threshold - 500
        tight_msg = UserMessage(content=" ".join(f"tight{i}" for i in range(600)))
        session.harness.message_list.append(tight_msg)
        session._record(tight_msg)
        await session._spill_oversized_user_messages()
        tight_budget = max(128, session.context.policy.threshold - session.context.fixed_tokens - 256)
        assert tight_budget == 244
        assert count_tokens(session.harness.message_list[-1].text) <= tight_budget
    finally:
        await session.close()


async def test_harness_cancel_marks_running_vs_skipped_sequential_tools() -> None:
    from nekopower.runtime.loop.provider_events import AssistantStartEvent
    from nekopower.runtime.loop.tools import AgentTool, AgentToolResult

    started = asyncio.Event()

    async def slow_exec(_id: str, _args: dict[str, Any], _signal: Any, _on_upd: Any) -> AgentToolResult:
        started.set()
        await asyncio.sleep(5.0)
        return AgentToolResult(content=[TextContent(text="done")])

    tool_a = AgentTool(name="first", label="first", description="a", parameters={"type": "object"}, execute_fn=slow_exec)
    tool_b = AgentTool(name="second", label="second", description="b", parameters={"type": "object"}, execute_fn=slow_exec)

    class _TwoToolProvider:
        async def stream_response(self, **_kw: Any):
            msg = AssistantMessage(
                content=[
                    ToolCall(id="call-1", name="first", arguments={}),
                    ToolCall(id="call-2", name="second", arguments={}),
                ],
                stop_reason="toolUse",
            )
            yield AssistantStartEvent(partial=msg)
            yield AssistantDoneEvent(reason="toolUse", message=msg)

    harness = AgentHarness(
        AgentHarnessConfig(provider=_TwoToolProvider(), model="m", system="s", tools=[tool_a, tool_b])
    )

    async def consume() -> None:
        async for _ev in harness.prompt("go"):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), timeout=2.0)
    harness.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    results = {m.tool_call_id: m.text for m in harness.messages if isinstance(m, ToolResultMessage)}
    assert results["call-1"] == INTERRUPTED_TOOL_RUNNING
    assert results["call-2"] == INTERRUPTED_TOOL_SKIPPED


def test_cache_control_review_regressions() -> None:
    from utils.llm_client import create_chat_llm
    from utils.llm_client.anthropic_client import ChatAnthropic
    from utils.llm_client.cache_control import (
        _apply_anthropic_cache_control,
        _inject_cache_control,
        _is_cache_control_rejection,
    )

    # 1) Explicit enable_cache_control=False on api.anthropic.com must not raise TypeError.
    client = create_chat_llm(
        model="claude-sonnet-4-6",
        base_url="https://api.anthropic.com/v1",
        api_key="test-key",
        provider_type="anthropic",
        max_tokens=1024,
        timeout=30,
        enable_cache_control=False,
    )
    assert isinstance(client, ChatAnthropic)
    assert client.enable_cache_control is False

    # 2) Single-message skip_cache_write without leading system must not mark the lone message.
    lone = [{"role": "user", "content": "summarize this"}]
    assert _inject_cache_control(lone, rolling_tail=True, skip_cache_write=True) == lone

    # 3) Longer 1h TTL in messages blocks injecting shorter 5m default on earlier system/tools.
    payload_1h = {
        "system": "sys prompt",
        "tools": [{"name": "t1", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": [{"type": "document", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]}
        ],
    }
    marked_1h = _apply_anthropic_cache_control(payload_1h)
    assert marked_1h["system"] == "sys prompt"
    assert "cache_control" not in marked_1h["tools"][0]

    # 4) Merged same-role user turn with skip_cache_write marks the prefix block before the disposable tail.
    anth_client = ChatAnthropic(
        model="claude-sonnet-4-6",
        base_url="https://api.anthropic.com/v1",
        api_key="test-key",
        max_tokens=1024,
        timeout=30,
        enable_cache_control=True,
    )
    built = anth_client._build_payload_for_call(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "existing user turn"},
            {"role": "user", "content": "one-shot summarize instruction"},
        ],
        {"skip_cache_write": True},
    )
    last_blocks = built["messages"][-1]["content"]
    assert len(last_blocks) == 2
    assert last_blocks[0].get("cache_control") == {"type": "ephemeral"}
    assert "cache_control" not in last_blocks[1]

    # 5) Tool schema error mentioning cache_control property is NOT misclassified as capability rejection.
    class _Schema400(RuntimeError):
        status_code = 400

    assert _is_cache_control_rejection(
        _Schema400("tools.0.input_schema.properties.cache_control.type: invalid schema")
    ) is False
    assert _is_cache_control_rejection(
        _Schema400("messages.0.content.0.cache_control: Extra inputs are not permitted")
    ) is True


async def test_model_switch_precompact_bounded_teardown_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nekopower.host.ledger import Session
    from nekopower.host.role_models import Choice
    from nekopower.host.task_agents.idle_compact import IdleCompactMixin
    from nekopower.host.task_agents.types import _SESSION_NOT_GIVEN_BACK

    monkeypatch.setattr("nekopower.host.task_agents._SERVICE_HANDOVER_SECONDS", 0.05)

    class _HungRuntime:
        async def start(self, spec: Any) -> None:
            mgr._service[spec.session_id].put_nowait({"type": "started", "session_id": spec.session_id})

        async def compact(self, session_id: str) -> None:
            mgr._service[session_id].put_nowait({"type": "error", "command": "compact", "error": "boom"})

        async def close(self, session_id: str) -> None:
            del session_id
            # Deliberately never emits ended(reason="closed")!

    class _FakeMgr(IdleCompactMixin):
        def __init__(self) -> None:
            self._closed = False
            self._switched_on = None
            self._gateway = None
            self._pump = object()
            self._service: dict[str, asyncio.Queue[dict[str, Any]]] = {}
            self._compacting: dict[str, asyncio.Task[Any]] = {}
            self._idle_over: dict[str, asyncio.Task[Any]] = {}
            self._usage_locks: dict[str, asyncio.Lock] = {}
            self._usage_lock_refs: dict[str, int] = {}
            self._context_written: dict[str, int] = {}
            self._context_said = 0
            self._ledger = SimpleNamespace(end_compacting=lambda *_a, **_kw: asyncio.sleep(0))
            self._rt = _HungRuntime()
            self._runtimes = SimpleNamespace(builtin=lambda: self._rt)

        async def _resolve_model_by_ident(self, _ident: str) -> Any:
            return Choice(slot="s", agent=False, name="big", ident="old", free=False, config={"model": "big"})

        async def _model_of(self, _cfg: dict[str, Any]) -> ModelConfig:
            return ModelConfig(model="big", context_window=200_000)

        async def _spec(self, _c: Any, kept: Any, model: Any, **_kw: Any) -> Any:
            return SimpleNamespace(session_id=kept.id, model=model)

        async def _charge(self, _f: bool, _k: str) -> bool:
            return True

        async def _note_usage(self, *_a: Any) -> None:
            pass

        def _settle_usage_of(self, _sid: str) -> None:
            pass

    mgr = _FakeMgr()
    kept = Session(
        id="sess-hung",
        name="demo",
        lanlan_name="Lan",
        kind="project",
        project="demo",
        workdir=str(tmp_path),
        session_dir=str(tmp_path),
        runtime="builtin",
        parent_id=None,
        forked_from=None,
        status="closed",
        created_at=0.0,
        last_active_at=0.0,
        compacted_at=None,
        context_tokens=28_000,
        model_ident="new",
        model_was="old",
    )
    with pytest.raises(RuntimeError, match=_SESSION_NOT_GIVEN_BACK):
        await mgr._maybe_precompact_for_model_switch(
            SimpleNamespace(id="c1"),
            kept,
            Choice(slot="s2", agent=False, name="small", ident="new", free=False),
            ModelConfig(model="small", context_window=32_000),
            workdir=str(tmp_path),
            session_path=str(tmp_path),
            template=SimpleNamespace(calls_nothing=False),
        )
    # Subsequent _stop_compacting() and drop_idle_work() must NOT cancel the closing
    # task or drop ownership while the old runtime has not confirmed release.
    mgr._idle_stops = 0
    mgr._sessions = {}
    mgr._queue = ()
    mgr._taking_up = ()
    mgr._requeueing = ()
    mgr._held_by = set()
    mgr._session_of = {}
    mgr._idle_stopped = set()
    mgr._idle_timers = {}
    assert await mgr._stop_compacting("sess-hung") is False
    assert "sess-hung" in mgr._compacting
    assert "sess-hung" in mgr._idle_over
    assert "sess-hung" in mgr._service
    mgr.drop_idle_work()
    assert await mgr._stop_compacting("sess-hung") is False
    assert "sess-hung" in mgr._compacting
    # Once the old runtime confirms close, _stop_compacting() succeeds cleanly.
    mgr._service["sess-hung"].put_nowait({"type": "ended", "reason": "closed"})
    assert await mgr._stop_compacting("sess-hung") is True
    assert "sess-hung" not in mgr._compacting
    assert "sess-hung" not in mgr._idle_over


# ---------------------------------------------------------------------------
# Round 2 review regression tests (Claude Code + Greptile + CodeRabbit)
# ---------------------------------------------------------------------------


async def test_mid_stream_text_then_partial_tool_drop_salvages_without_duplicate_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nekopower.runtime.loop.provider_events import TextDeltaEvent

    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    partial_tool = LLMStreamChunk(
        content="",
        tool_call_deltas=[
            {"index": 0, "id": "c1", "type": "function", "function": {"name": "write", "arguments": '{"path": "x'}}
        ],
    )
    llm = ScriptedLLM(
        [
            [say("Already shown to host. "), partial_tool, ConnectionResetError("reset mid-tool")],
            [say("SHOULD NOT BE RETRIED"), finish()],
        ]
    )

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=factory)
    events = [
        e
        async for e in provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="go")], tools=[]
        )
    ]
    text_deltas = [e.delta for e in events if isinstance(e, TextDeltaEvent)]
    assert "".join(text_deltas) == "Already shown to host. "
    assert len(llm.requests) == 1
    assert isinstance(events[-1], AssistantDoneEvent)
    assert events[-1].reason == "length"
    assert events[-1].message.tool_calls == ()
    assert provider.last_dropped_truncated_tools == ("write",)

    # Explicit finish_reason="stop" followed by trailing reset preserves "stop" (no bogus length cutoff).
    llm_stop = ScriptedLLM([[say("Complete answer."), finish("stop"), ConnectionResetError("trailing reset")]])

    async def stop_factory() -> ScriptedLLM:
        return llm_stop

    stop_provider = LLMClientProvider(ModelConfig(model="fake-model"), client_factory=stop_factory)
    stop_events = [
        e
        async for e in stop_provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="go")], tools=[]
        )
    ]
    assert isinstance(stop_events[-1], AssistantDoneEvent)
    assert stop_events[-1].reason == "stop"
    assert stop_events[-1].message.text == "Complete answer."
    assert len(llm_stop.requests) == 1


async def test_silent_wake_timer_turn_after_schedule_wake_is_not_nudged(tmp_path: Path) -> None:
    from config.prompts import prompts_nekopower_sessions as sess_words
    from nekopower.runtime.loop.tools import AgentTool, AgentToolResult

    async def fake_wake(_id: str, _args: dict[str, Any], _sig: Any, _upd: Any) -> AgentToolResult:
        return AgentToolResult(content=[TextContent(text="Wake scheduled.")])

    llm = ScriptedLLM(
        [
            # (The wake is set through ``more_tools``, as every tool that is needed only now and then.)
            [call("more_tools", {"tool": "schedule_wake", "arguments": {"delay_seconds": 600, "note": "check again"}}, "w1"), finish("tool_calls")],
            [think("Nothing changed; wake is set, end silently."), finish("stop")],
            [say("SHOULD NOT BE NUDGED"), finish()],
        ]
    )
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        wake_tool = AgentTool(
            name="more_tools",
            label="more_tools",
            description="schedule next wake",
            parameters={"type": "object"},
            execute_fn=fake_wake,
        )
        # In place of the session's own, which reaches no wake without a host that sets one.
        for held in (session._tools, session.harness._config.tools):
            held[:] = [tool for tool in held if tool.name != "more_tools"]
            held.append(wake_tool)
        mark = len(events.events)
        notice = sess_words.WAKE_TIMER_NOTICE.format(set_at="10:00", nonce="abc123")
        session.prompt(notice, human=False)
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        assert len(llm.requests) == 2
        assert texts.EMPTY_COMPLETION_NUDGE not in json.dumps(llm.requests)
    finally:
        await session.close()


def test_parallel_batch_cap_skips_uncapped_and_managed_tools_and_preserves_first_block(tmp_path: Path) -> None:
    spill = SpillStore(tmp_path / "outputs")
    big = " ".join(f"line{i}" for i in range(4_000))
    # Four parallel large `read` calls must stay untouched (exempt under _UNCAPPED_TOOLS).
    read_rows = [
        Row("e0", "human", UserMessage(content="read 4 files")),
        Row(
            "e1",
            "assistant",
            AssistantMessage(content=[ToolCall(id=f"r{i}", name="read", arguments={}) for i in range(4)]),
        ),
        *[
            Row(f"t{i}", "tool", ToolResultMessage(tool_call_id=f"r{i}", tool_name="read", content=big))
            for i in range(4)
        ],
    ]
    assert cap_parallel_batch_results(read_rows, budget=4_000, spill=spill) is None

    # Managed tools passed via skip_tools must also stay untouched while cappable siblings are capped.
    mixed_rows = [
        Row("m0", "human", UserMessage(content="run tools")),
        Row(
            "m1",
            "assistant",
            AssistantMessage(
                content=[
                    ToolCall(id="c0", name="managed_tool", arguments={}),
                    ToolCall(id="c1", name="grep", arguments={}),
                    ToolCall(id="c2", name="grep", arguments={}),
                ]
            ),
        ),
        Row("t0", "tool", ToolResultMessage(tool_call_id="c0", tool_name="managed_tool", content=big)),
        Row("t1", "tool", ToolResultMessage(tool_call_id="c1", tool_name="grep", content=big)),
        Row(
            "t2",
            "tool",
            ToolResultMessage(
                tool_call_id="c2",
                tool_name="grep",
                content=[TextContent(text="KEEP_FIRST_BLOCK " + " ".join(f"h{i}" for i in range(120))), TextContent(text=big)],
            ),
        ),
    ]
    capped = cap_parallel_batch_results(
        mixed_rows,
        budget=4_000,
        spill=spill,
        skip_tools={"managed_tool"},
        first_whole_up_to=2_048,
    )
    assert capped is not None
    assert capped[2].message.text == big
    assert "Full formatted result stored at:" in capped[3].message.text
    assert capped[4].message.content[0].text.startswith("KEEP_FIRST_BLOCK ")
    assert "Full formatted result stored at:" not in capped[4].message.content[0].text


async def test_summarize_no_tools_keeps_tools_and_sets_tool_choice_none_for_anthropic(tmp_path: Path) -> None:
    llm = ScriptedLLM([[say("<summary>## Current Work\n- ok</summary>"), finish()]])
    session, _events = await open_session(make_spec(tmp_path), llm)
    try:
        assert session._wire_tools
        history = [
            UserMessage(content="inspect"),
            AssistantMessage(content=[ToolCall(id="tc-1", name="read", arguments={"file_path": "a.py"})]),
            ToolResultMessage(tool_call_id="tc-1", tool_name="read", content="print(1)"),
        ]
        summary_text, _usage = await session._summarize(history, 512, no_tools=True)
        assert "ok" in summary_text
        assert llm.overrides[0]["tools"] is not None
        assert llm.overrides[0]["tool_choice"] == "none"

        # Verify ChatAnthropic keeps `tools` and emits `tool_choice: {"type": "none"}`
        # alongside tool_use/tool_result history blocks.
        anth = ChatAnthropic(
            model="claude-sonnet-4-6",
            base_url="https://api.anthropic.com/v1",
            api_key="test-key",
            max_tokens=512,
            timeout=30,
            enable_cache_control=True,
        )
        payload = anth._build_payload_for_call(llm.requests[0], llm.overrides[0])
        assert payload["tools"]
        assert payload["tool_choice"] == {"type": "none"}
        assert any(
            isinstance(blk, dict) and blk.get("type") == "tool_use"
            for msg in payload["messages"]
            for blk in (msg.get("content") if isinstance(msg.get("content"), list) else [])
        )
    finally:
        await session.close()


async def test_custom_anthropic_gateway_defaults_cache_control_and_probes_generic_400() -> None:
    from utils.llm_client import create_chat_llm

    custom = create_chat_llm(
        model="claude-sonnet-4-6",
        base_url="https://my-gateway.example/v1",
        api_key="test-key",
        provider_type="anthropic",
        max_tokens=1024,
        timeout=30,
    )
    assert isinstance(custom, ChatAnthropic)
    assert custom.enable_cache_control is True

    opted_out = create_chat_llm(
        model="claude-sonnet-4-6",
        base_url="https://my-gateway.example/v1",
        api_key="test-key",
        provider_type="anthropic",
        max_tokens=1024,
        timeout=30,
        enable_cache_control=False,
    )
    assert isinstance(opted_out, ChatAnthropic)
    assert opted_out.enable_cache_control is False

    # Generic 400 on a non-official gateway probes once without cache_control and downgrades on success.
    class _Generic400(RuntimeError):
        status_code = 400

    seen: list[dict[str, Any]] = []

    class _GatewayAPI:
        async def create(self, **kwargs: Any) -> Any:
            seen.append(kwargs)
            if len(seen) == 1:
                raise _Generic400("invalid request body")
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="ok")],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=5, output_tokens=1),
            )

    custom._aclient = SimpleNamespace(messages=_GatewayAPI())
    resp = await custom.ainvoke([{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}])
    assert resp.content == "ok"
    assert custom._cache_control_rejected is True
    assert len(seen) == 2
    assert "cache_control" in json.dumps(seen[0])
    assert "cache_control" not in json.dumps(seen[1])


async def test_harness_parallel_cancel_marks_running_sibling_even_before_start_event_drained() -> None:
    from nekopower.runtime.loop.events import ToolExecutionStartEvent
    from nekopower.runtime.loop.provider_events import AssistantStartEvent
    from nekopower.runtime.loop.tools import AgentTool, AgentToolResult

    both_started = asyncio.Event()
    started_calls: set[str] = set()
    release_listener = asyncio.Event()

    async def parallel_exec(call_id: str, _args: dict[str, Any], _signal: Any, _on_upd: Any) -> AgentToolResult:
        started_calls.add(call_id)
        if len(started_calls) == 2:
            both_started.set()
        await asyncio.sleep(5.0)
        return AgentToolResult(content=[TextContent(text="done")])

    tool_a = AgentTool(
        name="pa", label="pa", description="a", parameters={"type": "object"},
        execute_fn=parallel_exec, execution_mode="parallel",
    )
    tool_b = AgentTool(
        name="pb", label="pb", description="b", parameters={"type": "object"},
        execute_fn=parallel_exec, execution_mode="parallel",
    )

    class _ParallelProvider:
        async def stream_response(self, **_kw: Any):
            msg = AssistantMessage(
                content=[
                    ToolCall(id="p-1", name="pa", arguments={}),
                    ToolCall(id="p-2", name="pb", arguments={}),
                ],
                stop_reason="toolUse",
            )
            yield AssistantStartEvent(partial=msg)
            yield AssistantDoneEvent(reason="toolUse", message=msg)

    harness = AgentHarness(
        AgentHarnessConfig(provider=_ParallelProvider(), model="m", system="s", tools=[tool_a, tool_b])
    )

    # Block the consumer on the first ToolExecutionStartEvent while p-2 is already running in its pump.
    async def blocking_listener(ev: Any) -> None:
        if isinstance(ev, ToolExecutionStartEvent) and ev.tool_call_id == "p-1":
            await release_listener.wait()

    harness.subscribe(blocking_listener)

    async def consume() -> None:
        import contextlib

        async with contextlib.aclosing(harness.prompt("go")) as stream:
            async for _ev in stream:
                pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(both_started.wait(), timeout=2.0)
    harness.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    results = {m.tool_call_id: m.text for m in harness.messages if isinstance(m, ToolResultMessage)}
    assert results["p-1"] == INTERRUPTED_TOOL_RUNNING
    assert results["p-2"] == INTERRUPTED_TOOL_RUNNING


async def test_anthropic_thinking_deltas_refresh_stream_idle_watchdog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS", 0.12)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 1)

    class _ThinkingStream:
        def __init__(self) -> None:
            self.calls = 0

        async def __aenter__(self) -> "_ThinkingStream":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield SimpleNamespace(type="message_start", message=SimpleNamespace(usage=None))
            yield SimpleNamespace(
                type="content_block_start",
                index=0,
                content_block=SimpleNamespace(type="thinking", thinking="", signature=""),
            )
            # Emit 5 thinking_delta events spaced 0.05s apart (total 0.25s > 0.12s idle timeout).
            for i in range(5):
                await asyncio.sleep(0.05)
                yield SimpleNamespace(
                    type="content_block_delta",
                    index=0,
                    delta=SimpleNamespace(type="thinking_delta", thinking=f"step {i} "),
                )
            yield SimpleNamespace(
                type="content_block_delta",
                index=0,
                delta=SimpleNamespace(type="signature_delta", signature="sig-ok"),
            )
            yield SimpleNamespace(
                type="content_block_start",
                index=1,
                content_block=SimpleNamespace(type="text", text=""),
            )
            yield SimpleNamespace(
                type="content_block_delta",
                index=1,
                delta=SimpleNamespace(type="text_delta", text="Final answer."),
            )
            yield SimpleNamespace(
                type="message_delta",
                delta=SimpleNamespace(stop_reason="end_turn", usage=None),
                usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            )
            yield SimpleNamespace(type="message_stop", message=None)

    stream_calls = 0

    class _FakeMessages:
        def stream(self, **_kw: Any) -> _ThinkingStream:
            nonlocal stream_calls
            stream_calls += 1
            return _ThinkingStream()

    anth = object.__new__(ChatAnthropic)
    anth.model = "claude-sonnet-4-6"
    anth.base_url = "https://api.anthropic.com"
    anth.max_tokens = 256
    anth.extra_body = {}
    anth.tools = None
    anth.tool_choice = None
    anth.enable_cache_control = False
    anth._cache_control_rejected = False
    anth._cache_control_probed = False
    anth._aclient = SimpleNamespace(messages=_FakeMessages())

    async def factory() -> ChatAnthropic:
        return anth

    provider = LLMClientProvider(
        ModelConfig(model="claude-sonnet-4-6", provider_type="anthropic", request_timeout_seconds=0.12),
        client_factory=factory,
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="claude-sonnet-4-6", system="S", messages=[UserMessage(content="think long")], tools=[]
        )
    ]
    assert stream_calls == 1
    assert isinstance(events[-1], AssistantDoneEvent)
    assert events[-1].message.text == "Final answer."


def test_parallel_batch_cap_enforces_budget_on_20_result_fanout_in_8k_window(tmp_path: Path) -> None:
    spill = SpillStore(tmp_path / "outputs")
    big = " ".join(f"tok{i}" for i in range(600))
    rows = [
        Row("e0", "human", UserMessage(content="fanout")),
        Row(
            "e1",
            "assistant",
            AssistantMessage(content=[ToolCall(id=f"c{i}", name="grep", arguments={}) for i in range(20)]),
        ),
        *[
            Row(f"t{i}", "tool", ToolResultMessage(tool_call_id=f"c{i}", tool_name="grep", content=big))
            for i in range(20)
        ],
    ]
    budget = 8_000 // 3
    capped = cap_parallel_batch_results(rows, budget=budget, spill=spill)
    assert capped is not None
    total_after = sum(estimate_tokens(r.message, image_tokens=0) for r in capped[2:])
    assert total_after <= budget


def test_parallel_batch_cap_enforces_budget_with_large_protected_first_blocks(tmp_path: Path) -> None:
    spill = SpillStore(tmp_path / "outputs")
    # Two multi-block results each carrying a ~1,800-token first block plus a
    # long tail inside an 8K window (batch budget = 2,666). Protecting both
    # first blocks would exceed the batch budget, so the batch must fall back to
    # strict equal-share capping and stay within budget.
    first_block = " ".join(f"hdr{i}" for i in range(900))
    rest_block = " ".join(f"body{i}" for i in range(1200))
    rows = [
        Row("e0", "human", UserMessage(content="inspect")),
        Row(
            "e1",
            "assistant",
            AssistantMessage(
                content=[
                    ToolCall(id="c1", name="search", arguments={}),
                    ToolCall(id="c2", name="search", arguments={}),
                ]
            ),
        ),
        Row(
            "t1",
            "tool",
            ToolResultMessage(
                tool_call_id="c1",
                tool_name="search",
                content=[TextContent(text=first_block), TextContent(text=rest_block)],
            ),
        ),
        Row(
            "t2",
            "tool",
            ToolResultMessage(
                tool_call_id="c2",
                tool_name="search",
                content=[TextContent(text=first_block), TextContent(text=rest_block)],
            ),
        ),
    ]
    budget = 8_000 // 3
    capped = cap_parallel_batch_results(rows, budget=budget, spill=spill, first_whole_up_to=2_048)
    assert capped is not None
    total_after = sum(estimate_tokens(r.message, image_tokens=0) for r in capped[2:])
    assert total_after <= budget

    # When protected first blocks fit with room to spare, keep them intact
    # while still keeping the combined batch within budget.
    small_first = " ".join(f"schema{i}" for i in range(150))
    rows_fit = [
        rows[0],
        rows[1],
        Row(
            "t1",
            "tool",
            ToolResultMessage(
                tool_call_id="c1",
                tool_name="search",
                content=[TextContent(text=small_first), TextContent(text=rest_block)],
            ),
        ),
        Row(
            "t2",
            "tool",
            ToolResultMessage(tool_call_id="c2", tool_name="search", content=rest_block),
        ),
    ]
    capped_fit = cap_parallel_batch_results(rows_fit, budget=budget, spill=spill, first_whole_up_to=2_048)
    assert capped_fit is not None
    first_blocks = [b.text for b in capped_fit[2].message.content if isinstance(b, TextContent)]
    assert first_blocks[0] == small_first
    assert sum(estimate_tokens(r.message, image_tokens=0) for r in capped_fit[2:]) <= budget


def test_extract_compaction_summary_preserves_literal_closing_tag_when_truncated() -> None:
    truncated = "<summary>Handled `</summary>` tag parsing.\nNext steps: verify retry reset"
    assert extract_compaction_summary(truncated) == "Handled `</summary>` tag parsing.\nNext steps: verify retry reset"
    closed = "<summary>Handled `</summary>` tag parsing.\nNext steps: verify retry reset</summary>\n"
    assert extract_compaction_summary(closed) == "Handled `</summary>` tag parsing.\nNext steps: verify retry reset"


async def test_pre_output_idle_retry_resets_think_tag_splitter(monkeypatch: pytest.MonkeyPatch) -> None:
    from collections.abc import AsyncIterator

    import config.nekopower_settings as np_settings

    monkeypatch.setattr(np_settings, "TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(np_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 1)

    attempts = 0

    class _StallAfterTagPrefixClient:
        wire_dialect = "openai"

        async def astream(self, _wire: Any, **_overrides: Any) -> AsyncIterator[LLMStreamChunk]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                # Buffered inside _ThinkTagSplitter with no emitted output yet.
                yield LLMStreamChunk(content="<thi")
                await until_cut_off()
                return
            yield LLMStreamChunk(content="<think>hidden</think>Visible answer")
            yield LLMStreamChunk(content="", finish_reason="stop")

    async def factory() -> _StallAfterTagPrefixClient:
        return _StallAfterTagPrefixClient()

    provider = LLMClientProvider(
        ModelConfig(model="fake-model", provider_type="openai", request_timeout_seconds=0.05),
        client_factory=factory,
    )
    events = [
        ev
        async for ev in provider.stream_response(
            model="fake-model", system="S", messages=[UserMessage(content="hi")], tools=[]
        )
    ]
    assert attempts == 2
    assert isinstance(events[-1], AssistantDoneEvent)
    assert events[-1].message.text == "Visible answer"
    assert events[-1].message.thinking_text == "hidden"


async def test_empty_stop_reasoning_none_and_timer_wake_vs_ask_session(tmp_path: Path) -> None:
    from config.prompts import prompts_nekopower_sessions as session_words
    from nekopower.runtime.loop.events import MessageEndEvent
    from nekopower.runtime.loop.turns import AgentTurnContext

    # 1. Empty stop with Usage(reasoning=None) must not raise TypeError.
    empty_none_reply = AssistantMessage(content=[], stop_reason="stop", usage=Usage())
    session, _ev1 = await open_session(make_spec(tmp_path), ScriptedLLM())
    try:
        turn = AgentTurnContext(
            message=empty_none_reply,
            tool_results=(),
            messages=(UserMessage(content="hi"), empty_none_reply),
            new_messages=(empty_none_reply,),
        )
        assert session._finish_turn(turn, None) is None
        assert session.harness.queued_messages.steering == ()
    finally:
        await session.close()

    # 2. Inter-session ask_session (human=False) reading a file then returning
    # thinking-only MUST be nudged (not treated as silent timer wake).
    thinking_only = AssistantMessage(
        content=[ThinkingContent(thinking="let me check")],
        stop_reason="stop",
        usage=Usage(reasoning=12),
    )
    ask_dir = tmp_path / "ask"
    ask_dir.mkdir()
    session2, _ev2 = await open_session(make_spec(ask_dir, session_id="ask-1"), ScriptedLLM())
    try:
        ask_text = session_words.frame(
            session_words.ASK_OPENING_FRAME.format(asker="leader", whose="same", requests=4, nonce="abc12345"),
            "What failed?",
            "abc12345",
        )
        ask_msg = session2._give(ask_text, human=False)
        session2._on_harness_event(MessageEndEvent(message=ask_msg))
        assert session2._timer_wake_run is False
        tool_res = ToolResultMessage(tool_call_id="c1", tool_name="read", content="log")
        turn_after_tool = AgentTurnContext(
            message=thinking_only,
            tool_results=(tool_res,),
            messages=(ask_msg, tool_res, thinking_only),
            new_messages=(thinking_only,),
        )
        session2._finish_turn(turn_after_tool, None)
        assert len(session2.harness.queued_messages.steering) == 1
        assert session2.harness.queued_messages.steering[0].custom_type == "notice:empty_completion"
    finally:
        await session2.close()

    # 3. Pure timer wake ending silently on turn 1 (no tool call) MUST NOT nudge.
    wake_dir = tmp_path / "wake"
    wake_dir.mkdir()
    session3, _ev3 = await open_session(make_spec(wake_dir, session_id="wake-1"), ScriptedLLM())
    try:
        wake_text = session_words.frame(
            session_words.WAKE_TIMER_NOTICE.format(set_at="12:00", nonce="deadbeef"),
            "check build",
            "deadbeef",
        )
        wake_msg = session3._give(wake_text, human=False)
        session3._on_harness_event(MessageEndEvent(message=wake_msg))
        assert session3._timer_wake_run is True
        turn_wake_first = AgentTurnContext(
            message=thinking_only,
            tool_results=(),
            messages=(wake_msg, thinking_only),
            new_messages=(thinking_only,),
        )
        session3._finish_turn(turn_wake_first, None)
        assert session3.harness.queued_messages.steering == ()

        # 4. Mixed timer wake + colleague note MUST NOT be treated as pure timer wake.
        note_text = session_words.frame(
            session_words.SESSION_NOTE_FRAME.format(
                name="worker", whose="same", address="w1", nonce="feedface"
            ),
            "please respond",
            "feedface",
        )
        mixed_msg = session3._give(f"{wake_text}\n\n{note_text}", human=False)
        session3._on_harness_event(MessageEndEvent(message=mixed_msg))
        assert session3._timer_wake_run is False
    finally:
        await session3.close()


async def test_breaker_allows_single_bounded_overflow_compaction_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _ev = await open_session(make_spec(tmp_path), ScriptedLLM())
    try:
        calls: list[bool] = []

        async def spy_fit(_self: Any, *_args: Any, **kwargs: Any) -> list[Any]:
            calls.append(bool(kwargs.get("summarize")))
            return []

        monkeypatch.setattr(ContextManager, "fit", spy_fit)
        session._compaction_breaker_tripped = True
        session._breaker_overflow_compaction_used = False

        # Routine and non-overflow forced fits stay blocked while tripped.
        await session._fit(force=False)
        await session._fit(force=True)
        assert calls == [False, False]

        # Confirmed overflow gets exactly one bounded compaction attempt.
        await session._fit(force=True, overflow=True)
        await session._fit(force=True, overflow=True)
        assert calls == [False, False, True, False]
    finally:
        await session.close()


async def test_activity_only_chunk_followed_by_connection_reset_retries_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.0)
    monkeypatch.setattr(settings, "TASK_AGENT_STREAM_MAX_RETRIES", 2)

    attempts = 0

    class _ActivityDropClient:
        async def astream(self, _messages: Any, **_kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                # Activity-only keepalive chunk (e.g. Anthropic thinking_delta / ping)
                # never sets builder.emitted_output; a subsequent ConnectionResetError
                # must still use the bounded pre-output retry path.
                yield LLMStreamChunk(content="")
                raise ConnectionResetError("connection reset during extended thinking")
            yield LLMStreamChunk(content="recovered after thinking drop")
            yield LLMStreamChunk(content="", finish_reason="stop")

    async def factory() -> _ActivityDropClient:
        return _ActivityDropClient()

    provider = LLMClientProvider(
        ModelConfig(model="claude-sonnet-4-6", provider_type="anthropic"),
        client_factory=factory,
    )
    events = [
        e
        async for e in provider.stream_response(
            model="claude-sonnet-4-6", system="S", messages=[UserMessage(content="go")], tools=[]
        )
    ]
    assert attempts == 2
    assert isinstance(events[-1], AssistantDoneEvent)
    assert events[-1].reason == "stop"
    assert events[-1].message.text == "recovered after thinking drop"


async def test_exhausted_empty_and_unnamed_tool_recovery_mark_error_and_bound_tiny_spill(
    tmp_path: Path,
) -> None:
    from nekopower.runtime.context import _count, cap_result_text
    from nekopower.runtime.loop.turns import AgentTurnContext
    from nekopower.runtime.tools.base import SpillStore

    # 1) Exhausted thinking-only empty recovery marks message.stop_reason = "error".
    s_dir = tmp_path / "s_empty"
    s_dir.mkdir()
    session, _ev = await open_session(make_spec(s_dir, session_id="s-empty"), ScriptedLLM())
    try:
        thinking_only = AssistantMessage(
            model="m",
            stop_reason="stop",
            content=[ThinkingContent(thinking="still reasoning")],
        )
        session._empty_nudges = 2
        turn = AgentTurnContext(
            message=thinking_only,
            tool_results=(),
            messages=(UserMessage(content="do work"), thinking_only),
            new_messages=(thinking_only,),
        )
        session._finish_turn(turn, None)
        assert thinking_only.stop_reason == "error"
        assert "empty" in (thinking_only.error_message or "")

        # 2) Exhausted unnamed-tool recovery marks message.stop_reason = "error".
        unnamed = AssistantMessage(model="m", stop_reason="stop", content=[])
        session._model.last_dropped_unnamed_tool_calls = True
        session._invalid_tool_nudges = 2
        turn2 = AgentTurnContext(
            message=unnamed,
            tool_results=(),
            messages=(UserMessage(content="do work"), unnamed),
            new_messages=(unnamed,),
        )
        session._finish_turn(turn2, None)
        assert unnamed.stop_reason == "error"
        assert "unnamed tool" in (unnamed.error_message or "")
    finally:
        await session.close()

    # 3) cap_result_text strictly obeys tiny caps even when the full spill path exceeds cap.
    deep_dir = tmp_path / ("very_long_directory_name_" * 4) / "spills"
    deep_dir.mkdir(parents=True)
    spill = SpillStore(deep_dir)
    for tiny_cap in (12, 24, 40):
        capped = cap_result_text("word " * 500, tiny_cap, spill, "big-output")
        assert capped is not None
        assert _count(capped) <= tiny_cap
