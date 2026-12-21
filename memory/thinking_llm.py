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

"""Shared output budget for memory calls that deliberately keep thinking on.

Reasoning tokens and the JSON answer share one output cap. The shared runaway
guard (``LLM_OUTPUT_GUARD_MAX_TOKENS``) is exhausted by thinking models before
the JSON is written, so these calls ask for ``MEMORY_THINKING_OUTPUT_MAX_TOKENS``
and fall back to the shared guard once when an endpoint rejects the larger cap
(a 400 naming the token field, raised before anything is generated).

The helper never changes a call site's control flow: it returns the provider
response unchanged and only logs when the output looks exhausted, so a parse
failure downstream is no longer silent about its cause.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import random
import time
from typing import Any

import httpx2 as httpx

from config import (
    LLM_OUTPUT_GUARD_MAX_TOKENS,
    MEMORY_LLM_HARD_TIMEOUT_SECONDS,
    MEMORY_THINKING_OUTPUT_MAX_TOKENS,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")

_TOKEN_FIELDS = ('max_tokens', 'max_completion_tokens', 'max_output_tokens')
_OUTPUT_CAP_REJECTED_STATUS_CODES = frozenset({400, 422})
_TRANSIENT_MAX_RETRIES = 1
_TRANSIENT_BASE_BACKOFF_SECONDS = 1.0
_TRANSIENT_JITTER_MAX_SECONDS = 0.5
_TRANSIENT_MAX_BACKOFF_SECONDS = 15.0
_MIN_RETRY_REMAINING_SECONDS = 5.0
_MAX_RETRY_AFTER_HEADER_CHARS = 64


def _extract_status_code(exc: BaseException) -> int | None:
    """Return the HTTP status code on ``exc`` or its attached ``response``."""
    status = getattr(exc, 'status_code', None)
    if status is None:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None) if response is not None else None
    if isinstance(status, int) and not isinstance(status, bool):
        return status
    return None


def output_cap_rejected(exc: BaseException) -> bool:
    """True when a 400 or 422 says the requested output cap exceeds the model's limit."""
    if _extract_status_code(exc) not in _OUTPUT_CAP_REJECTED_STATUS_CODES:
        return False
    text = str(exc).lower()
    return any(key in text for key in _TOKEN_FIELDS)


def _is_timeout_error(exc: BaseException) -> bool:
    """True for stdlib, httpx, or SDK timeout errors, which must not be retried."""
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return True
    if any(cls.__name__ == 'APITimeoutError' for cls in type(exc).__mro__):
        return True
    cause = exc.__cause__
    return cause is not None and isinstance(cause, (TimeoutError, httpx.TimeoutException))


def _is_transient_error(exc: BaseException) -> bool:
    """True for retryable 429/5xx upstream responses or transient connection errors."""
    if _is_timeout_error(exc):
        return False
    status = _extract_status_code(exc)
    if status is not None:
        return status == 429 or 500 <= status < 600
    if isinstance(exc, (httpx.ConnectError, httpx.RemoteProtocolError, ConnectionError)):
        return True
    # OpenAI and Anthropic SDKs wrap connect/protocol drops in APIConnectionError
    # (APITimeoutError subclasses it and is already excluded above).
    return any(cls.__name__ == 'APIConnectionError' for cls in type(exc).__mro__)


def _parse_retry_after(exc: BaseException) -> float | None:
    """Parse a numeric or HTTP-date ``Retry-After`` header from ``exc``."""
    response = getattr(exc, 'response', None)
    headers = getattr(response, 'headers', None) if response is not None else None
    if headers is None:
        headers = getattr(exc, 'headers', None)
    if headers is None:
        return None
    raw: Any = None
    if hasattr(headers, 'get'):
        raw = headers.get('Retry-After')
        if raw is None:
            raw = headers.get('retry-after')
    if raw is None and hasattr(headers, 'items'):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == 'retry-after':
                raw = value
                break
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or len(text) > _MAX_RETRY_AFTER_HEADER_CHARS:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if not math.isfinite(seconds):
            return None
        return max(0.0, seconds)
    try:
        target = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if target is None:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())


def _compute_transient_backoff(exc: BaseException) -> float:
    """Compute bounded retry delay honoring ``Retry-After`` plus small jitter."""
    retry_after = _parse_retry_after(exc)
    base = (
        min(retry_after, _TRANSIENT_MAX_BACKOFF_SECONDS)
        if retry_after is not None
        else _TRANSIENT_BASE_BACKOFF_SECONDS
    )
    jitter = random.uniform(0.0, _TRANSIENT_JITTER_MAX_SECONDS)
    return min(base + jitter, _TRANSIENT_MAX_BACKOFF_SECONDS)


def _metadata(response: Any) -> dict:
    metadata = getattr(response, 'response_metadata', None)
    return metadata if isinstance(metadata, dict) else {}


def _completion_tokens(metadata: dict) -> Any:
    usage = metadata.get('token_usage') or {}
    if not isinstance(usage, dict):
        return None
    output_tokens = usage.get('completion_tokens')
    if output_tokens is None:
        output_tokens = usage.get('output_tokens')
    return output_tokens


def response_hit_output_limit(response: Any, output_cap: int) -> bool:
    """Classify only strong evidence that the provider exhausted output tokens.

    Either the provider says so (``finish_reason`` length / max_tokens), or the
    visible answer is empty while the output tokens reached the requested cap.
    """
    metadata = _metadata(response)
    finish_reason = str(metadata.get('finish_reason') or '').strip().lower()
    if finish_reason in {'length', 'max_tokens'}:
        return True

    content = str(getattr(response, 'content', '') or '').strip()
    if content:
        return False
    try:
        return int(_completion_tokens(metadata) or 0) >= output_cap
    except (TypeError, ValueError):
        return False


def describe_output(response: Any) -> str:
    """One-line ``finish_reason`` / output-token summary for failure logs."""
    metadata = _metadata(response)
    content = str(getattr(response, 'content', '') or '')
    return (
        f"finish_reason={metadata.get('finish_reason')!r} "
        f"completion_tokens={_completion_tokens(metadata)!r} "
        f"content_chars={len(content.strip())}"
    )


async def _acreate(api_config: dict, *, timeout: float, output_cap: int):
    from config.providers import memory_thinking_extra_body
    from utils.llm_client import create_chat_llm_async

    model = api_config['model']
    return await create_chat_llm_async(
        model,
        api_config['base_url'], api_config['api_key'],
        timeout=timeout, max_retries=0,
        max_completion_tokens=output_cap,  # thinking shares this cap with the JSON answer
        # None = no extra_body = the model's native thinking; a few endpoints get
        # an explicit lower-effort form because their native thinking is unbounded.
        extra_body=memory_thinking_extra_body(api_config.get('api_protocol'), output_cap),
        provider_type=api_config.get('provider_type'),
        api_protocol=api_config.get('api_protocol'),
        # These memory calls think on purpose: a chat_template slot must send
        # enable_thinking=true, not the normal-turn false.
        thinking_on=True,
    )


async def aclose_quietly(llm, call_label: str) -> None:
    # Closing is cleanup: a close failure must not mask the call outcome (a
    # raise here would replace a valid response or the original error).
    try:
        await llm.aclose()
    except Exception as exc:
        logger.warning(f"[MemoryThinking] {call_label}: LLM 关闭失败: {exc}")


class ThinkingCallCancelled(Exception):
    """Raised when a caller-supplied ``before_invoke`` gate cancels dispatch."""


async def ainvoke_thinking(
    api_config: dict, prompt: Any, *, timeout: float, call_label: str,
    output_caps: tuple[int, ...] | None = None,
    before_invoke: Callable[[], Awaitable[bool]] | None = None,
) -> tuple[Any, int]:
    """Run one thinking-on memory call; return ``(response, output_cap_used)``.

    ``prompt`` must already be input-budgeted by the caller. ``output_caps``
    is the ladder walked down while the endpoint rejects a cap (a 400 or 422
    naming the token field, raised before anything is generated); by default
    the shared thinking allowance, then the shared guard. Transient upstream
    failures (429/5xx or connection errors, never timeouts or deterministic
    4xx) are retried at most once within the remaining timeout budget (capped
    at ``MEMORY_LLM_HARD_TIMEOUT_SECONDS``). When ``before_invoke`` is supplied,
    it is awaited before client creation and again right before each dispatch
    (including retries); returning ``False`` closes any created client quietly
    and raises ``ThinkingCallCancelled``. Any other exception, and a
    rejection of the last step, propagates unchanged.
    """
    caps = output_caps or (MEMORY_THINKING_OUTPUT_MAX_TOKENS, LLM_OUTPUT_GUARD_MAX_TOKENS)
    effective_timeout = min(timeout, MEMORY_LLM_HARD_TIMEOUT_SECONDS)
    deadline = time.monotonic() + effective_timeout
    transient_retries_used = 0
    pending_transient_exc: Exception | None = None
    step = 0
    call_timeout: float = effective_timeout

    async def _await_before_invoke() -> float:
        remaining = deadline - time.monotonic()
        if pending_transient_exc is not None:
            if remaining < _MIN_RETRY_REMAINING_SECONDS:
                raise pending_transient_exc
        elif remaining <= 0:
            raise TimeoutError(f"{call_label}: timeout budget exhausted before before_invoke")
        assert before_invoke is not None
        try:
            async with asyncio.timeout(remaining) as gate_timeout:
                allowed = await before_invoke()
        except TimeoutError:
            if gate_timeout.expired() and pending_transient_exc is not None:
                raise pending_transient_exc from None
            raise
        if not allowed:
            raise ThinkingCallCancelled()
        remaining = deadline - time.monotonic()
        if pending_transient_exc is not None:
            if remaining < _MIN_RETRY_REMAINING_SECONDS:
                raise pending_transient_exc
        elif remaining <= 0:
            raise TimeoutError(f"{call_label}: timeout budget exhausted during before_invoke")
        return remaining

    while True:
        if before_invoke is not None:
            call_timeout = await _await_before_invoke()
        output_cap = caps[step]
        llm = await _acreate(api_config, timeout=call_timeout, output_cap=output_cap)
        try:
            try:
                if before_invoke is not None:
                    call_timeout = await _await_before_invoke()
                elif pending_transient_exc is not None:
                    call_timeout = deadline - time.monotonic()
                    if call_timeout < _MIN_RETRY_REMAINING_SECONDS:
                        raise pending_transient_exc
                response = await asyncio.wait_for(
                    llm.ainvoke(prompt),  # noqa: LLM_INPUT_BUDGET  # caller passes an already budgeted prompt.
                    timeout=call_timeout,
                )
            finally:
                await aclose_quietly(llm, call_label)
        except ThinkingCallCancelled:
            raise
        except Exception as exc:
            if step + 1 < len(caps) and output_cap_rejected(exc):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning(
                        f"[MemoryThinking] {call_label}: 模型拒绝 {output_cap} 输出额度，"
                        f"但剩余超时预算已耗尽，跳过降档重试"
                    )
                    raise
                logger.info(
                    f"[MemoryThinking] {call_label}: 模型拒绝 {output_cap} 输出额度，"
                    f"改用 {caps[step + 1]} 重试"
                )
                pending_transient_exc = None
                step += 1
                call_timeout = remaining
                continue
            if transient_retries_used < _TRANSIENT_MAX_RETRIES and _is_transient_error(exc):
                delay = _compute_transient_backoff(exc)
                remaining_before_sleep = deadline - time.monotonic()
                if remaining_before_sleep - delay < _MIN_RETRY_REMAINING_SECONDS:
                    logger.warning(
                        f"[MemoryThinking] {call_label}: 上游瞬态错误但剩余超时预算不足 "
                        f"(remaining={remaining_before_sleep:.1f}s, delay={delay:.1f}s)，跳过重试 "
                        f"({type(exc).__name__}, status={_extract_status_code(exc)})"
                    )
                    raise
                transient_retries_used += 1
                pending_transient_exc = exc
                logger.warning(
                    f"[MemoryThinking] {call_label}: 上游瞬态错误 "
                    f"({type(exc).__name__}, status={_extract_status_code(exc)})，"
                    f"{delay:.2f}s 后重试一次"
                )
                await asyncio.sleep(delay)
                remaining_after_sleep = deadline - time.monotonic()
                if remaining_after_sleep < _MIN_RETRY_REMAINING_SECONDS:
                    raise
                call_timeout = remaining_after_sleep
                continue
            raise
        break

    if response_hit_output_limit(response, output_cap):
        logger.warning(
            f"[MemoryThinking] {call_label}: 输出额度 {output_cap} 耗尽 "
            f"({describe_output(response)})"
        )
    return response, output_cap
