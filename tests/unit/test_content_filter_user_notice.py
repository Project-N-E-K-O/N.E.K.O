# -*- coding: utf-8 -*-
"""End-to-end tests for upstream content_filter / safety violation handling."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from main_logic.provider_failure_signals import (
    CODES_REQUIRING_MSG_DETAIL,
    _is_safety_violation_signal,
    classify_provider_failure_text,
    clean_safety_reason_token,
    extract_safety_violation_error_code,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = REPO_ROOT / "static" / "locales"
ALL_LOCALES = ("en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW")


class _DummySafetyError(Exception):
    def __init__(self, message: str = "", *, code: str | None = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.body = body


def _make_bare_offline_client():
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import SystemMessage

    client = OmniOfflineClient.__new__(OmniOfflineClient)
    client.lanlan_name = "Test"
    client.master_name = "Master"
    client._prefix_buffer_size = 0
    client._conversation_history = [SystemMessage(content="sys")]
    client._pending_images = []
    client._is_responding = False
    client._recent_responses = []
    client._repetition_threshold = 0.8
    client._max_recent_responses = 3
    client.max_response_length = 300
    client.max_response_rerolls = 0
    client.enable_response_guard = False
    client.enable_long_response_summary = False
    client.vision_model = ""
    client.model = "gemini-2.5-flash"
    client.base_url = "https://example.com/v1"
    client.api_key = "test-key"
    client.provider_type = "openai"
    client.api_protocol = ""
    client._use_genai_sdk = False
    client._genai_tools_unsupported = False
    client._resident_context = None
    client._resident_history = []
    client._active_response_generation = 0
    client._next_response_generation = 1
    client._interrupter_owners = set()
    client._completion_pending = set()
    client._turn_contexts = {}
    client._response_generations_active = set()
    client.on_text_delta = None
    client.on_input_transcript = None
    client.on_response_done = None
    client.on_response_discarded = None
    client.on_status_message = None
    client.on_repetition_detected = None
    client._last_finish_reason = None
    client._last_block_reason = None
    client._last_prompt_tokens = None
    client._displaced_followup = None
    client._proactive_image_to_inject = None
    client._proactive_turn_rounds = []
    client._max_tool_iterations = 4
    client.max_tool_iterations = 4
    return client


def test_safety_signal_helpers_handle_provider_variants_without_false_positives():
    for signal in (
        "content_filter",
        "FinishReason.SAFETY",
        "BlockedReason.PROHIBITED_CONTENT",
        "TurnCompleteReason.GENERATED_CONTENT_SAFETY",
        "MODEL_ARMOR",
        "JAILBREAK",
        "data_inspection_failed",
        "ResponsibleAIPolicyViolation",
        "contentFilter",
    ):
        assert _is_safety_violation_signal(signal) is True, signal

    assert clean_safety_reason_token("FinishReason.SAFETY") == "SAFETY"
    assert clean_safety_reason_token("BlockedReason.PROHIBITED_CONTENT") == "PROHIBITED_CONTENT"
    assert clean_safety_reason_token("TurnCompleteReason.BLOCKLIST") == "BLOCKLIST"
    assert clean_safety_reason_token("STOP") is None
    assert clean_safety_reason_token("FINISH_REASON_UNSPECIFIED") is None

    # Structured error code check vs free-form text false positive guard:
    assert (
        extract_safety_violation_error_code(
            _DummySafetyError("unsupported language parameter in request")
        )
        is None
    )
    assert (
        extract_safety_violation_error_code(
            _DummySafetyError(
                "Error code: 400",
                body={"error": {"code": "data_inspection_failed", "message": "Input data may contain inappropriate content."}},
            )
        )
        == "data_inspection_failed"
    )
    assert (
        extract_safety_violation_error_code(
            _DummySafetyError("Output blocked by content filtering policy")
        )
        == "content_filter"
    )
    assert "API_POLICY_VIOLATION" not in CODES_REQUIRING_MSG_DETAIL


@pytest.mark.asyncio
async def test_openai_client_detects_refusal_and_filter_results_in_stream_and_invoke():
    from utils.llm_client.openai_client import ChatOpenAI

    client = ChatOpenAI(
        model="gpt-4o-mini",
        base_url="https://example.com/v1",
        api_key="test-key",
    )

    async def _stream_prompt_filter(**_kwargs):
        yield SimpleNamespace(
            choices=[],
            prompt_filter_results=[{"content_filter_results": {"hate": {"filtered": True}}}],
            usage=None,
        )

    client._aclient = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(side_effect=_stream_prompt_filter))
        )
    )
    chunks = [chunk async for chunk in client.astream([{"role": "user", "content": "hi"}])]
    assert [chunk.finish_reason for chunk in chunks] == ["content_filter"]

    # Mock with MagicMock choice (no real string refusal) must NOT trigger content_filter.
    mock_resp = MagicMock()
    mock_choice = MagicMock()
    mock_choice.finish_reason = "stop"
    mock_choice.content_filter_results = None
    mock_choice.message = MagicMock()
    mock_choice.message.content = ""
    mock_choice.message.tool_calls = None
    mock_resp.choices = [mock_choice]
    mock_resp.prompt_filter_results = None
    mock_resp.content_filter_results = None
    mock_resp.usage = None
    client._aclient.chat.completions.create = AsyncMock(return_value=mock_resp)
    resp = await client.ainvoke([{"role": "user", "content": "hi"}])
    assert resp.response_metadata["finish_reason"] == "stop"

    # Real refusal string on empty message maps finish_reason -> content_filter.
    refusal_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content="", refusal="I cannot help with that.", tool_calls=None),
                content_filter_results=None,
            )
        ],
        prompt_filter_results=None,
        content_filter_results=None,
        usage=None,
    )
    client._aclient.chat.completions.create = AsyncMock(return_value=refusal_resp)
    resp2 = await client.ainvoke([{"role": "user", "content": "hi"}])
    assert resp2.response_metadata["finish_reason"] == "content_filter"


def test_chatgpt_client_exposes_content_filter_code_safely():
    from utils.llm_client.chatgpt_client import ChatGPTResponseError, ResponseState

    state = ResponseState()
    with pytest.raises(ChatGPTResponseError, match="content_filter"):
        state.feed({
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "content_filter"},
            },
        })


@pytest.mark.asyncio
async def test_stream_text_empty_content_filter_does_not_retry_and_has_no_english_msg(monkeypatch):
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import LLMStreamChunk

    calls = 0

    async def _astream_content_filter(self, messages, **overrides):
        nonlocal calls
        calls += 1
        self._last_finish_reason = "content_filter"
        self._last_block_reason = None
        self._last_prompt_tokens = 42
        yield LLMStreamChunk(content="", finish_reason="content_filter")

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _astream_content_filter)
    statuses: list[dict] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    client = _make_bare_offline_client()
    client.on_status_message = fake_status
    await client.stream_text("hello")

    assert calls == 1, "safety-filtered empty completion must not spam 3 identical retries"
    assert len(statuses) == 1
    assert statuses[0]["code"] == "API_POLICY_VIOLATION"
    assert "msg" not in statuses[0]["details"]
    assert statuses[0]["details"]["finish_reason"] == "content_filter"
    assert statuses[0]["details"]["model"] == "gemini-2.5-flash"


@pytest.mark.asyncio
async def test_stream_text_midstream_content_filter_emits_partial_policy_violation(monkeypatch):
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import LLMStreamChunk

    async def _astream_partial_filter(self, messages, **overrides):
        yield LLMStreamChunk(content="Here is the beginning")
        self._last_finish_reason = "content_filter"
        yield LLMStreamChunk(content="", finish_reason="content_filter")

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _astream_partial_filter)
    statuses: list[dict] = []
    emitted_deltas: list[str] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    async def fake_delta(chunk, is_first, **_kw):
        emitted_deltas.append(chunk)

    client = _make_bare_offline_client()
    client.on_status_message = fake_status
    client.on_text_delta = fake_delta
    await client.stream_text("hello")

    assert "".join(emitted_deltas) == "Here is the beginning"
    assert len(statuses) == 1
    assert statuses[0]["code"] == "API_POLICY_VIOLATION_PARTIAL"
    assert statuses[0]["details"]["finish_reason"] == "content_filter"


@pytest.mark.asyncio
async def test_stream_text_safety_exception_empty_and_after_partial(monkeypatch):
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import LLMStreamChunk

    # Case 1: Immediate 400-like safety error -> API_POLICY_VIOLATION (not TEXT_GEN_ERROR).
    async def _raise_safety(self, messages, **overrides):
        raise _DummySafetyError(
            "Input data may contain inappropriate content.",
            code="data_inspection_failed",
        )
        yield  # pragma: no cover

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _raise_safety)
    statuses: list[dict] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    client = _make_bare_offline_client()
    client.on_status_message = fake_status
    await client.stream_text("hello")
    assert [s["code"] for s in statuses] == ["API_POLICY_VIOLATION"]
    assert statuses[0]["details"]["finish_reason"] == "data_inspection_failed"

    # Case 2: Safety exception after partial text -> response_discarded carries API_POLICY_VIOLATION.
    async def _partial_then_safety(self, messages, **overrides):
        yield LLMStreamChunk(content="Partial text before block")
        raise _DummySafetyError("Output blocked by content filtering policy")

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _partial_then_safety)
    statuses.clear()
    discards: list[dict] = []

    async def fake_discard(reason, attempt, max_attempts, will_retry, message=None):
        discards.append({"reason": reason, "will_retry": will_retry, "message": json.loads(message)})

    client2 = _make_bare_offline_client()
    client2.on_status_message = fake_status
    client2.on_response_discarded = fake_discard
    await client2.stream_text("hello")

    assert statuses == []
    assert len(discards) == 1
    assert discards[0]["will_retry"] is False
    assert discards[0]["message"]["code"] == "API_POLICY_VIOLATION"
    assert discards[0]["message"]["details"]["finish_reason"] == "content_filter"


@pytest.mark.asyncio
async def test_realtime_response_done_and_error_report_content_filter():
    from tests.unit.runtime.test_realtime_connection_recovery import (
        _ControlledWs,
        _make_client,
        _settle_background_tasks,
        _start_receiver,
    )

    statuses: list[dict] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    client = _make_client(on_connection_error=AsyncMock())
    client.on_status_message = fake_status
    client.model = "gpt-realtime"
    ws = _ControlledWs()
    receiver = await _start_receiver(client, ws)

    # 1) Empty incomplete content_filter -> API_POLICY_VIOLATION
    ws._events.put_nowait(json.dumps({
        "type": "response.done",
        "response": {
            "id": "resp-1",
            "status": "incomplete",
            "status_details": {"type": "incomplete", "reason": "content_filter"},
        },
    }))
    # 2) Audio/transcript output before incomplete content_filter -> API_POLICY_VIOLATION_PARTIAL
    ws._events.put_nowait(json.dumps({
        "type": "response.audio_transcript.delta",
        "response_id": "resp-2",
        "delta": "Partial voice",
    }))
    ws._events.put_nowait(json.dumps({
        "type": "response.done",
        "response": {
            "id": "resp-2",
            "status": "incomplete",
            "status_details": {"type": "incomplete", "reason": "content_filter"},
        },
    }))
    # 3) max_output_tokens must NOT be misreported as safety filter
    ws._events.put_nowait(json.dumps({
        "type": "response.done",
        "response": {
            "id": "resp-3",
            "status": "incomplete",
            "status_details": {"type": "incomplete", "reason": "max_output_tokens"},
        },
    }))
    # 4) Turn-level error event with data_inspection_failed -> API_POLICY_VIOLATION without closing WS
    ws._events.put_nowait(json.dumps({
        "type": "error",
        "error": {"code": "data_inspection_failed", "message": "Input data may contain inappropriate content."},
    }))
    ws.finish_from_peer()
    await asyncio.wait_for(receiver, timeout=2)
    await _settle_background_tasks(client)

    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses] == [
        ("API_POLICY_VIOLATION", "content_filter"),
        ("API_POLICY_VIOLATION_PARTIAL", "content_filter"),
        ("API_POLICY_VIOLATION", "data_inspection_failed"),
    ]


@pytest.mark.asyncio
async def test_gemini_live_policy_close_with_closed_word_not_swallowed():
    from main_logic.omni_realtime_client import OmniRealtimeClient

    errors: list[str] = []

    async def on_err(msg):
        errors.append(msg)

    rt_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    rt_client._connection_generation = 1
    rt_client._fatal_error_occurred = False
    rt_client._gemini_session = SimpleNamespace(
        receive=lambda: _RaisingAsyncIter(
            RuntimeError("Websocket closed: received 1008 policy violation")
        )
    )
    rt_client._gemini_receive_running = True
    rt_client.on_connection_error = on_err
    rt_client._still_owns_connection = lambda gen: gen == 1
    rt_client._gemini_proactive_outcome_owner = None
    rt_client._gemini_external_outcome_token = None

    await rt_client._handle_messages_gemini()

    assert len(errors) == 1
    assert classify_provider_failure_text(errors[0]) == "API_POLICY_VIOLATION"


class _RaisingAsyncIter:
    def __init__(self, exc: BaseException):
        self._exc = exc

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise self._exc


def test_all_8_locales_explain_upstream_safety_filter_clearly():
    for lang in ALL_LOCALES:
        data = json.loads((LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        errors = data["errors"]
        for key in ("API_POLICY_VIOLATION", "API_POLICY_VIOLATION_PARTIAL"):
            val = errors[key]
            assert isinstance(val, str) and val.strip()
            assert "{{msg}}" not in val, f"{lang} errors.{key} must not contain {{{{msg}}}}"
            assert "N.E.K.O." in val, f"{lang} errors.{key} should explicitly clarify not a N.E.K.O. malfunction"
