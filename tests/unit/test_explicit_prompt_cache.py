"""Unit tests for Qwen/DashScope explicit prompt caching and observability (#1066)."""

from __future__ import annotations

import asyncio
import atexit
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 1. DashScope registry coverage and non-DashScope isolation
# ---------------------------------------------------------------------------


# Provider behaviour follows the provider a slot chose (its request dialect), not
# the address. These are the built-in providers whose own URLs the tests use; a
# client built without an ``api_protocol`` here stands for that provider's slot.
_PROVIDER_OF = {
    "https://dashscope.aliyuncs.com/compatible-mode/v1": "qwen",
    "https://dashscope-intl.aliyuncs.com/compatible-mode/v1": "qwen_intl",
    "https://dashscope-us.aliyuncs.com/compatible-mode/v1": "qwen_intl",
    "https://coding.dashscope.aliyuncs.com/v1": "bailian_coding_plan",
    "https://coding-intl.dashscope.aliyuncs.com/v1": "bailian_coding_plan",
    "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1": "bailian_token_plan",
    "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1": "bailian_token_plan",
    "https://api.openai.com/v1": "openai",
    "https://api.deepseek.com/v1": "deepseek",
    "https://open.bigmodel.cn/api/paas/v4": "glm",
    "https://api.anthropic.com/v1": "claude",
}


@pytest.fixture(autouse=True)
def _slots_carry_their_provider(monkeypatch):
    from utils import llm_client

    real = llm_client.create_chat_llm

    def create_chat_llm(model, base_url=None, api_key=None, *args, **kwargs):
        if "api_protocol" not in kwargs:
            kwargs["api_protocol"] = _PROVIDER_OF.get(base_url)
        return real(model, base_url, api_key, *args, **kwargs)

    monkeypatch.setattr(llm_client, "create_chat_llm", create_chat_llm)


@pytest.mark.parametrize(
    ("endpoint_url", "expected_id"),
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen"),
        ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen_intl"),
        ("https://dashscope-us.aliyuncs.com/compatible-mode/v1", "qwen_us"),
        ("https://coding.dashscope.aliyuncs.com/v1", "qwen"),
        ("https://coding-intl.dashscope.aliyuncs.com/v1", "qwen_coding_intl"),
        ("https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "qwen_token_plan"),
        ("https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1", "qwen_token_plan_intl"),
    ],
)
def test_dashscope_endpoints_resolve_with_body_flag_and_headers(endpoint_url: str, expected_id: str) -> None:
    """Every DashScope Chat Completions endpoint's provider gets explicit cache support."""
    from config.providers import get_cache_kwargs, resolve_cache_provider
    from utils.config_manager.legacy_endpoint_dialect import legacy_resolve_cache_provider

    # The pre-dialect address rule (kept for config migration) found these rows ...
    legacy = legacy_resolve_cache_provider(endpoint_url)
    assert legacy is not None and legacy.provider_id == expected_id
    # ... and the provider whose URL it is resolves to a row of the same behaviour.
    dialect = _PROVIDER_OF[endpoint_url]
    provider = resolve_cache_provider(dialect)
    assert provider is not None
    assert provider.requires_body_flag is True
    assert provider.requires_header is True
    assert provider.memory_thinking_extra_body is not None

    # The built-in provider keeps body-level cache_control; the custom dashscope
    # protocol (possibly a relay) gets the header only.
    for key, body_cache in ((dialect, True), ("dashscope", False)):
        cache_kw = get_cache_kwargs(key, model="qwen3.8-flash")
        assert cache_kw["enable_cache_control"] is body_cache
        assert cache_kw["default_headers"] == {"x-dashscope-session-cache": "enable"}

        for omitted_or_blank in (None, "", "   "):
            no_model_kw = get_cache_kwargs(key, model=omitted_or_blank)
            assert no_model_kw["enable_cache_control"] is False
            assert no_model_kw["default_headers"] == {"x-dashscope-session-cache": "enable"}


def test_non_dashscope_providers_keep_body_flag_disabled() -> None:
    """Only Anthropic and DashScope entries enable requires_body_flag in CACHE_PROVIDERS."""
    from config.providers import CACHE_PROVIDERS, DIALECT_CACHE_PROVIDER, get_cache_kwargs

    expected_body_flag_ids = {
        "anthropic",
        "qwen",
        "qwen_intl",
        "qwen_us",
        "qwen_coding_intl",
        "qwen_token_plan",
        "qwen_token_plan_intl",
    }
    for provider_id, cfg in CACHE_PROVIDERS.items():
        assert cfg.requires_body_flag is (provider_id in expected_body_flag_ids), provider_id
    for dialect, provider_id in DIALECT_CACHE_PROVIDER.items():
        cfg = CACHE_PROVIDERS[provider_id]
        kw = get_cache_kwargs(
            dialect,
            model="qwen3.8-flash" if cfg.body_flag_model_prefixes else None,
        )
        expected = provider_id in expected_body_flag_ids and dialect != "dashscope"
        assert kw["enable_cache_control"] is expected, dialect

    for dialect in ("claude", "anthropic"):
        assert get_cache_kwargs(dialect)["enable_cache_control"] is True
        assert get_cache_kwargs(dialect, model="")["enable_cache_control"] is True


def test_legacy_address_rule_hostname_and_workspace_domains() -> None:
    """The pre-dialect address rule (now only for config migration) matches hostnames and
    relay fallbacks while body cache stays host-only."""
    from utils.config_manager.legacy_endpoint_dialect import (
        legacy_cache_provider_with_match,
        legacy_resolve_cache_provider as resolve_cache_provider,
    )

    def host_matched(url):
        return legacy_cache_provider_with_match(url)[1]

    cn_ws_url = "https://ws123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    intl_ws_url = "https://ws123.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    hk_ws_url = "https://ws123.cn-hongkong.maas.aliyuncs.com/compatible-mode/v1"
    us_ws_url = "https://ws123.us-east-1.maas.aliyuncs.com/compatible-mode/v1"
    opencode_url = "https://opencode.ai/inference/go/openai/v1"

    cn_ws = resolve_cache_provider(cn_ws_url)
    intl_ws = resolve_cache_provider(intl_ws_url)
    hk_ws = resolve_cache_provider(hk_ws_url)
    us_ws = resolve_cache_provider(us_ws_url)
    opencode = resolve_cache_provider(opencode_url)

    assert cn_ws is not None and cn_ws.provider_id == "qwen"
    assert intl_ws is not None and intl_ws.provider_id == "qwen_intl"
    assert hk_ws is not None and hk_ws.provider_id == "qwen_intl"
    assert us_ws is not None and us_ws.provider_id == "qwen_us"
    assert opencode is not None and opencode.provider_id == "opencode_go"
    assert host_matched(cn_ws_url) is True
    assert host_matched(intl_ws_url) is True

    # Non-workspace maas host shapes must NOT match.
    assert resolve_cache_provider("https://foo.maas.aliyuncs.com/v1") is None
    assert resolve_cache_provider("https://a.b.cn-beijing.maas.aliyuncs.com/v1") is None
    assert resolve_cache_provider("https://proxy.example.com/ws123.cn-beijing.maas.aliyuncs.com/v1") is None

    # Path-encoded relays match through the substring fallback, with host_matched=False.
    relay_dashscope = "https://relay.example.com/dashscope.aliyuncs.com/compatible-mode/v1"
    resolved_relay_ds = resolve_cache_provider(relay_dashscope)
    assert resolved_relay_ds is not None and resolved_relay_ds.provider_id == "qwen"
    assert host_matched(relay_dashscope) is False

    relay_anthropic = "https://proxy.example.com/api.anthropic.com/v1"
    resolved_relay_anth = resolve_cache_provider(relay_anthropic)
    assert resolved_relay_anth is not None and resolved_relay_anth.provider_id == "anthropic"
    assert host_matched(relay_anthropic) is False

    relay_ds_url = "https://relay.example.com/api.deepseek.com/v1"
    relay_ds = resolve_cache_provider(relay_ds_url)
    assert relay_ds is not None and relay_ds.provider_id == "deepseek"

    relay_opencode = resolve_cache_provider("https://relay.example.com/opencode.ai/inference/go/v1")
    assert relay_opencode is not None and relay_opencode.provider_id == "opencode_go"

    # Malformed IPv6 URLs must not raise ValueError from urlsplit(), and must not count as host matches.
    assert resolve_cache_provider("http://[fe80::1/v1") is None
    malformed_qwen = resolve_cache_provider("http://[fe80::1/dashscope.aliyuncs.com/v1")
    assert malformed_qwen is not None and malformed_qwen.provider_id == "qwen"
    assert host_matched("http://[fe80::1/dashscope.aliyuncs.com/v1") is False
    malformed_ds = resolve_cache_provider("http://[fe80::1/api.deepseek.com/v1")
    assert malformed_ds is not None and malformed_ds.provider_id == "deepseek"


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("qwen3.8-flash", True),
        ("qwen3.8-omni-flash", True),
        ("qwen3-vl-plus", True),
        ("qwen4-max", True),
        ("qwen-long", False),
        ("qwen-max-longcontext", False),
        ("qwen-vl-ocr", False),
        ("deepseek-v4.1-flash", False),
        ("kimi-k3.1-pro", False),
        ("glm-5.3", False),
        ("MiniMax-M2.5", False),
    ],
)
def test_dashscope_model_name_gating_allows_qwen_and_blocks_incompatible(model: str, expected: bool) -> None:
    """DashScope body cache gating enables Qwen chat/VL models and excludes qwen-long/third-party SKUs."""
    from utils.llm_client import create_chat_llm

    for url in (
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "https://coding-intl.dashscope.aliyuncs.com/v1",
    ):
        client = create_chat_llm(
            model,
            url,
            "k",
            explicit_cache=True,
            cache_conversation=True,
        )
        try:
            assert client.enable_cache_control is expected, (model, url)
            assert client.cache_conversation is expected, (model, url)
        finally:
            client.close()


# ---------------------------------------------------------------------------
# 2. create_chat_llm opt-in gating
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dialect", ["", "dashscope"])
def test_dashscope_url_without_the_bailian_provider_never_enables_body_cache(dialect) -> None:
    """The address alone grants nothing: a slot that did not choose a Bailian provider
    (no dialect, or the custom ``dashscope`` protocol) sends no body cache_control,
    even when its caller opts in. (The autouse fixture only fills a missing dialect.)"""
    from utils.llm_client import create_chat_llm

    llm = create_chat_llm(
        "qwen3.8-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1", "k",
        api_protocol=dialect, explicit_cache=True, cache_conversation=True,
    )
    try:
        assert llm.enable_cache_control is False
    finally:
        llm.close()


def test_create_chat_llm_requires_caller_opt_in_for_explicit_cache() -> None:
    """One-shot DashScope calls stay on implicit cache unless callers opt in."""
    from utils.llm_client import create_chat_llm

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    oneshot = create_chat_llm("qwen3.8-flash", dashscope_url, "k")
    try:
        assert oneshot.enable_cache_control is False
        assert oneshot.cache_conversation is False
    finally:
        oneshot.close()

    sys_only = create_chat_llm("qwen3.8-flash", dashscope_url, "k", explicit_cache=True)
    try:
        assert sys_only.enable_cache_control is True
        assert sys_only.cache_conversation is False
    finally:
        sys_only.close()

    conv_only_flag = create_chat_llm("qwen3.8-flash", dashscope_url, "k", cache_conversation=True)
    try:
        assert conv_only_flag.enable_cache_control is True
        assert conv_only_flag.cache_conversation is True
    finally:
        conv_only_flag.close()

    dual = create_chat_llm(
        "qwen3.8-flash",
        dashscope_url,
        "k",
        explicit_cache=True,
        cache_conversation=True,
    )
    try:
        assert dual.enable_cache_control is True
        assert dual.cache_conversation is True
    finally:
        dual.close()


@pytest.mark.parametrize(
    ("model", "endpoint_url"),
    [
        ("gpt-5-nano", "https://api.openai.com/v1"),
        ("deepseek-flash", "https://api.deepseek.com/v1"),
        ("glm-5.2", "https://open.bigmodel.cn/api/paas/v4"),
        ("local-model", "http://127.0.0.1:11434/v1"),
    ],
)
def test_create_chat_llm_ignores_opt_in_on_non_body_flag_providers(model: str, endpoint_url: str) -> None:
    """Non-body-flag providers ignore explicit_cache and cache_conversation."""
    from utils.llm_client import create_chat_llm

    client = create_chat_llm(
        model,
        endpoint_url,
        "k",
        explicit_cache=True,
        cache_conversation=True,
    )
    try:
        assert client.enable_cache_control is False
        assert client.cache_conversation is False
    finally:
        client.close()


def test_create_chat_llm_explicit_enable_cache_control_override() -> None:
    """Explicit enable_cache_control kwargs override provider capability cleanly."""
    from utils.llm_client import create_chat_llm

    forced_on = create_chat_llm(
        "deepseek-flash",
        "https://api.deepseek.com/v1",
        "k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        assert forced_on.enable_cache_control is True
        assert forced_on.cache_conversation is True
    finally:
        forced_on.close()

    forced_off = create_chat_llm(
        "qwen3.8-flash",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "k",
        explicit_cache=True,
        cache_conversation=True,
        enable_cache_control=False,
    )
    try:
        assert forced_off.enable_cache_control is False
        assert forced_off.cache_conversation is False
    finally:
        forced_off.close()


# ---------------------------------------------------------------------------
# 3. Dual breakpoints, prefix split ordering, ephemeral skipping, tool safety
# ---------------------------------------------------------------------------


def test_params_splits_static_prefix_before_placeholder_substitution() -> None:
    """cache_static_prefix_len splits before character placeholder substitution and passes leak checks."""
    from utils.llm_client import (
        AIMessage,
        CACHE_EPHEMERAL_KEY,
        CACHE_STATIC_PREFIX_LEN_KEY,
        ChatOpenAI,
        HumanMessage,
        SystemMessage,
        reset_active_character,
        set_active_character,
    )

    static_raw = "You are {LANLAN_NAME}, speaking to {MASTER_NAME}."
    dynamic_raw = "\n\n======{LANLAN_NAME}'s Inner Thoughts======\nTime is 12:00."
    raw_prompt = static_raw + dynamic_raw

    client = ChatOpenAI(
        model="qwen3.8-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    msgs = [
        SystemMessage(content=raw_prompt, metadata={CACHE_STATIC_PREFIX_LEN_KEY: len(static_raw)}),
        HumanMessage(content="turn 1"),
        AIMessage(content="reply 1"),
        HumanMessage(content="turn 2"),
        HumanMessage(content="resident card", metadata={"turn_context": "resident"}),
        HumanMessage(content="ephemeral memory", metadata={"turn_context": "ephemeral"}),
        HumanMessage(content="proactive nudge", metadata={CACHE_EPHEMERAL_KEY: True}),
    ]
    token = set_active_character("VeryLongMasterName", "XiaoLan")
    try:
        params = client._params(msgs)
    finally:
        reset_active_character(token)
        client.close()

    wire_msgs = params["messages"]
    assert wire_msgs[0] == {
        "role": "system",
        "content": [
            {
                "type": "text",
                "text": "You are XiaoLan, speaking to VeryLongMasterName.",
                "cache_control": {"type": "ephemeral"},
            }
        ],
    }
    assert wire_msgs[1] == {
        "role": "system",
        "content": "\n\n======XiaoLan's Inner Thoughts======\nTime is 12:00.",
    }
    # Resident block shifted from index 4 -> 5; indices 6 and 7 remain ephemeral strings.
    assert wire_msgs[5]["content"] == [
        {
            "type": "text",
            "text": "resident card",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert wire_msgs[6]["content"] == "ephemeral memory"
    assert wire_msgs[7]["content"] == "proactive nudge"
    # Input BaseMessage instances stay unmodified.
    assert msgs[0].content == raw_prompt


def test_inject_cache_control_skips_tool_and_assistant_roles_and_is_idempotent() -> None:
    """Rolling BP2 targets the last non-ephemeral user message and never mutates tool/assistant content."""
    from utils.llm_client import _inject_cache_control, _split_system_prefix_blocks

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "check weather"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "w", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": '{"temp": 20}'},
        {"role": "user", "content": "ephemeral note"},
    ]

    once = _inject_cache_control(msgs, cache_conversation=True, ephemeral_indices={4})
    assert once[0]["content"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert once[1]["content"] == [{"type": "text", "text": "check weather", "cache_control": {"type": "ephemeral"}}]
    assert once[2]["content"] == ""
    assert once[3]["content"] == '{"temp": 20}'
    assert once[4]["content"] == "ephemeral note"

    # Idempotent: rerunning must return the exact same object without stacking onto earlier user messages.
    twice = _inject_cache_control(once, cache_conversation=True, ephemeral_indices={4})
    assert twice is once

    # Idempotent with split_system_indices: BP1 stays on static system[0] and leaves dynamic system[1] unmarked,
    # while both split system messages preserve extra message fields (e.g. name).
    split_raw = [
        {"role": "system", "name": "persona", "content": "static prefix||dynamic suffix"},
        {"role": "user", "content": "hello"},
        {"role": "user", "content": "ephemeral tail"},
    ]
    split_msgs, split_idx, ephem_idx = _split_system_prefix_blocks(split_raw, {0: len("static prefix")}, {2})
    assert split_idx == {0}
    assert ephem_idx == {3}
    split_once = _inject_cache_control(
        split_msgs, cache_conversation=True, split_system_indices=split_idx, ephemeral_indices=ephem_idx
    )
    assert split_once[0] == {
        "role": "system",
        "name": "persona",
        "content": [{"type": "text", "text": "static prefix", "cache_control": {"type": "ephemeral"}}],
    }
    assert split_once[1] == {"role": "system", "name": "persona", "content": "||dynamic suffix"}
    assert split_once[2]["content"] == [
        {"type": "text", "text": "hello", "cache_control": {"type": "ephemeral"}}
    ]
    assert split_once[3]["content"] == "ephemeral tail"
    split_twice = _inject_cache_control(
        split_once, cache_conversation=True, split_system_indices=split_idx, ephemeral_indices=ephem_idx
    )
    assert split_twice is split_once

    msgs_with_earlier_user = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "old user"},
        {"role": "assistant", "content": "old reply"},
        {
            "role": "user",
            "content": [{"type": "text", "text": "latest user", "cache_control": {"type": "ephemeral"}}],
        },
    ]
    kept = _inject_cache_control(msgs_with_earlier_user, cache_conversation=True)
    assert kept[1]["content"] == "old user"
    assert kept[3]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_inject_cache_control_trailing_system_notice_does_not_steal_breakpoint() -> None:
    """Trailing system notices must not steal BP1 from the leading stable system block."""
    from utils.llm_client import _inject_cache_control

    msgs = [
        {"role": "system", "content": "BIG STABLE SYSTEM PROMPT"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a"},
        {"role": "system", "content": "你已断开连接"},
    ]
    out = _inject_cache_control(msgs)
    assert out[0]["content"] == [
        {"type": "text", "text": "BIG STABLE SYSTEM PROMPT", "cache_control": {"type": "ephemeral"}}
    ]
    assert out[3] == {"role": "system", "content": "你已断开连接"}


def test_inject_cache_control_fallback_parts_and_unmarkable_content() -> None:
    """Default mode falls back to the last message, marks only the last text part, and no-ops on unmarkable content."""
    from utils.llm_client import _inject_cache_control

    eph = {"type": "ephemeral"}
    image = {"type": "image_url", "image_url": {"url": "x"}}

    # No system message: fall back to the last message.
    out = _inject_cache_control([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}])
    assert out[0] == {"role": "user", "content": "a"}
    assert out[1]["content"] == [{"type": "text", "text": "b", "cache_control": eph}]

    # Parts list: only the last text part is marked, and input parts stay unmutated.
    parts = [
        {"type": "text", "text": "p1"},
        {"type": "image_url", "image_url": {"url": "x"}},
        {"type": "text", "text": "p2"},
    ]
    out = _inject_cache_control([{"role": "system", "content": parts}])
    assert out[0]["content"] == [
        {"type": "text", "text": "p1"},
        {"type": "image_url", "image_url": {"url": "x"}},
        {"type": "text", "text": "p2", "cache_control": eph},
    ]
    assert parts == [
        {"type": "text", "text": "p1"},
        {"type": "image_url", "image_url": {"url": "x"}},
        {"type": "text", "text": "p2"},
    ]

    # Nothing markable: return the input unchanged.
    for msgs in (
        [],
        [{"role": "user", "content": [image]}],
        [{"role": "system", "content": [image]}],
        [{"role": "system", "content": ""}],
        [{"role": "system", "content": None}, {"role": "user", "content": "u"}],
    ):
        assert _inject_cache_control(msgs) is msgs

    # Non-dict members are kept as they are.
    out = _inject_cache_control([{"role": "system", "content": "s"}, None, {"role": "user", "content": "u"}])
    assert out[0]["content"] == [{"type": "text", "text": "s", "cache_control": eph}]
    assert out[1] is None


def test_cache_conversation_honors_skip_cache_write_override() -> None:
    """skip_cache_write skips stamping BP2 on a disposable tail user turn."""
    from utils.llm_client import ChatOpenAI, _inject_cache_control

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "history user"},
        {"role": "assistant", "content": "history reply"},
        {"role": "user", "content": "one-shot compaction prompt"},
    ]
    injected = _inject_cache_control(msgs, cache_conversation=True, skip_cache_write=True)
    assert injected[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert injected[1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(injected[2]["content"], str)
    assert isinstance(injected[3]["content"], str)

    client = ChatOpenAI(
        model="qwen3.8-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        wire = client._params(msgs, skip_cache_write=True)["messages"]
    finally:
        client.close()
    assert wire[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert wire[1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(wire[3]["content"], str)


def test_inject_cache_control_skips_ephemeral_bp1_and_non_user_fallbacks() -> None:
    """Ephemeral system is skipped for BP1; fallbacks avoid mutating tool/assistant or dropping history."""
    from utils.llm_client import _inject_cache_control

    # Ephemeral leading system must never receive BP1 (regardless of cache_conversation).
    ephem_sys = [{"role": "system", "content": "transient sys"}, {"role": "user", "content": "hello"}]
    res_sys_off = _inject_cache_control(ephem_sys, cache_conversation=False, ephemeral_indices={0})
    assert res_sys_off[0]["content"] == "transient sys"
    assert res_sys_off[1]["content"] == "hello"
    res_sys_on = _inject_cache_control(ephem_sys, cache_conversation=True, ephemeral_indices={0})
    assert res_sys_on[0]["content"] == "transient sys"
    assert res_sys_on[1]["content"][0] == {
        "type": "text",
        "text": "hello",
        "cache_control": {"type": "ephemeral"},
    }

    # No-leading-system fallbacks must not rewrite tool/assistant strings when cache_conversation=True.
    user_ephem_tool = [
        {"role": "user", "content": "ephemeral prompt"},
        {"role": "tool", "tool_call_id": "c1", "content": "raw tool output"},
    ]
    assert _inject_cache_control(user_ephem_tool, cache_conversation=True, ephemeral_indices={0}) is user_ephem_tool
    assert _inject_cache_control(user_ephem_tool, cache_conversation=False, ephemeral_indices={0}) is user_ephem_tool

    img_user_asst_tool = [
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://img"}}]},
        {"role": "assistant", "content": "calling tool"},
        {"role": "tool", "tool_call_id": "c2", "content": "done"},
    ]
    assert _inject_cache_control(img_user_asst_tool, cache_conversation=True) is img_user_asst_tool

    # skip_cache_write with an already-ephemeral tail user still preserves BP2 on history_user.
    with_ephem_tail = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "history user"},
        {"role": "user", "content": "ephemeral tail"},
    ]
    preserved = _inject_cache_control(
        with_ephem_tail, cache_conversation=True, skip_cache_write=True, ephemeral_indices={2}
    )
    assert preserved[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert preserved[1]["content"][0] == {
        "type": "text",
        "text": "history user",
        "cache_control": {"type": "ephemeral"},
    }
    assert preserved[2]["content"] == "ephemeral tail"


# ---------------------------------------------------------------------------
# 4. find_static_prefix_end and OmniOfflineClient wiring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("locale", "name"),
    [
        ("zh", "小蓝"),
        ("zh-TW", "小藍"),
        ("en", "XiaoLan"),
        ("ja", "シャオラン"),
        ("ko", "샤오란"),
        ("ru", "Сяолань"),
        ("es", "XiaoLan"),
        ("pt", "XiaoLan"),
    ],
)
def test_find_static_prefix_end_matches_all_eight_locales(locale: str, name: str) -> None:
    """find_static_prefix_end locates INNER_THOUGHTS_HEADER across every supported locale."""
    from config.prompts.prompts_memory import INNER_THOUGHTS_HEADER, find_static_prefix_end

    static_prefix = f"Persona prompt for {name}\nLong-term memory block."
    dynamic_part = INNER_THOUGHTS_HEADER[locale].format(name=name) + "Recent turns..."
    full = static_prefix + dynamic_part

    pos = find_static_prefix_end(full)
    assert pos is not None
    assert full[:pos] == static_prefix
    assert full[pos:] == dynamic_part

    assert find_static_prefix_end("") is None
    assert find_static_prefix_end("No inner thoughts marker here") is None
    assert find_static_prefix_end(dynamic_part) is None


def test_find_static_prefix_end_picks_earliest_locale_and_ignores_offset_zero() -> None:
    """find_static_prefix_end chooses the earliest header offset and returns None if that is 0."""
    from config.prompts.prompts_memory import INNER_THOUGHTS_HEADER, find_static_prefix_end

    en_header = INNER_THOUGHTS_HEADER["en"].format(name="XiaoLan")
    zh_header = INNER_THOUGHTS_HEADER["zh"].format(name="XiaoLan")

    prefix = "Stable instructions"
    prompt_en_first = f"{prefix}{en_header}Context\nQuoted: {zh_header}later"
    assert find_static_prefix_end(prompt_en_first) == len(prefix)

    prompt_zero_then_zh = f"{en_header}Context\nQuoted: {zh_header}later"
    assert find_static_prefix_end(prompt_zero_then_zh) is None


@pytest.mark.asyncio
async def test_omni_offline_client_wiring_and_prime_context_preserve_boundary(monkeypatch) -> None:
    """OmniOfflineClient opts in for chat/switch_model, preserves BP1 on prime_context, and skips TTS summary."""
    from config.prompts.prompts_memory import INNER_THOUGHTS_HEADER
    from main_logic.omni_offline_client import OmniOfflineClient
    from utils.llm_client import CACHE_EPHEMERAL_KEY, CACHE_STATIC_PREFIX_LEN_KEY

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    client = OmniOfflineClient(
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        model="qwen3.8-flash",
    )
    try:
        assert client.llm.enable_cache_control is True
        assert client.llm.cache_conversation is True

        static_part = "Stable role instructions\nLong-term persona"
        dynamic_part = INNER_THOUGHTS_HEADER["en"].format(name="Neko") + "Timestamp: 10:00"
        await client.connect(static_part + dynamic_part)
        assert client._conversation_history[0].metadata[CACHE_STATIC_PREFIX_LEN_KEY] == len(static_part)

        late_text = "\nuser | late context\n"
        await client.prime_context(late_text)
        assert client._conversation_history[0].metadata[CACHE_STATIC_PREFIX_LEN_KEY] == len(static_part)

        params = client.llm._params(client._conversation_history)
        assert params["messages"] == [
            {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": static_part,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            },
            {
                "role": "system",
                "content": dynamic_part + late_text,
            },
        ]

        await client.switch_model("qwen3.8-max")
        assert client.llm.enable_cache_control is True
        assert client.llm.cache_conversation is True

        # One-shot TTS tail summary must NOT opt into explicit caching.
        summary_calls: list[dict] = []

        class _FakeSummaryLLM:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

            async def ainvoke(self, _messages):
                return SimpleNamespace(content="summary")

        async def _fake_create_chat_llm_async(*args, **kwargs):
            summary_calls.append({"args": args, "kwargs": kwargs})
            return _FakeSummaryLLM()

        fake_cfg = SimpleNamespace(
            aget_model_api_config=AsyncMock(
                return_value={
                    "model": "qwen3.7-flash",
                    "base_url": dashscope_url,
                    "api_protocol": "qwen",
                    "api_key": "k",
                    "provider_type": "openai_compatible",
                }
            )
        )
        with monkeypatch.context() as scoped_patch:
            scoped_patch.setattr("utils.config_manager.get_config_manager", lambda: fake_cfg)
            scoped_patch.setattr(
                "main_logic.omni_offline_client._streaming.create_chat_llm_async",
                _fake_create_chat_llm_async,
            )
            out = await client._summarize_tail_for_tts("Already spoken.", "Remaining long tail sentence.")
        assert out == "summary"
        assert len(summary_calls) == 1
        assert summary_calls[0]["kwargs"].get("explicit_cache", False) is False
        assert summary_calls[0]["kwargs"].get("cache_conversation", False) is False
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_omni_offline_prompt_ephemeral_marks_instruction_so_bp2_skips_it() -> None:
    """prompt_ephemeral tags its instruction as ephemeral so BP2 stays on real user turns."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.llm_client import ChatOpenAI, HumanMessage

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    recorded_requests: list[list] = []
    ephemeral_client = _client("openai")
    real_llm = ChatOpenAI(
        model="qwen3.8-flash",
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        ephemeral_client._conversation_history.append(HumanMessage(content="real user message"))
        orig_astream = ephemeral_client.llm.astream

        async def _inspect_astream(messages, **overrides):
            recorded_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        ephemeral_client.llm.astream = _inspect_astream
        ephemeral_client.script = [[_text("ok"), _text("", "stop")]]
        assert await ephemeral_client.prompt_ephemeral("======[notice]======") is True
        assert len(recorded_requests) == 1
        wire = recorded_requests[0]
        assert wire[1]["content"] == [
            {"type": "text", "text": "real user message", "cache_control": {"type": "ephemeral"}}
        ]
        assert wire[2]["content"] == "======[notice]======"
    finally:
        real_llm.close()
        await ephemeral_client.close()


@pytest.mark.asyncio
async def test_visit_one_shot_turn_without_history_skips_bp2_on_disposable_user(monkeypatch) -> None:
    """Visit one_shot_turn (debrief/ritual) and cache_ephemeral=True keep BP2 off disposable user prompts."""
    from main_routers.visit_router.runtime_talk import TalkMixin
    from main_routers.visit_router.session_pool import close_visit_session, create_visit_session
    from utils.llm_client import AIMessage, CACHE_EPHEMERAL_KEY, HumanMessage, LLMStreamChunk

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    session = await create_visit_session(
        "XiaoLan",
        "host",
        instructions="Stable visit persona instructions",
        lang="zh",
        api_config={
            "model": "qwen3.8-flash",
            "base_url": dashscope_url,
            "api_protocol": "qwen",
            "api_key": "k",
            "provider_type": "openai_compatible",
        },
    )
    client = session.client
    client._publish_provider_frames = MagicMock()
    client._fire_bus_task = lambda coro: coro.close()
    recorded_requests: list[list] = []

    async def _fake_astream(messages, **_overrides):
        recorded_requests.append(client.llm._params(messages)["messages"])
        yield LLMStreamChunk(content="Home again!", finish_reason="stop")

    monkeypatch.setattr(client.llm, "astream", _fake_astream)
    session.history.extend(
        [
            HumanMessage(content="peer greeting"),
            AIMessage(content="hi peer"),
        ]
    )
    owner = SimpleNamespace(session=session, visit_id="v" * 32)
    try:
        # 1) Debrief path: one_shot_turn(..., without_history=True) must NOT stamp cache_control onto final user prompt.
        debrief_text = await TalkMixin.one_shot_turn(
            owner,
            "Full visit transcript to summarize",
            timeout=5.0,
            without_history=True,
        )
        assert debrief_text == "Home again!"
        assert [m.content for m in session.history] == [
            "Stable visit persona instructions",
            "peer greeting",
            "hi peer",
        ]
        wire_debrief = recorded_requests[0]
        assert wire_debrief[0] == {
            "role": "system",
            "content": [{"type": "text", "text": "Stable visit persona instructions", "cache_control": {"type": "ephemeral"}}],
        }
        assert wire_debrief[-1] == {
            "role": "user",
            "content": "Full visit transcript to summarize",
        }

        # 2) Ritual path: one_shot_turn(..., without_history=False) keeps BP2 on durable history and skips ritual prompt.
        ritual_text = await TalkMixin.one_shot_turn(
            owner,
            "Ritual homecoming notice",
            timeout=5.0,
            without_history=False,
        )
        assert ritual_text == "Home again!"
        wire_ritual = recorded_requests[1]
        assert wire_ritual[1]["content"] == [
            {"type": "text", "text": "peer greeting", "cache_control": {"type": "ephemeral"}}
        ]
        assert wire_ritual[-1] == {
            "role": "user",
            "content": "Ritual homecoming notice",
        }
        assert [m.content for m in session.history] == [
            "Stable visit persona instructions",
            "peer greeting",
            "hi peer",
        ]

        # 3) Multimodal stream_text(cache_ephemeral=True) also marks HumanMessage ephemeral and avoids BP2.
        monkeypatch.setattr(
            "main_logic.omni_offline_client._streaming.fit_images_to_turn_budget",
            AsyncMock(side_effect=lambda imgs, _limit: (list(imgs), {})),
        )
        await client.stream_text("Img prompt", turn_images=["ZmFrZQ=="], cache_ephemeral=True)
        assert client._conversation_history[-2].metadata.get(CACHE_EPHEMERAL_KEY) is True
        wire_img = recorded_requests[2]
        assert wire_img[1]["content"] == [
            {"type": "text", "text": "peer greeting", "cache_control": {"type": "ephemeral"}}
        ]
        assert wire_img[-1] == {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,ZmFrZQ=="}},
                {"type": "text", "text": "Img prompt"},
            ],
        }
    finally:
        await close_visit_session(session)


@pytest.mark.asyncio
async def test_game_session_disables_bp2_on_events_and_skips_explicit_cache_on_postgame(monkeypatch) -> None:
    """Mini-game sessions keep BP1 without rolling BP2 writes, and postgame skips explicit cache."""
    from main_routers.game_router._runtime_chat import _reset_game_session_text_history_for_turn
    from main_routers.game_router.session_pool import _build_and_register_game_session, _game_sessions
    from utils.llm_client import LLMStreamChunk

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    char_info = {
        "lanlan_name": "XiaoLan",
        "character_prompt": "Cheerful catgirl.",
        "master_name": "Master",
        "model": "qwen3.8-flash",
        "base_url": dashscope_url,
        "api_protocol": "qwen",
        "api_key": "k",
        "user_language": "zh",
        "user_language_full": "zh-CN",
    }
    live_key = "XiaoLan:custom_test:live_cache_test"
    postgame_key = "XiaoLan:custom_test:live_cache_test::postgame::00000000000000000000000000000000"
    live_entry = None
    postgame_entry = None
    try:
        # 1) Live minigame session: BP1 only (cache_conversation=False) so rebuilt recent history
        #    and disposable event JSON never incur 125% rolling BP2 cache creation charges.
        live_entry = await _build_and_register_game_session(
            live_key, "custom_test", "live_cache_test", char_info
        )
        live_session = live_entry["session"]
        assert live_session.llm.enable_cache_control is True
        assert live_session.llm.cache_conversation is False

        live_session._publish_provider_frames = MagicMock()
        live_session._fire_bus_task = lambda coro: coro.close()
        recorded_requests: list[list] = []

        async def _fake_astream(messages, **_overrides):
            recorded_requests.append(live_session.llm._params(messages)["messages"])
            yield LLMStreamChunk(content="Nice shot!", finish_reason="stop")

        monkeypatch.setattr(live_session.llm, "astream", _fake_astream)
        _reset_game_session_text_history_for_turn(
            live_entry,
            {"game_dialog_log": [{"type": "user", "text": "nice shot"}, {"type": "assistant", "line": "yay!"}]},
        )
        await live_session.stream_text('{"event": "goal"}')
        assert len(recorded_requests) == 1
        wire = recorded_requests[0]
        assert wire[0]["role"] == "system"
        assert wire[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
        assert len(wire) >= 3
        assert all(isinstance(msg["content"], str) for msg in wire[1:])
        assert wire[-1] == {"role": "user", "content": '{"event": "goal"}'}

        # 2) Private postgame session: one-shot turn leaves explicit caching disabled altogether.
        postgame_entry = await _build_and_register_game_session(
            postgame_key,
            "custom_test",
            "live_cache_test::postgame::00000000000000000000000000000000",
            char_info,
            postgame_snapshot={"pre_game_context": None, "game_context": None, "mode": "spectator"},
        )
        postgame_session = postgame_entry["session"]
        assert postgame_session.llm.enable_cache_control is False
        assert postgame_session.llm.cache_conversation is False
        postgame_wire = postgame_session.llm._params(postgame_session._conversation_history)["messages"]
        assert isinstance(postgame_wire[0]["content"], str)
    finally:
        _game_sessions.pop(live_key, None)
        _game_sessions.pop(postgame_key, None)
        if live_entry is not None:
            await live_entry["session"].close()
        if postgame_entry is not None:
            await postgame_entry["session"].close()


@pytest.mark.asyncio
async def test_omni_offline_history_replacement_skips_bp2_during_turn_and_restores_durability() -> None:
    """Turns with different history_replacement_text skip BP2 in-flight and restore durability after replacement."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.llm_client import AIMessage, CACHE_EPHEMERAL_KEY, ChatOpenAI, HumanMessage

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    recorded_requests: list[list[dict]] = []
    client = _client("openai")
    real_llm = ChatOpenAI(
        model="qwen3.8-flash",
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        client._conversation_history.extend(
            [
                HumanMessage(content="earlier durable turn"),
                AIMessage(content="earlier answer"),
            ]
        )
        orig_astream = client.llm.astream

        async def _inspect_astream(messages, **overrides):
            recorded_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _inspect_astream
        reply_idx = 0

        def _bp2_contents(wire: list[dict]) -> list:
            return [m["content"] for m in wire[1:] if isinstance(m.get("content"), list)]

        def _next_reply() -> None:
            nonlocal reply_idx
            reply_idx += 1
            client.script = [[_text(f"reply {reply_idx}"), _text("", "stop")]]

        # 1) Different history_replacement_text without system_prefix: skip BP2 on sent body, clear ephemeral on exit.
        _next_reply()
        await client.stream_text("Full dropped document body", history_replacement_text="short summary")
        wire_drop = recorded_requests[0]
        assert _bp2_contents(wire_drop) == [
            [{"type": "text", "text": "earlier durable turn", "cache_control": {"type": "ephemeral"}}]
        ]
        assert wire_drop[-1] == {"role": "user", "content": "Full dropped document body"}
        replaced_no_prefix = client._conversation_history[-2]
        assert replaced_no_prefix.content == "short summary"
        assert CACHE_EPHEMERAL_KEY not in replaced_no_prefix.metadata

        # 2) Follow-up ephemeral turn places BP2 onto that now-durable replacement message.
        _next_reply()
        assert await client.prompt_ephemeral("ephemeral follow-up") is True
        wire_follow = recorded_requests[1]
        assert _bp2_contents(wire_follow) == [
            [{"type": "text", "text": "short summary", "cache_control": {"type": "ephemeral"}}]
        ]
        assert wire_follow[-1] == {"role": "user", "content": "ephemeral follow-up"}

        # 3) Different history_replacement_text WITH system_prefix: skip BP2 on sent text, keep prefix + restore durability.
        _next_reply()
        await client.stream_text(
            "doc with prefix",
            system_prefix="[Notice]",
            history_replacement_text="summary with prefix",
        )
        wire_prefixed = recorded_requests[2]
        assert _bp2_contents(wire_prefixed) == [
            [{"type": "text", "text": "short summary", "cache_control": {"type": "ephemeral"}}]
        ]
        assert wire_prefixed[-1] == {"role": "user", "content": "[Notice]\n\ndoc with prefix"}
        replaced_with_prefix = client._conversation_history[-2]
        assert replaced_with_prefix.content == "[Notice]\n\nsummary with prefix"
        assert CACHE_EPHEMERAL_KEY not in replaced_with_prefix.metadata

        # 4) Identical or whitespace-only history_replacement_text does NOT mark ephemeral.
        _next_reply()
        await client.stream_text(
            "same text",
            system_prefix="[Tag]",
            history_replacement_text="same text",
        )
        wire_same = recorded_requests[3]
        assert wire_same[-1]["content"] == [
            {"type": "text", "text": "[Tag]\n\nsame text", "cache_control": {"type": "ephemeral"}}
        ]
        assert _bp2_contents(wire_same) == [wire_same[-1]["content"]]

        _next_reply()
        await client.stream_text("whitespace only repl", history_replacement_text="   ")
        wire_ws = recorded_requests[4]
        assert wire_ws[-1]["content"] == [
            {"type": "text", "text": "whitespace only repl", "cache_control": {"type": "ephemeral"}}
        ]
        assert _bp2_contents(wire_ws) == [wire_ws[-1]["content"]]

        # 5) Explicit cache_ephemeral=True + history_replacement_text preserves CACHE_EPHEMERAL_KEY after replacement.
        _next_reply()
        await client.stream_text(
            "full explicit body",
            history_replacement_text="short explicit",
            cache_ephemeral=True,
        )
        wire_explicit = recorded_requests[5]
        assert _bp2_contents(wire_explicit) == [
            [{"type": "text", "text": "whitespace only repl", "cache_control": {"type": "ephemeral"}}]
        ]
        assert wire_explicit[-1] == {"role": "user", "content": "full explicit body"}
        replaced_explicit = client._conversation_history[-2]
        assert replaced_explicit.content == "short explicit"
        assert replaced_explicit.metadata.get(CACHE_EPHEMERAL_KEY) is True
    finally:
        real_llm.close()
        await client.close()


@pytest.mark.asyncio
async def test_tool_result_images_marked_ephemeral_so_bp2_stays_on_durable_user() -> None:
    """Synthetic tool-image user turns are cache-ephemeral in-flight and durable text placeholders afterward."""
    from main_logic.tool_calling import ToolImage, ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text, _tool_calls
    from utils.llm_client import CACHE_EPHEMERAL_KEY, ChatOpenAI

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    raw_requests: list[list] = []
    wire_requests: list[list[dict]] = []

    async def _image_tool_handler(call):
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            output={"ok": True},
            images=[ToolImage(data_b64="IMGDATA", mime="image/jpeg", vision_prompt="look")],
        )

    client = _client("openai", handler=_image_tool_handler, cap=2)
    real_llm = ChatOpenAI(
        model="qwen3.8-flash",
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        orig_astream = client.llm.astream

        async def _inspect_astream(messages, **overrides):
            raw_requests.append(list(messages))
            wire_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _inspect_astream
        client.script = [
            [_tool_calls("call_1")],
            [_text("I see it!"), _text("", "stop")],
        ]

        await client.stream_text("check screen")
        assert len(raw_requests) == 2

        # Round 2 sees the synthetic tool-image user dict carrying CACHE_EPHEMERAL_KEY in-memory...
        raw_round2 = raw_requests[1]
        synthetic_raw = raw_round2[-1]
        assert isinstance(synthetic_raw, dict)
        assert synthetic_raw.get("role") == "user"
        assert synthetic_raw.get("metadata") == {CACHE_EPHEMERAL_KEY: True}

        # ...while the wire request keeps BP1 on system, BP2 on "check screen", strips metadata,
        # and puts no cache_control on the temporary tool-image message.
        wire_round2 = wire_requests[1]
        assert all("metadata" not in msg for msg in wire_round2)
        assert wire_round2[0]["content"] == [
            {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
        ]
        assert wire_round2[1]["content"] == [
            {"type": "text", "text": "check screen", "cache_control": {"type": "ephemeral"}}
        ]
        assert wire_round2[-1]["role"] == "user"
        assert isinstance(wire_round2[-1]["content"], list)
        assert all("cache_control" not in part for part in wire_round2[-1]["content"])

        # After _release_tool_image_slots runs on exit, history replaces it with a clean durable placeholder.
        placeholder_msg = client._conversation_history[-2]
        assert isinstance(placeholder_msg, dict)
        assert placeholder_msg["role"] == "user"
        assert isinstance(placeholder_msg["content"], str)
        assert "IMGDATA" not in placeholder_msg["content"]
        assert "metadata" not in placeholder_msg

        # Follow-up ephemeral turn can now place BP2 onto that durable placeholder message.
        client.script = [[_text("follow-up ok"), _text("", "stop")]]
        await client.stream_text("ephemeral follow-up", cache_ephemeral=True)
        wire_followup = wire_requests[2]
        assert wire_followup[-3]["content"] == [
            {"type": "text", "text": placeholder_msg["content"], "cache_control": {"type": "ephemeral"}}
        ]
        assert wire_followup[-1] == {"role": "user", "content": "ephemeral follow-up"}
    finally:
        real_llm.close()
        await client.close()


@pytest.mark.asyncio
async def test_bp2_stops_before_first_ephemeral_and_bp1_uses_first_split_system() -> None:
    """BP2 never crosses an earlier ephemeral turn onto following resident/durable blocks; BP1 uses min split."""
    from main_logic.omni_offline_client._turn_context import TurnContext
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.llm_client import (
        AIMessage,
        CACHE_EPHEMERAL_KEY,
        ChatOpenAI,
        HumanMessage,
        _inject_cache_control,
        _split_system_prefix_blocks,
    )

    # 1) Two split leading system messages: BP1 marks static0 before dynamic0 so dynamic0 never enters cached prefix.
    multi_sys_raw = [
        {"role": "system", "content": "static0||dynamic0"},
        {"role": "system", "content": "static1||dynamic1"},
        {"role": "user", "content": "u1"},
    ]
    multi_msgs, multi_splits, _ = _split_system_prefix_blocks(
        multi_sys_raw,
        {0: len("static0"), 1: len("static1")},
    )
    assert multi_splits == {0, 2}
    multi_out = _inject_cache_control(
        multi_msgs,
        cache_conversation=True,
        split_system_indices=multi_splits,
    )
    assert multi_out[0]["content"] == [{"type": "text", "text": "static0", "cache_control": {"type": "ephemeral"}}]
    assert multi_out[1]["content"] == "||dynamic0"
    assert multi_out[2]["content"] == "static1"
    assert multi_out[3]["content"] == "||dynamic1"
    assert multi_out[4]["content"] == [{"type": "text", "text": "u1", "cache_control": {"type": "ephemeral"}}]

    # 2) Unit check: with and without leading system (and rolling_tail), BP2 stops strictly before first ephemeral.
    sys_ephem_res = _inject_cache_control(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2_ephemeral"},
            {"role": "user", "content": "resident_after"},
        ],
        cache_conversation=True,
        ephemeral_indices={3},
    )
    assert sys_ephem_res[1]["content"] == [{"type": "text", "text": "u1", "cache_control": {"type": "ephemeral"}}]
    assert sys_ephem_res[3]["content"] == "u2_ephemeral"
    assert sys_ephem_res[4]["content"] == "resident_after"

    sys_rolling_res = _inject_cache_control(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "user", "content": "u2_ephemeral"},
            {"role": "user", "content": "resident_after"},
        ],
        cache_conversation=False,
        rolling_tail=True,
        ephemeral_indices={2},
    )
    assert sys_rolling_res[1]["content"] == [{"type": "text", "text": "u1", "cache_control": {"type": "ephemeral"}}]
    assert sys_rolling_res[3]["content"] == "resident_after"

    sys_res_before_ephem = _inject_cache_control(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u1"},
            {"role": "user", "content": "resident_before"},
            {"role": "user", "content": "u3_ephemeral"},
        ],
        cache_conversation=True,
        ephemeral_indices={3},
    )
    assert sys_res_before_ephem[2]["content"] == [
        {"type": "text", "text": "resident_before", "cache_control": {"type": "ephemeral"}}
    ]

    no_sys_mid = _inject_cache_control(
        [
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2_ephemeral"},
            {"role": "user", "content": "resident_after"},
        ],
        cache_conversation=True,
        ephemeral_indices={2},
    )
    assert no_sys_mid[0]["content"] == [{"type": "text", "text": "u1", "cache_control": {"type": "ephemeral"}}]
    assert no_sys_mid[3]["content"] == "resident_after"

    no_sys_first = _inject_cache_control(
        [
            {"role": "user", "content": "u1_ephemeral"},
            {"role": "user", "content": "resident_after"},
        ],
        cache_conversation=True,
        ephemeral_indices={0},
    )
    assert no_sys_first == [
        {"role": "user", "content": "u1_ephemeral"},
        {"role": "user", "content": "resident_after"},
    ]

    # 3) End-to-end: history_replacement_text + TurnContext.resident keeps BP2 before document and resident block,
    #    then promotes resident block once document is replaced with short durable summary.
    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    recorded_requests: list[list[dict]] = []
    client = _client("openai")
    real_llm = ChatOpenAI(
        model="qwen3.8-flash",
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        client._conversation_history.extend(
            [
                HumanMessage(content="earlier durable turn"),
                AIMessage(content="earlier answer"),
            ]
        )
        orig_astream = client.llm.astream

        async def _inspect_astream(messages, **overrides):
            recorded_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _inspect_astream
        resident_msg = HumanMessage(content="resident knowledge block", metadata={"turn_context": "resident"})
        turn_ctx = TurnContext(
            resident=resident_msg,
            resident_ids=("card_1",),
            resident_tokens=10,
        )

        client.script = [[_text("doc reply"), _text("", "stop")]]
        await client.stream_text(
            "Huge dropped document body",
            history_replacement_text="short summary",
            turn_context=turn_ctx,
        )
        wire_turn = recorded_requests[0]
        bp2_turn = [m["content"] for m in wire_turn[1:] if isinstance(m.get("content"), list)]
        assert bp2_turn == [
            [{"type": "text", "text": "earlier durable turn", "cache_control": {"type": "ephemeral"}}]
        ]
        assert any(m.get("content") == "resident knowledge block" for m in wire_turn)
        assert CACHE_EPHEMERAL_KEY not in client._conversation_history[-2].metadata

        client.script = [[_text("ephemeral ok"), _text("", "stop")]]
        assert await client.prompt_ephemeral("ephemeral check") is True
        wire_next = recorded_requests[1]
        bp2_next = [m["content"] for m in wire_next[1:] if isinstance(m.get("content"), list)]
        assert bp2_next == [
            [{"type": "text", "text": "resident knowledge block", "cache_control": {"type": "ephemeral"}}]
        ]
    finally:
        real_llm.close()
        await client.close()


@pytest.mark.asyncio
async def test_live_frames_marked_ephemeral_until_stripped_and_preserves_other_ephemeral_reasons(monkeypatch) -> None:
    """Live frames mark the turn ephemeral until _strip_answered_live_frames strips pixels back to receipts."""
    from main_logic.omni_offline_client._media import (
        _CACHE_EPHEMERAL_CALLER_KEY,
        _CACHE_EPHEMERAL_LIVE_FRAMES_KEY,
    )
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.llm_client import AIMessage, CACHE_EPHEMERAL_KEY, ChatOpenAI, HumanMessage

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    recorded_requests: list[list[dict]] = []
    monkeypatch.setattr(
        "main_logic.omni_offline_client._streaming.fit_images_to_turn_budget",
        AsyncMock(side_effect=lambda imgs, _limit: (list(imgs), {})),
    )

    def _bp2_contents(wire: list[dict]) -> list:
        return [
            m["content"]
            for m in wire[1:]
            if isinstance(m.get("content"), list)
            and any(isinstance(part, dict) and "cache_control" in part for part in m["content"])
        ]

    def _make_inspected_client():
        client = _client("openai")
        real_llm = ChatOpenAI(
            model="qwen3.8-flash",
            base_url=dashscope_url,
            api_protocol="qwen",
            api_key="k",
            enable_cache_control=True,
            cache_conversation=True,
        )
        orig_astream = client.llm.astream

        async def _inspect_astream(messages, **overrides):
            recorded_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _inspect_astream
        return client, real_llm

    client, real_llm = _make_inspected_client()
    try:
        client._conversation_history.extend(
            [
                HumanMessage(content="earlier durable turn"),
                AIMessage(content="earlier answer"),
            ]
        )

        # 1) Live frame turn: BP2 skips live-frame user message and stays on earlier durable turn.
        client.script = [[_text("saw screen"), _text("", "stop")]]
        await client.stream_text(
            "what is on screen?",
            turn_images=[_png_b64(4, 4)],
            turn_source="screen",
            turn_source_count=1,
            turn_image_user_flags=(False,),
        )
        wire_live = recorded_requests[0]
        assert _bp2_contents(wire_live) == [
            [{"type": "text", "text": "earlier durable turn", "cache_control": {"type": "ephemeral"}}]
        ]
        live_msg = client._conversation_history[-2]
        assert live_msg.metadata.get(CACHE_EPHEMERAL_KEY) is True
        assert live_msg.metadata.get(_CACHE_EPHEMERAL_LIVE_FRAMES_KEY) is True

        # 2) Next turn strips live frames back to receipts and restores Turn 1's durability.
        client.script = [[_text("next reply"), _text("", "stop")]]
        await client.stream_text("plain follow-up")
        assert CACHE_EPHEMERAL_KEY not in live_msg.metadata
        assert _CACHE_EPHEMERAL_LIVE_FRAMES_KEY not in live_msg.metadata
        wire_plain = recorded_requests[1]
        assert _bp2_contents(wire_plain) == [
            [{"type": "text", "text": "plain follow-up", "cache_control": {"type": "ephemeral"}}]
        ]

        # 3) Explicit user photo (not live) stays durable and receives BP2 immediately.
        client.script = [[_text("nice photo"), _text("", "stop")]]
        await client.stream_text(
            "check my photo",
            turn_images=[_png_b64(4, 4)],
            turn_image_user_flags=(True,),
        )
        photo_msg = client._conversation_history[-2]
        assert CACHE_EPHEMERAL_KEY not in photo_msg.metadata
        wire_photo = recorded_requests[2]
        assert _bp2_contents(wire_photo) == [wire_photo[-1]["content"]]
        assert wire_photo[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}

        # 4) Live frame + history_replacement_text: stays ephemeral after text replacement until next turn strips live pixels.
        client.script = [[_text("doc+screen reply"), _text("", "stop")]]
        await client.stream_text(
            "Long doc prompt",
            history_replacement_text="short summary",
            turn_images=[_png_b64(4, 4)],
            turn_source="screen",
            turn_source_count=1,
            turn_image_user_flags=(False,),
        )
        combo_msg = client._conversation_history[-2]
        assert combo_msg.metadata.get(CACHE_EPHEMERAL_KEY) is True
        assert combo_msg.metadata.get(_CACHE_EPHEMERAL_LIVE_FRAMES_KEY) is True

        # Follow-up strips live frames from combo_msg and restores its durability for prompt_ephemeral.
        client.script = [[_text("after strip"), _text("", "stop")]]
        assert await client.prompt_ephemeral("ephemeral probe") is True
        assert CACHE_EPHEMERAL_KEY not in combo_msg.metadata
        assert _CACHE_EPHEMERAL_LIVE_FRAMES_KEY not in combo_msg.metadata
        wire_after_combo_strip = recorded_requests[4]
        assert _bp2_contents(wire_after_combo_strip) == [wire_after_combo_strip[-3]["content"]]

        # 5) Explicit cache_ephemeral=True + live frame preserves CACHE_EPHEMERAL_KEY even after live pixels are stripped.
        client.script = [[_text("visit live"), _text("", "stop")]]
        await client.stream_text(
            "disposable screen prompt",
            turn_images=[_png_b64(4, 4)],
            turn_source="screen",
            turn_source_count=1,
            turn_image_user_flags=(False,),
            cache_ephemeral=True,
        )
        explicit_live_msg = client._conversation_history[-2]
        assert explicit_live_msg.metadata.get(_CACHE_EPHEMERAL_CALLER_KEY) is True
        client._strip_answered_live_frames()
        assert _CACHE_EPHEMERAL_LIVE_FRAMES_KEY not in explicit_live_msg.metadata
        assert explicit_live_msg.metadata.get(CACHE_EPHEMERAL_KEY) is True
    finally:
        real_llm.close()
        await client.close()


@pytest.mark.asyncio
async def test_evicting_active_live_frame_turn_transfers_history_replacement_cleanup(monkeypatch) -> None:
    """Evicting an in-flight turn transfers history_replacement_text & ephemeral cleanup ownership."""
    from main_logic.omni_offline_client._media import (
        _CACHE_EPHEMERAL_HISTORY_REPLACE_KEY,
        _CACHE_EPHEMERAL_LIVE_FRAMES_KEY,
    )
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.image_history import image_count
    from utils.llm_client import CACHE_EPHEMERAL_KEY, ChatOpenAI

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    recorded_requests: list[list[dict]] = []
    monkeypatch.setattr(
        "main_logic.omni_offline_client._streaming.fit_images_to_turn_budget",
        AsyncMock(side_effect=lambda imgs, _limit: (list(imgs), {})),
    )

    def _bp2_contents(wire: list[dict]) -> list:
        return [
            m["content"]
            for m in wire[1:]
            if isinstance(m.get("content"), list)
            and any(isinstance(part, dict) and "cache_control" in part for part in m["content"])
        ]

    client = _client("openai")
    real_llm = ChatOpenAI(
        model="qwen3.8-flash",
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        orig_astream = client.llm.astream

        async def _inspect_astream(messages, **overrides):
            recorded_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _inspect_astream
        client.script = [
            [_text("reply B"), _text("", "stop")],
            [_text("reply C"), _text("", "stop")],
            [_text("reply A"), _text("", "stop")],
            [_text("reply probe"), _text("", "stop")],
        ]

        paused = asyncio.Event()
        release = asyncio.Event()
        task_a: asyncio.Task | None = None

        async def _pause_turn_a(_transcript: str) -> None:
            paused.set()
            await release.wait()

        task_a = asyncio.create_task(
            client.stream_text(
                "Full scaffold prompt A",
                history_replacement_text="short A",
                turn_images=[_png_b64(4, 4)],
                turn_source="screen",
                turn_source_count=1,
                turn_image_user_flags=(False,),
                input_transcript_callback=_pause_turn_a,
                turn_context=SimpleNamespace(ephemeral=None, resident=None, memory_ids=("mem-evicted-a",)),
            )
        )
        paused_waiter = asyncio.create_task(paused.wait())
        try:
            done, _ = await asyncio.wait(
                {paused_waiter, task_a},
                timeout=5.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task_a in done:
                task_a.result()
                pytest.fail("task_a finished before reaching transcript checkpoint")
            assert paused_waiter in done, "timed out waiting for task_a checkpoint"
        finally:
            if not paused_waiter.done():
                paused_waiter.cancel()
            await asyncio.gather(paused_waiter, return_exceptions=True)

        a_idx = 1
        original_a = client._conversation_history[a_idx]
        assert original_a.metadata.get(_CACHE_EPHEMERAL_LIVE_FRAMES_KEY) is True
        assert original_a.metadata.get(_CACHE_EPHEMERAL_HISTORY_REPLACE_KEY) is True
        assert original_a.metadata.get(CACHE_EPHEMERAL_KEY) is True

        # Two user-photo turns trigger _evict_old_images(keep_turns=2) and evict Turn A while paused.
        await client.stream_text("photo B", turn_images=[_png_b64(4, 4)], turn_image_user_flags=(True,))
        await client.stream_text("photo C", turn_images=[_png_b64(4, 4)], turn_image_user_flags=(True,))

        evicted_a = client._conversation_history[a_idx]
        assert evicted_a is not original_a
        assert image_count(evicted_a.content) == 0
        assert _CACHE_EPHEMERAL_LIVE_FRAMES_KEY not in evicted_a.metadata
        assert evicted_a.metadata.get(_CACHE_EPHEMERAL_HISTORY_REPLACE_KEY) is True
        assert evicted_a.metadata.get(CACHE_EPHEMERAL_KEY) is True
        assert client._in_flight_user_messages[task_a] is evicted_a

        release.set()
        await task_a

        final_a = client._conversation_history[a_idx]
        assert "Full scaffold prompt A" not in str(final_a.content)
        assert "short A" in str(final_a.content)
        assert "Historical image attachment record" in str(final_a.content)
        assert CACHE_EPHEMERAL_KEY not in final_a.metadata
        assert _CACHE_EPHEMERAL_HISTORY_REPLACE_KEY not in final_a.metadata
        assert _CACHE_EPHEMERAL_LIVE_FRAMES_KEY not in final_a.metadata
        assert client._active_user_message_refs == {}
        assert "mem-evicted-a" in client.excluded_turn_context_memory_ids()

        assert await client.prompt_ephemeral("ephemeral check") is True
        wire_after = recorded_requests[-1]
        bp2_texts = " ".join(
            part.get("text", "")
            for content in _bp2_contents(wire_after)
            for part in content
            if isinstance(part, dict)
        )
        assert "photo C" in bp2_texts
    finally:
        release.set()
        if task_a is not None:
            if not task_a.done():
                task_a.cancel()
            await asyncio.gather(task_a, return_exceptions=True)
        real_llm.close()
        await client.close()


@pytest.mark.parametrize("exc_cls", [RuntimeError, asyncio.CancelledError])
@pytest.mark.asyncio
async def test_input_transcript_callback_failure_cleans_up_history_replacement_and_ephemeral_mark(exc_cls) -> None:
    """Callback failure/cancellation after append still finalizes history replacement and auto ephemeral mark."""
    from main_logic.omni_offline_client._media import (
        _CACHE_EPHEMERAL_CALLER_KEY,
        _CACHE_EPHEMERAL_HISTORY_REPLACE_KEY,
    )
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.llm_client import AIMessage, CACHE_EPHEMERAL_KEY, ChatOpenAI, HumanMessage

    dashscope_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    recorded_requests: list[list[dict]] = []
    client = _client("openai")
    real_llm = ChatOpenAI(
        model="qwen3.8-flash",
        base_url=dashscope_url,
        api_protocol="qwen",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=True,
    )
    try:
        orig_astream = client.llm.astream

        async def _inspect_astream(messages, **overrides):
            recorded_requests.append(real_llm._params(messages)["messages"])
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _inspect_astream
        client._conversation_history.extend(
            [
                HumanMessage(content="earlier durable"),
                AIMessage(content="earlier answer"),
            ]
        )

        async def _failing_callback(_transcript: str) -> None:
            raise exc_cls("transcript sink failed")

        with pytest.raises(exc_cls):
            await client.stream_text(
                "Full dropped document body",
                history_replacement_text="short summary",
                input_transcript_callback=_failing_callback,
            )

        assert recorded_requests == []
        replaced_msg = client._conversation_history[-1]
        assert replaced_msg.content == "short summary"
        assert "Full dropped document body" not in str(client._conversation_history)
        assert CACHE_EPHEMERAL_KEY not in replaced_msg.metadata
        assert _CACHE_EPHEMERAL_HISTORY_REPLACE_KEY not in replaced_msg.metadata
        assert client._active_user_message_refs == {}
        assert client._in_flight_user_messages == {}

        client.script = [[_text("ephemeral ok"), _text("", "stop")]]
        assert await client.prompt_ephemeral("ephemeral check") is True
        wire_next = recorded_requests[-1]
        bp2_next = [
            m["content"]
            for m in wire_next[1:]
            if isinstance(m.get("content"), list)
            and any(isinstance(part, dict) and "cache_control" in part for part in m["content"])
        ]
        assert bp2_next == [
            [{"type": "text", "text": "short summary", "cache_control": {"type": "ephemeral"}}]
        ]

        # Explicit cache_ephemeral=True + failing callback still swaps text & keeps caller ephemeral mark.
        with pytest.raises(exc_cls):
            await client.stream_text(
                "Full explicit body",
                history_replacement_text="short explicit",
                cache_ephemeral=True,
                input_transcript_callback=_failing_callback,
            )
        explicit_msg = client._conversation_history[-1]
        assert explicit_msg.content == "short explicit"
        assert _CACHE_EPHEMERAL_HISTORY_REPLACE_KEY not in explicit_msg.metadata
        assert explicit_msg.metadata.get(_CACHE_EPHEMERAL_CALLER_KEY) is True
        assert explicit_msg.metadata.get(CACHE_EPHEMERAL_KEY) is True
    finally:
        real_llm.close()
        await client.close()


@pytest.mark.asyncio
async def test_post_send_eviction_still_publishes_sent_user_photo_to_frame_bus(monkeypatch) -> None:
    """User photo evicted after request snapshot is sent still publishes to frame bus on first chunk."""
    from main_logic.omni_offline_client._media import _FRAME_SOURCE_USER
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from utils.image_history import image_count

    monkeypatch.setattr(
        "main_logic.omni_offline_client._streaming.fit_images_to_turn_budget",
        AsyncMock(side_effect=lambda imgs, _limit: (list(imgs), {})),
    )

    client = _client("openai")
    photo_a = _png_b64(4, 4)
    sending = asyncio.Event()
    release_first_chunk = asyncio.Event()
    task_a: asyncio.Task | None = None
    try:
        orig_astream = client.llm.astream

        async def _gated_astream(messages, **overrides):
            sending.set()
            await release_first_chunk.wait()
            async for chunk in orig_astream(messages, **overrides):
                yield chunk

        client.llm.astream = _gated_astream
        client.script = [[_text("saw photo A"), _text("", "stop")]]

        task_a = asyncio.create_task(
            client.stream_text(
                "photo A",
                turn_images=[photo_a],
                turn_image_user_flags=(True,),
                turn_id="turn-a",
            )
        )
        sending_waiter = asyncio.create_task(sending.wait())
        try:
            done, _ = await asyncio.wait(
                {sending_waiter, task_a},
                timeout=5.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task_a in done:
                task_a.result()
                pytest.fail("task_a finished before reaching provider stream")
            assert sending_waiter in done, "timed out waiting for task_a provider call"
        finally:
            if not sending_waiter.done():
                sending_waiter.cancel()
            await asyncio.gather(sending_waiter, return_exceptions=True)

        async def _fail_transcript(_transcript: str) -> None:
            raise RuntimeError("abort before provider")

        for label in ("photo B", "photo C"):
            with pytest.raises(RuntimeError, match="abort before provider"):
                await client.stream_text(
                    label,
                    turn_images=[_png_b64(4, 4)],
                    turn_image_user_flags=(True,),
                    input_transcript_callback=_fail_transcript,
                )

        # Turn A's history message has now been evicted to a pixel-less receipt before its first chunk arrives.
        assert image_count(client._conversation_history[1].content) == 0

        release_first_chunk.set()
        await task_a

        client._publish_provider_frames.assert_called_once_with(
            [photo_a],
            [_FRAME_SOURCE_USER],
            turn_id="turn-a",
        )
    finally:
        release_first_chunk.set()
        if task_a is not None:
            if not task_a.done():
                task_a.cancel()
            await asyncio.gather(task_a, return_exceptions=True)
        await client.close()


# ---------------------------------------------------------------------------
# 5. nekopower runtime model + usage_from_metadata
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nekopower_runtime_provider_keeps_implicit_cache_and_parses_dashscope_cache_write() -> None:
    """LLMClientProvider keeps DashScope on implicit cache while parsing cache_creation_input_tokens."""
    from nekopower.runtime.model import LLMClientProvider, usage_from_metadata
    from nekopower.runtime.protocol import ModelConfig

    provider = LLMClientProvider(
        ModelConfig(
            model="qwen3.8-flash",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key="k",
        )
    )
    client = await provider._create_client()
    try:
        assert client.enable_cache_control is False
        assert client.cache_conversation is False
        assert client._aclient.default_headers.get("x-dashscope-session-cache") == "enable"
    finally:
        await client.aclose()

    usage = usage_from_metadata(
        {
            "prompt_tokens": 2000,
            "completion_tokens": 50,
            "total_tokens": 2050,
            "prompt_tokens_details": {
                "cached_tokens": 1200,
                "cache_creation_input_tokens": 300,
            },
        }
    )
    assert usage.cache_read == 1200
    assert usage.cache_write == 300
    assert usage.input == 500
    assert usage.output == 50


# ---------------------------------------------------------------------------
# 6. nekopower dsh forwarder
# ---------------------------------------------------------------------------


def test_dsh_forward_prepare_request_preserves_headers_without_body_injection() -> None:
    """prepare_request keeps DashScope headers and developer->system normalization without body mutation."""
    from nekopower.dsh.forward import prepare_request
    from nekopower.runtime.protocol import ModelConfig

    payload = {
        "model": "slot-0",
        "messages": [
            {"role": "developer", "content": "System rules"},
            {"role": "user", "content": "Step 1"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "t1", "content": "file body"},
        ],
        "stream": True,
        "max_completion_tokens": 2048,
    }

    for url in (
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
    ):
        _url, headers, body = prepare_request(
            payload,
            ModelConfig(model="qwen3.8-flash", base_url=url, api_key="k", api_protocol=_PROVIDER_OF[url]),
        )
        assert headers["x-dashscope-session-cache"] == "enable"
        assert body["messages"][0] == {"role": "system", "content": "System rules"}
        assert body["messages"][1] == {"role": "user", "content": "Step 1"}
        assert body["messages"][2]["content"] == ""
        assert body["messages"][3]["content"] == "file body"

    for url, model in (
        ("https://api.anthropic.com/v1", "claude-sonnet-4-6"),
        ("https://api.deepseek.com/v1", "m"),
        ("https://api.openai.com/v1", "m"),
        ("http://127.0.0.1:11434/v1", "m"),
    ):
        _url, _headers, body = prepare_request(
            payload,
            ModelConfig(model=model, base_url=url, api_key="k"),
        )
        assert body["messages"][0] == {"role": "system", "content": "System rules"}
        assert body["messages"][1] == {"role": "user", "content": "Step 1"}


# ---------------------------------------------------------------------------
# 7. Theater numeric_v2_prompt_cache + numeric_v2_actor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_theater_prompt_cache_marks_transient_message_and_actor_opts_in(monkeypatch) -> None:
    """cache_ordered_messages isolates transient turns and Actor sets explicit_cache only when ordered & non-suggestion."""
    from services.theater import numeric_v2_actor as actor_mod
    from services.theater.numeric_v2_prompt_cache import cache_ordered_messages
    from services.theater.numeric_v2_prompt_mark import theater_system_message
    from utils.llm_client import CACHE_EPHEMERAL_KEY, ChatOpenAI, HumanMessage

    ordered = cache_ordered_messages(
        [
            theater_system_message(
                "Static guide\n"
                "======以下为本轮玩家动作结果投影======\n{\"action\": \"wave\"}\n======以上为本轮玩家动作结果投影======"
            ),
            HumanMessage(content="Hello there"),
        ]
    )
    assert ordered[-1].metadata.get(CACHE_EPHEMERAL_KEY) is True

    # BP1-only client (matching NumericV2Actor's configuration) leaves user messages untouched.
    client = ChatOpenAI(
        model="qwen3.8-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="k",
        enable_cache_control=True,
        cache_conversation=False,
    )
    try:
        wire = client._params(ordered)["messages"]
        assert wire[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
        assert wire[1]["content"] == "Hello there"
        assert isinstance(wire[2]["content"], str)
    finally:
        client.close()

    class _StopAfterCreate(BaseException):
        pass

    captured: list[dict] = []

    class _DummyActorClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

    async def _fake_create_chat_llm_async(*args, **kwargs):
        captured.append(kwargs)
        return _DummyActorClient()

    async def _stop_invoke(*_args, **_kwargs):
        raise _StopAfterCreate()

    monkeypatch.setattr(actor_mod, "_model_config", AsyncMock(return_value={
        "model": "qwen3.8-flash",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "k",
        "provider_type": "openai_compatible",
    }))
    monkeypatch.setattr(actor_mod, "_ensure_actor_messages_fit", lambda msgs, **_kw: msgs)
    monkeypatch.setattr(actor_mod, "create_chat_llm_async", _fake_create_chat_llm_async)
    monkeypatch.setattr(actor_mod, "invoke_with_usage", _stop_invoke)

    actor = actor_mod.NumericV2Actor.__new__(actor_mod.NumericV2Actor)
    actor.config_manager = object()
    actor.provider_call_count = 0

    sample_msgs = [
        theater_system_message("Static rules"),
        HumanMessage(content="hi"),
    ]

    # 1) Optimized cache-ordered normal turn: BP1 only (explicit_cache=True, no cache_conversation).
    monkeypatch.setattr(actor_mod, "optimized_turn_enabled", lambda: True)
    with pytest.raises(_StopAfterCreate):
        await actor._invoke(sample_msgs)
    assert captured[-1]["explicit_cache"] is True
    assert not captured[-1].get("cache_conversation", False)

    # 2) Suggestion / transition-suggestion one-shot fills stay on implicit cache even when optimized_turn is enabled.
    with pytest.raises(_StopAfterCreate):
        await actor._invoke(sample_msgs, suggestions_only=True)
    assert captured[-1]["explicit_cache"] is False
    assert not captured[-1].get("cache_conversation", False)

    with pytest.raises(_StopAfterCreate):
        await actor._invoke(sample_msgs, transition_suggestions_only=True)
    assert captured[-1]["explicit_cache"] is False
    assert not captured[-1].get("cache_conversation", False)

    # 3) When optimized_turn is disabled, Actor keeps implicit caching too.
    monkeypatch.setattr(actor_mod, "optimized_turn_enabled", lambda: False)
    with pytest.raises(_StopAfterCreate):
        await actor._invoke(sample_msgs)
    assert captured[-1]["explicit_cache"] is False
    assert not captured[-1].get("cache_conversation", False)


# ---------------------------------------------------------------------------
# 8. TokenTracker cache_write_tokens observability & backward compatibility
# ---------------------------------------------------------------------------


def test_token_tracker_records_merges_and_validates_cache_write_tokens(tmp_path, monkeypatch) -> None:
    """TokenTracker extracts, accumulates, and stays backward-compatible with legacy stats."""
    from utils import token_tracker as tt
    from utils.token_tracker import recording as recording_mod
    from utils.token_tracker import reporting as reporting_mod
    from utils.token_tracker._shared import _merge_day_stats
    from utils.token_tracker.reporting import _is_valid_day_stats

    # Extraction checks nested OpenAI/DashScope details and Anthropic top-level fields.
    assert tt._extract_cache_write_tokens({
        "prompt_tokens_details": {"cached_tokens": 500, "cache_creation_input_tokens": 250}
    }) == 250
    assert tt._extract_cache_write_tokens({"cache_creation_input_tokens": 120}) == 120
    assert tt._extract_cache_write_tokens({"cache_creation_input_tokens": True}) == 0
    assert tt._extract_cache_write_tokens({"cache_creation_input_tokens": -5}) == 0
    assert tt._extract_cache_write_tokens({}) == 0

    # Hook dispatch forwards cache_write_tokens only when > 0.
    rec_mock = MagicMock()
    with patch.object(tt.TokenTracker, "get_instance", return_value=SimpleNamespace(record=rec_mock)):
        tt._record_usage_from_response(
            SimpleNamespace(
                model="qwen3.8-flash",
                usage={
                    "prompt_tokens": 1500,
                    "completion_tokens": 50,
                    "total_tokens": 1550,
                    "prompt_tokens_details": {
                        "cached_tokens": 1000,
                        "cache_creation_input_tokens": 400,
                    },
                },
            ),
            "conversation",
        )
    rec_mock.assert_called_once_with(
        model="qwen3.8-flash",
        prompt_tokens=1500,
        completion_tokens=50,
        total_tokens=1550,
        cached_tokens=1000,
        call_type="conversation",
        success=True,
        cache_write_tokens=400,
    )

    # Pin date and monotonically increasing timestamps before any record() call so
    # Windows coarse timer resolution and midnight rollover never collide in _dedupe_records.
    class _FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return date(2026, 11, 29)

    ticks = iter([1_700_000_001.0 + i for i in range(16)])
    monkeypatch.setattr(recording_mod, "date", _FixedDate)
    monkeypatch.setattr(reporting_mod, "date", _FixedDate)
    monkeypatch.setattr(recording_mod, "time", SimpleNamespace(time=lambda: next(ticks)))

    # Full TokenTracker persistence & merging.
    monkeypatch.setattr(tt, "get_config_manager", lambda: SimpleNamespace(config_dir=tmp_path))
    tracker = tt.TokenTracker()
    atexit.unregister(tracker._atexit_save)
    tracker.record(
        "qwen3.8-flash",
        1500,
        50,
        1550,
        1000,
        "conversation",
        cache_write_tokens=400,
    )
    tracker.record(
        "qwen3.8-flash",
        1500,
        50,
        1550,
        1400,
        "conversation",
        cache_write_tokens=100,
    )

    today_key = "2026-11-29"
    today_stats = tracker.get_today_stats()["stats"]
    assert today_stats["cached_tokens"] == 2400
    assert today_stats["cache_write_tokens"] == 500
    assert today_stats["by_model"]["qwen3.8-flash"]["cache_write_tokens"] == 500
    assert today_stats["by_call_type"]["conversation"]["cache_write_tokens"] == 500

    all_stats = tracker.get_stats(days=1)
    assert all_stats["daily_stats"][today_key]["cache_write_tokens"] == 500
    assert [r["cwr"] for r in all_stats["recent_records"]] == [400, 100]
    assert _is_valid_day_stats(today_stats) is True

    # Reload from disk into a fresh TokenTracker instance to verify persistence of cwr and daily sum.
    monkeypatch.setattr(tracker, "_report_to_server", lambda *_a, **_kw: None)
    tracker.save()
    reloaded = tt.TokenTracker()
    atexit.unregister(reloaded._atexit_save)
    reloaded_stats = reloaded.get_stats(days=1)
    assert reloaded_stats["daily_stats"][today_key]["cache_write_tokens"] == 500
    assert [r["cwr"] for r in reloaded_stats["recent_records"]] == [400, 100]

    # Backward compatibility with legacy on-disk day/bucket dicts lacking cache_write_tokens.
    legacy_day = {
        "total_prompt_tokens": 100,
        "total_completion_tokens": 10,
        "total_tokens": 110,
        "cached_tokens": 50,
        "total_prompt_chars": 0,
        "call_count": 1,
        "error_count": 0,
        "by_model": {
            "qwen3.8-flash": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
                "cached_tokens": 50,
                "prompt_chars": 0,
                "call_count": 1,
            }
        },
        "by_call_type": {
            "conversation": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
                "cached_tokens": 50,
                "prompt_chars": 0,
                "call_count": 1,
            }
        },
    }
    _merge_day_stats(legacy_day, today_stats)
    assert legacy_day["cache_write_tokens"] == 500
    assert legacy_day["by_model"]["qwen3.8-flash"]["cache_write_tokens"] == 500
    assert _is_valid_day_stats(legacy_day) is True

    bad_day = dict(today_stats, cache_write_tokens=True)
    assert _is_valid_day_stats(bad_day) is False


@pytest.mark.unit
def test_all_providers_cache_config_and_min_tokens():
    """Verify every registered cache provider entry carries required metadata."""
    from config.providers import CACHE_PROVIDERS as PROVIDER_CACHE_CONFIG

    for config in PROVIDER_CACHE_CONFIG.values():
        assert config.get("name") and config.get("cache_mode")
        min_tokens = config["min_cache_tokens"]
        assert isinstance(min_tokens, int) and min_tokens > 0, (
            f"{config['name']}: invalid min_cache_tokens {min_tokens}"
        )


@pytest.mark.unit
def test_cache_cost_calculation_all_providers():
    """Verify modeled cache savings stay bounded across every cache mode."""
    from config.providers import CACHE_PROVIDERS as PROVIDER_CACHE_CONFIG

    prompt_tokens = 10000
    cached_tokens = 9000
    input_price = 0.001
    miss_tokens = prompt_tokens - cached_tokens
    session_turns = 10
    for config in PROVIDER_CACHE_CONFIG.values():
        cache_price = config["cache_price"]
        creation_price = config["creation_price"]
        if config["cache_mode"] in ("session", "explicit"):
            assert creation_price >= 1.0, (
                f"{config['name']}: creation_price {creation_price} < 1.0"
            )
            write_turn_cost = (cached_tokens / 1000) * input_price * creation_price + (miss_tokens / 1000) * input_price
            read_turn_cost = (cached_tokens / 1000) * input_price * cache_price + (miss_tokens / 1000) * input_price
            total_cost = (write_turn_cost + (session_turns - 1) * read_turn_cost) / session_turns
        elif config["cache_mode"] == "upstream":
            total_cost = (cached_tokens / 1000) * input_price * 0.10 + (miss_tokens / 1000) * input_price
        else:
            total_cost = (cached_tokens / 1000) * input_price * cache_price + (miss_tokens / 1000) * input_price
        no_cache_cost = (prompt_tokens / 1000) * input_price
        savings = no_cache_cost - total_cost
        savings_pct = (savings / no_cache_cost) * 100
        assert savings >= 0, f"{config['name']}: negative savings {savings}"
        assert 0 <= savings_pct <= 100, f"{config['name']}: savings_pct {savings_pct}% out of range"


@pytest.mark.unit
def test_provider_cache_dialect_compatibility():
    """Verify cache provider dialect lookup and requires_body_flag registry."""
    from config.providers import (
        CACHE_PROVIDERS as PROVIDER_CACHE_CONFIG,
        DIALECT_CACHE_PROVIDER,
        get_cache_kwargs,
    )

    dialect_of = {}
    for dialect_key, provider_key in DIALECT_CACHE_PROVIDER.items():
        assert provider_key in PROVIDER_CACHE_CONFIG, (
            f"dialect {dialect_key!r} references unknown cache provider {provider_key!r}"
        )
        dialect_of.setdefault(provider_key, dialect_key)

    body_flag_providers = [
        name
        for name, c in PROVIDER_CACHE_CONFIG.items()
        if name in dialect_of
        and get_cache_kwargs(
            dialect_of[name],
            model="qwen3.8-flash" if c.get("body_flag_model_prefixes") else None,
        )["enable_cache_control"]
    ]
    expected_body_flag = [
        name for name, c in PROVIDER_CACHE_CONFIG.items() if name in dialect_of and c["requires_body_flag"]
    ]
    assert body_flag_providers == expected_body_flag
    expected_body_flag_set = {
        "anthropic",
        "qwen",
        "qwen_intl",
        "qwen_us",
        "qwen_coding_intl",
        "qwen_token_plan",
        "qwen_token_plan_intl",
    }
    assert {name for name, c in PROVIDER_CACHE_CONFIG.items() if c["requires_body_flag"]} == expected_body_flag_set
    assert set(body_flag_providers) == expected_body_flag_set & set(dialect_of)


@pytest.mark.unit
def test_body_flag_drives_enable_cache_control_orthogonally():
    """Verify requires_body_flag sets enable_cache_control independently of requires_header."""
    from config.providers import (
        CACHE_PROVIDERS,
        DIALECT_CACHE_PROVIDER,
        CacheProviderConfig,
        get_cache_kwargs,
    )

    fake = CacheProviderConfig(
        provider_id="anthropic_test",
        name="Anthropic (test)",
        base_url="https://anthropic-test.example/v1",
        base_url_pattern="anthropic-test.example",
        cache_mode="auto",
        requires_header=True,
        requires_body_flag=True,
        header_name="x-test-cache",
        header_value="on",
    )
    CACHE_PROVIDERS["anthropic_test"] = fake
    DIALECT_CACHE_PROVIDER["anthropic_test"] = "anthropic_test"
    try:
        kw = get_cache_kwargs("anthropic_test")
        assert kw["enable_cache_control"] is True
        assert kw["default_headers"] == {"x-test-cache": "on"}
    finally:
        del CACHE_PROVIDERS["anthropic_test"]
        del DIALECT_CACHE_PROVIDER["anthropic_test"]
