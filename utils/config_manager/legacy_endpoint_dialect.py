# -*- coding: utf-8 -*-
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

"""The pre-dialect rules that guessed a provider from the request address.

Requests used to pick their provider-specific behaviour (cache headers, token
field, memory thinking body, router model ids and efforts, Anthropic / Kimi
Code / Gemini handling, ...) by matching the base URL against host tables.
They now look it up by the request dialect (``config.providers``): the chosen
provider key for built-in slots, the stored protocol for custom slots.

These rules are kept, unchanged, for exactly two readers:
  - the one-time config migration, which turns an old custom slot's address
    into a provider or protocol choice;
  - the tests that prove the dialect lookup reproduces what the address
    lookup did for every built-in provider URL.

Production request paths must not call anything here.
"""

from __future__ import annotations

from urllib.parse import urlparse, urlsplit

from config.providers import (
    CACHE_PROVIDERS,
    CacheProviderConfig,
    RouterReasoningConfig,
    _ATLARA_REASONING,
    _ATLASCLOUD_REASONING,
    _LOWERCASE_MINIMAX_REASONING,
    _MARTLLM_REASONING,
    _OPPER_REASONING,
    _ORCAROUTER_REASONING,
    _REQUESTY_REASONING,
    _TENCENT_TOKEN_PLAN_REASONING,
    _WORLDROUTER_REASONING,
)


# ── Cache / token-field / memory-thinking rows ─────────────────────────────

def legacy_cache_provider_with_match(
    base_url: str | None,
) -> tuple[CacheProviderConfig | None, bool]:
    """Return ``(provider, host_matched)`` for ``base_url``.

    Host/workspace matches set ``host_matched=True`` so explicit body-level
    ``cache_control`` only fires on verified endpoints, while legacy substring
    fallback still preserves headers, token limits, and thinking budgets on
    path-encoded relays across all providers.
    """
    if not base_url:
        return None, False
    stripped = base_url.strip()
    if not stripped:
        return None, False
    try:
        parsed = urlsplit(stripped)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
    except ValueError:
        host = ""
        path = ""
    if host:
        for provider in CACHE_PROVIDERS.values():
            pattern = provider.base_url_pattern.lower()
            if "/" in pattern:
                pat_host, _, pat_path = pattern.partition("/")
                pat_prefix = "/" + pat_path
                if (
                    (host == pat_host or host.endswith("." + pat_host))
                    and (path == pat_prefix or path.startswith(pat_prefix + "/"))
                ):
                    return provider, True
            elif host == pattern or host.endswith("." + pattern):
                return provider, True
        if host.endswith(".maas.aliyuncs.com"):
            labels = host[: -len(".maas.aliyuncs.com")].split(".")
            if len(labels) == 2 and all(labels):
                region = labels[1]
                if region.startswith("us-"):
                    return CACHE_PROVIDERS["qwen_us"], True
                if region.startswith("cn-") and region != "cn-hongkong":
                    return CACHE_PROVIDERS["qwen"], True
                return CACHE_PROVIDERS["qwen_intl"], True
    # Legacy substring fallback for path-encoded relays / malformed URLs: matches
    # standard CACHE_PROVIDERS patterns (two-label maas.aliyuncs.com workspace
    # subdomains only match by hostname above) to keep session headers,
    # token_limit_field, and memory_thinking_extra_body intact while leaving
    # host_matched=False so explicit cache_control never fires.
    lower_url = stripped.lower()
    for provider in CACHE_PROVIDERS.values():
        if provider.base_url_pattern.lower() in lower_url:
            return provider, False
    return None, False


def legacy_resolve_cache_provider(base_url: str | None) -> CacheProviderConfig | None:
    """Identify the provider by hostname or legacy URL substring fallback."""
    provider, _ = legacy_cache_provider_with_match(base_url)
    return provider


# ── Router rows ────────────────────────────────────────────────────────────

LEGACY_ROUTER_REASONING_BY_HOST: dict[str, RouterReasoningConfig] = {
    "router.requesty.ai": _REQUESTY_REASONING,
    "router.eu.requesty.ai": _REQUESTY_REASONING,
    "api.opper.ai": _OPPER_REASONING,
    "api.orcarouter.ai": _ORCAROUTER_REASONING,
    "api.atlascloud.ai": _ATLASCLOUD_REASONING,
    "api.martllm.com": _MARTLLM_REASONING,
    "inference-api.worldrouter.ai": _WORLDROUTER_REASONING,
    "api.atlara.ai": _ATLARA_REASONING,
    "tokenhub.tencentmaas.com": _TENCENT_TOKEN_PLAN_REASONING,
    "ollama.com": _LOWERCASE_MINIMAX_REASONING,
    "opencode.ai": _LOWERCASE_MINIMAX_REASONING,
}


def legacy_router_reasoning_config(base_url: str | None) -> RouterReasoningConfig | None:
    """Router row for an endpoint, matched on the exact hostname."""
    try:
        host = urlsplit(str(base_url or "")).hostname or ""
    except ValueError:
        return None
    return LEGACY_ROUTER_REASONING_BY_HOST.get(host)


# ── Anthropic Messages API / Kimi Code ─────────────────────────────────────

def _parse_base_url(base_url: str | None):
    if not base_url:
        return None
    raw = str(base_url).strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"//{raw}"
    try:
        return urlparse(raw)
    except ValueError:
        # Malformed (e.g. an unclosed IPv6 bracket): no host the old rules knew.
        return None


def legacy_is_kimi_code_url(base_url: str | None) -> bool:
    """Kimi Code's Anthropic-protocol coding endpoint (api.kimi.com / api.kimi.ai, /coding)."""
    parsed = _parse_base_url(base_url)
    if parsed is None:
        return False
    return (parsed.hostname or "").lower() in ("api.kimi.com", "api.kimi.ai") and parsed.path.rstrip("/") == "/coding"


def legacy_is_official_anthropic_host(base_url: str | None) -> bool:
    """The host is Anthropic's own ``api.anthropic.com``."""
    parsed = _parse_base_url(base_url)
    return parsed is not None and (parsed.hostname or "").lower() == "api.anthropic.com"


def legacy_mentions_anthropic_host(base_url: str | None) -> bool:
    """The substring test some call sites used (``"api.anthropic.com" in url``)."""
    return bool(base_url) and "api.anthropic.com" in str(base_url)


def legacy_normalize_anthropic_sdk_base_url(base_url: str | None) -> str | None:
    """``https://api.anthropic.com/v1`` -> ``https://api.anthropic.com`` (the SDK adds /v1)."""
    parsed = _parse_base_url(base_url)
    if parsed is None:
        return base_url
    if (parsed.hostname or "").lower() == "api.anthropic.com" and parsed.path.rstrip("/") == "/v1":
        scheme = parsed.scheme or "https"
        return f"{scheme}://{parsed.netloc}"
    return base_url


def legacy_is_anthropic_endpoint(base_url: str | None, provider_type: str | None = None) -> bool:
    """Detect endpoints that speak the Anthropic Messages API format."""
    if provider_type and str(provider_type).lower() == "anthropic":
        return True
    if legacy_is_official_anthropic_host(base_url):
        return True
    return legacy_is_kimi_code_url(base_url)


# ── Google Gemini ──────────────────────────────────────────────────────────

LEGACY_GENAI_NATIVE_BASE_URL_HINTS: tuple[str, ...] = (
    "generativelanguage.googleapis.com",
    "aiplatform.googleapis.com",
)


def legacy_is_native_genai_url(base_url: str | None) -> bool:
    """The address half of the old native-Gemini route test."""
    bl = (base_url or "").lower()
    return any(hint in bl for hint in LEGACY_GENAI_NATIVE_BASE_URL_HINTS)


# ── Routing and probe tables that also keyed off the address ──────────────

# Chat endpoints rehosted on first-token logprobs (decision routing), by host + base path.
LEGACY_LOGPROB_CHAT_ENDPOINTS: dict[str, frozenset[str]] = {
    "ark.cn-beijing.volces.com": frozenset({"/api/v3"}),
    "api.deepseek.com": frozenset({"", "/v1"}),
    "api.moonshot.cn": frozenset({"/v1"}),
    "api.stepfun.com": frozenset({"/v1"}),
}
# Native decision endpoints only some sites use, by host.
LEGACY_NATIVE_DECISION_SITE_HOSTS: frozenset[str] = frozenset({"ark.cn-beijing.volces.com"})
# Routers serving the OpenRouter decision catalog on /systemone, by host.
LEGACY_SYSTEMONE_ROUTER_HOSTS: frozenset[str] = frozenset({
    "api.orcarouter.ai", "router.requesty.ai", "router.eu.requesty.ai", "api.opper.ai",
})
# Hosts whose bare decision model ids are native there.
LEGACY_HOST_NATIVE_DECISION_MODEL_HOSTS: frozenset[str] = frozenset({"api.siliconflow.cn"})
# The connectivity probe's larger output budget, by host.
LEGACY_OPENAI_PROBE_HOST = "api.openai.com"

# CACHE_PROVIDERS row -> the built-in provider key it stands for.
_LEGACY_ROW_PROVIDER: dict[str, str] = {
    "qwen": "qwen", "qwen_intl": "qwen_intl", "qwen_us": "qwen_intl",
    "qwen_coding_intl": "bailian_coding_plan", "qwen_token_plan": "bailian_token_plan",
    "qwen_token_plan_intl": "bailian_token_plan",
    "openai": "openai", "glm": "glm", "glm_intl": "glm", "step": "step",
    "silicon": "silicon", "silicon_intl": "silicon", "deepseek": "deepseek", "gemini": "gemini",
    "kimi": "kimi", "grok": "grok", "doubao": "doubao", "opencode_go": "opencode_go", "anthropic": "claude",
}
# CACHE_PROVIDERS rows that behaved like no row at all for request shaping.
_LEGACY_NULL_ROWS: frozenset[str] = frozenset({"openai", "step", "gemini", "grok", "doubao"})
# Router host -> the built-in provider key it stands for.
_LEGACY_ROUTER_HOST_PROVIDER: dict[str, str] = {
    "router.requesty.ai": "requesty", "router.eu.requesty.ai": "requesty", "api.opper.ai": "opper",
    "api.orcarouter.ai": "orcarouter", "api.atlascloud.ai": "atlascloud", "api.martllm.com": "martllm",
    "tokenhub.tencentmaas.com": "tencent_token_plan", "ollama.com": "ollama_cloud", "opencode.ai": "opencode_go",
    "inference-api.worldrouter.ai": "worldrouter", "api.atlara.ai": "atlara",
}
_DASHSCOPE_ROWS: frozenset[str] = frozenset({
    "qwen", "qwen_intl", "qwen_us", "qwen_coding_intl", "qwen_token_plan", "qwen_token_plan_intl",
})


def legacy_dashscope_row(base_url: str | None) -> bool:
    """The address picked a DashScope (Bailian) row: host, workspace host or substring relay."""
    provider = legacy_resolve_cache_provider(base_url)
    return provider is not None and provider.provider_id in _DASHSCOPE_ROWS


def legacy_provider_hint(base_url: str | None) -> str:
    """Built-in provider key whose special behaviour the address rules gave this URL, or ''.

    Covers every pre-dialect address rule with an effect on requests or routing:
    cache / token-field / memory-thinking rows (incl. substring relays), router
    rows, the decision routing and protocol host tables, and the OpenAI probe
    budget. Rows that behaved exactly like no row give ''.
    """
    raw = str(base_url or "").strip()
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        path = (parts.path or "").rstrip("/").lower()
    except ValueError:
        host, path = "", ""
    row = legacy_resolve_cache_provider(raw)
    if row is not None and row.provider_id not in _LEGACY_NULL_ROWS:
        return _LEGACY_ROW_PROVIDER.get(row.provider_id, row.provider_id)
    if host in _LEGACY_ROUTER_HOST_PROVIDER:
        return _LEGACY_ROUTER_HOST_PROVIDER[host]
    if path in LEGACY_LOGPROB_CHAT_ENDPOINTS.get(host, ()) or (
        host in LEGACY_NATIVE_DECISION_SITE_HOSTS and path.endswith("/systemone")
    ):
        return _LEGACY_ROW_PROVIDER.get(row.provider_id, "") if row is not None else ""
    if host == "openrouter.ai":
        return "openrouter"
    if host == LEGACY_OPENAI_PROBE_HOST:
        return "openai"
    return ""


# ── Free service and model-name rules (reference for the before/after tests) ──
#
# Whether a slot was the free service, and which free route it took, used to be
# read from the address (``lanlan.tech`` / ``lanlan.app`` substrings) and the
# model name. Production now takes "free" from the explicit type and the route
# from utils.free_route; these reproduce the old checks verbatim so the tests
# can compare both on every address the product produces.

LEGACY_FREE_TIER_HOSTS: frozenset[str] = frozenset({
    "www.lanlan.tech", "lanlan.tech", "www.lanlan.app", "lanlan.app",
})
LEGACY_FREE_TIER_LOGPROB_ENDPOINTS: dict[str, frozenset[str]] = {
    "www.lanlan.tech": frozenset({"/text/v1"}),
    "lanlan.tech": frozenset({"/text/v1"}),
}


def legacy_free_mainland_voice_route(core_api_type: str | None, url: str | None) -> bool:
    """Free preset voices offered / delivered: core type free and ``lanlan.tech`` in the URL."""
    return core_api_type == "free" and "lanlan.tech" in (url or "")


def legacy_is_lanlan_app_url(url: str | None) -> bool:
    """StepFun-protocol TTS (worker and voice preview): ``lanlan.app`` in the URL it built."""
    return "lanlan.app" in (url or "")


def legacy_free_domain_route(core_api_type: str | None, url: str | None, domain: str) -> bool:
    """The native voice registry's free route test: type free and the host on ``domain``."""
    raw_url = str(url or "").strip()
    hostname = (urlparse(raw_url if "://" in raw_url else f"//{raw_url}").hostname or "").lower()
    return str(core_api_type or "").lower() == "free" and (hostname == domain or hostname.endswith(f".{domain}"))


def legacy_free_tier_host(url: str | None) -> bool:
    """Decision routing: the endpoint's host is one of the free tier's hosts."""
    return (urlsplit(str(url or "").strip()).hostname or "").lower() in LEGACY_FREE_TIER_HOSTS


def legacy_free_tier_logprob_endpoint(url: str | None) -> bool:
    """Decision routing: the chat endpoint is the mainland free text endpoint."""
    parts = urlsplit(str(url or "").strip())
    host = (parts.hostname or "").lower()
    path = (parts.path or "").rstrip("/").lower()
    return path in LEGACY_FREE_TIER_LOGPROB_ENDPOINTS.get(host, ())


def legacy_is_native_genai_model_route(model: str | None, base_url: str | None) -> bool:
    """The model-name half of the old native-Gemini route test: no URL and a Gemini model."""
    return not (base_url or "").lower() and "gemini" in (model or "").lower()


def legacy_is_free_silence_timeout(api_type: str | None, model: str | None) -> bool:
    """Silence-timeout reason: api type free, or ``free`` anywhere in the model name."""
    return str(api_type or "").lower() == "free" or "free" in str(model or "").lower()
