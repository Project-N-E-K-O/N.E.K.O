"""Unit tests for Wave 0 cross-cutting explicit prompt-cache contracts."""

from __future__ import annotations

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
    create_chat_llm,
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
    """Tool specs stay byte-identical regardless of registration or unregister/reregister order."""
    reg = ToolRegistry()
    for name in ("zeta_tool", "alpha_tool", "mid_tool"):
        reg.register(ToolDefinition(name=name, description=name, handler=lambda _: {}))

    expected_names = ["alpha_tool", "mid_tool", "zeta_tool"]
    assert reg.names() == expected_names
    assert [t.name for t in reg.all()] == expected_names
    chat_before = reg.specs_for(dialect="openai_chat")
    rt_before = reg.specs_for(dialect="openai_realtime")
    gem_before = reg.specs_for(dialect="gemini")
    assert [s["function"]["name"] for s in chat_before] == expected_names
    assert [s["name"] for s in rt_before] == expected_names
    assert [s["name"] for s in gem_before] == expected_names

    # Unregistering and re-registering alpha_tool must not move it to the tail.
    assert reg.unregister("alpha_tool") is True
    reg.register(ToolDefinition(name="alpha_tool", description="alpha_tool", handler=lambda _: {}))
    assert reg.names() == expected_names
    assert reg.specs_for(dialect="openai_chat") == chat_before
    assert reg.specs_for(dialect="openai_realtime") == rt_before
    assert reg.specs_for(dialect="gemini") == gem_before
