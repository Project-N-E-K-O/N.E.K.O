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

"""Model adapter: the loop's ``ModelProvider`` on top of ``utils.llm_client``.

The loop speaks provider-neutral messages and events; ``utils.llm_client``
speaks OpenAI-format message dicts and yields ``LLMStreamChunk``. This module
translates both ways so every provider quirk stays in the one model layer the
rest of the application uses, including ``http://`` endpoints of local models.

Two provider-owned values have to survive a round trip unchanged or the next
request is rejected:

* ``reasoning_content`` of a turn that calls tools (thinking models). It is
  kept as ``ThinkingContent`` and sent back on that assistant message.
* ``extra_content`` on a tool call (Gemini's thought signature). It is kept as
  JSON text in ``ToolCall.thought_signature`` and parsed back when sending.

Anthropic thinking blocks never reach this module: ``ChatAnthropic`` remembers
and replays them itself.

Initial HTTP transport retries (429 / 5xx / connection errors) live in the
underlying model clients (``max_retries``); this layer adds 5-state mid-stream
drop recovery, stream idle watchdog timeouts, HTTP 529 overloaded backoff, and
one-shot non-streaming fallback when a streaming endpoint returns HTTP 404.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import hashlib
import json
import logging
import random
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any, Literal

from nekopower.runtime.loop.messages import (
    AgentMessage,
    AssistantMessage,
    BashExecutionMessage,
    ImageContent,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
    message_text,
)
from nekopower.runtime.loop.provider import CancellationToken
from nekopower.runtime.loop.provider_events import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantMessageEvent,
    AssistantStartEvent,
    TextDeltaEvent,
    TextEndEvent,
    TextStartEvent,
    ThinkingDeltaEvent,
    ThinkingEndEvent,
    ThinkingStartEvent,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.protocol import ModelConfig
from nekopower.runtime.tools.base import INVALID_ARGUMENTS_KEY

logger = logging.getLogger(__name__)

# Backstop on a single text part of a request. Context management keeps the
# conversation as a whole within the window; this bounds one part that it
# cannot shrink, such as an enormous message from the user.
WIRE_TEXT_PART_MAX_TOKENS = 64_000
_CANCEL_POLL_SECONDS = 0.1
_IMAGE_NOT_ACCEPTED = "[image omitted: the model does not accept images]"
_IMAGE_WITHHELD = "[image omitted: the provider refused this picture]"
# Marks thinking that arrived in the provider's ``reasoning_content`` field, the
# only kind that is sent back. Reasoning a model wrote inside ``<think>`` tags
# of its content is kept for the record but never replayed.
REASONING_FIELD_SIGNATURE = "reasoning_content"

_OVERFLOW_PATTERNS = re.compile(
    "|".join(
        [
            r"context[_ ]length[_ ]exceeded",
            r"maximum context length",
            r"context window",
            r"prompt is too long",
            r"too many tokens",
            r"exceeds? the (?:model'?s? )?(?:maximum|max)(?: number of)? (?:input )?tokens",
            r"input (?:is )?too long",
            r"range of input length",
            r"request too large",
            r"reduce the length of the (?:messages|prompt|input)",
            r"input token count .* exceeds",
            # llama.cpp's server ("exceed_context_size_error") and LM Studio.
            r"exceed_context_size",
            r"available context size",
            r"context length of only",
            # Anthropic combined input + max_tokens rejection ("exceed context limit").
            r"exceeds? context limit",
        ]
    ),
    re.IGNORECASE,
)

# Where a provider states its window when it refuses a request as too long.
_STATED_WINDOW_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # OpenAI, DeepSeek, vLLM, OpenRouter: "maximum context length is 32768 tokens".
        r"maximum context length (?:is|of) ([\d,]+)",
        # llama.cpp's server names it in the error object: 'n_ctx': 8192.
        r"['\"]n_ctx['\"]\s*:\s*([\d,]+)",
        # LM Studio: "loaded with context length of only 4096 tokens".
        r"context length of only ([\d,]+)",
        # Anthropic: "prompt is too long: 210000 tokens > 200000 maximum".
        r">\s*([\d,]+) maximum",
        # DashScope: "Range of input length should be [1, 30720]".
        r"range of input length should be \[\s*\d+\s*,\s*([\d,]+)\s*\]",
        # Gemini: "exceeds the maximum number of tokens allowed (1048576)".
        r"maximum number of tokens allowed \(([\d,]+)\)",
    )
)
_STATED_WINDOW_RANGE = (1_024, 10_000_000)


class ContextOverflowError(Exception):
    """The provider refused the request because the input exceeds its window."""

    def __init__(self, message: str, *, from_fallback: bool = False) -> None:
        super().__init__(message)
        self.from_fallback: bool = from_fallback


class RequestRefusedError(Exception):
    """The provider refused the request outright, in words that say nothing recognized about its length.

    With a status a request that is too long is refused with
    (``OVERFLOW_STATUSES``), and before any output. Whether it was too long
    is for the session to judge, which knows how long it was.
    """

    def __init__(
        self,
        message: str,
        *,
        error_kind: ErrorKind | None = None,
        from_fallback: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_kind: ErrorKind | None = error_kind
        self.from_fallback: bool = from_fallback


class ModelRequestError(Exception):
    """A one-shot model request (see ``complete``) failed."""

    def __init__(
        self,
        message: str,
        *,
        from_fallback: bool = False,
        model: str | None = None,
    ) -> None:
        super().__init__(message)
        self.from_fallback: bool = from_fallback
        self.model: str | None = model


# The statuses a provider refuses a request that is too long with.
OVERFLOW_STATUSES = (400, 413, 422)


def is_context_overflow(error: BaseException) -> bool:
    """Recognize a provider's "input too long" rejection from its message."""
    status = _extract_status_code(error)
    if status is not None and status not in OVERFLOW_STATUSES:
        return False
    return says_context_overflow(str(error))


def says_context_overflow(said: str) -> bool:
    """Whether what a provider answered a refused request with says that its input was too long."""
    return bool(_OVERFLOW_PATTERNS.search(said)) or parse_combined_overflow(said) is not None


# What a failed model request says when the provider refused its API key: the
# SDK's error class, the HTTP status as the SDKs write it into the message,
# or the provider's own words.
_KEY_REFUSED_PATTERNS = re.compile(
    r"authenticationerror|permissiondeniederror|invalid[_ ]api[_ ]key|incorrect api key|"
    r"invalid subscription key|api key (?:is )?(?:invalid|not valid|expired)|\b401 unauthorized\b|"
    r"(?:error code|status code)[:= ]*(?:401|403)\b|\bhttp (?:401|403)\b",
    re.IGNORECASE,
)
# A 403 (as opposed to a 401) may be a refusal of where the request came from
# rather than of the key: told apart by the providers' own wording for that.
_FORBIDDEN_PATTERNS = re.compile(r"\b403\b|permissiondeniederror", re.IGNORECASE)
# What it says when the account behind the key has no quota or balance left:
# words that only an account with nothing left is answered with.
_ACCOUNT_EMPTY_PATTERNS = re.compile(
    r"insufficient_quota|insufficient[_ ](?:balance|credits?|funds)|exceeded_current_quota|"
    r"out of credits?|credit balance is too low|"
    r"\barrearage\b|\boverdue\b|余额不足|欠费",
    re.IGNORECASE,
)
# Wordings that may be either: a quota used up, or one of the short-term
# limits below. Taken for an account with nothing left only without them.
# ("You exceeded your current quota" among them: OpenAI says it with
# ``insufficient_quota`` when the account is empty, Gemini with a wait when
# a per-minute limit was reached.)
_QUOTA_WORDS_PATTERNS = re.compile(
    r"insufficient\s+quota|quota (?:has been )?exceeded|exceeded (?:your |the )?(?:current )?quota|out of quota|额度(?:已)?(?:用尽|用完|不足)",
    re.IGNORECASE,
)
# A limit that waiting lifts: per second, minute or hour, a rate limit, a
# wait the provider names. Not a reason to pay or to change the API.
_SHORT_TERM_LIMIT_PATTERNS = re.compile(
    r"per (?:second|minute|hour)|for this (?:second|minute|hour)|\b(?:rpm|tpm|rps)\b|"
    r"rate[_ ]limit|try again|retry (?:after|later|in)|please retry|稍后(?:再试|重试)|每秒|每分钟|每小时|限流|频率",
    re.IGNORECASE,
)

# A 403 for where the request came from is not about the key. Only the
# wordings for that: "regional endpoint" and the like say nothing of it.
_REGION_REFUSAL_PATTERNS = re.compile(
    r"unsupported_country_region_territory|"
    r"\b(?:unsupported|not supported|not available)\b.{0,40}\b(?:country|countries|region|regions|territory|territories|location)\b|"
    r"\b(?:country|region|territory|location)\b.{0,40}\b(?:not supported|unsupported|is not available)\b",
    re.IGNORECASE,
)

# The kinds ``model_failure_kind`` returns.
MODEL_KEY_REFUSED = "model_key"
MODEL_QUOTA_USED_UP = "model_quota"


def model_failure_kind(said: str) -> str | None:
    """Return why a model request failed when it is one the user has to fix, from what the failure said.

    ``MODEL_KEY_REFUSED``: the provider refused the API key (wrong, expired,
    or not allowed to use the model). ``MODEL_QUOTA_USED_UP``: the account
    has no quota or balance left. None for anything else, a rate limit among
    them. Read from the text, as the SDKs fold the HTTP status into it and
    the text is all that reaches the host.
    """
    text = str(said or "")
    if _ACCOUNT_EMPTY_PATTERNS.search(text):
        return MODEL_QUOTA_USED_UP
    if _QUOTA_WORDS_PATTERNS.search(text):
        # A quota that is used up, or one that waiting lifts: either way not
        # the key, whatever status it came with.
        return None if _SHORT_TERM_LIMIT_PATTERNS.search(text) else MODEL_QUOTA_USED_UP
    if _KEY_REFUSED_PATTERNS.search(text):
        if _FORBIDDEN_PATTERNS.search(text) and _REGION_REFUSAL_PATTERNS.search(text):
            return None
        return MODEL_KEY_REFUSED
    return None


def window_from_overflow(said: str) -> int | None:
    """Return the context window a provider stated when it refused a request as too long, if it stated one.

    Read from the wordings the common providers use; a refusal in other
    words, or one that names no number, teaches nothing. Only asked of what
    ``is_context_overflow`` recognized. A number that cannot be a window is
    not taken for one.
    """
    low, high = _STATED_WINDOW_RANGE
    for pattern in _STATED_WINDOW_PATTERNS:
        found = pattern.search(said)
        if found is None:
            continue
        try:
            stated = int(found.group(1).replace(",", ""))
        except ValueError:
            continue
        if low <= stated <= high:
            return stated
    return None


# Combined "input + max_tokens > limit" overflow messages where lowering
# max_tokens avoids unnecessary compaction.
_COMBINED_OVERFLOW_PATTERNS = (
    # Anthropic: "input length and max_tokens exceed context limit: 195000 + 8192 > 200000"
    (re.compile(r"(\d[\d,]*)\s*\+\s*(\d[\d,]*)\s*>\s*(\d[\d,]*)", re.IGNORECASE), (1, 3)),
    # OpenAI / vLLM / OpenRouter:
    # "maximum context length is 128000 tokens. However, you requested 130000 tokens
    #  (122000 in the messages, 8000 in the completion)"
    (
        re.compile(
            r"maximum context length (?:is|of) ([\d,]+)[^\n]*?\(\s*([\d,]+)\s+in the messages",
            re.IGNORECASE,
        ),
        (2, 1),
    ),
    # Generic: "input tokens (195000) + max_tokens (8192) exceeds 200000"
    (
        re.compile(
            r"input(?: token)?s?[^0-9\n]{0,20}([\d,]+)[^0-9\n]{0,20}\+[^0-9\n]{0,20}"
            r"(?:max_tokens|max_completion_tokens|output|completion)[^0-9\n]{0,20}([\d,]+)"
            r"[^0-9\n]{0,30}(?:exceeds?|limit|maximum|>)[^0-9\n]{0,20}([\d,]+)",
            re.IGNORECASE,
        ),
        (1, 3),
    ),
)


def parse_combined_overflow(said: str) -> tuple[int, int] | None:
    """Return ``(input_tokens, limit)`` when an overflow comes from ``input + max_tokens > limit``.

    Only returns a pair when ``0 < input_tokens < limit`` so lowering
    ``max_tokens`` can actually let the request fit without compaction.
    """
    low, high = _STATED_WINDOW_RANGE
    for pattern, (input_group, limit_group) in _COMBINED_OVERFLOW_PATTERNS:
        found = pattern.search(said)
        if found is None:
            continue
        try:
            input_tokens = int(found.group(input_group).replace(",", ""))
            limit = int(found.group(limit_group).replace(",", ""))
        except ValueError:
            continue
        if 0 < input_tokens < limit and low <= limit <= high:
            return input_tokens, limit
    return None


class _StreamIdleTimeoutError(TimeoutError):
    """Raised when an open model stream yields no chunk for the idle timeout."""


_TRANSIENT_STREAM_ERROR_NAMES = frozenset(
    {
        "RemoteProtocolError",
        "ReadError",
        "ReadTimeout",
        "ConnectError",
        "ConnectTimeout",
        "WriteError",
        "WriteTimeout",
        "CloseError",
        "ProtocolError",
        "APIConnectionError",
        "APITimeoutError",
        "IncompleteRead",
    }
)
_TRANSIENT_STREAM_DROP_PATTERNS = re.compile(
    r"incomplete chunked read|peer closed connection|unexpected eof|stream stalled|"
    r"stream closed unexpectedly|connection reset|broken pipe|server disconnected",
    re.IGNORECASE,
)
_OVERLOADED_529_PATTERNS = re.compile(r"\b529\b|overloaded_error", re.IGNORECASE)
_RETRY_AFTER_PATTERNS = re.compile(
    r"retry[- ]after[:=\s]+([\d.]+)|(?:try again|retry) in\s+([\d.]+)\s*s(?:ec(?:ond)?s?)?",
    re.IGNORECASE,
)


def _is_transient_stream_drop(exc: BaseException) -> bool:
    """Whether ``exc`` indicates a transport drop or stall mid-stream."""
    if isinstance(exc, (_StreamIdleTimeoutError, ConnectionError, TimeoutError, asyncio.TimeoutError, EOFError)):
        return True
    for cls in type(exc).__mro__:
        if cls.__name__ in _TRANSIENT_STREAM_ERROR_NAMES:
            return True
    return bool(_TRANSIENT_STREAM_DROP_PATTERNS.search(str(exc)))


def _is_overloaded_529(exc: BaseException) -> bool:
    """Whether ``exc`` is an HTTP 529 overloaded refusal (or 500/503 proxy-wrapped overload)."""
    code = _extract_status_code(exc)
    if code is not None:
        if code == 529:
            return True
        if code in (500, 503):
            return bool(_OVERLOADED_529_PATTERNS.search(str(exc)))
        return False
    return bool(_OVERLOADED_529_PATTERNS.search(str(exc)))


def _parse_retry_after(exc: BaseException, *, cap: float) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    raw = None
    if headers is not None and hasattr(headers, "get"):
        raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is not None:
        try:
            seconds = float(str(raw).strip())
            if seconds >= 0:
                return min(seconds, cap)
        except ValueError:
            # Non-numeric Retry-After (for example HTTP-date): fall through to body/backoff.
            pass
    found = _RETRY_AFTER_PATTERNS.search(str(exc))
    if found is not None:
        raw_match = found.group(1) or found.group(2)
        if raw_match:
            try:
                seconds = float(raw_match)
                if seconds >= 0:
                    return min(seconds, cap)
            except ValueError:
                # Ignore unparseable retry hints and fall back to exponential backoff.
                pass
    return None


def _retry_delay(attempt: int, exc: BaseException) -> float:
    from config.nekopower_settings import (
        TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS,
        TASK_AGENT_STREAM_BACKOFF_MAX_SECONDS,
    )

    cap = max(0.0, float(TASK_AGENT_STREAM_BACKOFF_MAX_SECONDS))
    hinted = _parse_retry_after(exc, cap=cap)
    if hinted is not None:
        return hinted
    base = max(0.0, float(TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS))
    delay = min(cap, base * (2 ** attempt))
    return delay * random.uniform(0.75, 1.25)


async def _sleep_cancellable(seconds: float, signal: CancellationToken | None) -> None:
    if seconds <= 0:
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        if signal is not None and signal.is_cancelled():
            raise _Aborted
        remaining = deadline - loop.time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(_CANCEL_POLL_SECONDS, remaining))


# What a provider says when a request carries a picture its model cannot take.
# Each alternative names the picture and the refusal together, so an error
# that merely mentions an image (a failed download, a size limit) is not
# taken for one.
_IMAGE_REFUSAL_PATTERNS = re.compile(
    "|".join(
        [
            r"image_url[^.\n]{0,80}(?:only supported|not supported|unsupported|unknown variant|unexpected)",
            r"unknown variant [`'\"]?image_url",
            r"(?:does not|doesn't|do not|cannot|can't|not) support[^.\n]{0,40}(?:image|vision|multimodal|multi-modal)",
            r"(?:image|vision|multimodal|multi-modal)[^.\n]{0,40}(?:is|are) not supported",
            r"(?:image|vision)[^.\n]{0,20}input[^.\n]{0,40}(?:not supported|unsupported|not enabled|not available)",
            # A router with no upstream that takes pictures for this model (HTTP 404).
            r"no endpoints? found that supports?[^.\n]{0,20}(?:image|vision|multimodal|multi-modal)",
            r"invalid content type[^.\n]{0,40}image",
            r"expected [`'\"]?text[`'\"]?[^.\n]{0,40}image_url",
            r"不支持[^。\n]{0,12}(?:图片|图像|视觉|多模态)",
            r"(?:图片|图像|视觉|多模态)[^。\n]{0,12}不支持",
        ]
    ),
    re.IGNORECASE,
)


# An error that speaks of pictures at all.
_MENTIONS_PICTURES = re.compile(r"image|vision|multimodal|multi-modal|picture|图片|图像|视觉|多模态", re.IGNORECASE)

# What makes a refusal one of *these* pictures and not of pictures as such:
# their format, their size, that they could not be read. A model that takes
# pictures says such things too, so nothing is concluded about the model from
# them. These words are about pictures wherever in the error they stand.
_ABOUT_THESE_PICTURES = re.compile(
    "|".join(
        [
            r"format|mime|media type|file type|extension",
            r"size|large|big|dimension|resolution|pixel|megabyte|\bMB\b|\bKB\b|bytes|payload|entity",
            r"decod|base64|corrupt|invalid image|malformed|could not (?:be )?process|unable to process|cannot (?:be )?process",
            r"download|fetch|\burl\b|expired|not found at",
            r"格式|尺寸|过大|太大|大小|分辨率|像素|下载|解码|损坏|无法处理",
        ]
    ),
    re.IGNORECASE,
)

# The same of how many pictures there are and where they stand in the
# request. Words like these turn up in what a gateway appends to every error
# as well ("Max Retries: 2", a rate limit), so they only count in a sentence
# that speaks of pictures.
_LIMITS_ON_PICTURES = re.compile(
    "|".join(
        [
            r"too many|multiple|more than|at most|maximum|\bmax\b|limit|exceed|count|number of",
            r"system (?:message|prompt)|\brole\b|assistant message",
            r"数量|多张|张数|超过|超出|上限|系统消息",
        ]
    ),
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.\n。；;!?！？]")

# "At most 0 images" is no limit on pictures: it is a model that takes none
# (what vLLM answers for a model without vision).
_NO_PICTURE_ALLOWED = re.compile(
    r"\b(?:at most|a maximum of|maximum(?: of)?|max(?: of)?|up to|limit(?:ed)? (?:of|to)) (?:0|zero|no) (?:image|picture)",
    re.IGNORECASE,
)


def _about_these_pictures(text: str) -> bool:
    if _ABOUT_THESE_PICTURES.search(text):
        return True
    return any(
        _MENTIONS_PICTURES.search(sentence) and _LIMITS_ON_PICTURES.search(sentence)
        for sentence in _SENTENCE_END.split(text)
    )

REFUSAL_OF_THE_MODEL = "model"
REFUSAL_OF_THESE_PICTURES = "pictures"
# A provider that has refused the pictures of this many requests of a session
# is sent no more pictures in that session: each refusal costs a request, and
# a tool that takes a screenshot at every step would pay it at every step.
PICTURE_REFUSALS_BEFORE_GOING_WITHOUT = 2


def image_refusal(error: BaseException) -> str | None:
    """Say whether a provider's rejection is about the pictures a request carried, and of which kind.

    ``REFUSAL_OF_THE_MODEL``: the model takes no pictures at all; worth
    remembering. ``REFUSAL_OF_THESE_PICTURES``: it would not take these (a
    format, a size, too many of them); the request can go once more without
    them, and nothing follows for the model. None: not about pictures.
    Only asked of a request that carried pictures.
    """
    if is_context_overflow(error):
        # The input is too long, pictures or not ("... tokens (including
        # image tokens)"): the loop makes the context shorter. Taken for a
        # refusal of pictures, two of these would end the pictures of the
        # session, and with them the tools that work from pictures.
        return None
    status = getattr(error, "status_code", None)
    if status == 413:
        # Too large a request: the pictures are what weighs.
        return REFUSAL_OF_THESE_PICTURES
    if status is not None and status not in (400, 404, 415, 422):
        return None
    text = str(error)
    if not _MENTIONS_PICTURES.search(text):
        return None
    if _NO_PICTURE_ALLOWED.search(text):
        return REFUSAL_OF_THE_MODEL
    if _IMAGE_REFUSAL_PATTERNS.search(text) and not _about_these_pictures(text):
        return REFUSAL_OF_THE_MODEL
    if status is None:
        # No status to go by: only what is plainly a refusal counts.
        return REFUSAL_OF_THESE_PICTURES if _IMAGE_REFUSAL_PATTERNS.search(text) else None
    return REFUSAL_OF_THESE_PICTURES


def is_image_refusal(error: BaseException) -> bool:
    """Recognize a provider's "this model takes no pictures" rejection from its message."""
    return image_refusal(error) == REFUSAL_OF_THE_MODEL


def _image_key(image: ImageContent) -> str:
    """Return what a picture is known by, to leave it out of later requests."""
    return hashlib.sha1(image.data.encode("ascii", errors="replace"), usedforsecurity=False).hexdigest()


def _image_keys(messages: Sequence[AgentMessage]) -> set[str]:
    keys: set[str] = set()
    for message in messages:
        content = getattr(message, "content", None)
        if isinstance(content, list):
            keys.update(_image_key(block) for block in content if isinstance(block, ImageContent))
    return keys


def _ordered_image_keys(messages: Sequence[AgentMessage]) -> list[str]:
    """Return distinct image keys ordered by their last occurrence, oldest first."""
    ordered: list[str] = []
    seen: set[str] = set()
    for message in reversed(messages):
        content = getattr(message, "content", None)
        if isinstance(content, list):
            for block in reversed(content):
                if isinstance(block, ImageContent):
                    key = _image_key(block)
                    if key not in seen:
                        seen.add(key)
                        ordered.append(key)
    ordered.reverse()
    return ordered


# ---------------------------------------------------------------------------
# Loop messages -> OpenAI-format messages
# ---------------------------------------------------------------------------


def _bounded(text: str, part_max_tokens: int) -> str:
    """Head/tail-truncate one text part that exceeds the per-part token cap."""
    # A token is at least one byte, so a short text cannot exceed the cap and
    # is not tokenized at all.
    if len(text.encode("utf-8", errors="replace")) <= part_max_tokens:
        return text
    from utils.tokenize import truncate_head_tail_tokens

    half = part_max_tokens // 2
    return truncate_head_tail_tokens(
        text, half, part_max_tokens - half, separator="\n[... middle omitted ...]\n"
    )


def _image_part(image: ImageContent) -> dict[str, Any]:
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{image.mime_type};base64,{image.data}"},
    }


def _user_content(content: str | list[Any], *, supports_images: bool, cap: int, withheld: frozenset[str]) -> Any:
    if isinstance(content, str):
        return _bounded(content, cap)
    parts: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, TextContent):
            parts.append({"type": "text", "text": _bounded(block.text, cap)})
        elif isinstance(block, ImageContent):
            if not supports_images:
                parts.append({"type": "text", "text": _IMAGE_NOT_ACCEPTED})
            elif withheld and _image_key(block) in withheld:
                parts.append({"type": "text", "text": _IMAGE_WITHHELD})
            else:
                parts.append(_image_part(block))
    if all(part["type"] == "text" for part in parts):
        return "\n".join(part["text"] for part in parts)
    return parts


def _tool_call_wire(call: ToolCall) -> dict[str, Any]:
    arguments = call.arguments
    if INVALID_ARGUMENTS_KEY in arguments:
        # Send back what the model actually wrote, so its history stays its own.
        raw = str(arguments[INVALID_ARGUMENTS_KEY])
        try:
            json.loads(raw)
            text = raw
        except ValueError:
            text = json.dumps({INVALID_ARGUMENTS_KEY: raw}, ensure_ascii=False)
    else:
        text = json.dumps(arguments, ensure_ascii=False)
    entry: dict[str, Any] = {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": text},
    }
    if call.thought_signature:
        try:
            extra = json.loads(call.thought_signature)
        except ValueError:
            extra = None
        if isinstance(extra, dict) and extra:
            entry["extra_content"] = extra
    return entry


def to_wire_messages(
    system: str,
    messages: Sequence[AgentMessage],
    *,
    anthropic: bool,
    supports_images: bool,
    part_max_tokens: int,
    withheld: frozenset[str] = frozenset(),
    merge_consecutive_users: bool = False,
) -> list[dict[str, Any]]:
    """Convert a loop transcript into OpenAI-format message dicts.

    ``anthropic`` selects how tool results carry images: the Anthropic client
    accepts them inside the tool message, while OpenAI-compatible endpoints
    only take text there, so images follow in a user message placed after the
    tool results of that turn. ``withheld`` names pictures (``_image_key``)
    the provider refused: a line of text stands in their place. When
    ``merge_consecutive_users`` is True, consecutive plain-text user messages
    (e.g. runtime notices followed by user text) are merged into a single user
    turn to improve cross-provider compatibility and keep trailing cache
    breakpoints stable.

    Without ``anthropic`` the system prompt stays one string with the boundary
    collapsed to a blank line; its ``metadata`` records where the static head
    ends (``cache_static_prefix_len``). The OpenAI-compatible client reads that
    only when explicit caching is in effect (to cut the head into a system
    message of its own for breakpoint 1) and strips ``metadata`` before
    sending, so every other endpoint receives the same bytes as before.
    """
    from config.prompts import prompts_nekopower as texts
    from nekopower.runtime.prompt import split_system_prompt, wrap_system_reminder
    from utils.llm_client.cache_control import CACHE_STATIC_PREFIX_LEN_KEY

    wire: list[dict[str, Any]] = []
    if system:
        if anthropic:
            static, dynamic = split_system_prompt(system)
            if static and dynamic:
                wire.append(
                    {
                        "role": "system",
                        "content": [
                            {
                                "type": "text",
                                "text": static,
                                "cache_control": {"type": "ephemeral", "scope": "global"},
                            },
                            {"type": "text", "text": dynamic},
                        ],
                    }
                )
            else:
                wire.append({"role": "system", "content": static or dynamic})
        else:
            # Same text as ``strip_system_prompt_boundary(system)``.
            static, dynamic = split_system_prompt(system)
            system_entry: dict[str, Any] = {
                "role": "system",
                "content": "\n\n".join(part for part in (static, dynamic) if part),
            }
            if static and dynamic:
                system_entry["metadata"] = {CACHE_STATIC_PREFIX_LEN_KEY: len(static)}
            wire.append(system_entry)
    deferred_images: list[dict[str, Any]] = []

    def append_user(content: Any) -> None:
        # Merge adjacent plain-text user/notice turns when enabled without
        # touching multipart image messages (such as deferred OpenAI tool images).
        if (
            merge_consecutive_users
            and isinstance(content, str)
            and wire
            and wire[-1].get("role") == "user"
            and isinstance(wire[-1].get("content"), str)
        ):
            prev = wire[-1]["content"]
            wire[-1]["content"] = f"{prev}\n\n{content}" if prev and content else (prev or content)
        else:
            wire.append({"role": "user", "content": content})

    def flush_images() -> None:
        if deferred_images:
            wire.append({"role": "user", "content": list(deferred_images)})
            deferred_images.clear()

    for message in messages:
        if not isinstance(message, ToolResultMessage):
            flush_images()
        if isinstance(message, UserMessage):
            append_user(
                _user_content(
                    message.content, supports_images=supports_images, cap=part_max_tokens, withheld=withheld
                )
            )
        elif isinstance(message, AssistantMessage):
            text = message.text
            calls = [_tool_call_wire(call) for call in message.tool_calls]
            if not text and not calls:
                continue
            if message.stop_reason == "aborted" and text.strip() and not calls:
                fenced = wrap_system_reminder(text, tag="interrupted-output")
                text = f"{fenced}\n{texts.INTERRUPTED_OUTPUT_NOTE}"
            entry: dict[str, Any] = {"role": "assistant", "content": text}
            if calls:
                entry["tool_calls"] = calls
                thinking = "".join(
                    block.thinking
                    for block in message.content
                    if isinstance(block, ThinkingContent)
                    and block.thinking_signature == REASONING_FIELD_SIGNATURE
                )
                if thinking:
                    entry["reasoning_content"] = thinking
            wire.append(entry)
        elif isinstance(message, ToolResultMessage):
            text = _bounded(message.text, part_max_tokens) or "(empty result)"
            if message.is_error and not text.startswith("Error: "):
                text = f"Error: {text}"
            images = [block for block in message.content if isinstance(block, ImageContent)]
            content: Any = text
            if images and supports_images and withheld:
                kept = [image for image in images if _image_key(image) not in withheld]
                if len(kept) < len(images):
                    text = f"{text}\n{_IMAGE_WITHHELD}"
                    content = text
                images = kept
            if images and not supports_images:
                content = f"{text}\n{_IMAGE_NOT_ACCEPTED}"
            elif images and anthropic:
                content = [{"type": "text", "text": text}, *(_image_part(i) for i in images)]
            elif images:
                deferred_images.append(
                    {
                        "type": "text",
                        "text": f"Image returned by the {message.tool_name} call {message.tool_call_id}:",
                    }
                )
                deferred_images.extend(_image_part(image) for image in images)
            wire.append({"role": "tool", "tool_call_id": message.tool_call_id, "content": content})
        elif isinstance(message, BashExecutionMessage):
            if not message.exclude_from_context:
                header = f"[Command output: `{message.command}`]" if message.command else "[Command output]"
                append_user(_bounded(f"{header}\n{message.output}", part_max_tokens))
        else:
            append_user(_bounded(message_text(message), part_max_tokens))
    flush_images()
    return wire


def to_wire_tools(tools: Sequence[AgentTool]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.parameters),
            },
        }
        for tool in tools
    ]


# ---------------------------------------------------------------------------
# Stream chunks -> loop events
# ---------------------------------------------------------------------------


def usage_from_metadata(metadata: dict[str, Any]) -> Usage:
    """Map the model layer's usage dict onto the loop's ``Usage``."""

    def number(*keys: str) -> int | None:
        for key in keys:
            value = metadata.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return int(value)
        return None

    def sub_number(container: Any, key: str) -> int | None:
        if not isinstance(container, dict):
            return None
        value = container.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
        return None

    def details_dict(value: Any) -> dict[str, Any] | None:
        if isinstance(value, dict):
            return value
        if value is not None and hasattr(value, "model_dump"):
            try:
                dumped = value.model_dump()
                if isinstance(dumped, dict):
                    return dumped
            except Exception:
                # Fall through to __dict__ inspection when model_dump fails on custom SDK objects.
                pass
        if value is not None and hasattr(value, "__dict__"):
            dumped = {k: v for k, v in vars(value).items() if not k.startswith("_")}
            return dumped or None
        return None

    output = number("completion_tokens", "output_tokens")
    cache_write_1h: int | None = None
    prompt_details = details_dict(metadata.get("prompt_tokens_details"))
    input_details = details_dict(metadata.get("input_tokens_details"))
    has_anthropic_cache = any(
        metadata.get(k) is not None
        for k in ("cache_read_input_tokens", "cache_creation_input_tokens", "cache_creation")
    )
    has_openai_cache = (
        prompt_details is not None
        or input_details is not None
        or any(
            metadata.get(k) is not None
            for k in ("cached_tokens", "prompt_cache_hit_tokens", "cached_content_token_count")
        )
    )
    if metadata.get("input_tokens") is not None and (has_anthropic_cache or not has_openai_cache):
        # Anthropic shape: input excludes the cached portions.
        fresh = number("input_tokens")
        cache_read = number("cache_read_input_tokens")
        cache_write = number("cache_creation_input_tokens")
        creation = metadata.get("cache_creation")
        ephemeral_5m = sub_number(creation, "ephemeral_5m_input_tokens")
        ephemeral_1h = sub_number(creation, "ephemeral_1h_input_tokens")
        if ephemeral_1h is not None:
            cache_write_1h = ephemeral_1h
        if (cache_write or 0) <= 0 and (ephemeral_5m is not None or ephemeral_1h is not None):
            cache_write = max(0, (ephemeral_5m or 0) + (ephemeral_1h or 0))
    else:
        cache_read = None
        for details in (prompt_details, input_details):
            if isinstance(details, dict):
                raw_cached = details.get("cached_tokens")
                if isinstance(raw_cached, int) and not isinstance(raw_cached, bool) and raw_cached >= 0:
                    cache_read = raw_cached
                    break
        if not cache_read:
            fallback_keys = (
                ("cached_tokens", "prompt_cache_hit_tokens", "cached_content_token_count")
                if metadata.get("input_tokens") is not None
                else (
                    "cached_tokens",
                    "prompt_cache_hit_tokens",
                    "cached_content_token_count",
                    "cache_read_input_tokens",
                )
            )
            for top_key in fallback_keys:
                raw_top = metadata.get(top_key)
                if isinstance(raw_top, int) and not isinstance(raw_top, bool) and raw_top >= 0:
                    cache_read = raw_top
                    break
        cache_write = None
        for details in (prompt_details, input_details):
            if isinstance(details, dict):
                raw_created = details.get("cache_creation_input_tokens")
                if isinstance(raw_created, int) and not isinstance(raw_created, bool) and raw_created >= 0:
                    cache_write = raw_created
                    break
        prompt = number("prompt_tokens", "input_tokens")
        cached = (cache_read or 0) + (cache_write or 0)
        fresh = prompt - cached if prompt is not None and prompt >= cached else None
    reasoning: int | None = None
    completion_details = metadata.get("completion_tokens_details")
    if isinstance(completion_details, dict) and isinstance(
        completion_details.get("reasoning_tokens"), int
    ):
        reasoning = int(completion_details["reasoning_tokens"])
    # Keep the wire defaults while preserving the difference between an
    # omitted component and an explicit zero in Usage.model_fields_set.
    components = {"input": fresh, "output": output, "cache_read": cache_read, "cache_write": cache_write}
    reported = {key: value for key, value in components.items() if value is not None}
    total = number("total_tokens") or sum(reported.values())
    return Usage(
        **reported,
        cache_write_1h=cache_write_1h,
        reasoning=reasoning,
        total_tokens=total,
    )


ErrorKind = Literal[
    "rate_limit",
    "auth",
    "billing",
    "invalid_request",
    "server_error",
    "max_output_tokens",
    "empty_completion",
    "context_overflow",
    "unknown",
]

_AUTH_ERROR_RE = re.compile(
    r"\b(?:invalid[_\s-]?api[_\s-]?key|unauthorized|authentication|forbidden|permission[_\s-]?denied)\b",
    re.IGNORECASE,
)
_BILLING_ERROR_CODES = frozenset(
    {
        "insufficient_quota",
        "exceeded_current_quota",
        "billing_hard_limit_reached",
        "billing_not_active",
        "insufficient_balance",
        "credit_balance_too_low",
        "quota_exhausted",
        "monthly_quota_exceeded",
    }
)
_RATE_LIMIT_ERROR_CODES = frozenset(
    {
        "rate_limit_exceeded",
        "rate_limit_error",
        "too_many_requests",
        "requests_per_minute_limit_exceeded",
        "tokens_per_minute_limit_exceeded",
    }
)
_BILLING_ERROR_RE = re.compile(
    r"\b(?:insufficient_quota|insufficient[_\s-]?(?:balance|credit|funds)|"
    r"payment[_\s-]+(?:required|declined|failed|method[_\s-]+(?:was[_\s-]+)?(?:declined|rejected|failed|expired|invalid|required))|"
    r"card[_\s-]+(?:was[_\s-]+)?(?:declined|rejected|expired)|"
    r"billing[_\s-]+(?:hard[_\s-]+limit|limit[_\s-]+(?:reached|exceeded)|not[_\s-]+active|disabled|suspended|error|failed|issue|required|quota)|"
    r"(?:low|zero|no|empty|insufficient|negative)[_\s-]+credit[_\s-]?balance|"
    r"credit[_\s-]?balance[_\s-]+(?:is[_\s-]+)?(?:too[_\s-]+low|exhausted|depleted|insufficient|zero|empty|exceeded)|"
    r"(?:monthly|account|plan|subscription|billing)[_\s-]+quota[_\s-]+(?:exhausted|exceeded|depleted|reached))\b",
    re.IGNORECASE,
)
_GENERIC_QUOTA_EXHAUSTED_RE = re.compile(
    r"\b(?:insufficient[\s-]+quota|quota[_\s-]+(?:exhausted|depleted))\b",
    re.IGNORECASE,
)


def _extract_structured_error_codes(exc: BaseException | str) -> tuple[str, ...]:
    """Extract normalized structured error code/type strings from an SDK exception."""
    if isinstance(exc, str):
        return ()
    candidates: list[object] = [
        getattr(exc, "code", None),
        getattr(exc, "error_code", None),
        getattr(exc, "type", None),
    ]
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        candidates.extend([body.get("code"), body.get("type")])
        nested = body.get("error")
        if isinstance(nested, dict):
            candidates.extend([nested.get("code"), nested.get("type")])
    return tuple(raw.strip().lower() for raw in candidates if isinstance(raw, str) and raw.strip())


def _has_structured_billing_code(exc: BaseException | str) -> bool:
    """Check structured SDK error attributes/payloads for billing or quota exhaustion codes."""
    return any(code in _BILLING_ERROR_CODES for code in _extract_structured_error_codes(exc))


def _has_structured_rate_limit_code(exc: BaseException | str) -> bool:
    """Check structured SDK error attributes/payloads for explicit short-term rate-limit codes."""
    return any(code in _RATE_LIMIT_ERROR_CODES for code in _extract_structured_error_codes(exc))


def _is_billing_or_quota_exhaustion(exc: BaseException | str, text: str) -> bool:
    """Return True when a failure reflects account billing/quota exhaustion rather than short-term throttling."""
    if _has_structured_billing_code(exc):
        return True
    if _BILLING_ERROR_RE.search(text) or _ACCOUNT_EMPTY_PATTERNS.search(text):
        return True
    if _has_structured_rate_limit_code(exc):
        return False
    if _GENERIC_QUOTA_EXHAUSTED_RE.search(text):
        return not (_SHORT_TERM_LIMIT_PATTERNS.search(text) or _RATE_LIMIT_ERROR_RE.search(text))
    return model_failure_kind(text) == MODEL_QUOTA_USED_UP
_RATE_LIMIT_ERROR_RE = re.compile(
    r"\b(?:rate[_\s-]?limit|too\s+many\s+requests|requests\s+per\s+(?:minute|second|day)|tpm|rpm)\b",
    re.IGNORECASE,
)
_SERVER_ERROR_RE = re.compile(
    r"\b(?:overloaded|service[_\s-]?unavailable|bad[_\s-]?gateway|gateway[_\s-]?timeout|"
    r"internal[_\s-]?server[_\s-]?error|timed?\s*out|connection\s+(?:reset|refused|closed|error)|"
    r"stream\s+stalled|remoteprotocolerror|apiconnectionerror)\b",
    re.IGNORECASE,
)


def classify_model_error(exc: BaseException | str, status_code: int | None = None) -> ErrorKind:
    """Classify a model/transport failure into a structured ``ErrorKind``."""
    if isinstance(exc, ContextOverflowError):
        return "context_overflow"
    code = status_code
    if code is None and not isinstance(exc, str):
        raw_code = getattr(exc, "status_code", None)
        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
            code = raw_code
        else:
            response = getattr(exc, "response", None)
            resp_code = getattr(response, "status_code", None)
            if isinstance(resp_code, int) and not isinstance(resp_code, bool):
                code = resp_code
    text = str(exc)
    if (isinstance(exc, BaseException) and is_context_overflow(exc)) or (
        isinstance(exc, str)
        and (code is None or code in OVERFLOW_STATUSES)
        and says_context_overflow(text)
    ):
        return "context_overflow"
    if code in (401, 403):
        return "auth"
    if code == 402:
        return "billing"
    if code == 429:
        if _is_billing_or_quota_exhaustion(exc, text):
            return "billing"
        return "rate_limit"
    if code in (500, 502, 503, 504, 529):
        return "server_error"
    if code in (400, 404, 422):
        if _is_billing_or_quota_exhaustion(exc, text):
            return "billing"
        if _AUTH_ERROR_RE.search(text):
            return "auth"
        return "invalid_request"
    if _is_billing_or_quota_exhaustion(exc, text):
        return "billing"
    if _AUTH_ERROR_RE.search(text):
        return "auth"
    if _RATE_LIMIT_ERROR_RE.search(text):
        return "rate_limit"
    if isinstance(exc, (_StreamIdleTimeoutError, TimeoutError, ConnectionError)) or _SERVER_ERROR_RE.search(text):
        return "server_error"
    return "unknown"


@dataclass(frozen=True, slots=True)
class ModelFallbackInfo:
    """Structured metadata emitted when a request falls back to ``fallback_model``."""

    from_model: str
    to_model: str
    reason: str
    status_code: int | None
    from_context_window: int
    to_context_window: int
    window_shrunk: bool
    estimated_tokens: int | None = None
    compacted: bool = False
    adjusted_max_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class FallbackPreparation:
    """Adjusted request payload prepared before a single-hop availability fallback."""

    messages: Sequence[AgentMessage]
    system: str
    tools: Sequence[AgentTool]
    max_tokens: int | None = None
    estimated_tokens: int | None = None
    compacted: bool = False
    abort_reason: str | None = None


FallbackPreparer = Callable[
    [ModelConfig, str, int | None, int | None],
    Awaitable[FallbackPreparation],
]

_URL_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")


def _normalize_model_base_url(base_url: Any) -> str:
    """Normalize a model endpoint URL matching ``model_capabilities.model_key``."""
    address = str(base_url or "").strip().rstrip("/")
    scheme, separator, rest = address.partition("://")
    if not separator or not _URL_SCHEME_RE.fullmatch(scheme):
        scheme, separator, rest = "", "", address
    ends = [at for at in (rest.find(mark) for mark in "/?#") if at != -1]
    end = min(ends) if ends else len(rest)
    authority, after = rest[:end], rest[end:]
    credentials, at, host = authority.rpartition("@")
    return f"{scheme.lower()}{separator}{credentials}{at}{host.lower()}{after}"


def is_same_model_target(primary: ModelConfig, fallback: ModelConfig) -> bool:
    """Return True when ``fallback`` resolves to the same runtime target as ``primary``."""
    primary_provider = (primary.provider_type or "openai-compatible").strip().lower()
    fallback_provider = (fallback.provider_type or "openai-compatible").strip().lower()
    return (
        primary_provider == fallback_provider
        and _normalize_model_base_url(primary.base_url) == _normalize_model_base_url(fallback.base_url)
        and str(primary.model or "").strip() == str(fallback.model or "").strip()
    )


_FALLBACK_SERVER_STATUSES = frozenset({500, 502, 503, 504})
_FALLBACK_SERVER_5XX_RE = re.compile(
    r"\b(?:500|502|503|504|529|overloaded(?:_error)?|service[_\s-]?unavailable|"
    r"bad[_\s-]?gateway|gateway[_\s-]?timeout|internal[_\s-]?server[_\s-]?error)\b",
    re.IGNORECASE,
)


def _extract_status_code(exc: BaseException) -> int | None:
    raw_code = getattr(exc, "status_code", None)
    if isinstance(raw_code, int) and not isinstance(raw_code, bool):
        return raw_code
    response = getattr(exc, "response", None)
    resp_code = getattr(response, "status_code", None)
    if isinstance(resp_code, int) and not isinstance(resp_code, bool):
        return resp_code
    return None


def _fallback_eligibility(exc: BaseException) -> tuple[bool, str, int | None]:
    """Return ``(eligible, reason, status_code)`` for single-hop availability fallback.

    Only non-billing/non-quota HTTP 429 (``rate_limit``), 529 (``overloaded``),
    and 500/502/503/504 (``server_error``) qualify. When an HTTP status code is
    present on the exception or its response, eligibility follows that code
    rather than free-form message substrings.
    """
    code = _extract_status_code(exc)
    kind = classify_model_error(exc, status_code=code)
    if kind in ("auth", "billing", "invalid_request", "context_overflow"):
        return False, kind, code
    if code == 529 or (code is None and _is_overloaded_529(exc)):
        return True, "overloaded", 529
    if code == 429 or (code is None and kind == "rate_limit"):
        return True, "rate_limit", code
    if code in _FALLBACK_SERVER_STATUSES:
        return True, "server_error", code
    if code is None and kind == "server_error" and _FALLBACK_SERVER_5XX_RE.search(str(exc)):
        return True, "server_error", code
    return False, kind, code


def _scrub_wire_images(value: Any) -> tuple[Any, int]:
    """Return a copy of wire JSON with encoded image blocks stripped and the image count."""
    if isinstance(value, list):
        cleaned_list: list[Any] = []
        images = 0
        for item in value:
            if isinstance(item, dict) and item.get("type") in ("image_url", "image"):
                images += 1
                continue
            cleaned_item, sub_images = _scrub_wire_images(item)
            cleaned_list.append(cleaned_item)
            images += sub_images
        return cleaned_list, images
    if isinstance(value, dict):
        cleaned_dict: dict[str, Any] = {}
        images = 0
        for key, item in value.items():
            cleaned_item, sub_images = _scrub_wire_images(item)
            cleaned_dict[key] = cleaned_item
            images += sub_images
        return cleaned_dict, images
    return value, 0


def _estimate_wire_tokens(
    wire: list[dict[str, Any]],
    wire_tools: list[dict[str, Any]] | None,
    *,
    image_tokens: int = 1_500,
) -> int:
    """Estimate token size of an already-built wire payload (called off the event loop)."""
    from utils.tokenize import count_tokens

    scrubbed_wire, image_count = _scrub_wire_images(wire)
    total = count_tokens(json.dumps(scrubbed_wire, ensure_ascii=False)) + image_count * image_tokens
    if wire_tools:
        total += count_tokens(json.dumps(wire_tools, ensure_ascii=False))
    return total


class _ThinkTagSplitter:
    """Routes a leading ``<think>...</think>`` span of the text stream to thinking.

    Some local reasoning models write their reasoning into the content stream
    inside ``<think>`` tags. Only a span that opens the response is treated
    this way; text that merely mentions the tag later is left alone.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._state = "probe"
        self._buffer = ""

    def feed(self, text: str) -> tuple[str, str]:
        """Return ``(thinking, visible)`` for one content fragment."""
        if self._state == "text":
            return "", text
        self._buffer += text
        if self._state == "probe":
            stripped = self._buffer.lstrip()
            if stripped.startswith(self._OPEN):
                self._state = "thinking"
                self._buffer = stripped[len(self._OPEN):]
            elif self._OPEN.startswith(stripped) and len(stripped) < len(self._OPEN):
                return "", ""
            else:
                self._state = "text"
                visible, self._buffer = self._buffer, ""
                return "", visible
        end = self._buffer.find(self._CLOSE)
        if end != -1:
            thinking = self._buffer[:end]
            visible = self._buffer[end + len(self._CLOSE):].lstrip("\n")
            self._buffer = ""
            self._state = "text"
            return thinking, visible
        # Hold back a tail that could be the start of the closing tag.
        keep = 0
        for size in range(min(len(self._CLOSE) - 1, len(self._buffer)), 0, -1):
            if self._CLOSE.startswith(self._buffer[-size:]):
                keep = size
                break
        thinking = self._buffer[: len(self._buffer) - keep]
        self._buffer = self._buffer[len(self._buffer) - keep:]
        return thinking, ""

    def flush(self) -> tuple[str, str]:
        rest, self._buffer = self._buffer, ""
        if self._state == "thinking":
            return rest, ""
        return "", rest


class _Aborted(Exception):
    pass


class _ResponseBuilder:
    """Accumulates one streamed response and produces the loop's events."""

    def __init__(self, model: str, provider: str) -> None:
        self.partial = AssistantMessage(model=model, provider=provider, api="chat-completions")
        self.finish_reason: str | None = None
        self.emitted_output = False
        self.emitted_text = False
        self.dropped_truncated_tools: list[str] = []
        self.dropped_unnamed_tool_calls = False
        self._splitter = _ThinkTagSplitter()
        self._open: str | None = None
        self._tool_slots: dict[int, dict[str, Any]] = {}
        self._emitted_tool_indices: dict[int, int] = {}
        self._next_emit_index = 0
        self._max_emitted_tool_index: int | None = None
        self._next_tool_position = 0

    # -- text and thinking ----------------------------------------------------

    def _close_open_block(self) -> list[AssistantMessageEvent]:
        if self._open is None:
            return []
        index = len(self.partial.content) - 1
        block = self.partial.content[index]
        kind, self._open = self._open, None
        if kind == "text" and isinstance(block, TextContent):
            return [TextEndEvent(content_index=index, content=block.text, partial=self.partial)]
        if kind != "text" and isinstance(block, ThinkingContent):
            return [
                ThinkingEndEvent(content_index=index, content=block.thinking, partial=self.partial)
            ]
        return []

    def _append(self, kind: str, delta: str) -> list[AssistantMessageEvent]:
        if not delta:
            return []
        events: list[AssistantMessageEvent] = []
        if self._open != kind:
            events.extend(self._close_open_block())
            if kind == "text":
                self.partial.content.append(TextContent(text=""))
                events.append(
                    TextStartEvent(content_index=len(self.partial.content) - 1, partial=self.partial)
                )
            else:
                signature = REASONING_FIELD_SIGNATURE if kind == "reasoning" else None
                self.partial.content.append(
                    ThinkingContent(thinking="", thinking_signature=signature)
                )
                events.append(
                    ThinkingStartEvent(
                        content_index=len(self.partial.content) - 1, partial=self.partial
                    )
                )
            self._open = kind
        index = len(self.partial.content) - 1
        block = self.partial.content[index]
        self.emitted_output = True
        if isinstance(block, TextContent):
            block.text += delta
            self.emitted_text = True
            events.append(TextDeltaEvent(content_index=index, delta=delta, partial=self.partial))
        elif isinstance(block, ThinkingContent):
            block.thinking += delta
            events.append(
                ThinkingDeltaEvent(content_index=index, delta=delta, partial=self.partial)
            )
        return events

    # -- chunks ---------------------------------------------------------------

    def feed(self, chunk: Any) -> list[AssistantMessageEvent]:
        events: list[AssistantMessageEvent] = []
        reasoning = getattr(chunk, "reasoning_content", None)
        if reasoning:
            events.extend(self._append("reasoning", str(reasoning)))
        content = getattr(chunk, "content", "") or ""
        if content:
            thinking, visible = self._splitter.feed(str(content))
            events.extend(self._append("tagged", thinking))
            events.extend(self._append("text", visible))
        for fragment in getattr(chunk, "tool_call_deltas", None) or []:
            events.extend(self._tool_fragment(fragment))
        finish = getattr(chunk, "finish_reason", None)
        if finish:
            self.finish_reason = str(finish)
            if self.finish_reason != "length" and self._tool_slots:
                events.extend(self._emit_ready_tool_prefix())
        usage = getattr(chunk, "usage_metadata", None)
        if isinstance(usage, dict) and usage:
            self.partial.usage = usage_from_metadata(usage)
        return events

    def _emit_ready_tool_prefix(self, *, before_index: int | None = None) -> list[AssistantMessageEvent]:
        """Emit a contiguous prefix of complete tool slots in strict ascending slot-index order.

        Stops immediately at the lowest un-emitted expected slot index that is
        missing or incomplete so interleaved fragments can never reorder tool
        calls or let a later read overtake an earlier mutating call. Supports
        sparse/non-zero content-block indices on Anthropic streams and once
        ``finish_reason`` arrives (``before_index is None``).
        """
        events: list[AssistantMessageEvent] = []
        allow_empty_args = before_index is None
        sparse_indices = before_index is None or self.partial.provider == "anthropic"
        if sparse_indices:
            for idx in sorted(self._tool_slots):
                if before_index is not None and idx >= before_index:
                    break
                if idx in self._emitted_tool_indices:
                    continue
                if self._max_emitted_tool_index is not None and idx < self._max_emitted_tool_index:
                    break
                emitted = self._emit_complete_tool_slot(idx, allow_empty_args=allow_empty_args)
                if not emitted:
                    break
                self._max_emitted_tool_index = idx
                self._next_emit_index = max(self._next_emit_index, idx + 1)
                events.extend(emitted)
            return events
        while True:
            idx = self._next_emit_index
            if before_index is not None and idx >= before_index:
                break
            if idx not in self._tool_slots:
                break
            emitted = self._emit_complete_tool_slot(idx, allow_empty_args=allow_empty_args)
            if not emitted:
                break
            self._max_emitted_tool_index = idx
            self._next_emit_index += 1
            events.extend(emitted)
        return events

    def _emit_complete_tool_slot(
        self, index: int, *, allow_empty_args: bool = False
    ) -> list[AssistantMessageEvent]:
        """Finalize and emit ``ToolCallEndEvent`` for one complete tool slot during streaming."""
        if index in self._emitted_tool_indices:
            return []
        slot = self._tool_slots.get(index)
        if slot is None or not slot["name"]:
            return []
        raw = slot["arguments"]
        if not raw.strip():
            if not allow_empty_args:
                return []
            parsed: Any = {}
        else:
            try:
                parsed = json.loads(raw)
            except ValueError:
                return []
        if not isinstance(parsed, dict):
            return []
        extra = slot["extra_content"]
        events = self._close_open_block()
        position = self._next_tool_position
        self._next_tool_position += 1
        call = ToolCall(
            id=slot["id"] or f"call_{position}",
            name=slot["name"],
            arguments=parsed,
            thought_signature=json.dumps(extra, ensure_ascii=False) if extra else None,
        )
        content_index = len(self.partial.content)
        self.partial.content.append(call)
        self._emitted_tool_indices[index] = content_index
        events.append(
            ToolCallEndEvent(
                content_index=content_index,
                tool_call=call,
                partial=self.partial,
            )
        )
        return events

    def discard_tool_calls(self) -> list[str]:
        """Drop all tracked tool slots and any early-emitted tool blocks on partial-text salvage."""
        names = [str(slot["name"]) for slot in self._tool_slots.values() if slot.get("name")]
        if self._emitted_tool_indices:
            self.partial.content = [
                block for block in self.partial.content if not isinstance(block, ToolCall)
            ]
            self._emitted_tool_indices.clear()
        self._next_emit_index = 0
        self._max_emitted_tool_index = None
        self._tool_slots.clear()
        return names

    def _tool_fragment(self, fragment: dict[str, Any]) -> list[AssistantMessageEvent]:
        index = int(fragment.get("index", 0) or 0)
        slot = self._tool_slots.get(index)
        events: list[AssistantMessageEvent] = []
        if slot is None:
            events.extend(self._close_open_block())
            events.extend(self._emit_ready_tool_prefix(before_index=index))
            slot = {"id": "", "name": "", "arguments": "", "extra_content": None, "dirty": False}
            self._tool_slots[index] = slot
            self.emitted_output = True
            events.append(
                ToolCallStartEvent(content_index=len(self.partial.content), partial=self.partial)
            )
        if fragment.get("id"):
            slot["id"] = str(fragment["id"])
            if index in self._emitted_tool_indices:
                slot["dirty"] = True
        function = fragment.get("function") or {}
        if function.get("name"):
            slot["name"] = str(function["name"])
            if index in self._emitted_tool_indices:
                slot["dirty"] = True
        arguments = function.get("arguments")
        if arguments:
            slot["arguments"] += str(arguments)
            if index in self._emitted_tool_indices:
                slot["dirty"] = True
            events.append(
                ToolCallDeltaEvent(
                    content_index=self._emitted_tool_indices.get(index, len(self.partial.content)),
                    delta=str(arguments),
                    partial=self.partial,
                )
            )
        extra = fragment.get("extra_content")
        if isinstance(extra, dict) and extra:
            slot["extra_content"] = _merge(slot["extra_content"], extra)
            if index in self._emitted_tool_indices:
                slot["dirty"] = True
        return events

    def has_complete_tool_calls(self) -> bool:
        """Whether every streamed tool call slot has a name and non-empty valid JSON object arguments."""
        if not self._tool_slots:
            return False
        found = False
        for slot in self._tool_slots.values():
            if not slot["name"]:
                return False
            raw = slot["arguments"]
            if not raw.strip():
                return False
            try:
                parsed = json.loads(raw)
            except ValueError:
                return False
            if not isinstance(parsed, dict):
                return False
            found = True
        return found

    def has_salvageable_text(self) -> bool:
        """Whether visible assistant text was emitted and no tool call is left half-streamed."""
        if self._tool_slots:
            return False
        if self.partial.text.strip():
            return True
        return self._splitter._state != "thinking" and bool(self._splitter._buffer.strip())

    def feed_raw_response(self, raw: Any) -> list[AssistantMessageEvent]:
        """Convert a non-streaming ``ainvoke_raw`` response into builder events."""
        from utils.llm_client.messages import LLMStreamChunk

        events: list[AssistantMessageEvent] = []
        choices = getattr(raw, "choices", None)
        if choices:
            choice = choices[0]
            message = getattr(choice, "message", None)
            reasoning = getattr(message, "reasoning_content", None) if message is not None else None
            content = getattr(message, "content", None) if message is not None else None
            if isinstance(content, list):
                content = "".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            deltas: list[dict[str, Any]] = []
            for idx, call in enumerate(getattr(message, "tool_calls", None) or []):
                fn = getattr(call, "function", None)
                entry: dict[str, Any] = {
                    "index": idx,
                    "id": str(getattr(call, "id", "") or ""),
                    "type": "function",
                    "function": {
                        "name": str(getattr(fn, "name", "") or ""),
                        "arguments": str(getattr(fn, "arguments", "") or ""),
                    },
                }
                extra = getattr(call, "extra_content", None)
                if extra is None and hasattr(call, "model_extra") and isinstance(call.model_extra, dict):
                    extra = call.model_extra.get("extra_content")
                if isinstance(extra, dict) and extra:
                    entry["extra_content"] = extra
                deltas.append(entry)
            usage_obj = getattr(raw, "usage", None)
            usage_meta: dict[str, Any] | None = None
            if usage_obj is not None:
                if isinstance(usage_obj, dict):
                    usage_meta = usage_obj
                elif hasattr(usage_obj, "model_dump"):
                    usage_meta = usage_obj.model_dump()
                    extra_usage = getattr(usage_obj, "model_extra", None)
                    if isinstance(usage_meta, dict) and isinstance(extra_usage, dict):
                        for k, v in extra_usage.items():
                            usage_meta.setdefault(k, v)
            events.extend(
                self.feed(
                    LLMStreamChunk(
                        content=str(content or ""),
                        reasoning_content=str(reasoning) if reasoning else None,
                        tool_call_deltas=deltas,
                        finish_reason=getattr(choice, "finish_reason", None),
                        usage_metadata=usage_meta,
                    )
                )
            )
            return events

        # Anthropic Message shape (content blocks list).
        blocks = getattr(raw, "content", None)
        if isinstance(blocks, list):
            tool_idx = 0
            for block in blocks:
                btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
                if btype == "text":
                    text = getattr(block, "text", None) if not isinstance(block, dict) else block.get("text")
                    if text:
                        events.extend(self.feed(LLMStreamChunk(content=str(text))))
                elif btype == "tool_use":
                    raw_input = getattr(block, "input", None) if not isinstance(block, dict) else block.get("input")
                    call_id = getattr(block, "id", "") if not isinstance(block, dict) else block.get("id", "")
                    name = getattr(block, "name", "") if not isinstance(block, dict) else block.get("name", "")
                    events.extend(
                        self.feed(
                            LLMStreamChunk(
                                content="",
                                tool_call_deltas=[
                                    {
                                        "index": tool_idx,
                                        "id": str(call_id or ""),
                                        "type": "function",
                                        "function": {
                                            "name": str(name or ""),
                                            "arguments": json.dumps(raw_input or {}, ensure_ascii=False),
                                        },
                                    }
                                ],
                            )
                        )
                    )
                    tool_idx += 1
            stop_reason = getattr(raw, "stop_reason", None)
            mapped_stop = {
                "end_turn": "stop",
                "stop_sequence": "stop",
                "max_tokens": "length",
                "tool_use": "tool_calls",
            }.get(str(stop_reason or ""), stop_reason)
            usage_obj = getattr(raw, "usage", None)
            usage_meta = None
            if usage_obj is not None:
                if isinstance(usage_obj, dict):
                    usage_meta = usage_obj
                elif hasattr(usage_obj, "model_dump"):
                    usage_meta = usage_obj.model_dump()
                    extra_usage = getattr(usage_obj, "model_extra", None)
                    if isinstance(usage_meta, dict) and isinstance(extra_usage, dict):
                        for k, v in extra_usage.items():
                            usage_meta.setdefault(k, v)
            events.extend(
                self.feed(
                    LLMStreamChunk(
                        content="",
                        finish_reason=str(mapped_stop) if mapped_stop else None,
                        usage_metadata=usage_meta,
                    )
                )
            )
        return events

    # -- completion -----------------------------------------------------------

    def finish(self) -> list[AssistantMessageEvent]:
        """Close open blocks, assemble the tool calls and emit the terminal event."""
        events: list[AssistantMessageEvent] = []
        thinking, visible = self._splitter.flush()
        events.extend(self._append("tagged", thinking))
        events.extend(self._append("text", visible))
        events.extend(self._close_open_block())
        truncated = self.finish_reason == "length"
        removed_content_indices: set[int] = set()
        for index in sorted(self._tool_slots):
            if index not in self._emitted_tool_indices:
                continue
            slot = self._tool_slots[index]
            if not slot.get("dirty"):
                continue
            content_idx = self._emitted_tool_indices[index]
            raw = slot["arguments"]
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except ValueError:
                parsed = None
            if not isinstance(parsed, dict):
                if truncated:
                    # Apply the same output-limit truncation rule as un-emitted tool calls.
                    self.dropped_truncated_tools.append(slot["name"])
                    removed_content_indices.add(content_idx)
                    continue
                parsed = {INVALID_ARGUMENTS_KEY: raw}
            extra = slot["extra_content"]
            prev = self.partial.content[content_idx]
            prev_id = prev.id if isinstance(prev, ToolCall) else f"call_{index}"
            self.partial.content[content_idx] = ToolCall(
                id=slot["id"] or prev_id,
                name=slot["name"],
                arguments=parsed,
                thought_signature=json.dumps(extra, ensure_ascii=False) if extra else None,
            )
        if removed_content_indices:
            self.partial.content = [
                block
                for idx, block in enumerate(self.partial.content)
                if idx not in removed_content_indices
            ]
        for index in sorted(self._tool_slots):
            if index in self._emitted_tool_indices:
                continue
            slot = self._tool_slots[index]
            if not slot["name"]:
                # A fragment without a name is a streaming glitch; sending it back
                # would make the provider reject the whole history.
                self.dropped_unnamed_tool_calls = True
                logger.warning("dropping a streamed tool call without a name (index %d)", index)
                continue
            raw = slot["arguments"]
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except ValueError:
                parsed = None
            if not isinstance(parsed, dict):
                if truncated:
                    # The output limit cut the call short; running it would act on
                    # half an argument list.
                    self.dropped_truncated_tools.append(slot["name"])
                    continue
                parsed = {INVALID_ARGUMENTS_KEY: raw}
            extra = slot["extra_content"]
            position = self._next_tool_position
            self._next_tool_position += 1
            call = ToolCall(
                id=slot["id"] or f"call_{position}",
                name=slot["name"],
                arguments=parsed,
                thought_signature=json.dumps(extra, ensure_ascii=False) if extra else None,
            )
            self.partial.content.append(call)
            events.append(
                ToolCallEndEvent(
                    content_index=len(self.partial.content) - 1,
                    tool_call=call,
                    partial=self.partial,
                )
            )
        if self.partial.tool_calls:
            reason = "toolUse"
        elif truncated:
            reason = "length"
        else:
            reason = "stop"
        self.partial.stop_reason = reason  # type: ignore[assignment]
        events.append(AssistantDoneEvent(reason=reason, message=self.partial))  # type: ignore[arg-type]
        return events

    def fail(self, reason: str, message: str, *, error_kind: str | None = None) -> AssistantErrorEvent:
        if reason == "aborted":
            # Flush any buffered visible text so soft redirects keep partial prose.
            thinking, visible = self._splitter.flush()
            self._append("tagged", thinking)
            self._append("text", visible)
            self._close_open_block()
        # Strip any early-emitted ToolCall blocks so failed or aborted turns never
        # replay orphaned tool_use blocks (or missing Anthropic thinking signatures).
        self.dropped_truncated_tools.extend(self.discard_tool_calls())
        self.partial.stop_reason = reason  # type: ignore[assignment]
        self.partial.error_message = message
        return AssistantErrorEvent(reason=reason, error=self.partial, error_kind=error_kind)  # type: ignore[arg-type]


def _merge(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    if not old:
        return dict(new)
    merged = dict(old)
    for key, value in new.items():
        previous = merged.get(key)
        merged[key] = (
            _merge(previous, value)
            if isinstance(previous, dict) and isinstance(value, dict)
            else value
        )
    return merged


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------

ClientFactory = Callable[[], Awaitable[Any]]


class LLMClientProvider:
    """``ModelProvider`` backed by ``utils.llm_client``.

    The client is created on first use. ``client_factory`` replaces the real
    client in tests; it must return an object with an ``astream(messages,
    **overrides)`` async generator of ``LLMStreamChunk``-like objects.

    Whether the model can see pictures is what the configuration says until
    the provider says otherwise. A request with pictures that is refused for
    carrying them is sent once more with a line of text in their place, and
    then it depends on what the provider said (``image_refusal``):

    * the model takes no pictures: every later request of this provider goes
      without them, and ``on_images_refused`` is called once, with what the
      provider said, so whoever configured the model can remember it;
    * it would not take *these* pictures (their format, their size, how many
      there are): they are not sent again, later pictures are. Should that
      happen ``PICTURE_REFUSALS_BEFORE_GOING_WITHOUT`` times, the rest of the
      session goes without pictures and ``on_images_refused`` is called with
      ``about_model`` False: said for this session, not about the model.
    """

    def __init__(
        self,
        config: ModelConfig,
        *,
        client_factory: ClientFactory | None = None,
        fallback_client_factory: ClientFactory | None = None,
        on_images_refused: Callable[[str, bool], None] | None = None,
        on_model_fallback: Callable[[ModelFallbackInfo], None] | None = None,
        prepare_fallback: FallbackPreparer | None = None,
        allow_fallback: Callable[[ModelConfig], bool] | None = None,
        admit_single_attempt: Callable[[int], bool] | None = None,
        explicit_cache: bool = False,
    ) -> None:
        self._config = config
        # Ask OpenAI-compatible endpoints that take body-level breakpoints for
        # them (``_create_client``); worth it where many requests share a head.
        self._explicit_cache = bool(explicit_cache)
        self._client_factory = client_factory
        self._fallback_client_factory = fallback_client_factory
        self._client: Any = None
        self._fallback_client: Any = None
        self._client_lock = asyncio.Lock()
        self._draining_clients: dict[asyncio.Task[None], Any] = {}
        self._supports_images = bool(config.supports_images)
        self._fallback_supports_images = (
            bool(config.fallback_model.supports_images) if config.fallback_model is not None else False
        )
        self.on_images_refused = on_images_refused
        self.on_model_fallback = on_model_fallback
        self.prepare_fallback = prepare_fallback
        self.allow_fallback = allow_fallback
        # Bounded callers can reserve the final estimated wire size. Each
        # admission buys one attempt, so the caller owns any further retry.
        self._admit_single_attempt = admit_single_attempt
        # Pictures each model would not take, by ``_image_key``. Kept separate
        # so a fallback model's refusal never hides images from the primary.
        self._withheld: set[str] = set()
        self._fallback_withheld: set[str] = set()
        self._picture_refusals = 0
        # Per-request diagnostics inspected by ``TaskAgentSession._finish_turn``
        # for targeted cutoff and malformed-tool-call nudges.
        self.last_dropped_truncated_tools: tuple[str, ...] = ()
        self.last_dropped_unnamed_tool_calls = False
        self.last_error_kind: ErrorKind | None = None
        self.last_fallback_info: ModelFallbackInfo | None = None

    @property
    def config(self) -> ModelConfig:
        return self._config

    @property
    def supports_images(self) -> bool:
        """Whether requests carry pictures: the configured value, until the provider refused one."""
        return self._supports_images

    def _images_refused(self, said: str, *, about_model: bool) -> None:
        self._supports_images = False
        callback = self.on_images_refused
        if callback is None:
            return
        try:
            callback(said, about_model)
        except Exception:  # noqa: BLE001 - remembering it is best effort
            logger.debug("reporting that the model takes no pictures failed", exc_info=True)

    def _notify_model_fallback(self, info: ModelFallbackInfo) -> None:
        callback = self.on_model_fallback
        if callback is None:
            return
        try:
            callback(info)
        except Exception:  # noqa: BLE001 - fallback notification is best effort
            logger.debug("reporting model fallback failed", exc_info=True)

    async def _get_client(self) -> Any:
        async with self._client_lock:
            if self._client is None:
                if self._client_factory is not None:
                    self._client = await self._client_factory()
                else:
                    self._client = await self._create_client(self._config)
            return self._client

    async def _get_fallback_client(self) -> Any:
        fallback = self._config.fallback_model
        if fallback is None:
            raise RuntimeError("fallback_model is not configured")
        async with self._client_lock:
            if self._fallback_client is None:
                if self._fallback_client_factory is not None:
                    self._fallback_client = await self._fallback_client_factory()
                else:
                    self._fallback_client = await self._create_client(fallback)
            return self._fallback_client

    async def _create_client(self, target: ModelConfig | None = None) -> Any:
        from utils.http.pool_utils import DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS
        from utils.llm_client import _is_anthropic_endpoint, create_chat_llm_async

        config = target if target is not None else self._config
        extra: dict[str, Any] = {}
        if config.extra_body is not None:
            extra["extra_body"] = config.extra_body
        elif not config.auto_extra_body:
            extra["extra_body"] = None
        if self._explicit_cache and not _is_anthropic_endpoint(
            provider_type=config.provider_type, dialect=config.api_protocol,
        ):
            # Breakpoint 1 on the static head of the system prompt, breakpoint 2
            # on the newest message whatever its role: in a tool loop the user
            # message stays where it is while assistant and tool turns follow it,
            # so a breakpoint kept on the newest user message (cache_conversation)
            # would fall behind. Only providers registered for body-level
            # breakpoints get them (config.providers); the rest are sent the same
            # request as without. Anthropic endpoints keep their default (both
            # breakpoints), which passing explicit_cache alone would narrow.
            extra["explicit_cache"] = True
            extra["rolling_tail"] = True
        return await create_chat_llm_async(
            config.model,
            config.base_url,
            config.api_key,
            max_completion_tokens=config.max_output_tokens,
            timeout=config.request_timeout_seconds,
            max_retries=config.max_retries,
            keepalive_expiry=DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS,
            provider_type=config.provider_type,
            streaming=True,
            **({"api_protocol": config.api_protocol} if config.api_protocol else {}),
            **extra,
        )

    async def _close_one_client(self, client: Any) -> None:
        close = getattr(client, "aclose", None)
        if close is not None:
            try:
                await close()
            except Exception:  # noqa: BLE001 - closing a client must not fail a shutdown or reset
                logger.debug("closing the model client failed", exc_info=True)

    async def aclose(self) -> None:
        client, self._client = self._client, None
        fb_client, self._fallback_client = self._fallback_client, None
        draining = list(self._draining_clients.items())
        self._draining_clients.clear()
        for task, _old in draining:
            if not task.done():
                task.cancel()
        if draining:
            await asyncio.gather(*(task for task, _ in draining), return_exceptions=True)
        for _task, old_client in draining:
            await self._close_one_client(old_client)
        if client is not None:
            await self._close_one_client(client)
        if fb_client is not None:
            await self._close_one_client(fb_client)

    async def reset_client(self, *, grace_seconds: float = 10.0) -> None:
        """Detach the cached HTTP client so the next request opens fresh sockets.

        Defers closing the replaced client by ``grace_seconds`` so concurrent
        calls sharing this provider (e.g. side-question ``complete()``) are not
        aborted mid-flight. Pass ``grace_seconds=0`` to close immediately.
        """
        async with self._client_lock:
            client, self._client = self._client, None
            fb_client, self._fallback_client = self._fallback_client, None
        detached = [c for c in (client, fb_client) if c is not None]
        if not detached:
            return
        if grace_seconds <= 0.0:
            for item in detached:
                await self._close_one_client(item)
            return

        for item in detached:
            async def _drain_and_close(target_client: Any = item) -> None:
                try:
                    await asyncio.sleep(grace_seconds)
                    await self._close_one_client(target_client)
                except asyncio.CancelledError:
                    return

            task = asyncio.create_task(_drain_and_close())
            self._draining_clients[task] = item
            task.add_done_callback(lambda t: self._draining_clients.pop(t, None))

    def stream_response(
        self,
        *,
        model: str,
        system: str,
        messages: list[AgentMessage],
        tools: list[AgentTool],
        signal: CancellationToken | None = None,
        session_id: str | None = None,
        max_tokens: int | None = None,
        allow_session_compact: bool = False,
    ) -> AsyncIterator[AssistantMessageEvent]:
        # ``max_tokens``: the output to ask for, when that is less than the
        # model is configured for (a session in a small window).
        del session_id
        return self._stream(
            model,
            system,
            messages,
            tools,
            signal,
            max_tokens,
            allow_session_compact=allow_session_compact,
            track_fallback_state=True,
        )

    async def complete(
        self,
        *,
        system: str,
        messages: list[AgentMessage],
        tools: list[AgentTool],
        max_tokens: int,
        signal: CancellationToken | None = None,
        skip_cache_write: bool = False,
        strip_images: bool = False,
        strip_images_on_fallback: bool = False,
        tool_choice: str | None = None,
        use_fallback: bool = False,
        used_fallback_out: list[bool] | None = None,
    ) -> AssistantMessage:
        """Run one request to completion and return the assistant message.

        ``strip_images_on_fallback``: leave pictures out whenever the request
        goes to the fallback model, asked for (``use_fallback``) or taken after
        the primary failed, while ``strip_images`` is False.

        Raises ``ContextOverflowError`` or ``ModelRequestError`` on failure.
        """
        final: AssistantMessage | None = None
        # Closed here rather than whenever the generator is collected: leaving
        # on a failed or aborted response must end the HTTP stream right away.
        async with contextlib.aclosing(
            self._stream(
                self._config.model,
                system,
                messages,
                tools,
                signal,
                max_tokens,
                skip_cache_write=skip_cache_write,
                strip_images=strip_images,
                strip_images_on_fallback=strip_images_on_fallback,
                tool_choice=tool_choice,
                use_fallback=use_fallback,
                allow_session_compact=False,
                track_fallback_state=False,
                used_fallback_out=used_fallback_out,
            )
        ) as events:
            async for event in events:
                if isinstance(event, AssistantDoneEvent):
                    final = event.message
                elif isinstance(event, AssistantErrorEvent):
                    err_model = event.error.model or None
                    fb_cfg = self._config.fallback_model
                    from_fb = bool(
                        (use_fallback and fb_cfg is not None)
                        or (fb_cfg is not None and err_model == fb_cfg.model and err_model != self._config.model)
                    )
                    raise ModelRequestError(
                        event.error.error_message or event.reason,
                        from_fallback=from_fb,
                        model=err_model,
                    )
        # (A request refused outright raises from the stream itself, as one
        # that is too long does: ``RequestRefusedError``, ``ContextOverflowError``.)
        if final is None:
            raise ModelRequestError("the model returned no response")
        return final

    async def _stream(
        self,
        model: str,
        system: str,
        messages: Sequence[AgentMessage],
        tools: Sequence[AgentTool],
        signal: CancellationToken | None,
        max_tokens: int | None,
        *,
        skip_cache_write: bool = False,
        strip_images: bool = False,
        strip_images_on_fallback: bool = False,
        tool_choice: str | None = None,
        use_fallback: bool = False,
        allow_session_compact: bool = False,
        track_fallback_state: bool = False,
        used_fallback_out: list[bool] | None = None,
    ) -> AsyncIterator[AssistantMessageEvent]:
        from config.nekopower_settings import (
            TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS,
            TASK_AGENT_STREAM_MAX_RETRIES,
        )

        config = self._config
        used_fallback = bool(use_fallback and config.fallback_model is not None)
        if used_fallback and config.fallback_model is not None:
            if self.allow_fallback is not None and not self.allow_fallback(config.fallback_model):
                raise ModelRequestError(
                    f"fallback model {config.fallback_model.model} blocked: "
                    "session holds managed content authorized only for the primary model recipient"
                )
        active_config = config.fallback_model if used_fallback and config.fallback_model is not None else config
        active_model = active_config.model if used_fallback else model
        active_system = system
        active_messages = messages
        active_tools = tools
        active_max_tokens = max_tokens
        self.last_dropped_truncated_tools = ()
        self.last_dropped_unnamed_tool_calls = False
        self.last_error_kind = None
        if track_fallback_state and not use_fallback:
            self.last_fallback_info = None
        builder = _ResponseBuilder(active_model, active_config.provider_type or "openai-compatible")
        yield AssistantStartEvent(partial=builder.partial)
        iterator: Any = None
        pending: asyncio.Future[Any] | None = None

        from utils.token_tracker import suppress_token_tracking

        async def _close_stream() -> None:
            nonlocal iterator, pending
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            pending = None
            close = getattr(iterator, "aclose", None)
            iterator = None
            if close is not None:
                try:
                    with suppress_token_tracking():
                        close_task = asyncio.ensure_future(close())
                    await close_task
                except Exception:  # noqa: BLE001 - best effort; the request is over either way
                    logger.debug("closing the model stream failed", exc_info=True)

        request_emitted_output = False
        try:
            client = await (self._get_fallback_client() if used_fallback else self._get_client())
            if used_fallback and self.allow_fallback is not None and not self.allow_fallback(active_config):
                raise ModelRequestError(
                    f"fallback model {active_config.model} blocked: "
                    "session holds managed content authorized only for the primary model recipient"
                )
            stream_retries = 0
            max_stream_retries = max(0, int(TASK_AGENT_STREAM_MAX_RETRIES))
            idle_timeout = float(TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS)
            wire_text_part_cap = WIRE_TEXT_PART_MAX_TOKENS
            loop = asyncio.get_running_loop()

            async def _build_wire_payload(
                target_client: Any,
                target_config: ModelConfig,
                target_messages: Sequence[AgentMessage],
                target_system: str,
                target_tools: Sequence[AgentTool],
                target_max_tokens: int | None,
                target_used_fallback: bool,
            ) -> tuple[
                bool,
                list[dict[str, Any]],
                list[dict[str, Any]] | None,
                dict[str, Any],
                float,
                float,
                list[str],
                set[str],
                bool,
                set[str],
            ]:
                is_anthropic = (
                    getattr(target_client, "wire_dialect", None) == "anthropic"
                    or type(target_client).__name__ == "ChatAnthropic"
                )
                part_cap = min(wire_text_part_cap, max(1_000, target_config.context_window // 2))
                built_wire_tools = to_wire_tools(target_tools) or None
                built_overrides: dict[str, Any] = {"tools": built_wire_tools}
                if tool_choice and built_wire_tools:
                    built_overrides["tool_choice"] = tool_choice
                    if tool_choice == "none" and self._explicit_cache and not is_anthropic:
                        # DashScope leaves the tool definitions out of the prompt
                        # when tool_choice is "none", so this request shares no
                        # prefix with the tool loop's requests: it cannot read
                        # their cache, and a breakpoint on it would only write
                        # (at the write price) a prefix that nothing reads. Sent
                        # without breakpoints, as before explicit caching; an
                        # endpoint that never takes them gets the same bytes.
                        built_overrides["explicit_cache"] = False
                if target_max_tokens is not None:
                    built_overrides["max_completion_tokens"] = target_max_tokens
                if skip_cache_write:
                    built_overrides["skip_cache_write"] = True
                req_timeout = float(target_config.request_timeout_seconds)
                built_first_timeout = req_timeout if idle_timeout > 0 else 0.0
                built_idle_timeout = min(idle_timeout, req_timeout) if idle_timeout > 0 else 0.0
                eff_supports_images = (
                    (self._fallback_supports_images if target_used_fallback else self._supports_images)
                    and not strip_images
                    and not (target_used_fallback and strip_images_on_fallback)
                )
                withheld_set = self._fallback_withheld if target_used_fallback else self._withheld
                # The pictures this request carries, oldest first, as far as they are sent at all.
                ordered = (
                    [
                        key
                        for key in await asyncio.to_thread(_ordered_image_keys, list(target_messages))
                        if key not in withheld_set
                    ]
                    if eff_supports_images
                    else []
                )
                carried_set = set(ordered)
                has_images = bool(carried_set)
                should_merge_users = (
                    not is_anthropic
                    and (
                        getattr(target_client, "wire_dialect", None) == "openai"
                        or type(target_client).__name__ == "ChatOpenAI"
                    )
                )
                built_wire = await asyncio.to_thread(
                    to_wire_messages,
                    target_system,
                    list(target_messages),
                    anthropic=is_anthropic,
                    supports_images=eff_supports_images,
                    part_max_tokens=part_cap,
                    withheld=frozenset(withheld_set),
                    merge_consecutive_users=should_merge_users,
                )
                return (
                    is_anthropic,
                    built_wire,
                    built_wire_tools,
                    built_overrides,
                    built_first_timeout,
                    built_idle_timeout,
                    ordered,
                    carried_set,
                    has_images,
                    withheld_set,
                )

            prefetched_wire: (
                tuple[
                    bool,
                    list[dict[str, Any]],
                    list[dict[str, Any]] | None,
                    dict[str, Any],
                    float,
                    float,
                    list[str],
                    set[str],
                    bool,
                    set[str],
                ]
                | None
            ) = None
            pending_fallback_info: ModelFallbackInfo | None = None
            pending_fallback_origin_exc: Exception | None = None
            while True:
                if prefetched_wire is not None:
                    (
                        anthropic,
                        wire,
                        wire_tools,
                        overrides,
                        first_chunk_timeout,
                        chunk_idle_timeout,
                        carried_ordered,
                        carried,
                        with_images,
                        active_withheld,
                    ) = prefetched_wire
                    prefetched_wire = None
                else:
                    (
                        anthropic,
                        wire,
                        wire_tools,
                        overrides,
                        first_chunk_timeout,
                        chunk_idle_timeout,
                        carried_ordered,
                        carried,
                        with_images,
                        active_withheld,
                    ) = await _build_wire_payload(
                        client,
                        active_config,
                        active_messages,
                        active_system,
                        active_tools,
                        active_max_tokens,
                        used_fallback,
                    )
                if signal is not None and signal.is_cancelled():
                    raise _Aborted
                if used_fallback and self.allow_fallback is not None and not self.allow_fallback(active_config):
                    logger.warning(
                        "model availability fallback blocked before dispatch (%s -> %s): "
                        "session holds managed content authorized only for the primary model recipient",
                        model,
                        active_config.model,
                    )
                    origin_exc = pending_fallback_origin_exc
                    if origin_exc is not None:
                        used_fallback = False
                        active_config = config
                        active_model = model
                        builder = _ResponseBuilder(active_model, active_config.provider_type or "openai-compatible")
                        raise origin_exc
                    raise ModelRequestError(
                        f"fallback model {active_config.model} blocked: "
                        "session holds managed content authorized only for the primary model recipient"
                    )
                if pending_fallback_info is not None:
                    info = pending_fallback_info
                    pending_fallback_info = None
                    pending_fallback_origin_exc = None
                    if track_fallback_state:
                        self.last_fallback_info = info
                    logger.warning(
                        "model availability fallback: %s -> %s (reason=%s, status=%s, window_shrunk=%s, compacted=%s, max_tokens=%s)",
                        info.from_model,
                        info.to_model,
                        info.reason,
                        info.status_code,
                        info.window_shrunk,
                        info.compacted,
                        info.adjusted_max_tokens,
                    )
                    self._notify_model_fallback(info)
                if self._admit_single_attempt is not None:
                    estimate = await asyncio.to_thread(_estimate_wire_tokens, wire, wire_tools)
                    if not self._admit_single_attempt(estimate):
                        raise _Aborted
                with suppress_token_tracking():
                    iterator = client.astream(wire, **overrides).__aiter__()
                try:
                    last_activity = loop.time()
                    received_chunk = False
                    while True:
                        with suppress_token_tracking():
                            pending = asyncio.ensure_future(iterator.__anext__())
                        active_timeout = chunk_idle_timeout if received_chunk else first_chunk_timeout
                        while True:
                            done, _waiting = await asyncio.wait({pending}, timeout=_CANCEL_POLL_SECONDS)
                            if done:
                                break
                            if signal is not None and signal.is_cancelled():
                                raise _Aborted
                            if active_timeout > 0 and (loop.time() - last_activity) >= active_timeout:
                                pending.cancel()
                                await asyncio.gather(pending, return_exceptions=True)
                                pending = None
                                raise _StreamIdleTimeoutError(
                                    f"model stream stalled for {active_timeout:.0f}s with no chunks"
                                )
                        try:
                            chunk = pending.result()
                        except StopAsyncIteration:
                            break
                        finally:
                            pending = None
                        received_chunk = True
                        last_activity = loop.time()
                        for event in builder.feed(chunk):
                            yield event
                        if builder.emitted_output:
                            request_emitted_output = True
                        if signal is not None and signal.is_cancelled():
                            raise _Aborted
                    break
                except _Aborted:
                    raise
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - classified below; re-raised unless handled
                    if self._admit_single_attempt is not None:
                        raise  # No replay, even when the SDK supports a second, non-streaming request.
                    any_emitted = request_emitted_output or builder.emitted_output
                    kind = image_refusal(exc) if with_images and not any_emitted else None
                    if kind is not None:
                        if kind == REFUSAL_OF_THE_MODEL:
                            # The model takes no pictures. Sent once more without
                            # them, and without them from here on.
                            logger.warning("the model takes no pictures; sending the request without them: %s", exc)
                            if used_fallback:
                                # Never attribute the fallback model's refusal to the primary model.
                                self._fallback_supports_images = False
                            else:
                                self._images_refused(str(exc), about_model=True)
                        elif len(carried_ordered) > 1:
                            # Multi-image refusal (often 413 / per-request image payload cap):
                            # strip the oldest image(s) first while keeping the latest screenshot,
                            # and do not count this tiered shedding toward disabling vision permanently.
                            drop_count = max(1, len(carried_ordered) // 2)
                            dropped = carried_ordered[:drop_count]
                            logger.warning(
                                "provider refused multi-image request (%d images); stripping %d oldest image(s) and retrying: %s",
                                len(carried_ordered),
                                drop_count,
                                exc,
                            )
                            active_withheld.update(dropped)
                        else:
                            # It would not take this single image. Sent once more without
                            # it; it is not sent again, later ones are.
                            logger.warning("the provider refused the pictures of a request; sending it without them: %s", exc)
                            active_withheld |= carried
                            if not used_fallback:
                                self._picture_refusals += 1
                                if self._picture_refusals >= PICTURE_REFUSALS_BEFORE_GOING_WITHOUT:
                                    self._images_refused(str(exc), about_model=False)
                        await _close_stream()
                        builder = _ResponseBuilder(active_model, active_config.provider_type or "openai-compatible")
                        continue

                    # Streaming endpoint returned HTTP 404 before any output: try
                    # one-shot non-streaming fallback if the client supports it.
                    non_stream_failed = False
                    if (
                        not any_emitted
                        and _extract_status_code(exc) == 404
                        and callable(getattr(client, "ainvoke_raw", None))
                    ):
                        logger.warning("streaming endpoint returned 404; falling back once to non-streaming call")
                        await _close_stream()
                        builder = _ResponseBuilder(active_model, active_config.provider_type or "openai-compatible")
                        if signal is not None and signal.is_cancelled():
                            raise _Aborted
                        if used_fallback and self.allow_fallback is not None and not self.allow_fallback(active_config):
                            raise ModelRequestError(
                                f"fallback model {active_config.model} blocked: "
                                "session holds managed content authorized only for the primary model recipient"
                            )
                        with suppress_token_tracking():
                            pending = asyncio.ensure_future(client.ainvoke_raw(wire, **overrides))
                        while True:
                            done, _waiting = await asyncio.wait({pending}, timeout=_CANCEL_POLL_SECONDS)
                            if done:
                                break
                            if signal is not None and signal.is_cancelled():
                                raise _Aborted
                        try:
                            raw_resp = pending.result()
                        except (_Aborted, asyncio.CancelledError):
                            raise
                        except Exception as raw_exc:  # noqa: BLE001 - route terminal error into fallback eligibility
                            exc = raw_exc
                            non_stream_failed = True
                        finally:
                            pending = None
                        if not non_stream_failed:
                            if signal is not None and signal.is_cancelled():
                                raise _Aborted
                            for event in builder.feed_raw_response(raw_resp):
                                yield event
                            if builder.emitted_output:
                                request_emitted_output = True
                            break
                        any_emitted = request_emitted_output or builder.emitted_output

                    # Pre-output HTTP 529 overloaded, idle stream timeout, or transient transport
                    # drop after stream activity (e.g. Anthropic thinking/ping keepalive chunks):
                    # retry with backoff since no visible text or tool calls were emitted yet.
                    if (
                        not non_stream_failed
                        and not any_emitted
                        and (
                            _is_overloaded_529(exc)
                            or isinstance(exc, _StreamIdleTimeoutError)
                            or (received_chunk and _is_transient_stream_drop(exc))
                        )
                        and stream_retries < max_stream_retries
                    ):
                        delay = _retry_delay(stream_retries, exc)
                        stream_retries += 1
                        logger.warning(
                            "transient pre-output stream failure (%s); retrying %d/%d in %.2fs",
                            exc,
                            stream_retries,
                            max_stream_retries,
                            delay,
                        )
                        await _close_stream()
                        active_factory = self._fallback_client_factory if used_fallback else self._client_factory
                        if active_factory is None and (
                            isinstance(exc, _StreamIdleTimeoutError) or _is_transient_stream_drop(exc)
                        ):
                            await self.reset_client()
                            client = await (self._get_fallback_client() if used_fallback else self._get_client())
                        builder = _ResponseBuilder(active_model, active_config.provider_type or "openai-compatible")
                        await _sleep_cancellable(delay, signal)
                        continue

                    # LOOP-13: single-hop availability fallback after primary pre-output retries
                    # exhaust on HTTP 429 (rate_limit), 529 (overloaded), or 500/502/503/504.
                    fb_eligible, fb_reason, fb_status = (
                        _fallback_eligibility(exc)
                        if (
                            not used_fallback
                            and not any_emitted
                            and config.fallback_model is not None
                            and not is_same_model_target(config, config.fallback_model)
                        )
                        else (False, "", None)
                    )
                    if fb_eligible and config.fallback_model is not None:
                        fb = config.fallback_model
                        if self.allow_fallback is not None and not self.allow_fallback(fb):
                            logger.warning(
                                "model availability fallback blocked (%s -> %s, reason=%s): "
                                "session holds managed content authorized only for the primary model recipient",
                                model,
                                fb.model,
                                fb_reason,
                            )
                            fb_eligible = False
                    if fb_eligible and config.fallback_model is not None:
                        from nekopower.runtime.context import output_allowance

                        fb = config.fallback_model
                        window_shrunk = fb.context_window < config.context_window
                        await _close_stream()
                        if signal is not None and signal.is_cancelled():
                            raise _Aborted
                        fb_compacted = False
                        fb_estimated: int | None = None
                        fb_max_tokens: int | None = active_max_tokens
                        fb_client: Any = None
                        fb_blocked_post_prepare = False
                        if allow_session_compact and self.prepare_fallback is not None:
                            prepared = await self.prepare_fallback(fb, fb_reason, fb_status, active_max_tokens)
                            if signal is not None and signal.is_cancelled():
                                raise _Aborted
                            if self.allow_fallback is not None and not self.allow_fallback(fb):
                                logger.warning(
                                    "model availability fallback blocked after prepare (%s -> %s, reason=%s): "
                                    "session holds managed content authorized only for the primary model recipient",
                                    model,
                                    fb.model,
                                    fb_reason,
                                )
                                fb_blocked_post_prepare = True
                            elif prepared.abort_reason:
                                raise ContextOverflowError(prepared.abort_reason, from_fallback=True) from exc
                            else:
                                active_messages = prepared.messages
                                active_system = prepared.system
                                active_tools = prepared.tools
                                fb_max_tokens = prepared.max_tokens
                                fb_estimated = prepared.estimated_tokens
                                fb_compacted = prepared.compacted
                        else:
                            fb_client = await self._get_fallback_client()
                            if signal is not None and signal.is_cancelled():
                                raise _Aborted
                            if self.allow_fallback is not None and not self.allow_fallback(fb):
                                logger.warning(
                                    "model availability fallback blocked after client ready (%s -> %s, reason=%s): "
                                    "session holds managed content authorized only for the primary model recipient",
                                    model,
                                    fb.model,
                                    fb_reason,
                                )
                                fb_blocked_post_prepare = True
                            else:
                                fb_allowance = output_allowance(fb.context_window, fb.max_output_tokens)
                                fb_max_tokens = (
                                    min(fb_max_tokens, fb_allowance)
                                    if fb_max_tokens is not None
                                    else fb_allowance
                                )
                                fb_payload = await _build_wire_payload(
                                    fb_client,
                                    fb,
                                    active_messages,
                                    active_system,
                                    active_tools,
                                    fb_max_tokens,
                                    True,
                                )
                                fb_estimated = await asyncio.to_thread(
                                    _estimate_wire_tokens, fb_payload[1], fb_payload[2]
                                )
                                if signal is not None and signal.is_cancelled():
                                    raise _Aborted
                                if self.allow_fallback is not None and not self.allow_fallback(fb):
                                    logger.warning(
                                        "model availability fallback blocked after payload build (%s -> %s, reason=%s): "
                                        "session holds managed content authorized only for the primary model recipient",
                                        model,
                                        fb.model,
                                        fb_reason,
                                    )
                                    fb_blocked_post_prepare = True
                                else:
                                    room = fb.context_window - fb_estimated - 256
                                    min_room = (
                                        min(256, fb_max_tokens)
                                        if (fb_max_tokens is not None and fb_max_tokens > 0)
                                        else 256
                                    )
                                    if room < min_room:
                                        raise ContextOverflowError(
                                            f"fallback model {fb.model} context window ({fb.context_window}) "
                                            f"is too small for the current request (~{fb_estimated} tokens)",
                                            from_fallback=True,
                                        ) from exc
                                    fb_max_tokens = min(fb_max_tokens, room) if fb_max_tokens is not None else room
                                    fb_payload[3]["max_completion_tokens"] = fb_max_tokens
                                    prefetched_wire = fb_payload

                        if not fb_blocked_post_prepare:
                            next_client = fb_client if fb_client is not None else await self._get_fallback_client()
                            if signal is not None and signal.is_cancelled():
                                raise _Aborted
                            if self.allow_fallback is not None and not self.allow_fallback(fb):
                                logger.warning(
                                    "model availability fallback blocked after client ready (%s -> %s, reason=%s): "
                                    "session holds managed content authorized only for the primary model recipient",
                                    model,
                                    fb.model,
                                    fb_reason,
                                )
                            else:
                                used_fallback = True
                                active_config = fb
                                active_model = fb.model
                                active_max_tokens = fb_max_tokens
                                stream_retries = 0
                                client = next_client
                                builder = _ResponseBuilder(
                                    active_model, active_config.provider_type or "openai-compatible"
                                )
                                pending_fallback_info = ModelFallbackInfo(
                                    from_model=model,
                                    to_model=fb.model,
                                    reason=fb_reason,
                                    status_code=fb_status,
                                    from_context_window=config.context_window,
                                    to_context_window=fb.context_window,
                                    window_shrunk=window_shrunk,
                                    estimated_tokens=fb_estimated,
                                    compacted=fb_compacted,
                                    adjusted_max_tokens=fb_max_tokens,
                                )
                                pending_fallback_origin_exc = exc
                                continue

                    if non_stream_failed:
                        raise exc

                    # 5-state mid-stream recovery on transient drop or stall.
                    if builder.emitted_output and _is_transient_stream_drop(exc):
                        await _close_stream()
                        # On Anthropic Messages API, signed thinking replay blocks
                        # are only persisted at message_delta (which also sets
                        # finish_reason). Never salvage a tool turn dropped before
                        # message_delta on Anthropic, or the next round would lose
                        # its signed thinking blocks and fail.
                        can_salvage_tools = builder.has_complete_tool_calls() and not (
                            anthropic and builder.finish_reason is None
                        )
                        if can_salvage_tools:
                            logger.warning(
                                "stream dropped after complete tool call(s); salvaging tool turn: %s", exc
                            )
                            break
                        if builder.has_salvageable_text() or builder.emitted_text:
                            # Discard any incomplete tool call slots that trailed already-streamed
                            # visible text so we neither execute partial tools nor re-emit duplicate text.
                            dropped_tools = bool(builder._tool_slots)
                            builder.dropped_truncated_tools.extend(builder.discard_tool_calls())
                            if builder.finish_reason is None or dropped_tools:
                                logger.warning(
                                    "stream dropped after partial visible text; salvaging as length cutoff: %s", exc
                                )
                                builder.finish_reason = "length"
                            else:
                                logger.warning(
                                    "stream dropped after finish_reason=%s; preserving completed text: %s",
                                    builder.finish_reason,
                                    exc,
                                )
                            break
                        if (
                            not builder.emitted_text
                            and not builder._emitted_tool_indices
                            and stream_retries < max_stream_retries
                        ):
                            delay = _retry_delay(stream_retries, exc)
                            stream_retries += 1
                            logger.warning(
                                "stream dropped mid-reasoning/incomplete-tool (%s); resetting and retrying %d/%d in %.2fs",
                                exc,
                                stream_retries,
                                max_stream_retries,
                                delay,
                            )
                            builder = _ResponseBuilder(active_model, active_config.provider_type or "openai-compatible")
                            await _sleep_cancellable(delay, signal)
                            continue
                    raise
            if used_fallback_out is not None:
                used_fallback_out.append(bool(used_fallback))
            finished = builder.finish()
            self.last_dropped_truncated_tools = tuple(builder.dropped_truncated_tools)
            self.last_dropped_unnamed_tool_calls = builder.dropped_unnamed_tool_calls
            for event in finished:
                yield event
        except _Aborted:
            yield builder.fail("aborted", "Operation aborted")
        except asyncio.CancelledError:
            raise
        except ContextOverflowError:
            self.last_error_kind = "context_overflow"
            raise
        except ModelRequestError as exc:
            if use_fallback:
                raise
            self.last_error_kind = "unknown"
            logger.warning("model request failed (fallback blocked): %s", exc)
            yield builder.fail("error", f"{type(exc).__name__}: {exc}", error_kind="unknown")
        except Exception as exc:  # noqa: BLE001 - reported to the loop as a failed response
            kind = classify_model_error(exc)
            self.last_error_kind = kind
            any_emitted = request_emitted_output or builder.emitted_output
            if not any_emitted and is_context_overflow(exc):
                self.last_error_kind = "context_overflow"
                raise ContextOverflowError(str(exc), from_fallback=used_fallback) from exc
            if not any_emitted and _extract_status_code(exc) in OVERFLOW_STATUSES:
                # Told as it would be reported, for whoever does report it.
                raise RequestRefusedError(
                    f"{type(exc).__name__}: {exc}", error_kind=kind, from_fallback=used_fallback
                ) from exc
            logger.warning("model request failed (%s): %s", kind, exc)
            yield builder.fail("error", f"{type(exc).__name__}: {exc}", error_kind=kind)
        finally:
            await _close_stream()
