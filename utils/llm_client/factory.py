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
"""Provider-aware synchronous and asynchronous chat-client factories."""

from __future__ import annotations
import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    pass

from .anthropic_client import (
    ChatAnthropic, _SENTINEL, _is_anthropic_endpoint,
    _is_kimi_code_anthropic_base_url,
)
from .openai_client import ChatOpenAI

def create_chat_llm(
    model: str,
    base_url: str | None,
    api_key: str | None,
    *,
    streaming: bool = False,
    max_retries: int = 2,
    max_completion_tokens: int | None = None,
    max_tokens: int | None = None,
    timeout: float | None = None,
    extra_body: Any = _SENTINEL,
    model_kwargs: dict | None = None,
    tools: list[dict] | None = None,
    tool_choice: str | dict | None = None,
    provider_type: str | None = None,
    api_protocol: str | None = None,
    thinking_on: bool = False,
    explicit_cache: Any = _SENTINEL,
    cache_conversation: Any = _SENTINEL,
    rolling_tail: bool = False,
    **kw: Any,
) -> "ChatOpenAI | ChatAnthropic":
    """Create a chat client with automatic provider-specific configuration.

    Returns either a :class:`ChatOpenAI` (OpenAI-compatible endpoints) or a
    :class:`ChatAnthropic` (Anthropic Messages API endpoints such as Kimi Code).

    Provider cache headers and extra_body (thinking-disable etc.) are resolved
    automatically from ``config.providers``.  Pass ``extra_body=None`` to
    explicitly skip the auto-resolved extra_body (e.g. when thinking should
    remain enabled).

    Args:
        model: Model name (e.g. "qwen-flash", "gpt-4.1-mini", "kimi-for-coding").
        base_url: Provider API base URL.
        api_key: API key.
        provider_type: Optional provider type hint ("anthropic" selects the
            Anthropic Messages API path).
        api_protocol: Interface protocol of a custom API slot
            (``config.providers.API_PROTOCOLS``), passed along the same chain
            as ``provider_type``. Empty / None rewrites nothing;
            ``"chat_template"`` writes the thinking switch into
            ``chat_template_kwargs`` on the OpenAI-compatible client.
        thinking_on: The client is made for a Focus (thinking-on) turn, as
            its ``focus_extra_body`` says; only ``chat_template`` reads it.
            A call can also pass ``thinking_on`` itself.
        extra_body: Override auto-resolved extra_body.  ``_SENTINEL`` (default)
            means "auto-resolve from model name"; ``None`` means "no extra_body".
        explicit_cache: Opt in/out of body-level explicit ``cache_control``
            markers. On OpenAI-compatible endpoints, omitting this defaults to
            False (implicit caching only). On native Anthropic / custom
            Anthropic gateways, omitting both ``explicit_cache`` and
            ``cache_conversation`` preserves the legacy default (both enabled),
            while explicitly passing ``explicit_cache=False`` disables cache
            markers and ``explicit_cache=True`` enables system/tools BP1 only.
        cache_conversation: Also stamp a rolling breakpoint on the latest
            non-ephemeral conversation turn (implies ``explicit_cache`` when
            the provider supports body-level flags).
        rolling_tail: On OpenAI-compatible endpoints with ``explicit_cache=True``
            and ``cache_conversation=False``, allow BP2 on the newest
            non-ephemeral non-system message (including assistant/tool turns).
        **kw: Forwarded to the selected client class.
    """
    from config.providers import get_cache_kwargs, get_extra_body

    if provider_type == "chatgpt":
        from .chatgpt_client import ChatChatGPT

        if extra_body is _SENTINEL:
            explicit = (model_kwargs or {}).get("extra_body")
            # User-supplied reasoning wins over the inferred model default.
            extra_body = (
                explicit if ChatChatGPT._reasoning_params(explicit)
                else get_extra_body(model, base_url) or None
            )
        return ChatChatGPT(
            model=model, base_url=base_url, streaming=streaming,
            max_completion_tokens=max_completion_tokens, max_tokens=max_tokens,
            timeout=timeout, extra_body=extra_body, model_kwargs=model_kwargs,
            tools=tools, tool_choice=tool_choice, **kw,
        )

    is_anthropic = _is_anthropic_endpoint(base_url, provider_type)

    cache_kw = get_cache_kwargs(base_url, model=model)

    if extra_body is _SENTINEL:
        resolved = get_extra_body(model, base_url)
        extra_body = resolved or None

    if is_anthropic:
        # Kimi Code requires User-Agent claude-code/0.1.0; see AstrBot / LingChat implementations.
        cache_default_headers = cache_kw.pop("default_headers", None) or {}
        default_headers = dict(cache_default_headers)
        default_headers.update(dict(kw.pop("default_headers", {}) or {}))
        if _is_kimi_code_anthropic_base_url(base_url):
            default_headers.setdefault("User-Agent", "claude-code/0.1.0")
            merged_kw = {**cache_kw, **kw}
        else:
            # Native Anthropic and custom Anthropic-protocol gateways default
            # to explicit cache_control breakpoints (with 400 auto-fallback)
            # when callers omit explicit_cache/cache_conversation, while
            # honoring explicit opt-out / BP1-only flags symmetrically with
            # OpenAI-compatible clients.
            cache_kw.pop("enable_cache_control", None)
            if "enable_cache_control" in kw:
                resolved_enable = bool(kw.pop("enable_cache_control"))
                if cache_conversation is not _SENTINEL:
                    resolved_conv = bool(cache_conversation) and resolved_enable
                elif explicit_cache is not _SENTINEL:
                    resolved_conv = False
                else:
                    resolved_conv = resolved_enable
            elif explicit_cache is _SENTINEL and cache_conversation is _SENTINEL:
                resolved_enable = True
                resolved_conv = True
            else:
                eff_explicit = False if explicit_cache is _SENTINEL else bool(explicit_cache)
                eff_conv = False if cache_conversation is _SENTINEL else bool(cache_conversation)
                resolved_enable = bool(eff_explicit or eff_conv)
                resolved_conv = bool(eff_conv and resolved_enable)
            merged_kw = {
                **cache_kw,
                "enable_cache_control": resolved_enable,
                "cache_conversation": resolved_conv,
                **kw,
            }
        return ChatAnthropic(
            model=model,
            base_url=base_url,
            api_key=api_key,
            streaming=streaming,
            max_retries=max_retries,
            max_completion_tokens=max_completion_tokens,
            max_tokens=max_tokens,
            timeout=timeout,
            extra_body=extra_body,
            model_kwargs=model_kwargs,
            tools=tools,
            tool_choice=tool_choice,
            default_headers=default_headers or None,
            **merged_kw,
        )

    # Anthropic API uses x-api-key rather than a Bearer token; inject dedicated headers.
    _api_key = api_key
    cache_default_headers = cache_kw.pop("default_headers", None) or {}
    caller_default_headers = kw.pop("default_headers", None) or {}
    merged_headers = {**cache_default_headers, **caller_default_headers}
    if base_url and "api.anthropic.com" in base_url:
        merged_headers.update({
            "x-api-key": api_key or "",
            "anthropic-version": "2023-06-01",
        })
        # OpenAI SDK requires a nonempty api_key; use a placeholder (actual authentication uses x-api-key).
        _api_key = "anthropic-via-header"
    if merged_headers:
        kw["default_headers"] = merged_headers

    eff_explicit = False if explicit_cache is _SENTINEL else bool(explicit_cache)
    eff_conv = False if cache_conversation is _SENTINEL else bool(cache_conversation)
    provider_body_flag = bool(cache_kw.pop("enable_cache_control", False))
    if "enable_cache_control" in kw:
        resolved_enable_cache_control = bool(kw.pop("enable_cache_control"))
    else:
        resolved_enable_cache_control = bool(
            (eff_explicit or eff_conv) and provider_body_flag
        )
    resolved_cache_conversation = bool(
        eff_conv and resolved_enable_cache_control
    )
    resolved_rolling_tail = bool(
        rolling_tail and resolved_enable_cache_control and not resolved_cache_conversation
    )
    merged_openai_kw = {
        **cache_kw,
        "enable_cache_control": resolved_enable_cache_control,
        "cache_conversation": resolved_cache_conversation,
        "rolling_tail": resolved_rolling_tail,
        **kw,
    }
    client = ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=_api_key,
        streaming=streaming,
        max_retries=max_retries,
        max_completion_tokens=max_completion_tokens,
        max_tokens=max_tokens,
        timeout=timeout,
        extra_body=extra_body,
        model_kwargs=model_kwargs,
        tools=tools,
        tool_choice=tool_choice,
        api_protocol=api_protocol,
        thinking_on=thinking_on,
        **merged_openai_kw,
    )
    client._provider_supports_cache_control = bool(
        provider_body_flag or resolved_enable_cache_control
    )
    return client


# Keep a marker on the original implementation so the async bridge can honor
# either patch point: the consumer module used by focused unit tests, or the
# historical package facade used throughout the repository.
create_chat_llm._original_impl = create_chat_llm


def _is_borrowed_async_http_closed(llm: Any) -> bool:
    if getattr(llm, "_borrowed_async_http", False) is not True:
        return False
    aclient = getattr(llm, "_aclient", None)
    underlying = getattr(aclient, "_client", None)
    return getattr(underlying, "is_closed", False) is True


async def create_chat_llm_async(*args: Any, **kwargs: Any) -> "ChatOpenAI | ChatAnthropic":
    """Create a chat client without blocking the running event loop."""
    from utils import llm_client as _facade
    from .http_pool import reset_active_shared_http_pool_loop, set_active_shared_http_pool_loop

    loop = asyncio.get_running_loop()
    factory = create_chat_llm
    facade_factory = _facade.create_chat_llm
    original = getattr(facade_factory, "__dict__", {}).get("_original_impl")
    if original is None or factory is original:
        factory = facade_factory
    token = set_active_shared_http_pool_loop(loop)
    try:
        task = asyncio.create_task(asyncio.to_thread(factory, *args, **kwargs))
    finally:
        reset_active_shared_http_pool_loop(token)
    try:
        llm = await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(
            lambda done: loop.create_task(_close_cancelled_chat_llm_result(done))
        )
        raise

    if _is_borrowed_async_http_closed(llm):
        try:
            await llm.aclose()
        except Exception:
            # Best-effort cleanup of the stale wrapper before rebuilding.
            pass
        retry_token = set_active_shared_http_pool_loop(None)
        try:
            retry_task = asyncio.create_task(asyncio.to_thread(factory, *args, **kwargs))
        finally:
            reset_active_shared_http_pool_loop(retry_token)
        try:
            return await asyncio.shield(retry_task)
        except asyncio.CancelledError:
            retry_task.add_done_callback(
                lambda done: loop.create_task(_close_cancelled_chat_llm_result(done))
            )
            raise
    return llm

async def _close_cancelled_chat_llm_result(task: asyncio.Task["ChatOpenAI | ChatAnthropic"]) -> None:
    try:
        llm = task.result()
    except Exception:
        return
    try:
        await llm.aclose()
    except Exception:
        return
