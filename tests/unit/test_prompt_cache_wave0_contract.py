"""Unit tests for Wave 0 cross-cutting explicit prompt-cache contracts."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from main_logic.tool_calling import ToolDefinition, ToolRegistry
from utils.llm_client import (
    AIMessage,
    CACHE_EPHEMERAL_KEY,
    CACHE_STATIC_PREFIX_LEN_KEY,
    CACHE_STATIC_SYSTEM_KEY,
    HumanMessage,
    SystemMessage,
    _inject_cache_control,
    _split_system_prefix_blocks_with_static,
    _strip_openai_cache_control,
    create_chat_llm as _create_chat_llm,
    reset_active_character,
    reset_dialog_slop_lang,
    set_active_character,
    set_dialog_slop_lang,
    warm_pool,
)
from utils.llm_client.cache_control import _apply_anthropic_cache_control

pytestmark = pytest.mark.unit

DASHSCOPE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ANTHROPIC_URL = "https://api.anthropic.com"
OPENAI_URL = "https://api.openai.com/v1"
KIMI_CODING_URL = "https://api.kimi.com/coding"
# Provider behaviour follows the provider a slot chose (its request dialect), not the
# address: these endpoints stand for the built-in providers whose own URLs they are.
_PROVIDER_OF = {DASHSCOPE_URL: "qwen", ANTHROPIC_URL: "claude", OPENAI_URL: "openai", KIMI_CODING_URL: "kimi_code"}


def create_chat_llm(model, base_url, api_key, **kwargs):
    kwargs.setdefault("api_protocol", _PROVIDER_OF.get(base_url))
    return _create_chat_llm(model, base_url, api_key, **kwargs)
EPH = {"type": "ephemeral"}


class _FakeAPIError(Exception):
    def __init__(self, message: str, *, status_code: int = 400, body: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


# ---------------------------------------------------------------------------
# 1. Multi-tier static system boundaries (CACHE_STATIC_SYSTEM_KEY)
# ---------------------------------------------------------------------------


def test_openai_multi_tier_static_system_and_combined_prefix_split() -> None:
    """OpenAI-compat path marks up to 2 contiguous static system tiers and leaves dynamic unmarked."""
    llm = create_chat_llm(
        "qwen3.8-flash",
        DASHSCOPE_URL,
        "test-key",
        explicit_cache=True,
        cache_conversation=True,
    )
    try:
        # 2-tier pre-split: [static, dynamic]
        two_tier = [
            SystemMessage(content="global static rules", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(content="turn-dynamic memory"),
            HumanMessage(content="hello"),
        ]
        p2 = llm._params(two_tier)
        assert p2["messages"][0]["content"] == [
            {"type": "text", "text": "global static rules", "cache_control": EPH}
        ]
        assert p2["messages"][1]["content"] == "turn-dynamic memory"
        assert p2["messages"][2]["content"] == [
            {"type": "text", "text": "hello", "cache_control": EPH}
        ]

        # 3-tier multi-tenant: [tier0_global, tier1_char, tier2_dynamic]
        three_tier = [
            SystemMessage(content="tier0 global rules", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(content="tier1 char persona", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(content="tier2 dynamic time"),
            HumanMessage(content="hi"),
        ]
        p3 = llm._params(three_tier)
        assert p3["messages"][0]["content"] == [
            {"type": "text", "text": "tier0 global rules", "cache_control": EPH}
        ]
        assert p3["messages"][1]["content"] == [
            {"type": "text", "text": "tier1 char persona", "cache_control": EPH}
        ]
        assert p3["messages"][2]["content"] == "tier2 dynamic time"
        assert p3["messages"][3]["content"] == [
            {"type": "text", "text": "hi", "cache_control": EPH}
        ]

        # Combined: tier0 via CACHE_STATIC_SYSTEM_KEY + tier1/dynamic via CACHE_STATIC_PREFIX_LEN_KEY
        combined = [
            SystemMessage(content="tier0 global", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(
                content="tier1 char||dynamic suffix",
                metadata={CACHE_STATIC_PREFIX_LEN_KEY: len("tier1 char")},
            ),
            HumanMessage(content="u1"),
        ]
        pc = llm._params(combined)
        assert pc["messages"][0]["content"] == [
            {"type": "text", "text": "tier0 global", "cache_control": EPH}
        ]
        assert pc["messages"][1]["content"] == [
            {"type": "text", "text": "tier1 char", "cache_control": EPH}
        ]
        assert pc["messages"][2]["content"] == "||dynamic suffix"
        assert pc["messages"][3]["content"] == [
            {"type": "text", "text": "u1", "cache_control": EPH}
        ]

        # Non-contiguous static system with dynamic gap stops before gap.
        gapped = [
            SystemMessage(content="tier0", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(content="dynamic gap"),
            SystemMessage(content="late static", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            HumanMessage(content="u1"),
        ]
        pg = llm._params(gapped)
        assert pg["messages"][0]["content"] == [{"type": "text", "text": "tier0", "cache_control": EPH}]
        assert pg["messages"][1]["content"] == "dynamic gap"
        assert pg["messages"][2]["content"] == "late static"
    finally:
        llm.close()


def test_openai_system_ephemeral_and_preexisting_marker_invariants() -> None:
    """[static, dynamic(ephemeral)] anchors BP1 on static; split ephemeral skips both halves."""
    # [static, dynamic(ephemeral)] -> BP1 lands on index 0, never index 1.
    msgs = [
        {"role": "system", "content": "static"},
        {"role": "system", "content": "dynamic ephemeral"},
        {"role": "user", "content": "u1"},
    ]
    out = _inject_cache_control(msgs, cache_conversation=True, ephemeral_indices={1})
    assert out[0]["content"] == [{"type": "text", "text": "static", "cache_control": EPH}]
    assert out[1]["content"] == "dynamic ephemeral"
    assert out[2]["content"] == [{"type": "text", "text": "u1", "cache_control": EPH}]

    # Pre-marked static system + unmarked dynamic system stays idempotent without marking dynamic.
    out_again = _inject_cache_control(out, cache_conversation=True)
    assert out_again is out

    # Split message also marked ephemeral marks BOTH halves ephemeral so neither is cached.
    split_msgs, split_idx, _static_idx, ephem_idx = _split_system_prefix_blocks_with_static(
        [{"role": "system", "content": "aaa||bbb"}, {"role": "user", "content": "u1"}],
        {0: 3},
        ephemeral_indices={0},
    )
    assert split_idx == {0}
    assert ephem_idx == {0, 1}
    no_sys_bp = _inject_cache_control(
        split_msgs,
        cache_conversation=True,
        split_system_indices=split_idx,
        ephemeral_indices=ephem_idx,
    )
    assert no_sys_bp[0]["content"] == "aaa"
    assert no_sys_bp[1]["content"] == "||bbb"
    assert no_sys_bp[2]["content"] == [{"type": "text", "text": "u1", "cache_control": EPH}]


def test_anthropic_dual_stack_parity_for_static_prefix_and_ephemeral() -> None:
    """ChatAnthropic honors CACHE_STATIC_SYSTEM_KEY, CACHE_STATIC_PREFIX_LEN_KEY, and CACHE_EPHEMERAL_KEY."""
    llm = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "test-key",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=True,
    )
    try:
        # 1) 3-tier multi-tenant system + tools + conversation fits exactly in 4 breakpoints.
        three_tier = [
            SystemMessage(content="tier0 global", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(
                content="tier1 {LANLAN_NAME}",
                metadata={CACHE_STATIC_SYSTEM_KEY: True},
            ),
            SystemMessage(content="tier2 dynamic"),
            HumanMessage(content="u1"),
            AIMessage(content="a1"),
            HumanMessage(content="u2"),
        ]
        tok = set_active_character("Master", "Xiao8")
        try:
            payload = llm._build_payload_for_call(
                three_tier,
                {
                    "tools": [
                        {
                            "type": "function",
                            "function": {
                                "name": "ping",
                                "description": "ping",
                                "parameters": {"type": "object", "properties": {}},
                            },
                        }
                    ]
                },
            )
        finally:
            reset_active_character(tok)
        assert payload["system"] == [
            {"type": "text", "text": "tier0 global", "cache_control": EPH},
            {"type": "text", "text": "tier1 Xiao8", "cache_control": EPH},
            {"type": "text", "text": "tier2 dynamic"},
        ]
        assert payload["tools"][-1]["cache_control"] == EPH
        assert payload["messages"][-1]["content"][-1]["cache_control"] == EPH

        # 2) CACHE_STATIC_PREFIX_LEN_KEY splits BEFORE placeholder expansion.
        split_msg = [
            SystemMessage(
                content="static {LANLAN_NAME}||dynamic",
                metadata={CACHE_STATIC_PREFIX_LEN_KEY: len("static {LANLAN_NAME}")},
            ),
            HumanMessage(content="hi"),
        ]
        tok = set_active_character("Master", "LongCharacterName")
        try:
            p_split = llm._build_payload_for_call(split_msg, {})
        finally:
            reset_active_character(tok)
        assert p_split["system"] == [
            {"type": "text", "text": "static LongCharacterName", "cache_control": EPH},
            {"type": "text", "text": "||dynamic"},
        ]

        # 3) Ephemeral trailing user merged onto preceding resident user places BP2 on resident block.
        merged_ephem = [
            SystemMessage(content="static", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            HumanMessage(content="u1"),
            AIMessage(content="a1"),
            HumanMessage(content="resident block"),
            HumanMessage(content="ephemeral doc", metadata={CACHE_EPHEMERAL_KEY: True}),
        ]
        p_ephem = llm._build_payload_for_call(merged_ephem, {})
        last_user = p_ephem["messages"][-1]
        assert last_user["role"] == "user"
        assert last_user["content"] == [
            {"type": "text", "text": "resident block", "cache_control": EPH},
            {"type": "text", "text": "ephemeral doc"},
        ]

        # 4) Ephemeral before resident stops BP2 strictly before ephemeral (never crosses it).
        crossed_ephem = [
            SystemMessage(content="static", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            HumanMessage(content="u1"),
            AIMessage(content="a1"),
            HumanMessage(content="ephemeral doc", metadata={CACHE_EPHEMERAL_KEY: True}),
            HumanMessage(content="resident after"),
        ]
        p_crossed = llm._build_payload_for_call(crossed_ephem, {})
        assert p_crossed["messages"][1]["role"] == "assistant"
        assert p_crossed["messages"][1]["content"][-1]["cache_control"] == EPH
        assert all("cache_control" not in blk for blk in p_crossed["messages"][2]["content"])

        # 5) System override in overrides/extra_body resets stale system_bp_indices cleanly.
        p_override = llm._build_payload_for_call(
            three_tier,
            {"extra_body": {"system": "override system"}},
        )
        assert p_override["system"] == [
            {"type": "text", "text": "override system", "cache_control": EPH}
        ]
    finally:
        llm.close()


# ---------------------------------------------------------------------------
# 2. Factory parity: Anthropic opt-out & BP1-only vs legacy omitted defaults
# ---------------------------------------------------------------------------


def test_factory_anthropic_explicit_cache_modes_and_legacy_default() -> None:
    """Native Anthropic preserves omitted default (True/True) while honoring explicit opt-out and BP1-only."""
    legacy = create_chat_llm(
        "claude-sonnet-4-6", ANTHROPIC_URL, "k", provider_type="anthropic"
    )
    opt_out = create_chat_llm(
        "claude-sonnet-4-6", ANTHROPIC_URL, "k", provider_type="anthropic", explicit_cache=False
    )
    bp1_only = create_chat_llm(
        "claude-sonnet-4-6", ANTHROPIC_URL, "k", provider_type="anthropic", explicit_cache=True
    )
    both_on = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=True,
    )
    kimi = create_chat_llm(
        "kimi-for-coding", KIMI_CODING_URL, "k", provider_type="anthropic", explicit_cache=True
    )
    try:
        assert legacy.enable_cache_control is True and legacy.cache_conversation is True
        assert opt_out.enable_cache_control is False and opt_out.cache_conversation is False
        assert bp1_only.enable_cache_control is True and bp1_only.cache_conversation is False
        assert both_on.enable_cache_control is True and both_on.cache_conversation is True
        assert kimi.enable_cache_control is False

        msgs = [SystemMessage(content="sys"), HumanMessage(content="u1"), AIMessage(content="a1"), HumanMessage(content="u2")]
        p_opt_out = opt_out._build_payload_for_call(msgs, {})
        assert p_opt_out["system"] == "sys"
        assert all("cache_control" not in blk for m in p_opt_out["messages"] for blk in m["content"])

        p_bp1 = bp1_only._build_payload_for_call(msgs, {})
        assert p_bp1["system"] == [{"type": "text", "text": "sys", "cache_control": EPH}]
        assert all("cache_control" not in blk for m in p_bp1["messages"] for blk in m["content"])

        # Per-call override does not mutate client defaults.
        p_per_call_off = legacy._build_payload_for_call(msgs, {"explicit_cache": False})
        assert p_per_call_off["system"] == "sys"
        assert legacy.enable_cache_control is True and legacy.cache_conversation is True

        p_per_call_bp1 = opt_out._build_payload_for_call(msgs, {"explicit_cache": True})
        assert p_per_call_bp1["system"] == [{"type": "text", "text": "sys", "cache_control": EPH}]
        assert all("cache_control" not in blk for m in p_per_call_bp1["messages"] for blk in m["content"])
        assert "explicit_cache" not in p_per_call_bp1
        assert "cache_conversation" not in p_per_call_bp1
    finally:
        for c in (legacy, opt_out, bp1_only, both_on, kimi):
            c.close()


def test_apply_anthropic_cache_control_respects_cache_conversation_false() -> None:
    payload = {
        "model": "claude-sonnet-4-6",
        "system": "sys",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
    }
    marked = _apply_anthropic_cache_control(payload, cache_conversation=False)
    assert marked["system"] == [{"type": "text", "text": "sys", "cache_control": EPH}]
    assert marked["messages"] == payload["messages"]


# ---------------------------------------------------------------------------
# 3. ChatOpenAI 400 cache_control auto-fallback & per-call overrides
# ---------------------------------------------------------------------------


def test_strip_openai_cache_control_collapses_promoted_text_block() -> None:
    msgs = [
        {"role": "system", "content": [{"type": "text", "text": "sys", "cache_control": EPH}]},
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                {"type": "text", "text": "look", "cache_control": EPH},
            ],
        },
    ]
    cleaned = _strip_openai_cache_control(msgs)
    assert cleaned[0]["content"] == "sys"
    assert cleaned[1]["content"] == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        {"type": "text", "text": "look"},
    ]
    # Original untouched.
    assert isinstance(msgs[0]["content"], list)


@pytest.mark.asyncio
async def test_openai_400_cache_control_auto_fallback_across_ainvoke_invoke_and_astream() -> None:
    """ChatOpenAI retries once without cache_control on 400 rejection and latches downgrade."""
    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")],
        usage=None,
    )

    # 1) Async ainvoke + latch check
    llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    seen_calls: list[dict] = []

    async def _fake_acreate(**kwargs):
        seen_calls.append(kwargs)
        if len(seen_calls) == 1:
            raise _FakeAPIError("Input should be a valid string", status_code=400)
        return fake_resp

    try:
        llm._aclient.chat.completions.create = _fake_acreate
        resp = await llm.ainvoke([SystemMessage(content="sys"), HumanMessage(content="hi")])
        assert resp.content == "ok"
        assert len(seen_calls) == 2
        assert isinstance(seen_calls[0]["messages"][0]["content"], list)
        assert seen_calls[1]["messages"][0]["content"] == "sys"
        assert llm._cache_control_rejected is True

        # Subsequent call skips cache_control immediately.
        resp2 = await llm.ainvoke([SystemMessage(content="sys"), HumanMessage(content="hi2")])
        assert resp2.content == "ok"
        assert len(seen_calls) == 3
        assert seen_calls[2]["messages"][0]["content"] == "sys"
    finally:
        llm.close()

    # 2) Sync invoke + invoke_raw
    llm_sync = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    sync_calls: list[dict] = []

    def _fake_create(**kwargs):
        sync_calls.append(kwargs)
        if len(sync_calls) == 1:
            raise _FakeAPIError("Unsupported field: cache_control", status_code=400)
        return fake_resp

    try:
        llm_sync._client.chat.completions.create = _fake_create
        r_sync = llm_sync.invoke([SystemMessage(content="sys"), HumanMessage(content="hi")])
        assert r_sync.content == "ok"
        assert len(sync_calls) == 2
        assert sync_calls[1]["messages"][0]["content"] == "sys"
        assert llm_sync._cache_control_rejected is True
    finally:
        llm_sync.close()

    # 3) Async astream pre-first-chunk fallback
    llm_stream = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    stream_calls: list[dict] = []

    class _FakeStream:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._chunks:
                raise StopAsyncIteration
            return self._chunks.pop(0)

        async def aclose(self):
            return None

    async def _fake_stream_create(**kwargs):
        stream_calls.append(kwargs)
        if len(stream_calls) == 1:
            raise _FakeAPIError("unknown field cache_control", status_code=400)
        return _FakeStream(
            [
                SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"), finish_reason="stop")],
                    usage=None,
                )
            ]
        )

    try:
        llm_stream._aclient.chat.completions.create = _fake_stream_create
        chunks = [c async for c in llm_stream.astream([SystemMessage(content="sys"), HumanMessage(content="hi")])]
        assert [c.content for c in chunks] == ["hi"]
        assert len(stream_calls) == 2
        assert stream_calls[1]["messages"][0]["content"] == "sys"
        assert llm_stream._cache_control_rejected is True
    finally:
        llm_stream.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("client_kind", ["openai", "anthropic"])
@pytest.mark.parametrize("decision", ["allow", "veto", "cancelled"])
async def test_astream_cache_downgrade_resend_can_be_vetoed(client_kind, decision) -> None:
    """``before_cache_retry`` runs before the stripped resend; a veto (or a
    check that never finished) keeps the original error and spends nothing,
    so a later request on the same client still downgrades."""
    from utils.llm_client.cache_control import _has_anthropic_cache_control, _has_openai_cache_control

    calls: list[dict] = []
    asked: list[bool] = []

    async def before_cache_retry():
        asked.append(True)
        if decision == "cancelled":
            raise asyncio.CancelledError
        return decision == "allow"

    # A generic 400 that names no field: the Anthropic client's one probe.
    rejection = _FakeAPIError("invalid request body", status_code=400)
    if client_kind == "openai":
        llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
        marked = lambda call: _has_openai_cache_control(call.get("messages"))  # noqa: E731

        class _EmptyStream:
            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

            async def aclose(self):
                return None

        async def _create(**kwargs):
            calls.append(kwargs)
            if marked(kwargs):
                raise rejection
            return _EmptyStream()

        llm._aclient.chat.completions.create = _create
    else:
        llm = create_chat_llm(
            "gateway-model", "https://gateway.example.com", "k", provider_type="anthropic",
            explicit_cache=True,
        )
        marked = _has_anthropic_cache_control

        class _Stream:
            def __init__(self, fail):
                self._fail = fail

            async def __aenter__(self):
                if self._fail:
                    raise rejection
                return self

            async def __aexit__(self, *exc):
                return False

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        def _stream(**kwargs):
            calls.append(kwargs)
            return _Stream(fail=marked(kwargs))

        llm._aclient.messages.stream = _stream
    try:
        messages = [SystemMessage(content="sys"), HumanMessage(content="hi")]
        if decision == "allow":
            [c async for c in llm.astream(messages, before_cache_retry=before_cache_retry)]
            assert len(calls) == 2 and marked(calls[0]) and not marked(calls[1])
        else:
            expected = asyncio.CancelledError if decision == "cancelled" else _FakeAPIError
            with pytest.raises(expected):
                [c async for c in llm.astream(messages, before_cache_retry=before_cache_retry)]
            assert len(calls) == 1
            assert llm._cache_control_rejected is False
            # Nothing was spent: a later request on the same client still
            # meets the 400 once and recovers with the stripped payload.
            [c async for c in llm.astream(messages)]
            assert len(calls) == 3 and marked(calls[1]) and not marked(calls[2])
        assert asked == [True]
        assert all("before_cache_retry" not in call for call in calls)
    finally:
        llm.close()


def test_openai_per_call_explicit_cache_respects_provider_support() -> None:
    """Per-call explicit_cache=True works on DashScope warm clients but stays off on unsupported hosts."""
    dash_client = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k")
    openai_client = create_chat_llm("gpt-4.1-mini", OPENAI_URL, "k")
    try:
        msgs = [SystemMessage(content="sys"), HumanMessage(content="u1")]
        assert dash_client._params(msgs)["messages"][0]["content"] == "sys"
        p_on = dash_client._params(msgs, explicit_cache=True)
        assert p_on["messages"][0]["content"] == [{"type": "text", "text": "sys", "cache_control": EPH}]
        assert p_on["messages"][1]["content"] == "u1"
        assert "explicit_cache" not in p_on

        p_conv = dash_client._params(msgs, explicit_cache=True, cache_conversation=True)
        assert p_conv["messages"][1]["content"] == [{"type": "text", "text": "u1", "cache_control": EPH}]

        # Unsupported provider (OpenAI implicit-only) must never inject cache_control via per-call flag.
        p_openai = openai_client._params(msgs, explicit_cache=True, cache_conversation=True)
        assert p_openai["messages"][0]["content"] == "sys"
        assert p_openai["messages"][1]["content"] == "u1"
    finally:
        dash_client.close()
        openai_client.close()


# ---------------------------------------------------------------------------
# 4. ChatAnthropic slop_filter ordering & prompt leak check parity
# ---------------------------------------------------------------------------


def test_anthropic_slop_filter_preserves_prefix_before_consecutive_tool_turn(monkeypatch) -> None:
    """Merging a later assistant(tool_use) onto a prior assistant(text) must not revert slop rewrites."""
    from utils import slop_filter as sf

    rules = [{"find": "心脏疯狂跳动", "replace": ["胸口闷闷地一沉"]}]
    monkeypatch.setattr(sf, "get_rules_for_language", lambda lang: rules if lang == "zz" else [])

    llm = create_chat_llm("claude-sonnet-4-6", ANTHROPIC_URL, "k", provider_type="anthropic")
    try:
        base_msgs = [
            SystemMessage(content="sys"),
            HumanMessage(content="t1"),
            AIMessage(content="他的心脏疯狂跳动"),
            HumanMessage(content="t2"),
            AIMessage(content="她的心脏疯狂跳动"),
        ]
        with_followup_tool = list(base_msgs) + [
            {
                "role": "assistant",
                "content": "心脏疯狂跳动地查一下",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "name": "lookup", "content": "done"},
        ]

        tok = set_dialog_slop_lang("zz")
        try:
            p_before = llm._build_payload_for_call(base_msgs, {})
            p_after = llm._build_payload_for_call(with_followup_tool, {})
        finally:
            reset_dialog_slop_lang(tok)

        # Turn 2's rewritten text must remain identical after Turn 3 (tool_use) merges onto it.
        before_turn2_text = p_before["messages"][3]["content"][0]["text"]
        after_turn2_text = p_after["messages"][3]["content"][0]["text"]
        assert before_turn2_text == "她的胸口闷闷地一沉"
        assert after_turn2_text == before_turn2_text
        # Turn 3 (the actual tool turn) stays untouched.
        assert p_after["messages"][3]["content"][1]["text"] == "心脏疯狂跳动地查一下"
    finally:
        llm.close()


def test_anthropic_build_payload_for_call_runs_prompt_leak_check() -> None:
    """Unresolved {placeholder} in Anthropic system prompt raises AssertionError under pytest."""
    llm = create_chat_llm("claude-sonnet-4-6", ANTHROPIC_URL, "k", provider_type="anthropic")
    try:
        with pytest.raises(AssertionError, match="unformatted_var"):
            llm._build_payload_for_call(
                [SystemMessage(content="hello {unformatted_var}"), HumanMessage(content="hi")],
                {},
            )
    finally:
        llm.close()


# ---------------------------------------------------------------------------
# 5. warm_pool key normalization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_warm_pool_normalizes_default_falsy_cache_kwargs() -> None:
    """OpenAI falsy defaults collapse to one pool entry; Anthropic preserves omitted vs explicit False."""
    created: list[dict] = []

    async def _fake_create(model, base_url, api_key, **kwargs):
        created.append({"model": model, "base_url": base_url, "kwargs": kwargs})
        client = MagicMock()
        client.is_closed = False
        client.aclose = AsyncMock()
        return client

    with patch("utils.llm_client.create_chat_llm_async", side_effect=_fake_create):
        try:
            c1 = await warm_pool.get_warm_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k")
            c2 = await warm_pool.get_warm_chat_llm(
                "qwen3.8-flash",
                DASHSCOPE_URL,
                "k",
                explicit_cache=False,
                cache_conversation=False,
                rolling_tail=False,
            )
            assert c1 is c2
            assert len(created) == 1

            # Anthropic omitted (legacy enabled) vs explicit_cache=False must NOT collide.
            a1 = await warm_pool.get_warm_chat_llm(
                "claude-sonnet-4-6", ANTHROPIC_URL, "k", provider_type="anthropic"
            )
            a2 = await warm_pool.get_warm_chat_llm(
                "claude-sonnet-4-6",
                ANTHROPIC_URL,
                "k",
                provider_type="anthropic",
                explicit_cache=False,
            )
            assert a1 is not a2
            assert len(created) == 3
        finally:
            await warm_pool.close_warm_chat_llms()


# ---------------------------------------------------------------------------
# 6. Deterministic ToolRegistry ordering
# ---------------------------------------------------------------------------


def test_tool_registry_deterministic_sorted_order_across_reregistration() -> None:
    """ToolRegistry.all() and exported wire tool specs stay sorted while names() preserves registration order."""
    reg = ToolRegistry()
    for name in ("zeta_tool", "alpha_tool", "mid_tool"):
        reg.register(ToolDefinition(name=name, description=name, handler=lambda _: {}))

    expected_sorted = ["alpha_tool", "mid_tool", "zeta_tool"]
    assert reg.names() == ["zeta_tool", "alpha_tool", "mid_tool"]
    assert [t.name for t in reg.all()] == expected_sorted
    chat_before = reg.specs_for(dialect="openai_chat")
    rt_before = reg.specs_for(dialect="openai_realtime")
    gem_before = reg.specs_for(dialect="gemini")
    assert [s["function"]["name"] for s in chat_before] == expected_sorted
    assert [s["name"] for s in rt_before] == expected_sorted
    assert [s["name"] for s in gem_before] == expected_sorted

    # Unregistering and re-registering alpha_tool moves it to the end of names(),
    # while all() (used by core set_tools/lifecycle sync) and wire specs stay sorted.
    assert reg.unregister("alpha_tool") is True
    reg.register(ToolDefinition(name="alpha_tool", description="alpha_tool", handler=lambda _: {}))
    assert reg.names() == ["zeta_tool", "mid_tool", "alpha_tool"]
    assert [t.name for t in reg.all()] == expected_sorted
    assert reg.specs_for(dialect="openai_chat") == chat_before
    assert reg.specs_for(dialect="openai_realtime") == rt_before
    assert reg.specs_for(dialect="gemini") == gem_before


@pytest.mark.asyncio
@pytest.mark.parametrize("api_type", ["gpt", "qwen"])
async def test_set_tools_sync_and_wire_serialization_stay_sorted_across_reregistration(
    api_type: str,
) -> None:
    """Core set_tools sync and client wire serialization keep tools sorted across unregister/re-register."""
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.omni_offline_client import OmniOfflineClient
    from main_logic.omni_realtime_client import OmniRealtimeClient

    class _SyncManager(ToolCallingMixin):
        def __init__(self, session, pending_session) -> None:
            self.tool_registry = ToolRegistry()
            self._tool_sync_lock = asyncio.Lock()
            self.session = session
            self.pending_session = pending_session

    def _make_tool(name: str) -> ToolDefinition:
        return ToolDefinition(
            name=name,
            description=f"tool {name}",
            parameters={"type": "object", "properties": {}},
            handler=lambda _: {},
        )

    def _rt_tool_names(tools_payload: list[dict]) -> list[str]:
        if api_type == "qwen":
            return [entry["function"]["name"] for entry in tools_payload]
        return [entry["name"] for entry in tools_payload]

    rt = OmniRealtimeClient.__new__(OmniRealtimeClient)
    rt._api_type = api_type
    rt._is_gemini = False
    rt._gemini_session = None
    rt.ws = object()
    rt._fatal_error_occurred = False
    rt._tool_definitions = []
    rt.on_tool_call = None
    sent: list[dict] = []

    async def _fake_send_event(event: dict) -> None:
        sent.append(event)

    rt.send_event = _fake_send_event

    offline = OmniOfflineClient.__new__(OmniOfflineClient)
    offline._tool_definitions = []
    offline.on_tool_call = None
    offline._openai_tools_unsupported = False
    offline._genai_tools_unsupported = False

    manager = _SyncManager(session=rt, pending_session=offline)
    expected_sorted = ["alpha_tool", "mid_tool", "zeta_tool"]
    sample_msgs = [
        SystemMessage(content="static system", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
        HumanMessage(content="hello"),
    ]

    openai_llm = create_chat_llm(
        "qwen3.8-flash",
        DASHSCOPE_URL,
        "test-key",
        max_tokens=64,
        timeout=10,
        explicit_cache=True,
    )
    anthropic_llm = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "test-key",
        provider_type="anthropic",
        max_tokens=64,
        timeout=10,
        explicit_cache=True,
    )
    try:
        for name in ("zeta_tool", "alpha_tool", "mid_tool"):
            await manager.register_tool_and_sync(_make_tool(name))

        assert manager.tool_registry.names() == ["zeta_tool", "alpha_tool", "mid_tool"]
        assert sent[-1]["type"] == "session.update"
        rt_tools_before = sent[-1]["session"]["tools"]
        assert _rt_tool_names(rt_tools_before) == expected_sorted

        offline_tools_before = offline._openai_tools_payload()
        assert offline_tools_before is not None
        assert [t["function"]["name"] for t in offline_tools_before] == expected_sorted

        openai_wire_before = openai_llm._params(sample_msgs, tools=offline_tools_before)["tools"]
        assert [t["function"]["name"] for t in openai_wire_before] == expected_sorted

        anthropic_wire_before = anthropic_llm._build_payload_for_call(
            sample_msgs, {"tools": offline_tools_before}
        )["tools"]
        assert [t["name"] for t in anthropic_wire_before] == expected_sorted

        # Unregistering and re-registering alpha_tool shifts ToolRegistry.names() order,
        # while the synced session.update and OpenAI/Anthropic wire payloads stay identical.
        assert await manager.unregister_tool_and_sync("alpha_tool") is True
        assert _rt_tool_names(sent[-1]["session"]["tools"]) == ["mid_tool", "zeta_tool"]
        offline_mid = offline._openai_tools_payload()
        assert offline_mid is not None
        assert [t["function"]["name"] for t in offline_mid] == ["mid_tool", "zeta_tool"]

        await manager.register_tool_and_sync(_make_tool("alpha_tool"))
        assert manager.tool_registry.names() == ["zeta_tool", "mid_tool", "alpha_tool"]
        assert sent[-1]["type"] == "session.update"
        assert sent[-1]["session"]["tools"] == rt_tools_before

        offline_tools_after = offline._openai_tools_payload()
        assert offline_tools_after == offline_tools_before
        assert (
            openai_llm._params(sample_msgs, tools=offline_tools_after)["tools"]
            == openai_wire_before
        )
        assert (
            anthropic_llm._build_payload_for_call(
                sample_msgs, {"tools": offline_tools_after}
            )["tools"]
            == anthropic_wire_before
        )
    finally:
        openai_llm.close()
        anthropic_llm.close()


# ---------------------------------------------------------------------------
# 7. CodeRabbit round-1 regression coverage
# ---------------------------------------------------------------------------


def test_leading_unmarked_system_stops_static_prefix_scan() -> None:
    """An unmarked leading system message before an explicit static message must not be cached."""
    msgs = [
        {"role": "system", "content": "per-turn dynamic"},
        {"role": "system", "content": "static rules"},
        {"role": "user", "content": "u1"},
    ]
    out = _inject_cache_control(
        msgs,
        cache_conversation=False,
        static_system_indices={1},
    )
    assert out is msgs


def test_anthropic_instance_extra_body_system_override_resets_bp_indices() -> None:
    """Instance-level extra_body={'system': ...} clears stale static block indices."""
    llm = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        extra_body={"system": "instance override"},
        explicit_cache=True,
        cache_conversation=False,
    )
    try:
        msgs = [
            SystemMessage(content="tier0", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(content="tier1", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            HumanMessage(content="hi"),
        ]
        payload = llm._build_payload_for_call(msgs, {})
        assert payload["system"] == [
            {"type": "text", "text": "instance override", "cache_control": EPH}
        ]
    finally:
        llm.close()


@pytest.mark.asyncio
async def test_anthropic_cache_downgrade_preserves_thinking_replay_key_across_tool_turns() -> None:
    """Split system block representation stays identical across 400 downgrade so thinking replay hits."""
    from utils.llm_client.anthropic_client import _remember_tool_turn_from_response, _replay_context_key

    llm = create_chat_llm(
        "claude-sonnet-4-6",
        "https://custom-anthropic.example",
        "k",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=True,
    )
    seen_payloads: list[dict] = []
    tool_resp = SimpleNamespace(
        stop_reason="tool_use",
        content=[
            SimpleNamespace(type="thinking", thinking="plan", signature="sig_123"),
            SimpleNamespace(type="tool_use", id="toolu_downgrade_1", name="ping", input={"x": 1}),
        ],
        usage=None,
    )

    async def _fake_create(**payload):
        seen_payloads.append(payload)
        if len(seen_payloads) == 1:
            raise _FakeAPIError("cache_control unsupported", status_code=400)
        return tool_resp

    try:
        llm._aclient.messages.create = _fake_create
        turn1_msgs = [
            SystemMessage(
                content="static||dynamic",
                metadata={CACHE_STATIC_PREFIX_LEN_KEY: len("static")},
            ),
            HumanMessage(content="run tool"),
        ]
        # Turn 1 fails with cache_control, retries stripped with plain string system, and latches downgrade.
        p1 = llm._build_payload_for_call(turn1_msgs, {})
        resp1, sent1 = await llm._acreate_with_cache_fallback(p1)
        assert llm._cache_control_rejected is True
        assert sent1["system"] == "static\n||dynamic"
        _remember_tool_turn_from_response(resp1, _replay_context_key(sent1, sent1["messages"]))

        # Turn 2 submits tool_result under downgraded client: system representation stays identical
        # and thinking replay restores the signed thinking block.
        turn2_msgs = turn1_msgs + [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "toolu_downgrade_1",
                        "type": "function",
                        "function": {"name": "ping", "arguments": '{"x": 1}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "toolu_downgrade_1", "name": "ping", "content": "ok"},
        ]
        p2 = llm._build_payload_for_call(turn2_msgs, {})
        assert p2["system"] == sent1["system"]
        replayed_asst = p2["messages"][1]["content"]
        assert replayed_asst[0] == {"type": "thinking", "thinking": "plan", "signature": "sig_123"}
    finally:
        llm.close()


def test_anthropic_tool_replay_shifts_ephemeral_boundary_to_message_start() -> None:
    """When replay replaces a merged assistant turn, BP2 must not stamp inside replayed blocks."""
    from utils.llm_client.anthropic_client import _remember_tool_turn, _replay_context_key

    llm = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=True,
    )
    try:
        msgs = [
            SystemMessage(content="sys"),
            HumanMessage(content="u1"),
            AIMessage(content="normal text 1"),
            AIMessage(content="normal text 2"),
            {
                "role": "assistant",
                "content": "ephemeral tool intro",
                "metadata": {CACHE_EPHEMERAL_KEY: True},
                "tool_calls": [
                    {
                        "id": "toolu_ephem_replay_1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "toolu_ephem_replay_1", "name": "lookup", "content": "res"},
        ]
        # Register a replayed block sequence [thinking, ephemeral text T, tool_use] matching prior context.
        base_payload = llm._build_payload(msgs)
        ctx_key = _replay_context_key(base_payload, base_payload["messages"][:1])
        _remember_tool_turn(
            [
                {"type": "thinking", "thinking": "hmm", "signature": "sig_e"},
                {"type": "text", "text": "ephemeral text T"},
                {"type": "tool_use", "id": "toolu_ephem_replay_1", "name": "lookup", "input": {}},
            ],
            ctx_key,
        )

        payload = llm._build_payload_for_call(msgs, {})
        # Assistant message 1 was replaced by replay -> BP2 must move back to message 0 (u1),
        # never stamping replayed "ephemeral text T".
        assert payload["messages"][0]["content"][0]["cache_control"] == EPH
        assert all("cache_control" not in blk for blk in payload["messages"][1]["content"])
    finally:
        llm.close()


def test_openai_custom_gateway_explicit_enable_and_rolling_tail_and_strip_on_override() -> None:
    """Verify custom gateway capability, BP1-only rolling_tail isolation, and explicit_cache=False strip."""
    # 1) Custom gateway with low-level enable_cache_control=True retains BP1 on cache_conversation=False.
    custom = create_chat_llm(
        "custom-model",
        "https://my-custom-gateway.example/v1",
        "k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    # 2) Instance with rolling_tail=True: per-call explicit_cache=True alone stays BP1-only.
    rt_client = create_chat_llm(
        "qwen3.8-flash",
        DASHSCOPE_URL,
        "k",
        explicit_cache=True,
        cache_conversation=False,
        rolling_tail=True,
    )
    try:
        msgs = [SystemMessage(content="sys"), HumanMessage(content="u1")]
        p_custom = custom._params(msgs, cache_conversation=False)
        assert p_custom["messages"][0]["content"] == [
            {"type": "text", "text": "sys", "cache_control": EPH}
        ]
        assert p_custom["messages"][1]["content"] == "u1"

        # Default inherits rolling_tail=True (marks trailing user).
        p_rt_default = rt_client._params(msgs)
        assert p_rt_default["messages"][1]["content"] == [
            {"type": "text", "text": "u1", "cache_control": EPH}
        ]
        # Per-call explicit_cache=True alone is strictly BP1-only (does not inherit rolling_tail).
        p_rt_bp1 = rt_client._params(msgs, explicit_cache=True)
        assert p_rt_bp1["messages"][0]["content"] == [
            {"type": "text", "text": "sys", "cache_control": EPH}
        ]
        assert p_rt_bp1["messages"][1]["content"] == "u1"
        # Explicit rolling_tail=True on the same call re-enables rolling tail.
        p_rt_explicit = rt_client._params(msgs, explicit_cache=True, rolling_tail=True)
        assert p_rt_explicit["messages"][1]["content"] == [
            {"type": "text", "text": "u1", "cache_control": EPH}
        ]

        # 3) Explicit per-call explicit_cache=False strips pre-existing cache_control markers.
        premarked = [
            {"role": "system", "content": [{"type": "text", "text": "sys", "cache_control": EPH}]},
            {"role": "user", "content": "u1"},
        ]
        p_off = rt_client._params(premarked, explicit_cache=False)
        assert p_off["messages"][0]["content"] == "sys"
    finally:
        custom.close()
        rt_client.close()


@pytest.mark.asyncio
async def test_openai_probe_failure_and_cancellation_do_not_block_later_fallback() -> None:
    """A failed unrelated generic 400 or CancelledError releases probe state for later requests."""
    import asyncio

    fake_ok = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")],
        usage=None,
    )
    llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    calls: list[dict] = []

    async def _scenario(**kwargs):
        calls.append(kwargs)
        n = len(calls)
        if n in (1, 2):
            # Request A: unrelated bad param fails both before and after stripping cache_control.
            raise _FakeAPIError("bad parameter foo", status_code=400)
        if n == 3:
            # Request B: generic 400 starts probe, then retry gets cancelled.
            raise _FakeAPIError("transient bad shape", status_code=400)
        if n == 4:
            raise asyncio.CancelledError()
        if n == 5:
            # Request C: genuine cache_control array rejection still gets probed and recovers.
            raise _FakeAPIError("Input should be a valid string", status_code=400)
        return fake_ok

    try:
        llm._aclient.chat.completions.create = _scenario
        msgs = [SystemMessage(content="sys"), HumanMessage(content="hi")]

        with pytest.raises(_FakeAPIError, match="bad parameter foo"):
            await llm.ainvoke(msgs)
        assert llm._cache_control_rejected is False

        with pytest.raises(asyncio.CancelledError):
            await llm.ainvoke(msgs)
        assert llm._cache_control_rejected is False

        resp = await llm.ainvoke(msgs)
        assert resp.content == "ok"
        assert llm._cache_control_rejected is True
        assert calls[5]["messages"][0]["content"] == "sys"
    finally:
        llm.close()


@pytest.mark.asyncio
async def test_openai_concurrent_requests_both_recover_on_generic_400_fallback() -> None:
    """Two concurrent requests hitting generic 400 on the same client both retry stripped and succeed."""
    import asyncio

    fake_ok = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")],
        usage=None,
    )
    llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    both_failed = asyncio.Event()
    initial_failures = 0

    async def _concurrent_endpoint(**kwargs):
        nonlocal initial_failures
        first_sys = kwargs["messages"][0]["content"]
        if isinstance(first_sys, list):
            initial_failures += 1
            if initial_failures == 2:
                both_failed.set()
            await asyncio.wait_for(both_failed.wait(), timeout=2.0)
            raise _FakeAPIError("Input should be a valid string", status_code=400)
        return fake_ok

    try:
        llm._aclient.chat.completions.create = _concurrent_endpoint
        msgs = [SystemMessage(content="sys"), HumanMessage(content="hi")]
        r1, r2 = await asyncio.gather(llm.ainvoke(msgs), llm.ainvoke(msgs))
        assert r1.content == "ok" and r2.content == "ok"
        assert llm._cache_control_rejected is True
    finally:
        llm.close()


@pytest.mark.asyncio
async def test_openai_astream_empty_chunk_before_error_does_not_latch_downgrade() -> None:
    """An empty SDK chunk followed by an error on the stripped retry must not latch rejection."""
    llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    call_count = 0

    class _EmptyThenFailStream:
        def __init__(self):
            self._step = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            self._step += 1
            if self._step == 1:
                return SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=""), finish_reason=None)],
                    usage=None,
                )
            raise RuntimeError("mid-stream disconnect")

        async def aclose(self):
            return None

    async def _fake_stream_create(**kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise _FakeAPIError("Input should be a valid string", status_code=400)
        return _EmptyThenFailStream()

    try:
        llm._aclient.chat.completions.create = _fake_stream_create
        with pytest.raises(RuntimeError, match="mid-stream disconnect"):
            _ = [c async for c in llm.astream([SystemMessage(content="sys"), HumanMessage(content="hi")])]
        assert call_count == 2
        assert llm._cache_control_rejected is False
    finally:
        llm.close()


# ---------------------------------------------------------------------------
# 8. Codex & CodeRabbit round-2 regression coverage
# ---------------------------------------------------------------------------


def test_anthropic_extra_body_and_override_system_prompts_substitute_placeholders() -> None:
    """Instance extra_body.system and per-call overrides.system still substitute character placeholders."""
    llm = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        extra_body={"system": "You are {LANLAN_NAME}, talking to {MASTER_NAME}."},
    )
    try:
        tok = set_active_character("Alice", "Neko")
        try:
            p_default = llm._build_payload_for_call([HumanMessage(content="hi")], {})
            p_override = llm._build_payload_for_call(
                [HumanMessage(content="hi")],
                {"system": "Override for {LANLAN_NAME} & {MASTER_NAME}."},
            )
        finally:
            reset_active_character(tok)

        assert p_default["system"] == [
            {
                "type": "text",
                "text": "You are Neko, talking to Alice.",
                "cache_control": EPH,
            }
        ]
        assert p_override["system"] == [
            {
                "type": "text",
                "text": "Override for Neko & Alice.",
                "cache_control": EPH,
            }
        ]
    finally:
        llm.close()


def test_factory_anthropic_enable_cache_control_plus_explicit_cache_stays_bp1_only() -> None:
    """Passing both enable_cache_control=True and explicit_cache=True without cache_conversation stays BP1-only."""
    bp1 = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        enable_cache_control=True,
        explicit_cache=True,
    )
    legacy = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        enable_cache_control=True,
    )
    try:
        assert bp1.enable_cache_control is True and bp1.cache_conversation is False
        assert legacy.enable_cache_control is True and legacy.cache_conversation is True
    finally:
        bp1.close()
        legacy.close()


def test_openai_per_call_explicit_cache_without_system_does_not_mark_user() -> None:
    """Per-call BP1-only overrides without a leading system message leave user unmarked."""
    llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k")
    conv_llm = create_chat_llm(
        "qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True, cache_conversation=True
    )
    try:
        p1 = llm._params([HumanMessage(content="one-off")], explicit_cache=True)
        assert p1["messages"] == [{"role": "user", "content": "one-off"}]
        p2 = llm._params(
            [HumanMessage(content="one-off")], explicit_cache=True, cache_conversation=False
        )
        assert p2["messages"] == [{"role": "user", "content": "one-off"}]
        p3 = conv_llm._params([HumanMessage(content="one-off")], cache_conversation=False)
        assert p3["messages"] == [{"role": "user", "content": "one-off"}]
    finally:
        llm.close()
        conv_llm.close()


def test_anthropic_skips_whitespace_only_system_blocks() -> None:
    """Whitespace-only system blocks are dropped so Anthropic never 400s on empty text blocks."""
    llm = create_chat_llm(
        "claude-sonnet-4-6",
        ANTHROPIC_URL,
        "k",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=False,
    )
    try:
        msgs = [
            SystemMessage(content="tier0 static", metadata={CACHE_STATIC_SYSTEM_KEY: True}),
            SystemMessage(content="   \n\t  "),
            HumanMessage(content="hi"),
        ]
        payload = llm._build_payload_for_call(msgs, {})
        assert payload["system"] == [
            {"type": "text", "text": "tier0 static", "cache_control": EPH}
        ]
    finally:
        llm.close()


@pytest.mark.asyncio
async def test_openai_content_moderation_400_does_not_trigger_cache_probe_retry() -> None:
    """Content-inspection 400s (e.g. DashScope data_inspection_failed) fail immediately without retry."""
    llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
    call_count = 0

    async def _mod_fail(**kwargs):
        nonlocal call_count
        call_count += 1
        raise _FakeAPIError("data_inspection_failed: inappropriate content", status_code=400)

    try:
        llm._aclient.chat.completions.create = _mod_fail
        with pytest.raises(_FakeAPIError, match="data_inspection_failed"):
            await llm.ainvoke([SystemMessage(content="sys"), HumanMessage(content="hi")])
        assert call_count == 1
        assert llm._cache_control_rejected is False
    finally:
        llm.close()


@pytest.mark.asyncio
async def test_anthropic_astream_before_cache_retry_defers_generic_probe_claim() -> None:
    """before_cache_retry veto or concurrent claim prevents premature or duplicate generic-400 probes."""
    class _FakeStreamCtx:
        def __init__(self, *, error: Exception | None = None, text: str = "ok"):
            self._error = error
            self._text = text

        async def __aenter__(self):
            if self._error is not None:
                raise self._error
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def __aiter__(self):
            self._emitted = False
            return self

        async def __anext__(self):
            if self._emitted:
                raise StopAsyncIteration
            self._emitted = True
            return SimpleNamespace(
                type="content_block_delta",
                index=0,
                delta=SimpleNamespace(type="text_delta", text=self._text),
            )

    # 1) A vetoed or cancelled before_cache_retry must not consume the single generic-400 probe.
    llm = create_chat_llm(
        "claude-sonnet-4-6",
        "https://custom-anthropic.example",
        "k",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=False,
    )
    attempts: list[dict] = []

    def _stream_veto_then_ok(**payload):
        attempts.append(payload)
        if any(isinstance(blk, dict) and "cache_control" in blk for blk in (payload.get("system") or [])):
            return _FakeStreamCtx(error=_FakeAPIError("invalid request body", status_code=400))
        return _FakeStreamCtx(text="recovered")

    try:
        llm._aclient.messages.stream = _stream_veto_then_ok
        msgs = [SystemMessage(content="sys"), HumanMessage(content="hi")]

        async def _veto():
            return False

        with pytest.raises(_FakeAPIError, match="invalid request body"):
            _ = [c async for c in llm.astream(msgs, before_cache_retry=_veto)]
        assert llm._cache_control_probed is False
        assert len(attempts) == 1

        async def _cancel():
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            _ = [c async for c in llm.astream(msgs, before_cache_retry=_cancel)]
        assert llm._cache_control_probed is False
        assert len(attempts) == 2

        # Next request still gets the single probe and recovers.
        chunks = [c async for c in llm.astream(msgs)]
        assert "".join(c.content for c in chunks) == "recovered"
        assert llm._cache_control_probed is True
        assert llm._cache_control_rejected is True
    finally:
        llm.close()

    # 2) Overlapping concurrent requests: if Request 2 claims the single probe while
    # Request 1 is awaiting before_cache_retry (and Request 2's probe fails), Request 1
    # must observe _cache_control_probed == True on resume and not run a second probe.
    llm_race = create_chat_llm(
        "claude-sonnet-4-6",
        "https://custom-anthropic.example",
        "k",
        provider_type="anthropic",
        explicit_cache=True,
        cache_conversation=False,
    )
    race_attempts: list[dict] = []

    def _always_400(**payload):
        race_attempts.append(payload)
        return _FakeStreamCtx(error=_FakeAPIError("unrelated bad body", status_code=400))

    in_hook = asyncio.Event()
    release_hook = asyncio.Event()

    async def _slow_allow():
        in_hook.set()
        await release_hook.wait()
        return True

    try:
        llm_race._aclient.messages.stream = _always_400
        msgs = [SystemMessage(content="sys"), HumanMessage(content="hi")]

        async def _req1():
            return [c async for c in llm_race.astream(msgs, before_cache_retry=_slow_allow)]

        task1 = asyncio.create_task(_req1())
        await asyncio.wait_for(in_hook.wait(), timeout=2.0)
        assert llm_race._cache_control_probed is False

        # Request 2 runs while Request 1 is suspended in before_cache_retry and consumes the probe.
        with pytest.raises(_FakeAPIError, match="unrelated bad body"):
            _ = [c async for c in llm_race.astream(msgs)]
        assert llm_race._cache_control_probed is True
        assert llm_race._cache_control_rejected is False
        assert len(race_attempts) == 3  # req1 attempt 1 + req2 attempt 1 + req2 single probe

        release_hook.set()
        with pytest.raises(_FakeAPIError, match="unrelated bad body"):
            await task1
        # Request 1 did not issue a second generic probe after waking up.
        assert len(race_attempts) == 3
    finally:
        llm_race.close()


