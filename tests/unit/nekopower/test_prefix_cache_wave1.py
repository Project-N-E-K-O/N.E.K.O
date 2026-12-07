"""Prefix-cache wave 1 on the task agent side.

What is locked here:

* which sessions ask OpenAI-compatible endpoints for explicit cache
  breakpoints (a tool loop does; a dialogue session and a session opened only
  to be summed up after it went idle do not), and how (``explicit_cache`` with
  ``rolling_tail``, never ``cache_conversation``; Anthropic endpoints keep
  their default);
* the static head of the system prompt is kept as message metadata on the
  OpenAI wire, and an endpoint without body-level breakpoints is sent exactly
  the bytes it was sent before;
* one-shot requests write nothing: a summary's second breakpoint sits on the
  message before the request's own last message, so it only reads; a request
  with ``tool_choice="none"`` (the side question, a summary retried without
  tools) carries no breakpoint at all on the OpenAI wire, since DashScope drops
  the tool definitions for it and its prefix matches nothing the loop wrote;
  the Anthropic wire, and endpoints without body-level breakpoints, are sent
  what they were sent before;
* a summary request keeps pictures while the session's cache is known to work.
"""

from __future__ import annotations

import base64
import copy
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config.prompts import prompts_nekopower as texts
from nekopower.runtime.loop.messages import AssistantMessage, ImageContent, TextContent, UserMessage
from nekopower.runtime.model import LLMClientProvider, to_wire_messages
from nekopower.runtime.prompt import build_system_prompt, strip_system_prompt_boundary
from nekopower.runtime.protocol import ModelConfig
from nekopower.runtime.session import TaskAgentSession
from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish, make_spec, open_session, say, usage
from utils.llm_client import CACHE_STATIC_PREFIX_LEN_KEY
from utils.llm_client.messages import _normalize_messages

pytestmark = pytest.mark.asyncio

_DASHSCOPE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
_PNG_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-pixels").decode("ascii")


def _system() -> str:
    return build_system_prompt(
        tool_names=("read", "grep"),
        workdir="C:\\work",
        platform="win32",
        instructions=f"Shared rules.\n\n{texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY}\n\nYou work for Lan.",
        instructions_encoded=True,
    )


# The request dialect a slot on each endpoint resolves to (the chosen provider).
_DIALECTS = {_DASHSCOPE: "qwen", "https://api.deepseek.com/v1": "deepseek", "https://api.anthropic.com": "claude"}


async def _client(
    model: str, base_url: str | None, *, explicit_cache: bool, provider_type: str | None = None,
    api_protocol: str | None = None,
) -> Any:
    provider = LLMClientProvider(
        ModelConfig(
            model=model, base_url=base_url, api_key="k", provider_type=provider_type,
            api_protocol=api_protocol if api_protocol is not None else _DIALECTS.get(base_url or ""),
        ),
        explicit_cache=explicit_cache,
    )
    return await provider._create_client()


def _has_marker(message: dict[str, Any]) -> bool:
    return "cache_control" in json.dumps(message, ensure_ascii=False)


# ---------------------------------------------------------------------------
# A1: which client a session gets
# ---------------------------------------------------------------------------


async def test_explicit_cache_uses_rolling_tail_on_body_flag_providers_only() -> None:
    client = await _client("qwen3.8-flash", _DASHSCOPE, explicit_cache=True)
    try:
        assert client.enable_cache_control is True
        assert client.rolling_tail is True
        # Breakpoint 2 must follow assistant and tool turns, not stay on the user message.
        assert client.cache_conversation is False
    finally:
        await client.aclose()

    # The provider default stays on implicit caching.
    plain = await _client("qwen3.8-flash", _DASHSCOPE, explicit_cache=False)
    try:
        assert plain.enable_cache_control is False
        assert plain.rolling_tail is False
    finally:
        await plain.aclose()

    # An endpoint not registered for body-level breakpoints gets none either way.
    for model, base_url in (("deepseek-chat", "https://api.deepseek.com/v1"), ("qwen-long", _DASHSCOPE)):
        other = await _client(model, base_url, explicit_cache=True)
        try:
            assert other.enable_cache_control is False
            assert other.rolling_tail is False
        finally:
            await other.aclose()


async def test_anthropic_endpoint_keeps_its_default_breakpoints() -> None:
    # Passing explicit_cache=True alone would narrow Anthropic to breakpoint 1 only.
    # A gateway by provider type; the official endpoint by the chosen provider (claude).
    for kwargs in ({"provider_type": "anthropic"}, {}):
        base_url = "https://gateway.example.com" if kwargs else "https://api.anthropic.com"
        client = await _client("claude-sonnet-test", base_url, explicit_cache=True, **kwargs)
        try:
            assert type(client).__name__ == "ChatAnthropic"
            assert client.enable_cache_control is True
            assert client.cache_conversation is True
        finally:
            await client.aclose()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, True),
        ({"prompt_profile": "dialogue"}, False),
        ({"idle_compaction": True}, False),
    ],
)
async def test_session_asks_for_explicit_cache_only_for_tool_loops(
    tmp_path: Path, overrides: dict[str, Any], expected: bool
) -> None:
    from nekopower.runtime.host import NoHost

    session = TaskAgentSession(make_spec(tmp_path, **overrides), NoHost(), Recorder())
    assert isinstance(session._model, LLMClientProvider)
    assert session._model._explicit_cache is expected


# ---------------------------------------------------------------------------
# A2: the static head on the OpenAI wire
# ---------------------------------------------------------------------------


async def test_openai_wire_keeps_one_system_string_with_the_static_offset() -> None:
    system = _system()
    wire = to_wire_messages(system, [UserMessage(content="go")], anthropic=False, supports_images=False, part_max_tokens=4096)
    entry = wire[0]
    assert entry["role"] == "system"
    assert entry["content"] == strip_system_prompt_boundary(system)
    assert texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY not in entry["content"]
    offset = entry["metadata"][CACHE_STATIC_PREFIX_LEN_KEY]
    static = entry["content"][:offset]
    assert static.endswith("Shared rules.")
    assert entry["content"][offset:].startswith("\n\nYou work for Lan.")

    # No dynamic part (or no static part): nothing to split, no metadata.
    plain = to_wire_messages("Only static.", [UserMessage(content="go")], anthropic=False, supports_images=False, part_max_tokens=4096)
    assert "metadata" not in plain[0]


async def test_endpoint_without_body_breakpoints_gets_the_same_bytes_as_before() -> None:
    system = _system()
    messages = [
        UserMessage(content="first"),
        AssistantMessage(content=[TextContent(text="ok")]),
        UserMessage(content="second"),
    ]
    wire = to_wire_messages(system, messages, anthropic=False, supports_images=False, part_max_tokens=4096)
    # What the wire was before this change: the same list without metadata.
    before = [{k: v for k, v in m.items() if k != "metadata"} for m in wire]
    assert before[0] == {"role": "system", "content": strip_system_prompt_boundary(system)}

    for model, base_url in (
        ("deepseek-chat", "https://api.deepseek.com/v1"),
        ("gpt-4.1-mini", "https://api.openai.com/v1"),
        ("qwen-long", _DASHSCOPE),
    ):
        for explicit in (True, False):
            client = await _client(model, base_url, explicit_cache=explicit)
            try:
                sent = client._params(wire, skip_cache_write=False)["messages"]
                old = client._params(before)["messages"]
                assert json.dumps(sent, ensure_ascii=False) == json.dumps(old, ensure_ascii=False), (model, explicit)
                assert json.dumps(sent, ensure_ascii=False) == json.dumps(_normalize_messages(before), ensure_ascii=False)
            finally:
                await client.aclose()


async def test_dashscope_splits_the_head_and_marks_it_and_the_tail() -> None:
    system = _system()
    wire = to_wire_messages(
        system,
        [UserMessage(content="go"), AssistantMessage(content=[TextContent(text="done")])],
        anthropic=False,
        supports_images=False,
        part_max_tokens=4096,
    )
    client = await _client("qwen3.8-flash", _DASHSCOPE, explicit_cache=True)
    try:
        sent = client._params(wire)["messages"]
    finally:
        await client.aclose()
    static_offset = wire[0]["metadata"][CACHE_STATIC_PREFIX_LEN_KEY]
    assert [m["role"] for m in sent] == ["system", "system", "user", "assistant"]
    # Breakpoint 1 on the static head only.
    assert sent[0]["content"][0]["text"] == wire[0]["content"][:static_offset]
    assert sent[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert not _has_marker(sent[1])
    # Breakpoint 2 on the newest message, an assistant turn here.
    assert _has_marker(sent[3])
    assert not _has_marker(sent[2])


# ---------------------------------------------------------------------------
# One-shot requests only read
# ---------------------------------------------------------------------------


class _AnthropicScriptedLLM(ScriptedLLM):
    wire_dialect = "anthropic"


def _scripted_one_shots(cls: type[ScriptedLLM] = ScriptedLLM) -> ScriptedLLM:
    summary = [say("<summary>## Current Work\n- ok</summary>"), finish()]
    return cls(
        [
            [say("Main answer."), finish()],
            [say("Side answer."), finish()],
            [say("Second answer."), finish()],
            list(summary),
            list(summary),
        ]
    )


async def _one_shots_around_the_loop(tmp_path: Path, llm: ScriptedLLM) -> None:
    """Loop turn, side question, loop turn, summary, summary retried without tools.

    The session asks for explicit caching, as a tool loop does in production.
    """
    from nekopower.runtime.host import NoHost

    async def factory() -> ScriptedLLM:
        return llm

    spec = make_spec(tmp_path)
    provider = LLMClientProvider(spec.model, client_factory=factory, explicit_cache=True)
    events = Recorder()
    session = await TaskAgentSession.open(spec, NoHost(), events, model=provider)
    try:
        session.prompt("Do the thing.")
        await events.wait_ended()
        session.ask_ephemeral("ask-1", "What are you doing?")
        await events.wait_for(lambda e: e["type"] == "ephemeral_answer" and e["ask_id"] == "ask-1")
        start = len(events.events)
        session.prompt("Go on.")
        await events.wait_ended(start=start)
        await session._summarize(list(session.harness.message_list), 512)
        await session._summarize(list(session.harness.message_list), 512, no_tools=True)
    finally:
        await session.close()
    assert len(llm.requests) == 5


def _without_explicit_cache(overrides: dict[str, Any]) -> dict[str, Any]:
    """The overrides as they were sent before ``tool_choice="none"`` turned explicit caching off."""
    return {key: value for key, value in overrides.items() if key != "explicit_cache"}


def _dump(params: dict[str, Any]) -> str:
    return json.dumps(params, ensure_ascii=False, sort_keys=True, default=repr)


async def test_one_shot_requests_on_dashscope_write_nothing(tmp_path: Path) -> None:
    llm = _scripted_one_shots()
    await _one_shots_around_the_loop(tmp_path, llm)
    main_req, side_req, next_req, summary_req, no_tools_req = llm.requests
    main_ov, side_ov, next_ov, summary_ov, no_tools_ov = llm.overrides
    real = await _client("qwen3.8-flash", _DASHSCOPE, explicit_cache=True)
    # What a session was given before explicit caching: implicit caching only.
    plain = await _client("qwen3.8-flash", _DASHSCOPE, explicit_cache=False)
    try:
        # The loop requests on either side of the side question are untouched:
        # breakpoint 1 on the head, breakpoint 2 on their own newest message.
        for request, overrides in ((main_req, main_ov), (next_req, next_ov)):
            assert "tool_choice" not in overrides
            assert "explicit_cache" not in overrides
            assert overrides.get("skip_cache_write") is None
            sent = real._params(request, **overrides)["messages"]
            assert _has_marker(sent[0])
            assert _has_marker(sent[-1])

        # The summary keeps its tools, so it reads what the loop wrote: its own
        # last message (the instruction) is never written, the breakpoint sits
        # on the turn before it.
        assert "tool_choice" not in summary_ov
        assert "explicit_cache" not in summary_ov
        assert summary_ov.get("skip_cache_write") is True
        sent = real._params(summary_req, **summary_ov)["messages"]
        assert _has_marker(sent[0])
        assert not _has_marker(sent[-1])
        assert _has_marker(sent[-2])
        assert sent[-2]["role"] == "assistant"
        assert "Second answer." in json.dumps(sent[-2], ensure_ascii=False)

        # With tool_choice "none" DashScope drops the tool definitions, so
        # nothing the loop wrote can be read and a breakpoint would only write.
        # These go out with none, byte for byte as before explicit caching.
        for request, overrides in ((side_req, side_ov), (no_tools_req, no_tools_ov)):
            assert overrides["tool_choice"] == "none"
            assert overrides.get("skip_cache_write") is True
            sent = real._params(request, **overrides)
            assert "cache_control" not in _dump(sent)
            assert _dump(sent) == _dump(plain._params(request, **_without_explicit_cache(overrides)))
            assert overrides["explicit_cache"] is False
    finally:
        await real.aclose()
        await plain.aclose()


async def test_tool_choice_none_changes_no_bytes_where_body_breakpoints_are_not_taken(tmp_path: Path) -> None:
    llm = _scripted_one_shots()
    await _one_shots_around_the_loop(tmp_path, llm)
    for model, base_url in (
        ("deepseek-chat", "https://api.deepseek.com/v1"),
        ("gpt-4.1-mini", "https://api.openai.com/v1"),
        ("qwen-long", _DASHSCOPE),
    ):
        client = await _client(model, base_url, explicit_cache=True)
        try:
            for index in (1, 4):
                request, overrides = llm.requests[index], llm.overrides[index]
                assert overrides["explicit_cache"] is False
                sent = client._params(request, **overrides)
                before = client._params(request, **_without_explicit_cache(overrides))
                assert _dump(sent) == _dump(before), (model, index)
        finally:
            await client.aclose()


async def test_anthropic_wire_gets_no_override_with_tool_choice_none(tmp_path: Path) -> None:
    llm = _scripted_one_shots(_AnthropicScriptedLLM)
    await _one_shots_around_the_loop(tmp_path, llm)
    # Nothing is added on this path, so the client keeps its own breakpoints.
    for overrides in llm.overrides:
        assert "explicit_cache" not in overrides
    assert llm.overrides[1]["tool_choice"] == "none"
    assert llm.overrides[4]["tool_choice"] == "none"
    real = await _client("claude-sonnet-test", "https://api.anthropic.com", explicit_cache=True)
    try:
        assert type(real).__name__ == "ChatAnthropic"
        for index in (1, 4):
            payload = real._build_payload_for_call(copy.deepcopy(llm.requests[index]), dict(llm.overrides[index]))
            assert "cache_control" in _dump(payload)
    finally:
        await real.aclose()


# ---------------------------------------------------------------------------
# A3: pictures in a summary request
# ---------------------------------------------------------------------------


def _history_with_picture() -> list[Any]:
    return [
        UserMessage(content=[TextContent(text="look at this"), ImageContent(data=_PNG_B64, mime_type="image/png")]),
        AssistantMessage(content=[TextContent(text="I see it.")]),
    ]


def _carries_picture(request: list[dict[str, Any]]) -> bool:
    return "image_url" in json.dumps(request, ensure_ascii=False)


@pytest.mark.parametrize(
    ("cache_observed", "replied_ago", "fallback", "idle", "kept"),
    [
        (True, 1.0, False, False, True),
        (False, 1.0, False, False, False),
        # Caching is known to work for the model, but nothing replied in this opening yet / long ago.
        (True, None, False, False, False),
        (True, 3600.0, False, False, False),
        (True, 1.0, True, False, False),
        (True, 1.0, False, True, False),
    ],
)
async def test_summary_keeps_pictures_only_while_the_cache_is_likely_warm(
    tmp_path: Path, cache_observed: bool, replied_ago: float | None, fallback: bool, idle: bool, kept: bool
) -> None:
    llm = ScriptedLLM([[say("<summary>## Current Work\n- ok</summary>"), finish()]])
    model = ModelConfig(model="fake-model", api_key="test-key", supports_images=True)
    session, _events = await open_session(make_spec(tmp_path, model=model), llm)
    try:
        session._cache_observed = cache_observed
        session._primary_reply_at = None if replied_ago is None else time.monotonic() - replied_ago
        session._summarize_with_fallback = fallback
        if idle:
            session.spec = session.spec.model_copy(update={"idle_compaction": True})
        await session._summarize(_history_with_picture(), 512)
        assert _carries_picture(llm.requests[-1]) is kept
        if not kept:
            assert "[image omitted" in json.dumps(llm.requests[-1], ensure_ascii=False)
    finally:
        await session.close()


async def test_a_reply_in_this_opening_is_what_keeps_the_summary_pictures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from config import nekopower_settings

    summary = [say("<summary>## Current Work\n- ok</summary>"), finish()]
    llm = ScriptedLLM(
        [
            list(summary),
            [say("first"), usage(2_000, 10), finish()],
            list(summary),
            list(summary),
        ]
    )
    model = ModelConfig(model="fake-model", api_key="test-key", supports_images=True)
    # The model's cache is on record as working (as the host says for a resumed session).
    session, events = await open_session(make_spec(tmp_path, model=model, cache_supported=True), llm)
    try:
        assert session._cache_observed is True
        # Nothing replied yet in this opening: the record alone does not keep pictures.
        await session._summarize(_history_with_picture(), 512)
        assert not _carries_picture(llm.requests[-1])

        session.prompt("Go on.")
        await events.wait_ended()
        await session._summarize(_history_with_picture(), 512)
        assert _carries_picture(llm.requests[-1])

        # Past the window the cache is taken to be cold again.
        monkeypatch.setattr(nekopower_settings, "TASK_AGENT_SUMMARY_IMAGES_WARM_SECONDS", -1.0)
        await session._summarize(_history_with_picture(), 512)
        assert not _carries_picture(llm.requests[-1])
    finally:
        await session.close()


class _HttpError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


async def test_summary_sent_to_the_fallback_after_the_primary_failed_carries_no_pictures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nekopower.runtime.host import NoHost

    async def _fast_sleep(_delay: float, _signal: Any) -> None:
        return None

    monkeypatch.setattr("nekopower.runtime.model._sleep_cancellable", _fast_sleep)
    primary = ScriptedLLM([[_HttpError(500, "Internal Server Error")]])
    fallback = ScriptedLLM([[say("<summary>## Current Work\n- ok</summary>"), finish()]])

    async def _primary() -> ScriptedLLM:
        return primary

    async def _fallback() -> ScriptedLLM:
        return fallback

    model = ModelConfig(
        model="primary-model",
        api_key="k",
        supports_images=True,
        fallback_model=ModelConfig(model="fallback-model", api_key="k2", supports_images=True),
    )
    spec = make_spec(tmp_path, model=model)
    provider = LLMClientProvider(spec.model, client_factory=_primary, fallback_client_factory=_fallback)
    session = await TaskAgentSession.open(spec, NoHost(), Recorder(), model=provider)
    try:
        # The primary's cache works and is warm: on the primary, pictures would stay.
        session._cache_observed = True
        session._primary_reply_at = time.monotonic()
        await session._summarize(_history_with_picture(), 512)
        assert len(primary.requests) == 1 and _carries_picture(primary.requests[0])
        assert len(fallback.requests) == 1
        assert not _carries_picture(fallback.requests[0])
        assert "[image omitted" in json.dumps(fallback.requests[0], ensure_ascii=False)
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# A5: cache_supported for the messenger's specs
# ---------------------------------------------------------------------------


async def test_model_cache_supported_reads_the_capability_store() -> None:
    from nekopower.host.task_agents import TaskAgentManager

    calls: list[tuple[Any, Any]] = []

    class _Store:
        def __init__(self, answer: Any) -> None:
            self.answer = answer

        async def cache_ttl_info(self, base_url: Any, model: Any, *, dialect: Any = None) -> dict[str, Any]:
            calls.append((base_url, model, dialect))
            if isinstance(self.answer, Exception):
                raise self.answer
            return {"cache_supported": self.answer}

    model = ModelConfig(model="qwen3.8-flash", base_url=_DASHSCOPE, api_key="k", api_protocol="qwen")
    manager = object.__new__(TaskAgentManager)
    for answer, expected in ((True, True), (False, False), (None, False), (RuntimeError("broken"), False)):
        manager._model_capabilities = _Store(answer)
        assert await manager.model_cache_supported(model) is expected
    assert calls[0] == (_DASHSCOPE, "qwen3.8-flash", "qwen")
    manager._model_capabilities = None
    assert await manager.model_cache_supported(model) is False
    manager._model_capabilities = _Store(True)
    assert await manager.model_cache_supported(SimpleNamespace(model="")) is False
