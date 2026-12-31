"""Provider-specific request shaping is looked up by the chosen provider, not the address.

Every built-in text slot (named providers, assist / follow chains, subscription
plans) carries its provider key as the request dialect (``api_protocol``), and
``config.providers`` looks its special behaviour up by that key. Before, the
same behaviour was found by matching the request URL; those address rules now
live in ``utils.config_manager.legacy_endpoint_dialect`` (config migration and
these tests only).

The anti-regression tests below compare, for every built-in provider key and
each of its profile URLs (regional variants and subscription plans included),
every registered model (plus router-prefixed ids) and every request-shaping
helper, the dialect lookup with the address lookup the code did before. The
``_legacy_*`` helpers are verbatim copies of the pre-dialect helper bodies,
driven by the moved address resolvers.

All data is synthetic; no network calls are made.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '../../')))

from config import providers as P
from config.providers import (
    MODELS_EXTRA_BODY_MAP,
    MODELS_FOCUS_EXTRA_BODY_MAP,
    clamp_reasoning_effort,
)
from utils.config_manager import legacy_endpoint_dialect as L

REPO = Path(__file__).resolve().parents[2]
MESSAGES = [{'role': 'system', 'content': 'Synthetic system prompt'},
            {'role': 'user', 'content': 'Synthetic test'}]
CAP = 777


# ---------------------------------------------------------------------------
# The pre-dialect helpers (bodies copied from config/providers.py before PR2)
# ---------------------------------------------------------------------------

def _legacy_resolve_router_model(model: str, base_url: str | None) -> str:
    config = L.legacy_router_reasoning_config(base_url)
    if config is None or not model or model in MODELS_EXTRA_BODY_MAP:
        return model
    for prefix in config.strip_prefixes:
        if model.startswith(prefix):
            upstream = model[len(prefix):]
            if config.dotted_versions:
                upstream = upstream.replace(".", "-")
            upstream = config.model_aliases.get(upstream, upstream)
            if upstream in MODELS_EXTRA_BODY_MAP:
                return upstream
    return model


def _legacy_get_extra_body(model: str, base_url: str | None = None) -> dict | None:
    if not model:
        return None
    return MODELS_EXTRA_BODY_MAP.get(_legacy_resolve_router_model(model, base_url), {})


def _legacy_get_agent_extra_body(model: str, base_url: str | None = None) -> dict | None:
    if not P.AGENT_USE_EXTRA_BODY:
        return None
    return _legacy_get_extra_body(model, base_url)


def _legacy_focus_extra_body(model: str, base_url: str | None = None) -> dict | None:
    if not model:
        return None
    enabled = MODELS_FOCUS_EXTRA_BODY_MAP.get(_legacy_resolve_router_model(model, base_url))
    return copy.deepcopy(enabled) if enabled else None


def _legacy_rewrite_router_reasoning(base_url, model, extra_body):
    config = L.legacy_router_reasoning_config(base_url)
    if config is None or not extra_body:
        return extra_body, None
    effort = None
    if config.reasoning_to_top_level:
        reasoning = extra_body.get("reasoning")
        if isinstance(reasoning, dict) and set(reasoning) == {"effort"}:
            extra_body = dict(extra_body)
            extra_body.pop("reasoning")
            effort = extra_body.pop("reasoning_effort", reasoning["effort"])
    efforts = config.efforts.get(model)
    if efforts:
        upstream = _legacy_resolve_router_model(model, base_url)
        forms = (
            (MODELS_EXTRA_BODY_MAP.get(upstream), efforts[0]),
            (MODELS_FOCUS_EXTRA_BODY_MAP.get(upstream), efforts[1]),
        )
        for form, form_effort in forms:
            if form and all(k in extra_body and extra_body[k] == v for k, v in form.items()):
                extra_body = {k: v for k, v in extra_body.items() if k not in form}
                if "reasoning_effort" not in extra_body:
                    effort = form_effort
                break
    if effort is None:
        return extra_body, None
    return extra_body, clamp_reasoning_effort(model, effort)


def _legacy_memory_thinking_extra_body(base_url: str | None, output_cap: int) -> dict | None:
    provider = L.legacy_resolve_cache_provider(base_url)
    body = provider.memory_thinking_extra_body if provider is not None else None
    if not body:
        return None
    body = copy.deepcopy(body)
    if "thinking_budget" in body:
        body["thinking_budget"] = min(body["thinking_budget"], max(1, output_cap // 2))
    return body


def _legacy_get_cache_kwargs(base_url: str | None, model: str | None = None) -> dict[str, Any]:
    provider, host_matched = L.legacy_cache_provider_with_match(base_url)
    if provider is None:
        return {"default_headers": {}, "enable_cache_control": False}
    headers: dict[str, str] = {}
    if provider.requires_header and provider.header_name is not None:
        headers[provider.header_name] = provider.header_value or ""
    return {
        "default_headers": headers,
        "enable_cache_control": host_matched and provider.supports_body_cache_for_model(model),
    }


def _legacy_get_token_limit_field(base_url: str | None) -> str:
    provider = L.legacy_resolve_cache_provider(base_url)
    if provider is None:
        return "max_completion_tokens"
    return provider.token_limit_field


def _legacy_openai_token_limit_field(base_url: str | None) -> str:
    """ChatOpenAI._token_limit_field before PR2 (substring Anthropic check first)."""
    if L.legacy_mentions_anthropic_host(base_url):
        return "max_tokens"
    return _legacy_get_token_limit_field(base_url)


# ---------------------------------------------------------------------------
# Every built-in provider key and the URLs its requests go to
# ---------------------------------------------------------------------------

def _builtin_targets() -> list[tuple[str, str, str]]:
    """(dialect, url, provider_type) for every built-in text endpoint."""
    raw = json.loads((REPO / 'config/api_providers.json').read_text(encoding='utf-8'))
    targets: list[tuple[str, str, str]] = []

    def add(key: str, url: Any, provider_type: str) -> None:
        url = str(url or '').strip()
        if url and (key, url, provider_type) not in targets:
            targets.append((key, url, provider_type))

    for key, profile in raw['assist_api_providers'].items():
        if key.startswith('_') or not isinstance(profile, dict):
            continue
        provider_type = str(profile.get('provider_type') or 'openai_compatible')
        for field in ('openrouter_url', 'token_plan_openrouter_url', 'decision_url'):
            add(key, profile.get(field), provider_type)
        for field in ('openrouter_urls', 'token_plan_openrouter_urls'):
            for url in profile.get(field) or []:
                add(key, url, provider_type)
    # The free route's overseas address (rewritten from lanlan.tech).
    add('free', 'https://www.lanlan.app/text/v1', 'openai_compatible')
    for plan_id, plan in raw['subscription_plans'].items():
        if plan_id.startswith('_') or not isinstance(plan, dict):
            continue
        provider_type = str(plan.get('provider_type') or 'openai_compatible')
        add(plan_id, plan.get('base_url'), provider_type)
        for url in (plan.get('regions') or {}).values():
            add(plan_id, url, provider_type)
    return targets


BUILTIN_TARGETS = _builtin_targets()
OPENAI_COMPAT_TARGETS = [t for t in BUILTIN_TARGETS if t[2] == 'openai_compatible']


def _model_ids() -> list[str]:
    """Every registered id, plus each router's own spellings of them."""
    ids = set(MODELS_EXTRA_BODY_MAP)
    routers = list({id(c): c for c in L.LEGACY_ROUTER_REASONING_BY_HOST.values()}.values())
    for config in routers:
        ids.update(config.efforts)
        for prefix in config.strip_prefixes:
            for model in MODELS_EXTRA_BODY_MAP:
                ids.add(prefix + model)
                if config.dotted_versions:
                    ids.add(prefix + model.replace('-', '.'))
                    ids.add(prefix + model[::-1].replace('-', '.', 1)[::-1])
            for alias in config.model_aliases:
                ids.add(prefix + alias)
    ids.update({'unregistered-model', 'qwen3.8-flash-2026-01-01', 'qwen-long', 'qwen3-asr-flash'})
    return sorted(ids)


MODEL_IDS = _model_ids()

# Registered ids whose thinking form a router that joined after the dialect switch
# replaces: the address lookup has no row for it, so there is nothing to compare.
# test_router_reasoning.py covers these.
POST_SWITCH_EFFORTS = {'quicksilverpro': frozenset(P.QUICKSILVERPRO_REASONING_EFFORT)}


def test_target_inventory_is_complete():
    """The inventory covers the regional / plan variants the dialect tables collapse."""
    urls = {url for _, url, _ in BUILTIN_TARGETS}
    for url in (
        'https://dashscope-us.aliyuncs.com/compatible-mode/v1',
        'https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1',
        'https://coding.dashscope.aliyuncs.com/v1',
        'https://api.z.ai/api/coding/paas/v4',
        'https://api.stepfun.ai/step_plan/v1',
        'https://api.kimi.ai/coding',
        'https://opencode.ai/inference/go/openai/v1',
        'https://ollama.com/v1',
        'https://tokenhub.tencentmaas.com/plan/v3',
        'https://router.requesty.ai/v1',
    ):
        assert url in urls, url
    keys = {key for key, _, _ in BUILTIN_TARGETS}
    assert {'qwen', 'qwen_intl', 'deepseek', 'glm', 'silicon', 'kimi', 'kimi_code', 'claude', 'opper',
            'atlascloud', 'martllm', 'orcarouter', 'requesty', 'bailian_token_plan', 'bailian_coding_plan',
            'glm_coding_plan', 'opencode_go', 'ollama_cloud', 'tencent_token_plan', 'chatgpt'} <= keys
    assert len(MODEL_IDS) > len(MODELS_EXTRA_BODY_MAP)


# ---------------------------------------------------------------------------
# Helper by helper: dialect lookup == address lookup, for every built-in target
# ---------------------------------------------------------------------------

def _mismatches(dialect: str, url: str, *, body_cache: bool = True) -> list[str]:
    """Differences between the dialect lookup and the address lookup.

    ``body_cache=False``: the dialect never enables body-level cache_control
    (the custom dashscope protocol); everything else must match, except the
    bodies GLM-5.3 / 5.4 have on the custom anthropic protocol and a dialect's
    own memory-thinking body, rules the address lookup never had."""
    out: list[str] = []
    own_bodies = P.ANTHROPIC_PROTOCOL_EXTRA_BODY if dialect == P.API_PROTOCOL_ANTHROPIC else {}

    def _legacy_cache(*args, **kwargs):
        kw = _legacy_get_cache_kwargs(*args, **kwargs)
        return kw if body_cache else {**kw, 'enable_cache_control': False}

    def check(label, new, old):
        if new != old:
            out.append(f'{label}: dialect={new!r} address={old!r}')

    check('token_limit_field', P.get_token_limit_field(dialect), _legacy_get_token_limit_field(url))
    for cap in (1, 100, 8192, 20000):
        if dialect not in P.DIALECT_MEMORY_THINKING_EXTRA_BODY:
            check(f'memory_thinking[{cap}]', P.memory_thinking_extra_body(dialect, cap),
                  _legacy_memory_thinking_extra_body(url, cap))
    check('cache_kwargs[no model]', P.get_cache_kwargs(dialect), _legacy_cache(url))
    for model in MODEL_IDS:
        check(f'{model}: cache_kwargs', P.get_cache_kwargs(dialect, model=model),
              _legacy_cache(url, model=model))
        if model in POST_SWITCH_EFFORTS.get(dialect, ()):
            continue
        check(f'{model}: router model', P.resolve_router_model(model, dialect),
              _legacy_resolve_router_model(model, url))
        regular = P.get_extra_body(model, dialect)
        focus = P.focus_extra_body(model, dialect)
        if model not in own_bodies:
            check(f'{model}: extra_body', regular, _legacy_get_extra_body(model, url))
            check(f'{model}: agent extra_body', P.get_agent_extra_body(model, dialect),
                  _legacy_get_agent_extra_body(model, url))
            check(f'{model}: focus extra_body', focus, _legacy_focus_extra_body(model, url))
        for label, body in (('regular', regular), ('focus', focus), ('none', None),
                            ('explicit effort', {**(regular or {}), 'reasoning_effort': 'high'})):
            check(f'{model}: router rewrite[{label}]',
                  P.rewrite_router_reasoning(dialect, model, copy.deepcopy(body)),
                  _legacy_rewrite_router_reasoning(url, model, copy.deepcopy(body)))
    return out


@pytest.mark.unit
@pytest.mark.parametrize('dialect,url,provider_type', BUILTIN_TARGETS)
def test_helpers_match_the_address_lookup(dialect, url, provider_type):
    mismatches = _mismatches(dialect, url)
    assert not mismatches, mismatches[:20]


@pytest.mark.unit
def test_opencode_session_header_is_one_value_per_process():
    """OpenCode Go's session header is made once per process and never copied per lookup."""
    first = P.get_cache_kwargs('opencode_go')['default_headers']['x-opencode-session']
    second = P.get_cache_kwargs('opencode_go')['default_headers']['x-opencode-session']
    assert first == second == P.CACHE_PROVIDERS['opencode_go'].header_value
    assert P.resolve_cache_provider('opencode_go') is P.CACHE_PROVIDERS['opencode_go']
    assert first == _legacy_get_cache_kwargs('https://opencode.ai/inference/go/openai/v1')[
        'default_headers']['x-opencode-session']


@pytest.mark.unit
def test_router_table_rows_are_the_shared_configs():
    """Each dialect row is the same object its host row was (no per-dialect copies)."""
    for dialect, host in (
        ('requesty', 'router.requesty.ai'), ('opper', 'api.opper.ai'),
        ('orcarouter', 'api.orcarouter.ai'), ('atlascloud', 'api.atlascloud.ai'),
        ('martllm', 'api.martllm.com'), ('tencent_token_plan', 'tokenhub.tencentmaas.com'),
        ('ollama_cloud', 'ollama.com'), ('opencode_go', 'opencode.ai'),
    ):
        assert P.ROUTER_REASONING[dialect] is L.LEGACY_ROUTER_REASONING_BY_HOST[host], dialect


# ---------------------------------------------------------------------------
# Custom slots: the protocol values
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.parametrize('protocol,official_url', [
    ('dashscope', 'https://dashscope.aliyuncs.com/compatible-mode/v1'),
    ('dashscope', 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1'),
    ('gemini', 'https://generativelanguage.googleapis.com/v1beta/openai/'),
    ('anthropic', 'https://api.anthropic.com/v1'),
])
def test_custom_protocols_match_the_official_address(protocol, official_url):
    assert P.normalize_api_protocol(protocol) == protocol
    # dashscope: everything the official address got except body-level cache_control.
    mismatches = _mismatches(protocol, official_url, body_cache=protocol != 'dashscope')
    assert not mismatches, mismatches[:20]


@pytest.mark.unit
def test_dashscope_protocol_never_enables_body_cache_but_builtins_keep_it():
    from utils.llm_client import create_chat_llm

    url = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    for model in MODEL_IDS:
        assert P.get_cache_kwargs('dashscope', model=model)['enable_cache_control'] is False, model
    assert P.get_cache_kwargs('dashscope')['default_headers'] == {'x-dashscope-session-cache': 'enable'}
    assert P.memory_thinking_extra_body('dashscope', 8192) == {'thinking_budget': 4096}
    for dialect in ('qwen', 'qwen_intl', 'bailian_token_plan', 'bailian_coding_plan'):
        assert P.get_cache_kwargs(dialect, model='qwen3.8-flash')['enable_cache_control'] is True, dialect
    for dialect, expected in (('dashscope', False), ('qwen', True)):
        llm = create_chat_llm('qwen3.8-flash', url, 'k', provider_type='openai_compatible', api_protocol=dialect,
                              explicit_cache=True, cache_conversation=True)
        try:
            assert llm.enable_cache_control is expected, dialect
            assert _default_headers(llm)['x-dashscope-session-cache'] == 'enable'
        finally:
            llm.close()


@pytest.mark.unit
def test_custom_default_protocol_sends_no_provider_extras():
    """A custom slot with the "" protocol gets nothing provider-specific, whatever its URL."""
    for model in MODEL_IDS:
        assert P.get_cache_kwargs('', model=model) == {'default_headers': {}, 'enable_cache_control': False}
        assert P.resolve_router_model(model, '') == model
        assert P.get_extra_body(model, '') == MODELS_EXTRA_BODY_MAP.get(model, {})
        assert P.rewrite_router_reasoning('', model, {'reasoning': {'effort': 'none'}}) == (
            {'reasoning': {'effort': 'none'}}, None)
    assert P.get_token_limit_field('') == 'max_completion_tokens'
    assert P.memory_thinking_extra_body('', 8192) is None
    assert P.resolve_cache_provider('') is None
    assert P.router_reasoning_config('') is None
    assert P.router_reasoning_config(P.API_PROTOCOL_CHAT_TEMPLATE) is None
    assert P.resolve_cache_provider(P.API_PROTOCOL_CHAT_TEMPLATE) is None


@pytest.mark.unit
def test_custom_default_protocol_on_a_dashscope_url_sends_no_dashscope_header():
    from utils.llm_client import create_chat_llm

    llm = create_chat_llm('qwen3.8-flash', 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'sk-test',
                          provider_type='openai_compatible', api_protocol='', explicit_cache=True)
    try:
        assert llm.enable_cache_control is False
        assert 'x-dashscope-session-cache' not in {k.lower() for k in llm._client.default_headers}
        assert 'max_completion_tokens' in llm._params(MESSAGES, max_completion_tokens=CAP)
    finally:
        llm.close()


@pytest.mark.unit
def test_storage_normalizer_stays_strict_and_runtime_normalizer_keeps_keys():
    for value in ('', 'anthropic', 'gemini', 'dashscope', 'chat_template'):
        assert P.normalize_api_protocol(value.upper()) == value
    for value in ('deepseek', 'qwen_intl', 'claude', 'bogus'):
        assert P.normalize_api_protocol(value) == ''
        assert P.normalize_api_dialect(f' {value.upper()} ') == value


# ---------------------------------------------------------------------------
# End to end: the OpenAI-compatible client's request
# ---------------------------------------------------------------------------

def _default_headers(llm) -> dict[str, str]:
    return {str(k).lower(): v for k, v in dict(llm._client.default_headers).items()}


@pytest.mark.unit
@pytest.mark.parametrize('dialect,url,provider_type', OPENAI_COMPAT_TARGETS)
def test_openai_client_request_matches_the_address_lookup(dialect, url, provider_type):
    from utils.llm_client import create_chat_llm

    problems: list[str] = []
    for model in MODEL_IDS:
        for explicit in (False, True):
            llm = create_chat_llm(model, url, 'sk-test', provider_type=provider_type, api_protocol=dialect,
                                  max_completion_tokens=CAP, explicit_cache=explicit)
            try:
                cache = _legacy_get_cache_kwargs(url, model=model)
                field = _legacy_openai_token_limit_field(url)
                other = 'max_tokens' if field == 'max_completion_tokens' else 'max_completion_tokens'
                if llm.enable_cache_control != (explicit and cache['enable_cache_control']):
                    problems.append(f'{model} explicit={explicit}: cache flag')
                headers = _default_headers(llm)
                for name, value in cache['default_headers'].items():
                    if headers.get(name.lower()) != value:
                        problems.append(f'{model}: header {name}')
                for name in ('x-dashscope-session-cache', 'x-opencode-session', 'x-api-key'):
                    if name in headers and name not in {k.lower() for k in cache['default_headers']}:
                        problems.append(f'{model}: extra header {name}')
                if explicit or model in POST_SWITCH_EFFORTS.get(dialect, ()):
                    continue
                for label, overrides, source in (
                    ('regular', {}, _legacy_get_extra_body(model, url) or None),
                    ('focus', {'extra_body': P.focus_extra_body(model, dialect), 'thinking_on': True},
                     _legacy_focus_extra_body(model, url)),
                ):
                    params = llm._params(MESSAGES, **copy.deepcopy(overrides))
                    body, effort = _legacy_rewrite_router_reasoning(url, model, copy.deepcopy(source))
                    if params.get(field) != CAP or other in params:
                        problems.append(f'{model} {label}: token field {sorted(params)}')
                    if params.get('reasoning_effort') != effort:
                        problems.append(f'{model} {label}: effort {params.get("reasoning_effort")!r} != {effort!r}')
                    if params.get('extra_body') != (body or None):
                        problems.append(f'{model} {label}: extra_body {params.get("extra_body")!r} != {body!r}')
            finally:
                llm.close()
    assert not problems, problems[:20]


# ---------------------------------------------------------------------------
# End to end: the Anthropic client (Claude, Kimi Code)
# ---------------------------------------------------------------------------

ANTHROPIC_TARGETS = [t for t in BUILTIN_TARGETS if t[2] == 'anthropic'] + [
    ('anthropic', 'https://api.anthropic.com/v1', 'anthropic'),
]


@pytest.mark.unit
def test_anthropic_targets_cover_claude_and_kimi_code():
    keys = {key for key, _, _ in ANTHROPIC_TARGETS}
    assert {'claude', 'kimi_code', 'anthropic'} <= keys
    assert len([t for t in ANTHROPIC_TARGETS if t[0] == 'kimi_code']) >= 2


@pytest.mark.unit
@pytest.mark.parametrize('dialect,url,provider_type', ANTHROPIC_TARGETS)
def test_anthropic_client_matches_the_address_lookup(dialect, url, provider_type):
    from utils.llm_client import ChatAnthropic, create_chat_llm
    from utils.llm_client.anthropic_client import _is_anthropic_endpoint

    assert _is_anthropic_endpoint(provider_type=provider_type, dialect=dialect) is \
        L.legacy_is_anthropic_endpoint(url, provider_type)
    # Without the provider type, the dialect alone still picks the Messages API.
    assert _is_anthropic_endpoint(dialect=dialect) is L.legacy_is_anthropic_endpoint(url)
    kimi = L.legacy_is_kimi_code_url(url)
    model = 'kimi-for-coding' if kimi else 'claude-sonnet-5-5'
    for cache_args in ({}, {'explicit_cache': False}, {'explicit_cache': True},
                       {'cache_conversation': True}, {'explicit_cache': True, 'cache_conversation': False}):
        llm = create_chat_llm(model, url, 'sk-test', provider_type=provider_type, api_protocol=dialect,
                              max_completion_tokens=CAP, **cache_args)
        try:
            assert isinstance(llm, ChatAnthropic)
            assert llm.base_url == L.legacy_normalize_anthropic_sdk_base_url(url)
            assert (_default_headers(llm).get('user-agent') == 'claude-code/0.1.0') is kimi
            cache = _legacy_get_cache_kwargs(url, model=model)
            if kimi:
                assert llm.enable_cache_control is cache['enable_cache_control']
            for overrides in ({}, {'explicit_cache': True}, {'cache_conversation': True},
                              {'explicit_cache': False, 'cache_conversation': True}):
                flags = llm._resolve_wanted_cache_flags(dict(overrides))
                if kimi and overrides and not llm.enable_cache_control:
                    assert flags == (False, False), (cache_args, overrides)
            assert llm.extra_body == (_legacy_get_extra_body(model, url) or {})
        finally:
            llm.close()


@pytest.mark.unit
def test_cache_control_probe_skips_only_the_named_claude_provider():
    """Claude (Anthropic's own endpoint) names the field it rejects; Kimi Code and custom gateways
    may not, so they keep the single stripped retry (as any non-official host did before)."""
    from utils.llm_client import create_chat_llm

    class _Rejected(Exception):
        status_code = 400

        def __str__(self):
            return 'invalid request body'

    payload = {'system': [{'type': 'text', 'text': 's', 'cache_control': {'type': 'ephemeral'}}],
               'messages': []}
    for dialect, url, expected in (
        ('claude', 'https://api.anthropic.com/v1', False),
        ('kimi_code', 'https://api.kimi.com/coding', True),
        ('anthropic', 'https://gateway.example.test/v1', True),
    ):
        llm = create_chat_llm('m', url, 'sk', provider_type='anthropic', api_protocol=dialect)
        try:
            assert llm._can_retry_without_cache_control(copy.deepcopy(payload), _Rejected()) is expected, dialect
        finally:
            llm.close()


# ---------------------------------------------------------------------------
# Other provider checks that used the address
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.parametrize('dialect,url,provider_type', BUILTIN_TARGETS)
def test_other_provider_checks_match_the_address_lookup(dialect, url, provider_type):
    from services.theater.numeric_v2_structured_output import response_format_for
    from utils.decision_client.routing import chat_logprobs_usable
    from utils.genai_route import is_native_genai_route

    # Native Gemini route.
    for model in ('gemini-3.5-flash', 'qwen3.8-flash'):
        assert is_native_genai_route(model, url, dialect=dialect) is (
            L.legacy_is_native_genai_url(url) or (not url and 'gemini' in model)), (model, url)
    # DashScope structured output (old rule: https + /compatible-mode/v1 on a DashScope host).
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    host = parts.hostname or ''
    legacy_dashscope = (
        parts.scheme == 'https' and parts.path.rstrip('/').endswith('/compatible-mode/v1')
        and (host in {'dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com', 'dashscope-us.aliyuncs.com'}
             or host.endswith('.maas.aliyuncs.com')))
    for model in ('qwen3.8-flash', 'qwen3.8-max-preview', 'deepseek-v4-flash'):
        cfg = {'model': model, 'base_url': url, 'provider_type': provider_type, 'api_protocol': dialect}
        expected = legacy_dashscope and provider_type != 'anthropic' and model.startswith('qwen3.8')
        assert (response_format_for(cfg, 'n', {}) is not None) is expected, (model, url)
    # Rehost on chat logprobs (old rule: host + base path table).
    legacy_logprob_endpoints = {
        'ark.cn-beijing.volces.com': {'/api/v3'}, 'api.deepseek.com': {'', '/v1'},
        'api.moonshot.cn': {'/v1'}, 'api.stepfun.com': {'/v1'},
    }
    path = parts.path.rstrip('/').lower()
    if path.endswith(('/systemone', '/decisions')):
        return  # A native decision route is never a chat endpoint.
    expected = provider_type not in ('anthropic', 'chatgpt') and path in legacy_logprob_endpoints.get(host, ())
    chat = {'model': 'm', 'base_url': url, 'provider_type': provider_type, 'api_protocol': dialect}
    assert chat_logprobs_usable(chat) is expected, url


@pytest.mark.unit
@pytest.mark.parametrize('url', [
    'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'https://coding.dashscope.aliyuncs.com/v1',
    'https://relay.example.test/dashscope.aliyuncs.com/compatible-mode/v1',
])
def test_custom_dashscope_protocol_never_gets_the_strict_schema(url):
    # Relays and the Coding Plan host never received a strict json_schema; the
    # protocol covers them all, so it sends none (as it sends no body cache_control).
    from services.theater.numeric_v2_structured_output import response_format_for

    cfg = {'model': 'qwen3.8-flash', 'base_url': url, 'provider_type': 'openai_compatible',
           'api_protocol': 'dashscope'}
    assert response_format_for(cfg, 'n', {}) is None


@pytest.mark.unit
@pytest.mark.parametrize('dialect,url,provider_type', BUILTIN_TARGETS)
def test_decision_protocol_matches_the_address_lookup(dialect, url, provider_type):
    from utils.decision_client.schema import infer_decision_protocol

    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or '').lower()
    path = urlsplit(url.rstrip('/').lower()).path
    # Hopscotch joined after the dialect switch; it serves the same System One route.
    systemone_routers = {
        'api.orcarouter.ai', 'router.requesty.ai', 'router.eu.requesty.ai', 'api.opper.ai',
        'api.hopscotchlabs.ai',
    }
    for model in ('google/gemini-decision-1', 'google/gemini-decision-2', 'Kev-4B', 'semif', 'decision-model',
                  'gpt-6-luna', 'gemini-decision-1', 'gemini-decision-2', 'decision-model-preview', 'qwen3.8-flash'):
        got = infer_decision_protocol(model, url, dialect=dialect)
        # The pre-dialect expectations, from the old host rules.
        m = model.lower()
        from utils.decision_client.openrouter_catalog import is_openrouter_decision_model
        if path.endswith('/systemone'):
            expected = 'systemone'
        elif path.endswith('/alpha/decisions') or (host == 'openrouter.ai' and path.endswith('/decisions')):
            expected = 'openrouter_decisions'
        elif path.endswith('/v1beta/decisions') or (
                host == 'generativelanguage.googleapis.com' and path.endswith('/decisions')):
            expected = 'gemini_decisions'
        elif path.endswith('/decisions'):
            expected = 'openai_decisions'
        elif is_openrouter_decision_model(m):
            expected = 'systemone' if host in systemone_routers else 'openrouter_decisions'
        elif host == 'api.siliconflow.cn' and m in ('kev-4b', 'semif'):
            expected = 'systemone'
        elif host == 'api.quicksilverpro.io':
            # Joined after the dialect switch; every other bare id is a chat model there.
            expected = 'chat_fallback'
        elif m == 'decision-model':
            expected = 'openrouter_decisions' if host == 'openrouter.ai' else 'systemone'
        elif m.startswith(('decision-model-', 'gpt-6-luna', 'gemini-decision-')):
            proto = ('systemone' if m.startswith('decision-model-')
                     else 'openai_decisions' if m.startswith('gpt-6-luna') else 'gemini_decisions')
            expected = 'openrouter_decisions' if host == 'openrouter.ai' else proto
        else:
            expected = 'chat_fallback'
        assert got == expected, (model, url)


@pytest.mark.unit
def test_native_decision_sites_by_dialect():
    from utils.decision_client.routing import SITE_MEMORY_RECALL, native_decision_usable

    doubao = {'model': 'doubao-decision', 'decision_protocol': 'systemone',
              'decision_url': 'https://ark.cn-beijing.volces.com/api/v1/systemone', 'api_protocol': 'doubao'}
    assert native_decision_usable(doubao, SITE_MEMORY_RECALL)
    assert not native_decision_usable(doubao, 'emotion_display')
    silicon = {'model': 'Kev-4B', 'decision_protocol': 'systemone',
               'decision_url': 'https://api.siliconflow.cn/v1/systemone', 'api_protocol': 'silicon'}
    assert native_decision_usable(silicon, 'emotion_display')


@pytest.mark.unit
def test_nekopower_cache_ttl_prior_follows_the_dialect():
    from nekopower.host.model_capabilities import ModelCapabilityStore

    assert ModelCapabilityStore._is_native_anthropic('claude')
    # The custom anthropic protocol usually points at a gateway: no Anthropic TTL prior
    # (the same line as the cache probe in ChatAnthropic).
    for dialect in ('', 'anthropic', 'kimi_code', 'deepseek', None):
        assert not ModelCapabilityStore._is_native_anthropic(dialect)


@pytest.mark.unit
def test_dsh_request_shaping_uses_the_dialect():
    from nekopower.dsh.forward import prepare_request, unsupported_reason
    from nekopower.runtime.protocol import ModelConfig

    payload = {'messages': [{'role': 'user', 'content': 'x'}], 'max_completion_tokens': CAP}
    for dialect, url in (('deepseek', 'https://api.deepseek.com/v1'),
                         ('qwen', 'https://dashscope.aliyuncs.com/compatible-mode/v1'),
                         ('opper', 'https://api.opper.ai/v3/compat'),
                         ('opencode_go', 'https://opencode.ai/inference/go/openai/v1')):
        for model in ('deepseek-v4-flash', 'qwen3.8-flash', 'gemini/gemini-3.5-flash', 'minimax-m3'):
            cfg = ModelConfig(model=model, base_url=url, api_key='k', api_protocol=dialect)
            _, headers, body = prepare_request(dict(payload), cfg)
            field = _legacy_get_token_limit_field(url)
            assert body[field] == CAP
            extra, effort = _legacy_rewrite_router_reasoning(url, model, _legacy_get_extra_body(model, url) or None)
            assert body.get('reasoning_effort') == effort
            for key, value in (extra or {}).items():
                assert body[key] == value
            for name, value in _legacy_get_cache_kwargs(url)['default_headers'].items():
                assert headers[name] == value
    assert unsupported_reason(ModelConfig(model='m', base_url='https://api.kimi.com/coding', api_protocol='kimi_code'))
    assert unsupported_reason(ModelConfig(model='m', base_url='https://x.test/v1', api_protocol='anthropic'))
    assert unsupported_reason(ModelConfig(model='m', base_url='https://x.test/v1', api_protocol='deepseek')) is None


@pytest.mark.unit
def test_plugin_host_follow_slot_carries_the_tiers_dialect():
    from plugin.server.domain.model_config import ModelSlot
    from plugin.server.infrastructure.host_model_slots import (
        adapt_host_follow_request,
        client_headers,
        manual_slot_dialect,
        materialize_host_slot,
        slot_dialect,
    )

    slot = ModelSlot(name='Follow', source='host_follow', host_api='agent')
    for dialect, url, model in (('deepseek', 'https://api.deepseek.com/v1', 'deepseek-v4-flash'),
                                ('opper', 'https://api.opper.ai/v3/compat', 'gemini/gemini-3.5-flash'),
                                ('qwen', 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen3.8-flash')):
        resolved = materialize_host_slot(slot, {'model': model, 'base_url': url, 'api_key': 'k',
                                                'provider_type': 'openai_compatible', 'api_protocol': dialect})
        assert resolved.api_dialect == dialect and slot_dialect(resolved) == dialect
        assert 'api_dialect' not in resolved.model_dump()
        request, headers = adapt_host_follow_request(resolved, {'model': model, 'max_completion_tokens': CAP,
                                                                'messages': []})
        assert request[_legacy_get_token_limit_field(url)] == CAP
        extra, effort = _legacy_rewrite_router_reasoning(url, model, _legacy_get_agent_extra_body(model, url) or None)
        assert request.get('reasoning_effort') == effort
        assert headers == _legacy_get_cache_kwargs(url)['default_headers']
        for key, value in (extra or {}).items():
            assert request[key] == value
    kimi = materialize_host_slot(slot, {'model': 'kimi-for-coding', 'base_url': 'https://api.kimi.com/coding',
                                        'provider_type': 'anthropic', 'api_protocol': 'kimi_code'})
    assert kimi.protocol == 'anthropic_messages'
    assert client_headers(kimi.protocol, slot_dialect(kimi)) == {'User-Agent': 'claude-code/0.1.0'}
    # Manual slots: dashscope is a dialect of its own; anthropic_messages keeps its old reading.
    assert manual_slot_dialect('dashscope', 'https://relay.example.test/v1') == 'dashscope'
    assert manual_slot_dialect('chat_template', 'http://127.0.0.1:8080/v1') == 'chat_template'
    assert manual_slot_dialect('openai_chat', 'https://api.deepseek.com/v1') == ''
    assert manual_slot_dialect('anthropic_messages', 'https://api.kimi.ai/coding') == 'kimi_code'
    assert manual_slot_dialect('anthropic_messages', 'https://api.anthropic.com/v1') == 'anthropic'
    assert manual_slot_dialect('anthropic_messages', 'https://gateway.example.test/v1') == ''
    with pytest.raises(ValueError):
        ModelSlot(name='M', base_url='https://x.test/v1', model='m', api_dialect='deepseek')
    manual = ModelSlot(name='M', base_url='https://x.test/v1', model='m', protocol='dashscope')
    assert manual.model_dump()['protocol'] == 'dashscope'


# ---------------------------------------------------------------------------
# get_model_api_config: the dialect each slot resolves to
# ---------------------------------------------------------------------------

@pytest.fixture()
def config_manager(clean_user_data_dir):
    from utils.config_manager import get_config_manager, read_cache

    cm = get_config_manager('N.E.K.O')
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    path = cm.config_dir / 'core_config.json'
    saved = path.read_bytes() if path.exists() else None
    try:
        yield cm
    finally:
        if saved is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(saved)
        cm._core_config_cache = None
        read_cache.invalidate()


def _write(cm, **data):
    base = {'coreApi': 'qwen', 'assistApi': 'qwen', 'coreApiKey': 'sk-core', 'assistApiKeyQwen': 'sk-core'}
    base.update(data)
    with open(str(cm.get_config_path('core_config.json')), 'w', encoding='utf-8') as f:
        json.dump(base, f)
    cm._core_config_cache = None


DEEPSEEK = 'https://api.deepseek.com/v1'
LOCAL = 'http://127.0.0.1:8081/v1'


@pytest.mark.unit
def test_assist_fallback_slots_carry_the_assist_provider(config_manager, monkeypatch):
    # Pin the route: the region verdict is process state, so an earlier test on the
    # same worker could otherwise leave this one on the overseas route.
    monkeypatch.setattr(config_manager, '_check_non_mainland', lambda: False)
    for assist, key_field in (('qwen', 'assistApiKeyQwen'), ('deepseek', 'assistApiKeyDeepseek'),
                              ('opper', 'assistApiKeyOpper'), ('claude', 'assistApiKeyClaude'),
                              ('free', None)):
        _write(config_manager, assistApi=assist, **({key_field: 'sk-x'} if key_field else {}))
        for tier in ('conversation', 'memory', 'recognition', 'decision', 'vision', 'agent',
                     'agent_small', 'agent_advanced', 'game_main', 'game_summary', 'game_recognition'):
            cfg = config_manager.get_model_api_config(tier)
            assert cfg.get('api_protocol') == assist, (assist, tier, cfg.get('base_url'))
        # Non-text slots carry no dialect.
        for tier in ('realtime', 'tts_default'):
            assert 'api_protocol' not in config_manager.get_model_api_config(tier), (assist, tier)


@pytest.mark.unit
@pytest.mark.parametrize('custom_api', [False, True])
@pytest.mark.parametrize('overseas,host', [(False, 'lanlan.tech'), (True, 'lanlan.app')])
def test_free_assist_agent_tiers_keep_the_free_dialect_on_either_route(
        config_manager, monkeypatch, custom_api, overseas, host):
    # The assist URL is rewritten for the user's route, but the agent tiers stay on the
    # free profile's lanlan.tech address: still the assist provider's own endpoint.
    monkeypatch.setattr(config_manager, '_check_non_mainland', lambda: overseas)
    _write(config_manager, assistApi='free', enableCustomApi=custom_api)
    assert host in config_manager.get_model_api_config('conversation')['base_url']
    for tier in ('agent', 'agent_advanced'):
        cfg = config_manager.get_model_api_config(tier)
        assert 'lanlan.tech' in cfg['base_url'], (tier, cfg['base_url'])
        assert cfg.get('api_protocol') == 'free', (tier, cfg['base_url'])


@pytest.mark.unit
def test_named_slot_carries_its_provider(config_manager):
    _write(config_manager, enableCustomApi=True, assistApiKeyDeepseek='sk-d',
           conversationModelProvider='deepseek', conversationModelUrl=DEEPSEEK,
           conversationModelId='deepseek-v4-flash', conversationModelApiKey='sk-d')
    cfg = config_manager.get_model_api_config('conversation')
    assert cfg['base_url'] == DEEPSEEK and cfg['api_protocol'] == 'deepseek'
    # game_main follows conversation by default: same endpoint, same dialect.
    assert config_manager.get_model_api_config('game_main')['api_protocol'] == 'deepseek'


@pytest.mark.unit
def test_named_slot_off_its_own_address_falls_back_like_provider_type(config_manager):
    _write(config_manager, enableCustomApi=True,
           conversationModelProvider='deepseek', conversationModelUrl='https://gateway.example.test/v1',
           conversationModelId='deepseek-v4-flash', conversationModelApiKey='sk-d')
    cfg = config_manager.get_model_api_config('conversation')
    assert cfg['base_url'] == 'https://gateway.example.test/v1'
    # Falls back to assist (qwen), whose endpoint this is not: nothing provider-specific.
    assert 'api_protocol' not in cfg


@pytest.mark.unit
def test_follow_core_and_follow_assist(config_manager):
    _write(config_manager, coreApi='glm', assistApi='deepseek', assistApiKeyDeepseek='sk-d',
           assistApiKeyGlm='sk-g', enableCustomApi=True,
           conversationModelProvider='follow_core', memoryModelProvider='follow_assist')
    conv = config_manager.get_model_api_config('conversation')
    assert conv['api_protocol'] == 'glm', conv['base_url']
    mem = config_manager.get_model_api_config('memory')
    assert mem['api_protocol'] == 'deepseek', mem['base_url']
    # game_summary follows memory by default.
    assert config_manager.get_model_api_config('game_summary')['api_protocol'] == 'deepseek'


@pytest.mark.unit
@pytest.mark.parametrize('overseas,host', [(False, 'lanlan.tech'), (True, 'lanlan.app')])
def test_follow_core_on_free_keeps_the_free_dialect_on_either_route(config_manager, monkeypatch, overseas, host):
    # The free core address reaches the slot rewritten for the user's route; it is
    # still the core provider's own endpoint.
    monkeypatch.setattr(config_manager, '_check_non_mainland', lambda: overseas)
    _write(config_manager, coreApi='free', assistApi='free', coreApiKey='free-access', enableCustomApi=True,
           conversationModelProvider='follow_core')
    conv = config_manager.get_model_api_config('conversation')
    assert host in conv['base_url'] and conv['api_protocol'] == 'free', conv['base_url']


@pytest.mark.unit
def test_follow_core_on_the_plain_free_address_rewrites_nothing_extra(config_manager, monkeypatch):
    # Mainland: the slot already sits on the core profile's own address, so the
    # dialect lookup must not rewrite every candidate for the other route (each
    # rewrite can log a livestream warning).
    monkeypatch.setattr(config_manager, '_check_non_mainland', lambda: False)
    _write(config_manager, coreApi='free', assistApi='free', coreApiKey='free-access', enableCustomApi=True,
           conversationModelProvider='follow_core')
    original = config_manager._adjust_free_api_url
    overseas_rewrites = []

    def _spy(url, is_free, non_mainland=None):
        if non_mainland is True:
            overseas_rewrites.append(url)
        return original(url, is_free, non_mainland=non_mainland)

    monkeypatch.setattr(config_manager, '_adjust_free_api_url', _spy)
    conv = config_manager.get_model_api_config('conversation')
    assert conv['api_protocol'] == 'free'
    assert overseas_rewrites == []


@pytest.mark.unit
def test_follow_chain_inherits_only_on_the_same_endpoint(config_manager):
    _write(config_manager, enableCustomApi=True, assistApiKeyDeepseek='sk-d',
           conversationModelProvider='deepseek', conversationModelUrl=DEEPSEEK,
           conversationModelId='deepseek-v4-flash',
           gameMainModelProvider='follow_conversation')
    assert config_manager.get_model_api_config('game_main')['api_protocol'] == 'deepseek'


@pytest.mark.unit
@pytest.mark.parametrize('protocol,provider_type', [
    ('', 'openai_compatible'), ('anthropic', 'anthropic'), ('gemini', 'openai_compatible'),
    ('dashscope', 'openai_compatible'), ('chat_template', 'openai_compatible'),
])
def test_custom_slot_carries_its_protocol(config_manager, protocol, provider_type):
    _write(config_manager, enableCustomApi=True,
           conversationModelProvider='custom', conversationModelUrl=LOCAL,
           conversationModelId='m', conversationModelApiProtocol=protocol)
    cfg = config_manager.get_model_api_config('conversation')
    assert cfg.get('api_protocol', '') == protocol
    assert cfg['provider_type'] == provider_type


@pytest.mark.unit
def test_inherited_anthropic_wire_protocol_only_on_the_same_endpoint(config_manager):
    # The game slot names a provider but sits on another address, so it falls back
    # to the conversation slot's chain while sending to its own gateway: that
    # gateway never chose the Messages API.
    _write(config_manager, enableCustomApi=True,
           conversationModelProvider='custom', conversationModelUrl='https://messages-gw.example.test/v1',
           conversationModelId='claude-sonnet-5-5', conversationModelApiProtocol='anthropic',
           gameMainModelProvider='qwen', gameMainModelUrl='https://openai-gw.example.test/v1',
           gameMainModelId='some-model')
    assert config_manager.get_model_api_config('conversation')['provider_type'] == 'anthropic'
    cfg = config_manager.get_model_api_config('game_main')
    assert cfg['base_url'] == 'https://openai-gw.example.test/v1'
    assert cfg['provider_type'] == 'openai_compatible'
    assert cfg.get('api_protocol', '') == ''
    # Following the slot itself (same endpoint) keeps the Messages API.
    _write(config_manager, enableCustomApi=True,
           conversationModelProvider='custom', conversationModelUrl='https://messages-gw.example.test/v1',
           conversationModelId='claude-sonnet-5-5', conversationModelApiProtocol='anthropic',
           gameMainModelProvider='follow_conversation')
    assert config_manager.get_model_api_config('game_main')['provider_type'] == 'anthropic'


@pytest.mark.unit
@pytest.mark.parametrize('url,protocol,provider_type', [
    ('https://api.anthropic.com/v1', 'anthropic', 'anthropic'),
    ('https://dashscope.aliyuncs.com/compatible-mode/v1', 'dashscope', 'openai_compatible'),
    (LOCAL, '', 'openai_compatible'),
])
def test_old_custom_vision_slot_keeps_what_its_address_gave_it(config_manager, url, protocol, provider_type):
    # The vision slot has no settings card, but an old custom vision slot still
    # sends requests: migration gives it the protocol and the runtime reads it.
    _write(config_manager, enableCustomApi=True,
           visionModelProvider='custom', visionModelUrl=url, visionModelId='m', visionModelApiKey='sk-v')
    cfg = config_manager.get_model_api_config('vision')
    assert cfg.get('api_protocol', '') == protocol
    assert cfg['provider_type'] == provider_type


@pytest.mark.unit
def test_custom_anthropic_protocol_resolves_like_the_named_claude_slot(config_manager):
    _write(config_manager, enableCustomApi=True, assistApiKeyClaude='sk-c',
           conversationModelProvider='claude', conversationModelUrl='https://api.anthropic.com/v1',
           conversationModelId='claude-sonnet-5-5')
    named = config_manager.get_model_api_config('conversation')
    _write(config_manager, enableCustomApi=True,
           conversationModelProvider='custom', conversationModelUrl='https://api.anthropic.com/v1',
           conversationModelId='claude-sonnet-5-5', conversationModelApiProtocol='anthropic')
    custom = config_manager.get_model_api_config('conversation')
    assert named['provider_type'] == custom['provider_type'] == 'anthropic'
    assert (named['api_protocol'], custom['api_protocol']) == ('claude', 'anthropic')
    # An incomplete custom slot runs on assist, with the assist provider's type.
    _write(config_manager, enableCustomApi=True,
           conversationModelProvider='custom', conversationModelUrl='',
           conversationModelId='claude-sonnet-5-5', conversationModelApiProtocol='anthropic')
    fallback = config_manager.get_model_api_config('conversation')
    assert fallback['provider_type'] == 'openai_compatible' and fallback['api_protocol'] == 'qwen'


@pytest.mark.unit
def test_subscription_tier_carries_the_plan(config_manager):
    overlay = {'conversation': {'model': 'glm-5', 'api_key': 'k', 'provider_type': 'openai_compatible',
                                'base_url': 'https://open.bigmodel.cn/api/coding/paas/v4',
                                'subscription': 'glm_coding_plan'}}
    _write(config_manager)
    core = dict(config_manager.get_core_config())
    core['SUBSCRIPTION_OVERLAY'] = overlay
    cfg = config_manager.get_model_api_config('conversation', _core_config=core)
    assert cfg['api_protocol'] == 'glm_coding_plan' and cfg['subscription'] == 'glm_coding_plan'
    assert config_manager.get_model_api_config('game_main', _core_config=core)['api_protocol'] == 'glm_coding_plan'


@pytest.mark.unit
def test_production_request_paths_do_not_import_the_legacy_module():
    offenders = []
    for path in REPO.rglob('*.py'):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith(('.venv/', 'tests/', 'plugin/tests/', 'docs/', 'scripts/')) or '/tests/' in rel:
            continue
        if rel in ('utils/config_manager/legacy_endpoint_dialect.py',
                   # The one-time config migration is what the old rules are kept for.
                   'utils/config_manager/api_protocol_migration.py'):
            continue
        text = path.read_text(encoding='utf-8', errors='ignore')
        if re.search(r'^\s*(from\s+\S*legacy_endpoint_dialect\s+import|import\s+\S*legacy_endpoint_dialect'
                     r'|from\s+\S+\s+import\s+[^\n]*\blegacy_endpoint_dialect\b)', text, re.M):
            offenders.append(rel)
    assert not offenders, offenders


@pytest.mark.unit
@pytest.mark.parametrize('url,expected', [
    # The built-in Gemini provider (and a custom gemini slot on Google's hosts): SDK default, as before.
    ('https://generativelanguage.googleapis.com/v1beta/openai/', None),
    ('https://us-central1-aiplatform.googleapis.com/v1', None),
    ('', None),
    # A proxy speaking the Gemini API receives the requests.
    # The path prefix is kept; only a trailing API version / OpenAI-compatible route is dropped.
    ('https://gemini-proxy.example.test/v1beta', 'https://gemini-proxy.example.test'),
    ('https://gemini-proxy.example.test/v1beta/openai/', 'https://gemini-proxy.example.test'),
    ('https://gateway.example.test/tenant/google/v1beta/openai', 'https://gateway.example.test/tenant/google'),
    ('https://gateway.example.test/v1/acct/gw/google-ai-studio', 'https://gateway.example.test/v1/acct/gw/google-ai-studio'),
    ('http://127.0.0.1:8317/gemini', 'http://127.0.0.1:8317/gemini'),
    ('http://127.0.0.1:8317/gemini/v1', 'http://127.0.0.1:8317/gemini'),
    ('https://user:secret@proxy.example.test:8443/x', 'https://proxy.example.test:8443/x'),
])
def test_native_gemini_client_honours_a_proxy_url(monkeypatch, url, expected):
    from types import SimpleNamespace

    from main_logic.omni_offline_client import _genai_support as gs

    made = []

    class _Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr(gs, '_genai', SimpleNamespace(Client=_Client))
    monkeypatch.setattr(gs, '_genai_types', SimpleNamespace(HttpOptions=lambda **kw: ('http_options', kw)))
    holder = SimpleNamespace(_genai_client=None, api_key='k', base_url=url)
    gs._GenaiMixin._ensure_genai_client(holder)
    if expected is None:
        assert made == [{'api_key': 'k'}]
    else:
        assert made == [{'api_key': 'k', 'http_options': ('http_options', {'base_url': expected})}]


@pytest.mark.unit
def test_native_gemini_proxy_never_falls_back_to_the_environment_key(monkeypatch):
    # With no key the SDK reads GOOGLE_API_KEY / GEMINI_API_KEY and would send it to the proxy.
    from types import SimpleNamespace

    from main_logic.omni_offline_client import _genai_support as gs

    made = []
    monkeypatch.setattr(gs, '_genai', SimpleNamespace(Client=lambda **kw: made.append(kw)))
    monkeypatch.setattr(gs, '_genai_types', SimpleNamespace(HttpOptions=lambda **kw: kw))
    for url in ('https://gemini-proxy.example.test/v1beta', 'https://generativelanguage.googleapis.com/v1beta'):
        gs._GenaiMixin._ensure_genai_client(SimpleNamespace(_genai_client=None, api_key='', base_url=url))
    assert made[0]['api_key'] == 'sk-placeholder'
    # Google's own host keeps the SDK's behaviour (its key may come from the environment).
    assert made[1] == {'api_key': None}


@pytest.mark.unit
@pytest.mark.parametrize('url,expected', [
    ('https://gateway.example.test/v1', 'https://gateway.example.test'),
    ('https://gateway.example.test/v1?tenant=blue', 'https://gateway.example.test'),
    ('https://gateway.example.test/anthropic', 'https://gateway.example.test/anthropic'),
])
def test_custom_anthropic_gateway_drops_only_a_bare_v1(url, expected):
    # The SDK appends /v1/messages itself; a query the gateway routes on is kept.
    from utils.llm_client.anthropic_client import _normalize_anthropic_sdk_base_url

    assert _normalize_anthropic_sdk_base_url(url, 'anthropic') == expected
    assert _normalize_anthropic_sdk_base_url(url, '') == url



@pytest.mark.unit
def test_malformed_anthropic_address_is_left_to_the_sdk():
    # Same as any other protocol: the SDK reports the bad address, not our URL helper.
    from utils.llm_client.anthropic_client import (
        _anthropic_sdk_base_url_query,
        _normalize_anthropic_sdk_base_url,
        _parse_base_url,
    )

    bad = 'http://[::1:8080/v1'
    assert _parse_base_url(bad) is None
    assert _normalize_anthropic_sdk_base_url(bad, 'anthropic') == bad
    assert _anthropic_sdk_base_url_query(bad, 'anthropic') == {}


@pytest.mark.unit
def test_custom_anthropic_gateway_query_goes_out_as_request_query():
    # The SDK appends /v1/messages to the base URL: a query left on it would swallow
    # the path. The tenant query is sent with every request instead.
    import httpx2 as httpx

    from utils.llm_client import ChatAnthropic, create_chat_llm

    llm = create_chat_llm('claude-sonnet-5-5', 'https://gateway.example.test/v1?tenant=blue', 'sk-test',
                          provider_type='anthropic', api_protocol='anthropic')
    try:
        assert isinstance(llm, ChatAnthropic)
        from anthropic._models import FinalRequestOptions

        request = llm._client._build_request(
            FinalRequestOptions.construct(method='post', url='/v1/messages', json_data={}))
        assert isinstance(request, httpx.Request)
        assert request.url.path == '/v1/messages'
        assert request.url.host == 'gateway.example.test'
        assert request.url.params.get('tenant') == 'blue'
    finally:
        llm.close()


@pytest.mark.unit
@pytest.mark.parametrize('protocol,url,expected', [
    ('anthropic', 'https://api.kimi.ai/coding', 'kimi_code'),
    ('anthropic', 'https://gateway.example.test/v1', 'anthropic'),
    ('ANTHROPIC', 'https://api.kimi.com/coding/', 'kimi_code'),
    ('chat_template', 'https://api.kimi.com/coding', 'chat_template'),
    # Not custom protocols: the default, as the runtime stores them.
    ('claude', 'https://api.anthropic.com/v1', ''),
    ('kimi_code', 'https://api.kimi.com/coding', ''),
    (None, 'https://api.kimi.com/coding', ''),
])
def test_custom_slot_dialect_takes_only_custom_protocols(protocol, url, expected):
    from config.providers import custom_slot_dialect

    assert custom_slot_dialect(protocol, url) == expected
