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
        == "content_filtering_policy"
    )
    assert extract_safety_violation_error_code(ValueError("Unsupported parameter: content_filter")) is None
    assert extract_safety_violation_error_code(ValueError("Invalid value for 'safety_filter': expected bool")) is None
    assert extract_safety_violation_error_code(ValueError("Unknown parameter: content_policy")) is None
    assert extract_safety_violation_error_code(RuntimeError("finish_reason=content_filter")) == "content_filter"
    assert extract_safety_violation_error_code(RuntimeError("Request rejected by content_filter")) == "content_filter"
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
    assert discards[0]["message"]["details"]["finish_reason"] == "content_filtering_policy"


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


@pytest.mark.asyncio
async def test_openai_stream_refusal_then_stop_preserves_content_filter():
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import ChatOpenAI

    client = ChatOpenAI(model="gpt-4o", base_url="https://example.com/v1", api_key="k")
    chunk_refusal = SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=None, refusal="Cannot comply", tool_calls=None, reasoning_content=None), finish_reason=None, logprobs=None)],
        usage=None,
    )
    chunk_stop = SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=None, refusal=None, tool_calls=None, reasoning_content=None), finish_reason="stop", logprobs=None)],
        usage=None,
    )

    class _FakeStream:
        def __init__(self):
            self._items = [chunk_refusal, chunk_stop]

        def __aiter__(self):
            self._it = iter(self._items)
            return self

        async def __anext__(self):
            try:
                return next(self._it)
            except StopIteration:
                raise StopAsyncIteration

        async def close(self):
            pass

    fake_create = AsyncMock(return_value=_FakeStream())
    client._aclient = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)),
        close=AsyncMock(),
    )
    try:
        chunks = [c async for c in client.astream([{"role": "user", "content": "hi"}])]
        assert [c.finish_reason for c in chunks] == ["content_filter", "content_filter"]
    finally:
        await client.aclose()

    # Also verify _astream_openai_with_tools retains content_filter even if a stream emits stop afterwards.
    offline = _make_bare_offline_client()

    async def _raw_astream(*_args, **_kwargs):
        from utils.llm_client import LLMStreamChunk

        yield LLMStreamChunk(content="", finish_reason="content_filter")
        yield LLMStreamChunk(content="", finish_reason="stop")

    offline.llm = SimpleNamespace(astream=_raw_astream)
    collected = [c async for c in offline._astream_openai_with_tools([{"role": "user", "content": "hi"}])]
    assert collected
    assert offline._last_finish_reason == "content_filter"


def test_chatgpt_mixed_server_error_and_content_filter_preserves_safety_code():
    from utils.llm_client.chatgpt_client import ChatGPTResponseError, ResponseState

    state = ResponseState()
    with pytest.raises(ChatGPTResponseError) as exc_info:
        state.feed({
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "error": {"code": "server_error"},
                "incomplete_details": {"reason": "content_filter"},
            },
        })
    assert extract_safety_violation_error_code(exc_info.value) == "content_filter"


@pytest.mark.asyncio
async def test_ephemeral_stale_generation_does_not_wipe_newer_finish_reason(monkeypatch):
    import main_logic.omni_offline_client._lifecycle as _lifecycle_mod

    class _TransientErr(Exception):
        pass

    offline = _make_bare_offline_client()
    offline._reasoning_stream_seq = 0
    offline._reasoning_active = False
    offline._resident_generation = 0
    offline._tool_scope_generation = 0
    offline._proactive_round_generation = 0
    offline._pending_budget_notices = []
    offline._notify_response_start = lambda: None
    offline._notify_response_done = lambda *_a, **_k: None
    offline._begin_reasoning_stream = lambda: 1
    offline._end_reasoning_stream = lambda *_a, **_k: None
    offline._run_displaced_followup = AsyncMock()
    offline._strip_answered_live_frames = lambda **_k: None
    offline._open_context_tool_turn = lambda *_a: []
    offline._close_context_tool_turn = lambda *_a: None
    offline._take_completion = lambda *_a: False
    offline._schedule_conversation_fact = lambda *_a, **_k: None
    offline._record_assistant_message = lambda *_a, **_k: None
    offline._record_proactive_message = lambda *_a, **_k: None
    offline._response_generations_active = set()
    offline._active_response_generation = None
    offline._completion_pending_generation = None
    offline._response_guard_paused_generations = set()

    def _begin_gen(*_a, **_k):
        offline._active_response_generation = 1
        offline._response_generations_active.add(1)
        return 1

    offline._begin_response_generation = _begin_gen
    offline._response_generation_is_active = lambda gen: gen in offline._response_generations_active

    async def _fail_first_attempt(*_a, **_k):
        raise _TransientErr("temporary hiccup")
        yield  # pragma: no cover

    async def _fake_sleep(_delay):
        offline._response_generations_active.discard(1)
        offline._active_response_generation = 2
        offline._last_finish_reason = "content_filter"
        offline._last_block_reason = "SAFETY"

    monkeypatch.setattr(_lifecycle_mod, "_llm_retry_error_types", lambda: (_TransientErr,))
    monkeypatch.setattr(_lifecycle_mod.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(offline, "_astream_visible_with_tools", _fail_first_attempt)
    offline.llm = SimpleNamespace()

    await offline.prompt_ephemeral("hi")
    assert offline._last_finish_reason == "content_filter"
    assert offline._last_block_reason == "SAFETY"


@pytest.mark.asyncio
async def test_gemini_live_native_output_vs_zero_output_turn_complete_reason():
    from main_logic.omni_realtime_client import OmniRealtimeClient

    rt_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    rt_client.model = "gemini-live"
    rt_client.lanlan_name = "Test"
    rt_client._connection_generation = 1
    rt_client._fatal_error_occurred = False
    rt_client._gemini_session = object()
    rt_client._is_responding = False
    rt_client._interrupted = False
    rt_client._skip_until_next_response = False
    rt_client._turn_epoch = 0
    rt_client._current_turn_epoch = 0
    rt_client._current_turn_host_id = None
    rt_client._voice_handoff_input_sequence = 0
    rt_client._voice_handoff_response_input_sequence = 0
    rt_client._user_recent_activity_time = 0.0
    rt_client._ai_recent_activity_time = 0.0
    rt_client._ai_recent_activity_window = 3.0
    rt_client._gemini_user_transcript_after_interrupt = False
    rt_client._gemini_user_transcript = ""
    rt_client._gemini_current_transcript = ""
    rt_client._gemini_turn_emitted_output = False
    rt_client._is_first_text_chunk = True
    rt_client._gemini_proactive_outcome_owner = None
    rt_client._gemini_external_outcome_token = None
    rt_client._gemini_cancelled_terminal_pending = False
    rt_client._gemini_cancelled_terminal_deadline = None
    rt_client._gemini_cancelled_terminal_awaiting_delivery = False
    rt_client._gemini_cancelled_terminal_id = None
    rt_client._consume_cancelled_terminal = lambda: False
    rt_client._still_owns_connection = lambda _g: True
    rt_client._read_host_turn_id = lambda: None
    rt_client._note_voice_handoff_input_boundary = lambda **_k: None
    rt_client._begin_gemini_conversation_observation = lambda *_a: None
    rt_client._close_realtime_conversation_observation = lambda *_a: None
    rt_client._settle_gemini_external_turn = lambda *_a: None
    async def _obs_text(cb, txt, is_first):
        await cb(txt, is_first)
    rt_client._observed_text_callback = _obs_text

    statuses: list[dict] = []
    texts: list[str] = []
    rt_client.on_new_message = AsyncMock()
    rt_client.on_response_done = AsyncMock()
    rt_client.on_input_transcript = None
    rt_client.on_input_transcript_with_route = None
    rt_client.on_audio_delta = AsyncMock()
    rt_client.on_text_delta = AsyncMock(side_effect=lambda t, _f: texts.append(t))
    rt_client.on_status_message = AsyncMock(side_effect=lambda m: statuses.append(json.loads(m)))

    # Turn 1: native output transcription before turn_complete(SAFETY) -> API_POLICY_VIOLATION_PARTIAL
    await rt_client._process_gemini_response(
        SimpleNamespace(
            server_content=SimpleNamespace(
                output_transcription=SimpleNamespace(text="Partial answer"),
                model_turn=None,
                turn_complete=False,
                interrupted=False,
            ),
            tool_call=None,
            usage_metadata=None,
        ),
        provider_session=rt_client._gemini_session,
        connection_generation=1,
    )
    await rt_client._process_gemini_response(
        SimpleNamespace(
            server_content=SimpleNamespace(
                output_transcription=None,
                model_turn=None,
                turn_complete=True,
                turn_complete_reason="TurnCompleteReason.SAFETY",
                interrupted=False,
            ),
            tool_call=None,
            usage_metadata=None,
        ),
        provider_session=rt_client._gemini_session,
        connection_generation=1,
    )
    # Turn 2: immediate safety block with zero output -> API_POLICY_VIOLATION
    await rt_client._process_gemini_response(
        SimpleNamespace(
            server_content=SimpleNamespace(
                output_transcription=None,
                model_turn=None,
                turn_complete=True,
                turn_complete_reason="TurnCompleteReason.PROHIBITED_CONTENT",
                interrupted=False,
            ),
            tool_call=None,
            usage_metadata=None,
        ),
        provider_session=rt_client._gemini_session,
        connection_generation=1,
    )

    assert texts == ["Partial answer"]
    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses] == [
        ("API_POLICY_VIOLATION_PARTIAL", "SAFETY"),
        ("API_POLICY_VIOLATION", "PROHIBITED_CONTENT"),
    ]


@pytest.mark.asyncio
async def test_realtime_interrupted_suppressed_and_transcript_done_partial():
    from tests.unit.runtime.test_realtime_connection_recovery import (
        _ControlledWs,
        _make_client,
        _settle_background_tasks,
        _start_receiver,
    )

    statuses: list[dict] = []
    transcripts: list[str] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    async def fake_transcript(text, is_first):
        transcripts.append(text)

    client = _make_client(on_connection_error=AsyncMock())
    client.on_status_message = fake_status
    client.on_output_transcript = fake_transcript
    client.model = "gpt-realtime"
    ws = _ControlledWs()
    ws.send = AsyncMock()
    receiver = await _start_receiver(client, ws)

    # 1) Interrupted response receives incomplete/content_filter -> suppressed (no policy status)
    ws._events.put_nowait(json.dumps({"type": "response.created", "response": {"id": "resp-int"}}))
    ws._events.put_nowait(json.dumps({"type": "input_audio_buffer.speech_started"}))
    ws._events.put_nowait(json.dumps({
        "type": "response.done",
        "response": {
            "id": "resp-int",
            "status": "incomplete",
            "status_details": {"type": "incomplete", "reason": "content_filter"},
        },
    }))

    # 2) response.audio_transcript.done fallback without deltas before content_filter -> PARTIAL
    ws._events.put_nowait(json.dumps({"type": "response.created", "response": {"id": "resp-done-fb"}}))
    ws._events.put_nowait(json.dumps({
        "type": "response.audio_transcript.done",
        "response_id": "resp-done-fb",
        "transcript": "Only final transcript",
    }))
    ws._events.put_nowait(json.dumps({
        "type": "response.done",
        "response": {
            "id": "resp-done-fb",
            "status": "incomplete",
            "status_details": {"type": "incomplete", "reason": "content_filter"},
        },
    }))
    ws.finish_from_peer()
    await asyncio.wait_for(receiver, timeout=2)
    await _settle_background_tasks(client)

    assert transcripts == ["Only final transcript"]
    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses] == [
        ("API_POLICY_VIOLATION_PARTIAL", "content_filter"),
    ]


@pytest.mark.asyncio
async def test_openai_nonempty_chunk_and_invoke_preserve_explicit_filter_metadata():
    from utils.llm_client import ChatOpenAI

    client = ChatOpenAI(model="gpt-4o", base_url="https://example.com/v1", api_key="k")
    resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="Partial text", tool_calls=None, refusal=None),
                finish_reason="stop",
                content_filter_results={"hate": {"filtered": True}},
            )
        ],
        usage=None,
    )
    client._aclient = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=resp))),
        close=AsyncMock(),
    )
    client._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=MagicMock(return_value=resp))),
        close=MagicMock(),
    )
    try:
        ares = await client.ainvoke([{"role": "user", "content": "hi"}])
        assert ares.content == "Partial text"
        assert ares.response_metadata["finish_reason"] == "content_filter"

        sres = client.invoke([{"role": "user", "content": "hi"}])
        assert sres.content == "Partial text"
        assert sres.response_metadata["finish_reason"] == "content_filter"

        chunk_filtered = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content="Partial ", refusal=None, tool_calls=None, reasoning_content=None),
                    finish_reason="stop",
                    content_filter_results={"hate": {"filtered": True}},
                    logprobs=None,
                )
            ],
            usage=None,
        )

        class _SingleStream:
            def __aiter__(self):
                self._it = iter([chunk_filtered])
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration:
                    raise StopAsyncIteration

            async def close(self):
                pass

        client._aclient = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=_SingleStream()))),
            close=AsyncMock(),
        )
        chunks = [c async for c in client.astream([{"role": "user", "content": "hi"}])]
        assert len(chunks) == 1
        assert chunks[0].content == "Partial "
        assert chunks[0].finish_reason == "content_filter"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_stream_text_partial_without_discard_callback_reports_partial_status(monkeypatch):
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import LLMStreamChunk

    async def _partial_then_safety(self, messages, **overrides):
        yield LLMStreamChunk(content="Visible before block")
        raise _DummySafetyError("Output blocked by content filtering policy")

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _partial_then_safety)
    statuses: list[dict] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    client = _make_bare_offline_client()
    client.on_status_message = fake_status
    client.on_response_discarded = None
    await client.stream_text("hello")
    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses] == [
        ("API_POLICY_VIOLATION_PARTIAL", "content_filtering_policy"),
    ]


@pytest.mark.asyncio
async def test_stream_text_partial_discard_callback_failure_falls_back_to_partial_status(monkeypatch):
    from main_logic.omni_offline_client import OmniOfflineClient
    from main_logic.omni_offline_client import _streaming as streaming_mod
    from utils.llm_client import LLMStreamChunk

    class _RetryableSafetyError(Exception):
        pass

    async def _failing_discard(*_a, **_k):
        raise RuntimeError("discard ui failed")

    # 1) Generic safety exception branch when discard callback raises
    async def _partial_then_generic_safety(self, messages, **overrides):
        yield LLMStreamChunk(content="Visible before generic block")
        raise _DummySafetyError("Output blocked by content filtering policy")

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _partial_then_generic_safety)
    statuses_generic: list[dict] = []

    async def fake_status_generic(msg):
        statuses_generic.append(json.loads(msg))

    c1 = _make_bare_offline_client()
    c1.on_status_message = fake_status_generic
    c1.on_response_discarded = _failing_discard
    await c1.stream_text("hello")
    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses_generic] == [
        ("API_POLICY_VIOLATION_PARTIAL", "content_filtering_policy"),
    ]

    # 2) Retryable safety exception branch when discard callback raises
    monkeypatch.setattr(streaming_mod, "_llm_retry_error_types", lambda: (_RetryableSafetyError,))

    async def _partial_then_retryable_safety(self, messages, **overrides):
        yield LLMStreamChunk(content="Visible before retryable block")
        raise _RetryableSafetyError("Upstream safety policy blocked content_filter")

    monkeypatch.setattr(OmniOfflineClient, "_astream_visible_with_tools", _partial_then_retryable_safety)
    statuses_retry: list[dict] = []

    async def fake_status_retry(msg):
        statuses_retry.append(json.loads(msg))

    c2 = _make_bare_offline_client()
    c2.on_status_message = fake_status_retry
    c2.on_response_discarded = _failing_discard
    await c2.stream_text("hello")
    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses_retry] == [
        ("API_POLICY_VIOLATION_PARTIAL", "content_filter"),
    ]


@pytest.mark.asyncio
async def test_ephemeral_response_mode_reports_policy_violation_while_proactive_stays_silent(monkeypatch):
    offline = _make_bare_offline_client()
    offline._reasoning_stream_seq = 0
    offline._reasoning_active = False
    offline._resident_generation = 0
    offline._tool_scope_generation = 0
    offline._proactive_round_generation = 0
    offline._pending_budget_notices = []
    offline._notify_response_start = lambda: None
    offline._notify_response_done = lambda *_a, **_k: None
    offline._begin_reasoning_stream = lambda: 1
    offline._end_reasoning_stream = lambda *_a, **_k: None
    offline._run_displaced_followup = AsyncMock()
    offline._strip_answered_live_frames = lambda **_k: None
    offline._open_context_tool_turn = lambda *_a: []
    offline._close_context_tool_turn = lambda *_a: None
    offline._schedule_conversation_fact = lambda *_a, **_k: None
    offline._record_assistant_message = lambda *_a, **_k: None
    offline._response_generations_active = set()
    offline._active_response_generation = None
    offline._response_generation = 0
    offline._completion_pending_generation = None
    offline._interrupter_owned_generations = set()
    offline._response_guard_paused_generations = set()

    async def _empty_safety_stream(*_a, **_k):
        offline._last_finish_reason = "content_filter"
        offline._last_block_reason = "SAFETY"
        if False:
            yield  # pragma: no cover

    monkeypatch.setattr(offline, "_astream_visible_with_tools", _empty_safety_stream)
    offline.llm = SimpleNamespace()
    statuses: list[dict] = []

    async def fake_status(msg):
        statuses.append(json.loads(msg))

    offline.on_status_message = fake_status

    await offline.prompt_ephemeral("hi", completion_mode="proactive")
    assert statuses == []

    await offline.prompt_ephemeral("hi", completion_mode="response")
    assert [(s["code"], s["details"].get("finish_reason"), s["details"].get("block_reason")) for s in statuses] == [
        ("API_POLICY_VIOLATION", "content_filter", "SAFETY"),
    ]

    statuses.clear()
    committed_texts: list[str] = []

    async def _normal_stream(*_a, **_k):
        offline._last_finish_reason = "stop"
        offline._last_block_reason = None
        yield "normal response"

    monkeypatch.setattr(offline, "_astream_visible_with_tools", _normal_stream)
    await offline.prompt_ephemeral(
        "hi",
        completion_mode="response",
        on_committed_text=committed_texts.append,
    )
    assert statuses == []
    assert committed_texts == ["normal response"]

    committed_texts.clear()

    async def _partial_safety_stream(*_a, **_k):
        offline._last_finish_reason = "content_filter"
        offline._last_block_reason = "SAFETY"
        yield "partial response"

    monkeypatch.setattr(offline, "_astream_visible_with_tools", _partial_safety_stream)
    await offline.prompt_ephemeral(
        "hi",
        completion_mode="response",
        on_committed_text=committed_texts.append,
    )
    assert [(s["code"], s["details"].get("finish_reason")) for s in statuses] == [
        ("API_POLICY_VIOLATION_PARTIAL", "content_filter"),
    ]
    assert committed_texts == ["partial response"]


@pytest.mark.asyncio
async def test_realtime_connection_attached_clears_gemini_output_flag():
    from tests.unit.runtime.test_realtime_connection_recovery import _make_client

    client = _make_client()
    client._gemini_turn_emitted_output = True
    client._gemini_current_transcript = "stale partial"
    client._on_connection_attached()
    assert client._gemini_turn_emitted_output is False
    assert client._gemini_current_transcript == ""


@pytest.mark.asyncio
async def test_ephemeral_displaced_safety_exception_stays_silent_and_completion_runs_before_status(monkeypatch):
    def _build_offline():
        offline = _make_bare_offline_client()
        offline._reasoning_stream_seq = 0
        offline._reasoning_active = False
        offline._resident_generation = 0
        offline._tool_scope_generation = 0
        offline._proactive_round_generation = 0
        offline._pending_budget_notices = []
        offline._notify_response_start = lambda: None
        offline._notify_response_done = lambda *_a, **_k: None
        offline._begin_reasoning_stream = lambda: 1
        offline._end_reasoning_stream = lambda *_a, **_k: None
        offline._run_displaced_followup = AsyncMock()
        offline._strip_answered_live_frames = lambda **_k: None
        offline._open_context_tool_turn = lambda *_a: []
        offline._close_context_tool_turn = lambda *_a: None
        offline._schedule_conversation_fact = lambda *_a, **_k: None
        offline._record_assistant_message = lambda *_a, **_k: None
        offline._response_generations_active = set()
        offline._active_response_generation = None
        offline._response_generation = 0
        offline._completion_pending_generation = None
        offline._interrupter_owned_generations = set()
        offline._response_guard_paused_generations = set()
        offline.llm = SimpleNamespace()
        return offline

    # 1) Displaced turn raising safety exception must NOT emit policy notice.
    offline1 = _build_offline()
    statuses1: list[dict] = []

    async def fake_status1(msg):
        statuses1.append(json.loads(msg))

    offline1.on_status_message = fake_status1

    async def _displaced_safety_stream(*_a, **_k):
        offline1._begin_response_generation("response", None)
        if False:
            yield  # pragma: no cover
        raise _DummySafetyError("upstream content_filter blocked")

    monkeypatch.setattr(offline1, "_astream_visible_with_tools", _displaced_safety_stream)
    await offline1.prompt_ephemeral("hi", completion_mode="response")
    assert statuses1 == []

    # 2) Synchronous commits and _mark_completion_pending happen BEFORE awaiting on_status_message,
    #    and an ordinary error inside on_status_message is isolated without breaking completion/cleanup.
    offline2 = _build_offline()
    events: list[str] = []

    async def _partial_fail_status(_msg):
        assert offline2._completion_pending_generation is not None
        assert len(offline2._conversation_history) == 2
        events.append("status_called")
        raise RuntimeError("transient ui error")

    async def _partial_done():
        events.append("response_done")

    async def _partial_safety_stream(*_a, **_k):
        offline2._last_finish_reason = "content_filter"
        offline2._last_block_reason = "SAFETY"
        yield "partial text"

    offline2.on_status_message = _partial_fail_status
    offline2.on_response_done = _partial_done
    monkeypatch.setattr(offline2, "_astream_visible_with_tools", _partial_safety_stream)
    committed = await offline2.prompt_ephemeral(
        "hi",
        completion_mode="response",
        on_committed=lambda: events.append("on_committed"),
        on_committed_text=lambda txt: events.append(f"on_committed_text:{txt}"),
    )
    assert committed is True
    assert events == [
        "on_committed_text:partial text",
        "on_committed",
        "status_called",
        "response_done",
    ]
    assert offline2._is_responding is False
    assert offline2._completion_pending_generation is None

    # 3) CancelledError from on_status_message still propagates while releasing completion window.
    offline3 = _build_offline()

    async def _cancel_status(_msg):
        raise asyncio.CancelledError

    async def _zero_safety_stream(*_a, **_k):
        offline3._last_finish_reason = "content_filter"
        if False:
            yield  # pragma: no cover

    offline3.on_status_message = _cancel_status
    monkeypatch.setattr(offline3, "_astream_visible_with_tools", _zero_safety_stream)
    with pytest.raises(asyncio.CancelledError):
        await offline3.prompt_ephemeral("hi", completion_mode="response")
    assert offline3._is_responding is False
    assert offline3._completion_pending_generation is None
