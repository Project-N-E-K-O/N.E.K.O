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

from utils.config_manager import get_config_manager
from utils.token_tracker import set_call_type
from memory.thinking_llm import (
    aclose_quietly,
    describe_output,
    output_cap_rejected,
    response_hit_output_limit,
)
from memory.experiences import (
    SUMMARY_EXPERIENCES_KEY,
    has_keyed_visit_diary,
    has_user_participation,
    parse_experience_ops,
    render_catalog_line,
    span_event_window,
    span_fingerprint,
)
from memory.message_sources import (
    is_game_archive_tail_message,
    is_theater_episode_summary,
    is_theater_memory_message,
    theater_memory_episode_key,
)
from utils.llm_client import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    create_chat_llm,
    message_metadata,
    messages_from_dict,
    messages_to_dict,
    openai_retry_error_types,
)
from bisect import bisect_right
import copy
import re
import json
import os
import asyncio
import hashlib
import logging
import locale
import secrets
import sys
import time
from concurrent.futures import Future
from contextlib import suppress
from typing import Literal, NamedTuple

from config.prompts.prompts_memory import (
    get_recent_history_manager_prompt, get_detailed_recent_history_manager_prompt,
    get_further_summarize_prompt, get_history_review_prompt,
    get_summary_stale_hint, render_summary_experience_addendum,
    get_playing_game_context_tag, get_recent_compress_playing_game_addendum,
)
from memory.message_sources import (
    PLAYING_GAME_KEY,
    has_playing_game_context,
    message_playing_game,
    validate_playing_game,
)
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable
from utils.language_utils import (
    detect_prompt_language_with_ascii_fallback,
    get_global_language_full,
)
from utils.tokenize import acount_tokens
from utils.screen_comment_guard import strip_screen_labels
from utils.memory_summary_alerts import (
    NON_RETRYABLE_REASONS,
    REASON_INVALID_OUTPUT,
    SummaryConfigError,
    aget_memory_config_signature,
    aread_memory_config_signature_with_observation,
    capture_summary_config_signature,
    capture_summary_failure,
    classify_summary_config_error,
    classify_summary_exception,
    clear_captured_summary_failure,
    compute_memory_config_signature_for_manager,
    extract_http_status,
    has_summary_failure_state,
    is_stale_summary_config_observation,
    record_captured_summary_config_signature,
    record_captured_summary_failure,
    record_hard_cap_trimmed,
    reconcile_config_signature,
)
from config import (
    LLM_OUTPUT_GUARD_MAX_TOKENS,
    MEMORY_LLM_HARD_TIMEOUT_SECONDS,
    MEMORY_THINKING_OUTPUT_MAX_TOKENS,
    RECENT_HISTORY_MAX_ITEMS,
    RECENT_COMPRESS_THRESHOLD_ITEMS,
    RECENT_SUMMARY_MAX_TOKENS,
    RECENT_PER_MESSAGE_MAX_TOKENS,
    RECENT_MEMO_INPUT_MAX_TOKENS,
    RECENT_SUMMARY_STALE_HOURS,
    RECENT_COMPRESS_INPUT_BUDGET_TOKENS,
    RECENT_HARD_CAP_TOKENS,
)
from datetime import datetime


def _safe_print(*args, **kwargs):
    """Print without crashing on GBK consoles (emoji cannot be encoded).

    On Windows Chinese (GBK) consoles, printing emoji like ✅/⚠️ raises
    ``UnicodeEncodeError`` and aborts the memory pipeline mid-flight. Keep the
    plain ``print`` (privacy rule: raw dialog only via print, never logger) but
    degrade only the un-encodable emoji to ``?`` (keep CJK text readable by
    encoding with the target stream's encoding).
    """
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        output = kwargs.get("file") or sys.stdout
        encoding = getattr(output, "encoding", None) or locale.getpreferredencoding(False)
        sep = kwargs.get("sep", " ")
        joined = str(sep).join(str(a) for a in args)
        safe = joined.encode(encoding, "replace").decode(encoding)
        kwargs.pop("file", None)
        kwargs.pop("flush", None)
        print(safe, **kwargs)


def _summary_retry_fingerprint(history, pinned_ids):
    """Hash the admitted rows independently of later sync enrichment."""
    from memory.recent_sync import ID_KEY, TIME_KEY, projected_original_time

    digest = hashlib.sha256()
    for index, message in enumerate(history):
        metadata = message_metadata(message).copy()
        metadata.pop(recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY, None)
        # Sync can mint an ID for a legacy row. Always compare the original
        # source, arrival marker and any ID that already existed at admission.
        if index not in pinned_ids:
            metadata.pop(ID_KEY, None)
        metadata[TIME_KEY] = projected_original_time(metadata)
        row = (message.type, message.content, message.additional_kwargs, metadata)
        digest.update(json.dumps(row, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


class SummaryRetry(NamedTuple):
    """Identify a persisted settlement without retaining a second copy of its messages."""

    generation: tuple[str, int]
    length: int
    fingerprint: str
    cutoff: int | None  # None when the original operation only needed a hard-cap trim.
    pinned_ids: frozenset[int]

    @classmethod
    def capture(cls, generation, history, cutoff):
        from memory.recent_sync import ID_KEY

        pinned = frozenset(i for i, message in enumerate(history) if message_metadata(message).get(ID_KEY))
        return cls(generation, len(history), _summary_retry_fingerprint(history, pinned), cutoff, pinned)

    def matches(self, history) -> bool:
        return len(history) >= self.length and (
            _summary_retry_fingerprint(history[:self.length], self.pinned_ids) == self.fingerprint
        )


class CompressionSnapshot(list):
    """Keep the five-argument callback's list API and report the actual foreground splice."""

    merged_prefix: list | None = None
    retry_scope: SummaryRetry | None = None
    config_signature: str = ""


class CompressionResult(tuple):
    """What ``compress_history`` returns: ``(memo message, summary text)``.

    Still a pair, so existing callers keep unpacking it. ``experience_ops``
    carries the shared-experience changes the adopted summary answer asked
    for (``memory.experiences.parse_experience_ops``); it is empty when the
    answer had none, when they were malformed, or when nobody but the
    character spoke in the compressed span.
    """

    experience_ops: list

    def __new__(cls, memo, summary, experience_ops=()):
        result = super().__new__(cls, (memo, summary))
        result.experience_ops = list(experience_ops)
        return result


_MEMO_PREFIXES: tuple[str, ...] = ()


def _is_memo_message(message) -> bool:
    """Whether a message is the memo a previous compression left at the head of the history."""
    global _MEMO_PREFIXES
    if not isinstance(message, SystemMessage) or not isinstance(message.content, str):
        return False
    if not _MEMO_PREFIXES:
        from config.prompts.prompts_sys import MEMORY_MEMO_WITH_SUMMARY

        _MEMO_PREFIXES = tuple(
            prefix for prefix in (
                template.split("{summary}", 1)[0].strip() for template in MEMORY_MEMO_WITH_SUMMARY.values()
            ) if prefix
        )
    return message.content.lstrip().startswith(_MEMO_PREFIXES)


# The line that sets a memo's older content apart: a divider on a line of its own.
_MEMO_DIVIDER_RE = re.compile(r"\n[ \t]*---[ \t]*(?:\n|$)")


def _memo_for_refeed(content: str) -> str:
    """The previous memo as the next compression reads it.

    The memo is the previous summary, up to RECENT_SUMMARY_MAX_TOKENS + 100
    long. Cut like an ordinary message it lost its middle paragraphs every
    time it was fed back in; within RECENT_MEMO_INPUT_MAX_TOKENS it goes in
    whole. A memo past that (a history review may write one) keeps its start
    and, in two sevenths of the budget, its end: the older content sits
    there, and a request of the user's kept in it must still reach the
    model. With a divider, the older content is cut on its own and the
    divider stays in front of it, so what follows is still read as older.
    """
    from utils.tokenize import count_tokens, truncate_head_tail_tokens

    cap = RECENT_MEMO_INPUT_MAX_TOKENS
    if not isinstance(content, str) or count_tokens(content) <= cap:
        return content
    older_budget = cap * 2 // 7
    divider = _MEMO_DIVIDER_RE.search(content)
    if divider is None:
        return truncate_head_tail_tokens(content, cap - older_budget, older_budget)
    older = truncate_head_tail_tokens(
        content[divider.end():].strip(), older_budget // 2, older_budget - older_budget // 2,
    )
    # Start and end of the newer part as well: what the summary was told to
    # keep word for word may be the last thing written before the divider.
    newer_budget = cap - min(count_tokens(older), older_budget) - 8
    newer = truncate_head_tail_tokens(
        content[:divider.start()].rstrip(), newer_budget * 2 // 3, newer_budget - newer_budget * 2 // 3,
    )
    return f"{newer}\n\n---\n\n{older}"


def _with_memo_prefix(original, revised):
    """``revised`` as the memo it replaces: with the memo prefix ``original`` had, if it lost it.

    A review may rewrite the memo and is only told to keep the entry, not
    its opening words. The memo is recognized by those words, so one saved
    without them would be cut like an ordinary message from then on.
    """
    if not _is_memo_message(original) or _is_memo_message(revised):
        return revised
    if not isinstance(revised, SystemMessage) or not isinstance(revised.content, str):
        return revised
    content = original.content.lstrip()
    prefix = next((item for item in _MEMO_PREFIXES if content.startswith(item)), "")
    if not prefix:
        return revised
    return SystemMessage(content=f"{prefix} {revised.content.strip()}")


def _detect_recent_prompt_language(text: str) -> str:
    return detect_prompt_language_with_ascii_fallback(
        text,
        ui_language=get_global_language_full(),
    )

# Backward-compat alias (Stage-1 → Stage-2 trigger threshold).
# Two-stage flow: Stage 1 (`compress_history`) summarises raw messages with no
# explicit length cap; Stage 2 (`further_compress`) is invoked only when Stage-1
# output exceeds this threshold. Stage-2's own prompt hard-caps output at
# 500 chars/words per language.
MAX_SUMMARY_TOKENS = RECENT_SUMMARY_MAX_TOKENS

# ── Phase C review snapshot/capacity algorithms ─────────────────────────────
# Fingerprint = list of (type, content[:50]) tuples for last K messages. K=3 balances
# collision resistance (three consecutive mixed user+AI messages rarely false-match) with location precision.
REVIEW_FINGERPRINT_K = 3
REVIEW_FINGERPRINT_CONTENT_PREFIX = 50
_PROMPT_TEXT_PART_TYPES = frozenset((None, 'text', 'input_text', 'output_text'))


def _review_message_content(message) -> str:
    if isinstance(message, dict):
        content = message.get('content', '')
        if 'content' not in message and isinstance(message.get('data'), dict):
            content = message['data'].get('content', '')
    elif hasattr(message, 'content'):
        content = message.content
    else:
        return str(message)
    content = content or ''
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get('text', '') or item))
            else:
                parts.append(str(item))
        return '\n'.join(parts)
    if isinstance(content, str):
        return content
    return str(content)


def _message_locale_text(message) -> str:
    if isinstance(message, dict):
        content = message.get('content', '')
        if 'content' not in message and isinstance(message.get('data'), dict):
            content = message['data'].get('content', '')
    elif hasattr(message, 'content'):
        content = message.content
    else:
        return ''
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    parts = []
    for item in content:
        if not isinstance(item, dict):
            if isinstance(item, str):
                parts.append(item)
            continue
        item_type = item.get('type')
        text = item.get('text')
        if item_type in _PROMPT_TEXT_PART_TYPES and isinstance(text, str):
            parts.append(text)
    return '\n'.join(parts)


def _message_prompt_role(message) -> str:
    if isinstance(message, dict):
        role = message.get('type') or message.get('role')
        if not role and isinstance(message.get('data'), dict):
            role = message['data'].get('type') or message['data'].get('role')
    else:
        role = getattr(message, 'type', None) or getattr(message, 'role', None)
    return str(role or '').strip().lower()


def _review_prompt_locale_text(messages: list) -> str:
    """Prefer user turns as locale evidence for the review prompt."""
    user_messages = [
        message
        for message in messages
        if _message_prompt_role(message) in {'human', 'user'}
    ]
    locale_messages = user_messages or messages
    return '\n\n'.join(
        _message_locale_text(message) for message in locale_messages
    )


async def _await_recent_mutation_to_completion(
    func, *args, start_gate: Future | None = None, on_result=None,
):
    """Wait for a submitted recent-file mutation before propagating cancellation."""
    operation = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        result = await asyncio.shield(operation)
    except asyncio.CancelledError:
        # Cancelling to_thread alone cannot stop a worker that has already been dispatched.
        # Only abandon a queued mutation if the worker can no longer enter it.
        if start_gate is not None and start_gate.cancel():
            operation.cancel()
        while not operation.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({operation})
        with suppress(BaseException):
            result = operation.result()
            if on_result is not None:
                on_result(result)
        raise
    if on_result is not None:
        on_result(result)
    return result


_REVIEW_TRUNCATION_SEPARATOR = "…[省略中段]…"
_OUTER_FENCE_OPEN_RE = re.compile(
    r'^(?P<fence>`{3,})(?:[ \t]*(?P<lang>[a-zA-Z][a-zA-Z0-9_-]*))?(?:[ \t]*\r?\n|[ \t]+)'
)
_FENCE_LINE_OPEN_RE = re.compile(
    r'^[ \t]*(?P<fence>`{3,})[ \t]*(?:(?P<lang>json)[ \t]*)?\r?\n',
    re.IGNORECASE | re.MULTILINE,
)
_FENCE_LINE_CLOSE_RE = re.compile(
    r'^[ \t]*(?P<fence>`{3,})[ \t]*\r?$',
    re.MULTILINE,
)
_FENCE_LINE_ANY_RE = re.compile(
    r'^[ \t]*(?P<fence>`{3,})(?!`)(?P<info>[^\r\n]*)\r?$',
    re.MULTILINE,
)
_SAME_LINE_JSON_INFO_RE = re.compile(
    r'^(?:json[c5]?[ \t]+)?'
    r'(?:\{[ \t]*(?:["}]|$)|\[[ \t]*(?:[\{\["\-\d\]]|(?:true|false|null)\b|$))',
    re.IGNORECASE,
)
_INLINE_FENCE_OPEN_RE = re.compile(
    r'(?<!`)(?P<fence>`{3,})(?!`)(?:[ \t]*(?P<lang>json)(?![a-zA-Z0-9_-]))?[ \t]*',
    re.IGNORECASE,
)
_INLINE_FENCE_CLOSE_RE = re.compile(r'(?<!`)(?P<fence>`{3,})(?!`)')
_MAX_FENCE_PARSE_ATTEMPTS = 32
_MAX_FENCE_PARSE_BYTES = 1024 * 1024
_PARSE_MISS = object()


def _is_non_retryable_client_error(exc: BaseException) -> bool:
    """True for deterministic 4xx provider errors (excluding 408/429) that must fail fast."""
    status = getattr(exc, 'status_code', None)
    if status is None:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None) if response is not None else None
    if isinstance(status, int) and not isinstance(status, bool):
        return 400 <= status < 500 and status not in (408, 429)
    return type(exc).__name__ == "ChatGPTAuthError"


def _parse_llm_json_response(response_content: str):
    """Parse JSON from an LLM response without truncating embedded code blocks.

    Tries parsing the raw text first so raw JSON whose string values contain
    markdown fences is never sliced apart. When an outer fence wraps the JSON
    (with or without surrounding prose), peels the outer fence up to its last
    closing delimiter instead of a non-greedy ``.*?`` match so embedded
    triple-backtick code blocks inside JSON string values remain intact.
    All fence-extraction branches share bounded attempt and cumulative byte
    caps so adversarial multi-fence outputs cannot exhaust CPU or memory.
    """
    text = str(response_content).strip()
    if not text:
        return robust_json_loads(text)
    first_error = None
    try:
        return robust_json_loads(text)
    except Exception as exc:
        first_error = exc

    seen_candidates: set[str] = set()
    attempts = 0
    candidate_bytes = 0

    def _try_candidate(raw_body: str):
        nonlocal attempts, candidate_bytes
        body = raw_body.strip()
        if not body or body in seen_candidates:
            return _PARSE_MISS
        body_bytes = len(body.encode("utf-8", errors="surrogatepass"))
        attempts += 1
        candidate_bytes += body_bytes
        if attempts > _MAX_FENCE_PARSE_ATTEMPTS or candidate_bytes > _MAX_FENCE_PARSE_BYTES:
            raise first_error
        seen_candidates.add(body)
        try:
            return robust_json_loads(body)
        except Exception:
            return _PARSE_MISS

    close_lines: list[tuple[int, str]] = [
        (cm.start(), cm.group("fence"))
        for cm in _FENCE_LINE_CLOSE_RE.finditer(text)
    ]
    max_close_line_len = max((len(f) for _, f in close_lines), default=0)

    def _try_closing_spans(
        open_end: int,
        open_fence: str,
        closers: list[tuple[int, str]],
        max_len: int,
        *,
        min_close_start: int | None = None,
    ):
        fence_char = open_fence[0]
        fence_len = len(open_fence)
        if fence_len > max_len:
            return _PARSE_MISS
        lower_bound = open_end if min_close_start is None else max(open_end, min_close_start)
        for close_start, close_fence in reversed(closers):
            if close_start < lower_bound:
                break
            if close_fence[0] != fence_char or len(close_fence) < fence_len:
                continue
            parsed = _try_candidate(text[open_end:close_start])
            if parsed is not _PARSE_MISS:
                return parsed
        return _PARSE_MISS

    m_open = _OUTER_FENCE_OPEN_RE.match(text)
    open_lang = (m_open.group("lang") or "").lower() if m_open else ""
    m_open_body_starts_container = False
    m_open_tried_closing_spans = False
    if m_open:
        fence = m_open.group("fence")
        rest = text[m_open.end():]
        m_open_body_starts_container = rest.lstrip().startswith(("{", "["))
        # Peel one trailing matching closing fence in O(1) without a full-string regex scan.
        stripped_rest = rest.rstrip(" \t")
        trailing_fence_len = len(stripped_rest) - len(stripped_rest.rstrip(fence[0]))
        peeled_rest = (
            stripped_rest[:-trailing_fence_len]
            if trailing_fence_len >= len(fence)
            else rest
        )
        parsed = _try_candidate(peeled_rest)
        if parsed is not _PARSE_MISS:
            return parsed
        # When the response itself opens with a JSON-tagged outer fence or an
        # untagged JSON-container outer fence followed by trailing commentary,
        # try its enclosing closing spans before any inline ```json examples
        # embedded inside its JSON string values, while avoiding burning the
        # attempt budget on leading non-JSON code/text blocks.
        if open_lang in ("json", "jsonc", "json5") or (
            not open_lang and m_open_body_starts_container
        ):
            m_open_tried_closing_spans = True
            parsed = _try_closing_spans(m_open.end(), fence, close_lines, max_close_line_len)
            if parsed is not _PARSE_MISS:
                return parsed

    # Track top-level Markdown fence open/close parity in one linear pass so
    # closing ``` lines of prior ordinary code blocks are never mistaken for
    # bare opening fences, and enclosing blocks beat embedded inline examples.
    top_level_blocks: list[tuple[int, int, str, str, int, int]] = []
    open_block: tuple[int, int, str, str] | None = None
    skip_until_close_fence: str | None = None
    for fm in _FENCE_LINE_ANY_RE.finditer(text):
        fm_fence = fm.group("fence")
        fm_info = fm.group("info").strip()
        if open_block is None:
            if skip_until_close_fence is not None:
                if (
                    not fm_info
                    and fm_fence[0] == skip_until_close_fence[0]
                    and len(fm_fence) >= len(skip_until_close_fence)
                ):
                    skip_until_close_fence = None
                    continue
                # A new fence opener appeared before any closing fence; reset.
                skip_until_close_fence = None
            # Per CommonMark §4.5, a backtick fence info string cannot contain
            # backticks (so single-line inline spans like ```` ```json {...}``` ````
            # are not block openers); also skip immediate JSON payloads placed
            # on the opening fence line itself (e.g. ```` ```{"a": 1} ```` or
            # ```` ```json {"a": 1} ````) without misclassifying attribute-style
            # info strings like ```` ```{.python} ```` or ```` ```{r} ````.
            if "`" in fm_info:
                continue
            if _SAME_LINE_JSON_INFO_RE.match(fm_info):
                # When a same-line JSON payload spans multiple lines without
                # closing backticks on the opener line, consume its matching
                # closing fence line too so parity does not invert below it.
                skip_until_close_fence = fm_fence
                continue
            open_end = fm.end()
            if open_end < len(text) and text[open_end] == "\n":
                open_end += 1
            open_block = (fm.start("fence"), open_end, fm_fence, fm_info)
        else:
            b_open_start, b_end, b_fence, b_info = open_block
            if not fm_info and fm_fence[0] == b_fence[0] and len(fm_fence) >= len(b_fence):
                top_level_blocks.append(
                    (b_open_start, b_end, b_fence, b_info, fm.start(), fm.end())
                )
                open_block = None

    block_open_starts = [b_open_start for b_open_start, *_ in top_level_blocks]
    block_body_starts = [b_end for _bs, b_end, *_ in top_level_blocks]

    def _inside_top_level_body(pos: int) -> bool:
        idx = bisect_right(block_body_starts, pos) - 1
        return idx >= 0 and pos < top_level_blocks[idx][4]

    def _inside_top_level_block(pos: int) -> bool:
        idx = bisect_right(block_open_starts, pos) - 1
        return idx >= 0 and pos < top_level_blocks[idx][5]

    line_open_matches = list(_FENCE_LINE_OPEN_RE.finditer(text))
    inline_fences: list[tuple[int, str]] = [
        (cm.start(), cm.group("fence"))
        for cm in _INLINE_FENCE_CLOSE_RE.finditer(text)
    ]
    max_inline_fence_len = max((len(f) for _, f in inline_fences), default=0)
    inline_open_matches = list(_INLINE_FENCE_OPEN_RE.finditer(text))

    # Pre-filter outside-block inline JSON object/array openers once in O(N log B)
    # so large responses with many prior code blocks never scan quadratically.
    text_len = len(text)
    enclosing_inline_openers: list[tuple[int, int, str]] = []
    for m_enc in inline_open_matches:
        enc_pos = m_enc.start("fence")
        if _inside_top_level_block(enc_pos):
            continue
        pos = m_enc.end()
        while pos < text_len and text[pos].isspace():
            pos += 1
        if pos < text_len and text[pos] in "{[":
            enclosing_inline_openers.append((enc_pos, m_enc.end(), m_enc.group("fence")))

    # 1. Explicit top-level JSON blocks (```json / ```jsonc / ```json5),
    #    outermost closer first so embedded code blocks inside JSON strings
    #    stay intact, followed by remaining line-level ```json openings outside
    #    any top-level block body (handles unclosed earlier fences that shifted
    #    parity while still skipping nested ```json inside non-JSON blocks).
    for _bs, b_end, b_fence, b_info, _b_close, _be in top_level_blocks:
        if b_info.lower() not in ("json", "jsonc", "json5"):
            continue
        parsed = _try_closing_spans(b_end, b_fence, close_lines, max_close_line_len)
        if parsed is not _PARSE_MISS:
            return parsed

    for m_line in line_open_matches:
        if not m_line.group("lang") or _inside_top_level_body(m_line.start("fence")):
            continue
        parsed = _try_closing_spans(
            m_line.end(), m_line.group("fence"), close_lines, max_close_line_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    # 2. Enclosing top-level JSON container blocks ({...} / [...]): any
    #    non-JSON-tagged outer fence at response start (e.g. ```javascript)
    #    whose body starts with a JSON container, plus untagged top-level
    #    blocks whose trimmed body starts with `{` or `[`. Skipping non-`{`/`[`
    #    bodies costs zero attempts so many plain/code blocks or bare scalars
    #    cannot block a later inline ```json answer, while genuine answer blocks
    #    still beat inline ```json examples mentioned in surrounding prose.
    if m_open and not m_open_tried_closing_spans and m_open_body_starts_container:
        m_open_tried_closing_spans = True
        parsed = _try_closing_spans(
            m_open.end(), m_open.group("fence"), close_lines, max_close_line_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    for _bs, b_end, _b_fence, b_info, b_close, _be in top_level_blocks:
        if b_info:
            continue
        body = text[b_end:b_close].strip()
        if not body.startswith(("{", "[")):
            continue
        parsed = _try_candidate(body)
        if parsed is not _PARSE_MISS:
            return parsed

    # 2b. Line-level ```json container openings that fell inside a top-level
    #     block body (e.g. when an earlier unclosed fence shifted parity) still
    #     run ahead of incidental inline ```json snippets in prose, while
    #     remaining behind genuine top-level ```json and untagged container
    #     blocks (and skipping nested scalars like ```json\n123\n```).
    for m_line in line_open_matches:
        if not m_line.group("lang") or not _inside_top_level_body(m_line.start("fence")):
            continue
        pos = m_line.end()
        while pos < text_len and text[pos].isspace():
            pos += 1
        if pos >= text_len or text[pos] not in "{[":
            continue
        parsed = _try_closing_spans(
            m_line.end(), m_line.group("fence"), close_lines, max_close_line_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    # 3. Standalone explicit inline ```json spans outside any top-level block.
    #    Before accepting an inline ```json span, try any earlier enclosing
    #    inline JSON object/array fence that closes past it so embedded
    #    examples inside inline outer fences cannot preempt the enclosing JSON.
    for m_inline in inline_open_matches:
        inline_pos = m_inline.start("fence")
        if not m_inline.group("lang") or _inside_top_level_block(inline_pos):
            continue
        for enc_pos, enc_end, enc_fence in enclosing_inline_openers:
            if enc_pos >= inline_pos:
                break
            parsed = _try_closing_spans(
                enc_end,
                enc_fence,
                inline_fences,
                max_inline_fence_len,
                min_close_start=m_inline.end(),
            )
            if parsed is not _PARSE_MISS:
                return parsed
        parsed = _try_closing_spans(
            m_inline.end(), m_inline.group("fence"), inline_fences, max_inline_fence_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    # 4. Remaining untagged top-level blocks (e.g. JSON scalars when no
    #    structured JSON block or standalone inline ```json existed) and any
    #    untried outer fence at response start (before probing inline ```json
    #    snippets embedded inside non-JSON blocks).
    for _bs, b_end, _b_fence, b_info, b_close, _be in top_level_blocks:
        if b_info:
            continue
        parsed = _try_candidate(text[b_end:b_close])
        if parsed is not _PARSE_MISS:
            return parsed

    if m_open and not m_open_tried_closing_spans:
        parsed = _try_closing_spans(
            m_open.end(), m_open.group("fence"), close_lines, max_close_line_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    # 5. Final fallbacks: remaining inside-body line-level ```json spans (e.g.
    #    scalars), inline ```json spans inside non-JSON blocks, then bare
    #    line-level and inline fences.
    for m_line in line_open_matches:
        if not m_line.group("lang") or not _inside_top_level_body(m_line.start("fence")):
            continue
        parsed = _try_closing_spans(
            m_line.end(), m_line.group("fence"), close_lines, max_close_line_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    for m_inline in inline_open_matches:
        if not m_inline.group("lang"):
            continue
        parsed = _try_closing_spans(
            m_inline.end(), m_inline.group("fence"), inline_fences, max_inline_fence_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    for m_line in line_open_matches:
        if m_line.group("lang"):
            continue
        parsed = _try_closing_spans(
            m_line.end(), m_line.group("fence"), close_lines, max_close_line_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed

    # Inline fenced spans with optional surrounding prose, e.g.:
    #   Here is the result: ```{"summary": "remember this"}```
    # Try the outermost (last) matching closing fence first so embedded
    # triple-backtick code blocks inside JSON string values stay intact.
    for m_inline in inline_open_matches:
        if m_inline.group("lang"):
            continue
        parsed = _try_closing_spans(
            m_inline.end(), m_inline.group("fence"), inline_fences, max_inline_fence_len,
        )
        if parsed is not _PARSE_MISS:
            return parsed
    raise first_error


def _render_review_message_content(message) -> tuple[str, bool]:
    """Render one message for ``review_history`` within per-message token bounds.

    Returns ``(rendered_text, was_truncated)``. Memo messages follow
    ``RECENT_MEMO_INPUT_MAX_TOKENS`` so normal memos remain editable under
    ``<Point3>``; ordinary messages follow ``RECENT_PER_MESSAGE_MAX_TOKENS``
    (head+tail). Truncated rows are restored verbatim from ``snapshot`` on
    commit so review never writes truncated content back to disk.
    """
    from utils.tokenize import truncate_head_tail_tokens

    raw = _review_message_content(message)
    if not raw:
        return raw, False
    if _is_memo_message(message):
        rendered = _memo_for_refeed(raw)
        return rendered, (rendered != raw)
    half_cap = RECENT_PER_MESSAGE_MAX_TOKENS // 2
    rendered = truncate_head_tail_tokens(
        raw, half_cap, half_cap, separator=_REVIEW_TRUNCATION_SEPARATOR,
    )
    return rendered, (rendered != raw)


async def review_context_token_count(messages: list) -> int:
    """Return a stable token-size metric without blocking the event loop.

    Uses the same per-message bounded view sent to ``review_history`` so a
    single oversized paste does not lock the output-exhaustion breaker. Note:
    on upgrade, an already-tripped breaker whose recorded minimum used the old
    unbounded raw count may release once because this bounded count is smaller,
    which is expected one-time recovery behavior.
    """
    def _build_text() -> str:
        rows = []
        for index, message in enumerate(messages):
            role = getattr(message, 'type', '') or ''
            content, _ = _render_review_message_content(message)
            if isinstance(message, dict):
                role = message.get('type', message.get('role', role)) or ''
            rows.append(f"[source_index={index}] {role}: {content}")
        return '\n\n'.join(rows)

    rendered_text = await asyncio.to_thread(_build_text)
    return await acount_tokens(rendered_text)


def _msg_identity(m) -> tuple[str, str]:
    """Normalize a message into its full type/content identity.

    Supports message objects (HumanMessage/AIMessage/...) and dicts (persisted
    fingerprints). When content is a list (multimodal), it is joined into a
    string.
    """
    if isinstance(m, dict):
        t = m.get('type', '') or ''
        c = m.get('content', '') if 'content' in m else (m.get('data', {}).get('content', '') if isinstance(m.get('data'), dict) else '')
    else:
        t = getattr(m, 'type', '') or ''
        c = getattr(m, 'content', '') or ''
    if isinstance(c, list):
        parts = []
        for p in c:
            if isinstance(p, dict):
                parts.append(p.get('text', '') or str(p))
            else:
                parts.append(str(p))
        c = ' '.join(parts)
    elif not isinstance(c, str):
        c = str(c)
    return (str(t), c)


def _msg_fingerprint(m) -> tuple[str, str]:
    """Return the legacy type/content-prefix fingerprint tuple."""
    t, c = _msg_identity(m)
    return (t, c[:REVIEW_FINGERPRINT_CONTENT_PREFIX])


def _msg_content_sha256(m) -> str:
    """Return a stable digest of the normalized full message content."""
    return hashlib.sha256(_msg_identity(m)[1].encode("utf-8")).hexdigest()


def build_review_fingerprint(snapshot, k: int = REVIEW_FINGERPRINT_K) -> list[dict]:
    """Take the last K messages of the snapshot as the fingerprint, serialized into JSON-persistable dicts."""
    if not snapshot:
        return []
    tail = snapshot[-k:] if len(snapshot) >= k else list(snapshot)
    out = []
    for m in tail:
        t, c = _msg_fingerprint(m)
        out.append({
            'type': t,
            'content': c,
            'content_sha256': _msg_content_sha256(m),
        })
    return out


def _find_fingerprint_position(current: list, fingerprint: list[dict]) -> int | None:
    """Find the unique run of K consecutive messages matching the fingerprint.

    Returns the index in current of the fingerprint's last element (i.e. the
    cutoff); None when not found or ambiguous. New fingerprints include a full
    content digest; legacy persisted fingerprints fall back to their prefix.
    """
    if not current or not fingerprint:
        return None
    k = len(fingerprint)
    if len(current) < k:
        return None
    def _matches(message, fp: dict) -> bool:
        msg_type, content_prefix = _msg_fingerprint(message)
        if msg_type != fp.get('type', '') or content_prefix != fp.get('content', ''):
            return False
        digest = fp.get('content_sha256')
        return digest is None or _msg_content_sha256(message) == digest

    match = None
    for i in range(len(current) - k + 1):
        if all(_matches(current[i + j], fingerprint[j]) for j in range(k)):
            if match is not None:
                # With multiple candidates, prefer wasted work over cutting review/compression results into the wrong range.
                return None
            match = i + k - 1
    return match


def history_has_prefix(history, prefix) -> bool:
    """Compare the same type and content as a commit, ignoring sync metadata."""
    return len(history) >= len(prefix) and all(
        _msg_identity(history[index]) == _msg_identity(message)
        for index, message in enumerate(prefix)
    )


def _compute_review_slots(snapshot: list, current: list) -> list[int]:
    """Locate ordinary-message slots in current history still safely replaceable by snapshot."""  # noqa: DOCSTRING_CJK

    if not snapshot or not current:
        return []
    # General-review snapshot excludes theater capsules; apply same projection to current history at commit,
    # while retaining original indices so capsules do not truncate reverse matching of surrounding ordinary dialogue.
    if (
        not any(is_theater_memory_message(message) for message in snapshot)
        and any(is_theater_memory_message(message) for message in current)
    ):
        current_indexes = [
            index
            for index, message in enumerate(current)
            if not is_theater_memory_message(message)
        ]
        projected_current = [current[index] for index in current_indexes]
    else:
        current_indexes = list(range(len(current)))
        projected_current = current
    if history_has_prefix(projected_current, snapshot):
        return current_indexes[:len(snapshot)]
    anchor = build_review_fingerprint(snapshot, REVIEW_FINGERPRINT_K)
    projected_cutoff = _find_fingerprint_position(projected_current, anchor)
    if projected_cutoff is None:
        return []
    slots: list[int] = []
    snapshot_index = len(snapshot) - 1
    current_index = projected_cutoff
    while (
        snapshot_index >= 0
        and current_index >= 0
        and _msg_identity(projected_current[current_index])
        == _msg_identity(snapshot[snapshot_index])
    ):
        slots.append(current_indexes[current_index])
        snapshot_index -= 1
        current_index -= 1
    slots.reverse()
    return slots


def _compute_review_capacity(snapshot: list, current: list) -> tuple[int, int | None]:
    """Given the snapshot taken at review start and the current history, compute (capacity, cutoff_idx).

    1. Use the snapshot's last K entries as an anchor to locate cutoff_idx in current.
    2. Walk backwards from cutoff_idx, comparing snapshot[-1], snapshot[-2], ...
       against current[cutoff_idx], current[cutoff_idx-1], ...; the consecutive
       match length is the capacity (stopping when an "alien" entry such as a
       compression SystemMessage appears in between).

    Returns ``(0, None)`` for a wasted (no-op) review.
    """
    slots = _compute_review_slots(snapshot, current)
    return (len(slots), slots[-1] if slots else None)


# A source_index the review model returned but that is not an int (null included).
_MALFORMED_REVIEW_SOURCE = object()


def _resolve_review_sources(
    snapshot,
    corrected_messages,
    source_indexes=None,
    *,
    strict=True,
    rendered_contents=None,
):
    """Resolve edits to snapshot rows, never to their destination slots.

    ``strict`` rejects any malformed or invalid explicit index. Otherwise such a
    position stays unknown: it is never inferred and never borrows another row's source.

    Text copied verbatim from a snapshot row (or its bounded review preview) proves
    that row, so an index naming a different row is invalid too: accepting it would
    swap the two rows' sync identities. Rewrites are unaffected unless their new text
    equals a row no output kept verbatim. Elimination obeys the same rule, so an
    omitted index cannot reach that swap either.
    """
    if source_indexes is not None and len(source_indexes) != len(corrected_messages):
        if strict:
            raise ValueError('invalid_review_sources')
        source_indexes = None
    sources = [None] * len(corrected_messages) if source_indexes is None else list(source_indexes)
    unknown = set()
    used = set()
    for position, source in enumerate(sources):
        if source is None:
            continue
        if (type(source) is not int or not 0 <= source < len(snapshot) or source in used
                or snapshot[source].type != corrected_messages[position].type):
            if strict:
                raise ValueError('invalid_review_sources')
            sources[position] = None
            unknown.add(position)
            continue
        used.add(source)
    contents = [_review_message_content(original) for original in snapshot]
    if rendered_contents is not None and len(rendered_contents) == len(snapshot):
        content_variants = [
            {contents[index], rendered_contents[index]}
            for index in range(len(snapshot))
        ]
    else:
        content_variants = [{contents[index]} for index in range(len(snapshot))]
    # An omitted index keeps a row only if no explicit index took it; invalid positions keep nothing.
    kept_verbatim = {index for position, message in enumerate(corrected_messages) if position not in unknown
                     for index, original in enumerate(snapshot)
                     if (sources[position] == index or (sources[position] is None and index not in used))
                     and original.type == message.type
                     and _review_message_content(message) in content_variants[index]}

    def names_another_row(message, source):
        content = _review_message_content(message)
        return content not in content_variants[source] and any(
            index not in kept_verbatim and original.type == message.type and content in content_variants[index]
            for index, original in enumerate(snapshot))

    for position, source in enumerate(sources):
        if source is None:
            continue
        if names_another_row(corrected_messages[position], source):
            if strict:
                raise ValueError('invalid_review_sources')
            sources[position] = None
            unknown.add(position)
            used.discard(source)
    # Legacy responses can omit indices. Only unique matches prove an identity.
    for position, message in enumerate(corrected_messages):
        if sources[position] is not None or position in unknown:
            continue
        matches = [index for index, original in enumerate(snapshot) if index not in used
                   and original.type == message.type
                   and _review_message_content(message) in content_variants[index]]
        if len(matches) == 1:
            sources[position] = matches[0]
            used.add(matches[0])
    for position, message in enumerate(corrected_messages):
        if sources[position] is not None or position in unknown:
            continue
        matches = [index for index, original in enumerate(snapshot)
                   if index not in used and original.type == message.type]
        # Unknown positions still compete for the remaining rows; they are only never assigned one.
        unresolved = sum(source is None and corrected.type == message.type
                         for source, corrected in zip(sources, corrected_messages, strict=True))
        if len(matches) == unresolved == 1 and not names_another_row(message, matches[0]):
            sources[position] = matches[0]
            used.add(matches[0])
    return sources


# Setup logger
from utils.file_utils import (
    atomic_write_json_async,
    read_json_async,
    robust_json_loads,
)
from utils import recent_file
from utils.logger_config import setup_logging
logger, log_config = setup_logging(service_name="Memory", log_level=logging.INFO)

# ── recent.json read states ────────────────────────────────────────────────────
# Crucial distinction: unreadable does not mean empty on disk. Previously both became [], so one
# transient read failure let next persistence overwrite all history with new messages.
RECENT_READ_OK = 'ok'
RECENT_READ_MISSING = 'missing'
RECENT_READ_UNREADABLE = 'unreadable'
# Only an ordinary append can recover, and only after saving the original bytes.
_RECENT_READ_BACKED_UP = 'backed_up'
_CORRUPT_APPEND_LIMIT = 3

# Refuse an overflowing batch before replacing any previously accepted messages.
RECENT_PENDING_MAX_ITEMS = 64
# Only latest three playthroughs per script enter everyday working memory; older complete narrative remains in public cold archives.
THEATER_RECENT_EPISODES_PER_STORY = 3
# All scripts together retain at most thirty recent capsules, protecting ordinary dialogue as script count grows.
THEATER_RECENT_EPISODES_TOTAL = 30


_REVIEW_EDIT_INVALIDATED_KWARGS = frozenset({"anti_repeat_visible_text_length"})


def is_avatar_action_note(message) -> bool:
    """Only the assistant's reply to an avatar action travels in the live session cache."""
    return isinstance(message, HumanMessage) and message_metadata(message).get("source") == "avatar_interaction"


def is_summary_boundary_dialogue(message) -> bool:
    """Identify dialogue that the next session can also receive through its live cache."""
    return (
        isinstance(message, (HumanMessage, AIMessage))
        and not is_avatar_action_note(message)
        and not is_game_archive_tail_message(message)
        and not is_theater_memory_message(message)
        and not has_keyed_visit_diary((message,))
    )


def _last_dialogue_index(history):
    return next((i for i in reversed(range(len(history))) if is_summary_boundary_dialogue(history[i])), None)


def _disk_revision(file_path):
    """An unreadable file can only establish a target once that same revision is readable."""
    try:
        info = os.stat(file_path)
    except OSError:
        return None
    # Permission repair changes ctime without changing the file contents.
    return f"file:{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"


def _dialogue_anchor(message, index, *, field=None):
    metadata = message_metadata(message)
    source = metadata.get("chat_original_source")
    source = source if isinstance(source, dict) else {}
    # Sync may have assigned a new projection ID since the failed write.
    # Keep comparing the field captured at settlement, even if a new one takes precedence.
    for key, value in (
        ("recent", metadata.get("recent_memory_id")),
        ("record", source.get("recordId")),
        ("message", source.get("messageId")),
        ("memory", metadata.get("memory_message_id")),
    ):
        if field in (None, key) and isinstance(value, str) and value:
            return key + ":" + hashlib.sha256(value.encode()).hexdigest()
    if field not in (None, "row"):
        return None
    return recent_file.legacy_boundary_anchor(index, message.type, message.content, metadata)


def _pending_boundary_target(history, pending, file_path):
    """Resolve against the locked disk snapshot, never against a later cache or sync tail."""
    anchor = pending.disk_boundary_anchor
    if not pending.disk_boundary_id or not anchor:
        return None
    if anchor.startswith("file:"):
        if file_path is None or anchor != _disk_revision(file_path):
            return None
        target = _last_dialogue_index(history)
        if target is None:
            # The original revision was empty or contained only memos.
            pending.clear_disk_boundary()
        else:
            pending.disk_boundary_anchor = _dialogue_anchor(history[target], target)
        return target
    field = anchor.partition(":")[0]
    matches = [
        index for index, message in enumerate(history)
        if is_summary_boundary_dialogue(message)
        and _dialogue_anchor(message, index, field=field) == anchor
    ]
    return matches[0] if len(matches) == 1 else None


def _stamp_summary_boundary(history: list, boundary_id: str | None, target: int | None):
    boundary_key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    for index, message in enumerate(history):
        metadata = message_metadata(message)
        if boundary_key in metadata:
            history[index] = _copy_message_metadata(
                message, {key: value for key, value in metadata.items() if key != boundary_key},
            )
    if target is not None and boundary_id:
        message = history[target]
        history[target] = _copy_message_metadata(
            message, {**message_metadata(message), boundary_key: boundary_id},
        )


def _history_with_pending(history, pending, file_path=None):
    """Apply a queued settlement to its original prefix, never to a later cache append."""
    result = list(history)
    if isinstance(pending, recent_file.RecentPending) and pending.replaces_boundary:
        # A marker in the pending tail supersedes an older one on disk.
        target = _pending_boundary_target(result, pending, file_path)
        if target is not None or not pending.disk_boundary_id:
            _stamp_summary_boundary(result, pending.disk_boundary_id, target)
    result.extend(pending)
    return result


def _prepare_boundary_rewrite_unlocked(file_path, current):
    """Resolve before rows change. Publish this ledger copy only after the write succeeds."""
    pending = recent_file.get_recent_pending_unlocked(file_path)
    boundary_id = pending.disk_boundary_id
    target = _pending_boundary_target(current, pending, file_path)
    if target is not None:
        pending.clear_disk_boundary()
    elif (pending.disk_boundary_anchor or "").startswith("row:"):
        # The old row was already unconfirmed. An identical later turn may
        # now occupy its position, so never retry that positional match.
        pending.disk_boundary_anchor = None
    return pending, boundary_id, target


def _write_compressed_prefix_unlocked(file_path, current, cutoff_idx, memo, preserved_messages):
    """Replace a verified prefix without letting a pending boundary follow its old row number."""
    pending, boundary_id, target = _prepare_boundary_rewrite_unlocked(file_path, current)
    prefix = [memo, *preserved_messages]
    tail_start = cutoff_idx + 1
    history = prefix + current[tail_start:]
    if target is not None:
        # A dialogue absorbed by the memo has no surviving row to mark.
        moved = len(prefix) + target - tail_start if target >= tail_start else None
        _stamp_summary_boundary(history, boundary_id, moved)

    recent_file.write_recent_payload_unlocked(file_path, messages_to_dict(history))
    if boundary_id:
        # Only the marker was handled. Queued text was not part of the prefix.
        recent_file.set_recent_pending_unlocked(file_path, pending)
    return history, pending


def _restore_review_boundaries(current, review_slots, first_source, retained, sources) -> bool:
    """Preserve each settled prefix even if review deleted its last dialogue."""
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    for cutoff, slot in enumerate(review_slots, start=first_source):
        boundary_id = message_metadata(current[slot]).get(key)
        if not boundary_id or not is_summary_boundary_dialogue(current[slot]):
            continue
        # The splice is right-aligned. Only original sources tell us which
        # retained rows were settled, including when the snapshot spans live turns.
        anchor = None
        past_cutoff = False
        for index, (message, source) in enumerate(zip(retained, sources, strict=True)):
            if not is_summary_boundary_dialogue(message):
                continue
            if source is None or not is_summary_boundary_dialogue(current[review_slots[source - first_source]]):
                return False
            if source > cutoff:
                past_cutoff = True
            elif past_cutoff:
                return False  # A live turn now precedes a settled one.
            else:
                anchor = index
        if anchor is None or key in message_metadata(retained[anchor]):
            # No surviving dialogue can carry this cutoff. Restore the original
            # row after any earlier cutoff and before the first live dialogue.
            if None in sources or cutoff in sources or len(retained) >= len(review_slots):
                return False
            position = 0 if anchor is None else anchor + 1
            while position < len(sources) and sources[position] < cutoff:
                position += 1
            retained.insert(position, current[slot])
            sources.insert(position, cutoff)
            continue
        message = retained[anchor]
        retained[anchor] = _copy_message_metadata(message, {**message_metadata(message), key: boundary_id})
    return True


def _copy_message_metadata(message, metadata, *, additional_kwargs=None):
    """Copy internal messages with replaced metadata without mutating caller objects."""  # noqa: DOCSTRING_CJK

    message_type = getattr(message, "type", "system")
    message_class = {
        "human": HumanMessage,
        "ai": AIMessage,
        "system": SystemMessage,
    }.get(message_type, SystemMessage)
    raw_additional = (
        additional_kwargs
        if additional_kwargs is not None
        else getattr(message, "additional_kwargs", None)
    )
    copied_additional = (
        copy.deepcopy(raw_additional)
        if isinstance(raw_additional, dict) and raw_additional
        else {}
    )
    copied = message_class(
        content=getattr(message, "content", ""),
        additional_kwargs=copied_additional,
        metadata=dict(metadata),
    )
    # Boundary edits must preserve the pending row's persona cutoff tag.
    # Keep it outside metadata so it never reaches recent.json.
    if (context := getattr(message, "_recent_context", None)) is not None:
        copied._recent_context = context
    return copied


def _preserved_review_additional_kwargs(orig, replacement) -> dict:
    """Return ``additional_kwargs`` from ``orig`` safe to keep on ``replacement``.

    When review edits the message content, drops character-offset fields such as
    ``anti_repeat_visible_text_length`` that only apply to the original verbatim
    text while preserving provenance markers like ``dialog_source`` and
    ``memory_line_context``.
    """
    raw = getattr(orig, "additional_kwargs", None)
    if not isinstance(raw, dict) or not raw:
        return {}
    merged = copy.deepcopy(raw)
    if getattr(replacement, "content", None) != getattr(orig, "content", None):
        for key in _REVIEW_EDIT_INVALIDATED_KWARGS:
            merged.pop(key, None)
    existing = getattr(replacement, "additional_kwargs", None)
    if isinstance(existing, dict) and existing:
        merged.update(copy.deepcopy(existing))
    return merged


def _positive_metadata_int(value) -> int:
    """Read a theater counter from capsule metadata; anything but a positive int is 0.

    Shared with the memory server's prompt rendering so the stored and rendered
    run_index / story_run_count can never disagree.
    """
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


def is_retracted_theater_episode(
    message, story_id: str, session_id: str, archive_through_revision: int,
) -> bool:
    """Match the capsule written by one theater archive range (story, session, through revision)."""

    if not is_theater_memory_message(message):
        return False
    metadata = message_metadata(message)
    through = metadata.get("archive_through_revision")
    return (
        str(metadata.get("story_id") or "") == story_id
        and str(metadata.get("session_id") or "") == session_id
        and isinstance(through, int)
        and not isinstance(through, bool)
        and through == archive_through_revision
    )


# A declined (retracted) theater archive leaves a tombstone next to recent.json so
# a late /cache write of that same archive attempt cannot resurrect the capsule.
# Late writes arrive within seconds to minutes; a week of history is ample.
THEATER_RETRACTIONS_FILENAME = "theater_retractions.json"
THEATER_RETRACTION_TTL_SECONDS = 7 * 24 * 3600
THEATER_RETRACTIONS_MAX = 128
THEATER_RUNS_FILENAME = "theater_runs.json"
THEATER_PREVIOUS_EPISODE = "_theater_previous_episode"


def restored_theater_history(history, story_id, session_id, through):
    """Replace a declined capsule with its previous version, without nesting backups."""
    restored = []
    for message in history:
        if not is_retracted_theater_episode(message, story_id, session_id, through):
            restored.append(message)
            continue
        backup = message_metadata(message).get(THEATER_PREVIOUS_EPISODE)
        if not isinstance(backup, dict):
            continue
        previous = messages_from_dict([backup])[0]
        metadata = message_metadata(previous)
        if (
            theater_memory_episode_key(previous) == (story_id, session_id)
            and _positive_metadata_int(metadata.get("archive_through_revision")) < through
        ):
            restored.append(previous)
    return restored


def _load_theater_runs_unlocked(recent_path):
    """Read durable numbers, quarantining malformed data but propagating I/O errors."""
    path = recent_file.recent_sidecar_path(recent_path, THEATER_RUNS_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = None
    if not isinstance(payload, dict) or any(
        not isinstance(story, dict)
        or not isinstance(story.get("sessions"), dict)
        or not isinstance(story.get("total"), int)
        or not _positive_metadata_int(story.get("total"))
        or any(not isinstance(number, int) or not _positive_metadata_int(number)
               for number in story["sessions"].values())
        or story["total"] < max(story["sessions"].values(), default=0)
        for story in payload.values()
    ):
        # Preserve the damaged file, then let the caller seed only verifiable
        # numbers from recent. I/O errors still propagate without resetting it.
        os.replace(path, f"{path}.{secrets.token_hex(8)}.corrupt")
        logger.warning("[RecentHistory] quarantined invalid theater run numbers: %s", path)
        return {}
    return payload


class RecentHistoryWriteFencedError(MaintenanceModeError):
    """The cloud-save fence rejected this batch before recent history accepted it."""


class RecentHistoryContextUnavailableError(OSError):
    """The persona cutoff could not be checked before accepting this batch."""


class RecentHistoryPendingError(OSError):
    """The batch passed admission and is queued for the next recent-file write."""


class RecentHistoryCorruptError(OSError):
    """A strict reader obtained the complete file but could not decode its history."""


class RecentSummaryBoundaryLostError(OSError):
    """A readable, persisted history no longer identifies the accepted prefix."""


def summary_boundary_index(history, boundary_id: str) -> int:
    """Resolve the unique dialogue marker in the snapshot being summarized or rendered."""
    matches = [
        i for i, message in enumerate(history)
        if message_metadata(message).get(recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY) == boundary_id
        and is_summary_boundary_dialogue(message)
    ]
    if len(matches) != 1:
        raise RecentSummaryBoundaryLostError("Cannot identify the accepted summary prefix")
    return matches[0]


class RecentSummaryPendingError(OSError):
    """The append is durable but its deferred summary could not be registered."""

    def __init__(self, retry: SummaryRetry):
        super().__init__("Deferred summary registration failed")
        self.retry = retry


class RecentHistoryCapacityError(OSError):
    """The pending ledger could not accept this batch. The caller still owns it."""


class TheaterEpisodeRetracted(RuntimeError):
    """A theater archive write matched a tombstone left by the player's decline."""


def _load_theater_retraction_state_unlocked(recent_path) -> tuple[list[dict], list[dict]]:
    """Read (attempt tombstones, story forget tombstones); the caller holds the file lock.

    A missing or structurally invalid file reads as empty (writes are atomic, so
    invalid content only comes from outside tampering); an I/O failure raises so
    a pending tombstone is never silently ignored.
    """

    path = recent_file.recent_sidecar_path(recent_path, THEATER_RETRACTIONS_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return [], []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning(f"[RecentHistory] ignoring invalid theater retraction file: {path}")
        return [], []
    if not isinstance(payload, dict):
        return [], []
    lists = []
    for key in ("entries", "forgotten_stories"):
        values = payload.get(key)
        lists.append(
            [entry for entry in values if isinstance(entry, dict)]
            if isinstance(values, list)
            else []
        )
    return lists[0], lists[1]


def _write_theater_retraction_state_unlocked(
    recent_path, entries: list[dict], forgotten: list[dict],
) -> None:
    """Atomically persist both tombstone lists; the caller holds the file lock."""

    recent_file.write_recent_sidecar_unlocked(
        recent_path,
        THEATER_RETRACTIONS_FILENAME,
        {
            "schema": "neko.theater.retractions.v1",
            "entries": entries[-THEATER_RETRACTIONS_MAX:],
            "forgotten_stories": forgotten[-THEATER_RETRACTIONS_MAX:],
        },
    )


def _is_fresh_tombstone(stamp, now: float) -> bool:
    return (
        isinstance(stamp, (int, float))
        and not isinstance(stamp, bool)
        and now - stamp < THEATER_RETRACTION_TTL_SECONDS
    )


def _theater_story_write_is_forgotten(
    forgotten: list[dict], story_id: str, forget_marker: str | None, now: float,
) -> bool:
    """True when a write for this story was issued before the story was forgotten.

    Every forget of a story stores a fresh random ``forget_marker`` and returns
    it to the theater, which persists it and attaches it to each archive request
    it issues afterwards (under the story's memory lock, which forget also
    holds). A write issued before the forget carries an older marker or none, so
    it cannot match and is dropped; an archive the player starts after the forget
    carries the current marker and lands. No clock is compared, so a system clock
    stepping backwards cannot reject a legitimate archive. A tombstone without a
    marker (written by an intermediate build) drops every write of its story.
    Tombstones stop applying after the retention window, which bounds the damage
    if the theater ever loses its marker.
    """

    if not story_id:
        return False
    for entry in forgotten:
        if str(entry.get("story_id") or "") != story_id:
            continue
        forgotten_at = entry.get("forgotten_at")
        if (
            isinstance(forgotten_at, (int, float))
            and not isinstance(forgotten_at, bool)
            and not _is_fresh_tombstone(forgotten_at, now)
        ):
            continue
        current_marker = entry.get("forget_marker")
        if not isinstance(current_marker, str) or not current_marker:
            return True
        if forget_marker != current_marker:
            return True
    return False


def _theater_attempt_is_retracted(
    entries: list[dict], archive_request_id: str, archive_attempt: int | None,
) -> bool:
    """True when this archive attempt was issued before a matching retraction.

    Attempts are numbered per archive request; a retraction covers every attempt
    up to the one the theater had issued when the player declined, while a later
    explicit archive of the same request (a new attempt) stays allowed.
    """

    if not archive_request_id:
        return False
    for entry in entries:
        if str(entry.get("archive_request_id") or "") != archive_request_id:
            continue
        through_attempt = entry.get("through_attempt")
        if not isinstance(through_attempt, int) or isinstance(through_attempt, bool):
            return True
        if archive_attempt is None or archive_attempt <= through_attempt:
            return True
    return False


def _theater_episode_capsule(messages: list):
    """Collapse legacy multiple narrative entries from one Session into a single episode-summary capsule."""  # noqa: DOCSTRING_CJK

    latest = messages[-1]
    metadata = dict(message_metadata(latest))
    summary = str(
        metadata.get("episode_summary")
        or metadata.get("ending_summary")
        or ""
    ).strip()
    if not summary:
        for message in reversed(messages):
            content = getattr(message, "content", "")
            if isinstance(content, list):
                content = "\n".join(
                    str(part.get("text") or "").strip()
                    for part in content
                    if isinstance(part, dict) and str(part.get("text") or "").strip()
                )
            summary = " ".join(str(content or "").split())
            if summary:
                break
    if len(summary) > 360:
        summary = summary[:360].rstrip() + "……"
    metadata.update({
        "memory_tier": "episode_summary",
        "message_kind": "episode_summary",
        "episode_summary": summary,
    })
    return SystemMessage(content=summary, metadata=metadata)


def _collapse_theater_episode_messages(history: list) -> list:
    """Merge legacy theater messages by story_id + session_id, retaining ordinary-dialogue order."""  # noqa: DOCSTRING_CJK

    collapsed: list = []
    groups: dict[tuple[str, str], list] = {}
    slots: dict[tuple[str, str], int] = {}
    for message in history:
        if not is_theater_memory_message(message):
            collapsed.append(message)
            continue
        key = theater_memory_episode_key(message)
        if not all(key):
            collapsed.append(message)
            continue
        groups.setdefault(key, []).append(message)
        if key not in slots:
            slots[key] = len(collapsed)
            collapsed.append(None)
    for key, slot in slots.items():
        group = groups[key]
        if len(group) == 1 and is_theater_episode_summary(group[0]):
            # An already-folded capsule stays byte-identical: rebuilding it would
            # turn list content into a string and truncate long ending summaries,
            # which resets the story's time-index timestamp and breaks in-flight
            # compression/review snapshots whenever another story is archived.
            collapsed[slot] = group[0]
        else:
            collapsed[slot] = _theater_episode_capsule(group)
    return [message for message in collapsed if message is not None]


def _merge_theater_episode_summary(history: list, incoming):
    """Idempotently update playthrough summary and bound recent memories for same script."""  # noqa: DOCSTRING_CJK

    merged = _collapse_theater_episode_messages(list(history))
    incoming_metadata = dict(message_metadata(incoming))
    incoming_key = theater_memory_episode_key(incoming)
    story_id = incoming_key[0]
    previous_index = next(
        (
            index
            for index, message in enumerate(merged)
            if is_theater_episode_summary(message)
            and theater_memory_episode_key(message) == incoming_key
        ),
        None,
    )
    previous = merged[previous_index] if previous_index is not None else None
    merged = [
        message
        for message in merged
        if not (
            is_theater_episode_summary(message)
            and theater_memory_episode_key(message) == incoming_key
        )
    ]

    story_episodes = [
        (position, message)
        for position, message in enumerate(merged)
        if is_theater_episode_summary(message)
        and message_metadata(message).get("story_id") == story_id
    ]
    known_total = 0
    ending_titles: list[str] = []
    for index, (position, message) in enumerate(story_episodes, start=1):
        metadata = dict(message_metadata(message))
        run_index = _positive_metadata_int(metadata.get("run_index"))
        if not run_index:
            run_index = index
            metadata["run_index"] = run_index
            replacement = _copy_message_metadata(message, metadata)
            merged[position] = replacement
        known_total = max(
            known_total,
            run_index,
            _positive_metadata_int(metadata.get("story_run_count")),
        )
        for title in metadata.get("ending_titles_seen") or []:
            normalized = str(title or "").strip()
            if normalized and normalized not in ending_titles:
                ending_titles.append(normalized)
        current_ending = str(metadata.get("ending_title") or "").strip()
        if current_ending and current_ending not in ending_titles:
            ending_titles.append(current_ending)

    previous_metadata = message_metadata(previous) if previous is not None else {}
    if previous is not None:
        if previous_metadata.get("archive_through_revision") == incoming_metadata.get("archive_through_revision"):
            backup = previous_metadata.get(THEATER_PREVIOUS_EPISODE)
        else:
            backup = messages_to_dict([previous])[0]
            backup["data"]["metadata"].pop(THEATER_PREVIOUS_EPISODE, None)
        if backup:
            incoming_metadata[THEATER_PREVIOUS_EPISODE] = backup
    previous_run_index = _positive_metadata_int(previous_metadata.get("run_index"))
    if previous_run_index:
        run_index = previous_run_index
        known_total = max(
            known_total,
            _positive_metadata_int(previous_metadata.get("story_run_count")),
        )
    else:
        run_index = _positive_metadata_int(incoming_metadata.get("run_index")) or known_total + 1
    known_total = max(known_total, _positive_metadata_int(incoming_metadata.get("story_run_count")))
    for title in previous_metadata.get("ending_titles_seen") or []:
        normalized = str(title or "").strip()
        if normalized and normalized not in ending_titles:
            ending_titles.append(normalized)
    previous_ending = str(previous_metadata.get("ending_title") or "").strip()
    if previous_ending and previous_ending not in ending_titles:
        ending_titles.append(previous_ending)
    current_ending = str(incoming_metadata.get("ending_title") or "").strip()
    if current_ending and current_ending not in ending_titles:
        ending_titles.append(current_ending)
    incoming_metadata.update({
        "run_index": run_index,
        "story_run_count": max(known_total, run_index),
        "ending_titles_seen": ending_titles,
    })
    stored_incoming = _copy_message_metadata(incoming, incoming_metadata)

    def retry_payload(message):
        metadata = dict(message_metadata(message))
        # These describe the whole story, not a change to this episode.
        metadata.pop("story_run_count", None)
        metadata.pop("ending_titles_seen", None)
        return messages_to_dict([_copy_message_metadata(message, metadata)])

    if (
        previous is not None
        and retry_payload(stored_incoming) == retry_payload(previous)
    ):
        # A retried archive that changes nothing keeps its slot, so the retry
        # cannot reorder history under an in-flight compression snapshot or
        # reset the story's time-index timestamp. A changed capsule (resumed,
        # paused again, or completed) is the newest event and moves to the end,
        # matching the fresh timestamp reconcile gives an updated story.
        merged.insert(previous_index, stored_incoming)
    else:
        merged.append(stored_incoming)

    story_indexes = [
        index
        for index, message in enumerate(merged)
        if is_theater_episode_summary(message)
        and message_metadata(message).get("story_id") == story_id
    ]
    # The durable run number determines the recent three episodes. An evicted
    # old Session arriving late must not displace a newer run just by arriving.
    ranked_story_indexes = sorted(story_indexes, key=lambda index: (
        _positive_metadata_int(message_metadata(merged[index]).get("run_index")), index,
    ))
    drop_indexes = set(ranked_story_indexes[:-THEATER_RECENT_EPISODES_PER_STORY])
    incoming_evicted_by_run_limit = any(merged[index] is stored_incoming for index in drop_indexes)
    if drop_indexes:
        merged = [
            message
            for index, message in enumerate(merged)
            if index not in drop_indexes
        ]
    theater_indexes = [
        index
        for index, message in enumerate(merged)
        if is_theater_episode_summary(message)
    ]
    global_drop_indexes = set(
        theater_indexes[:-THEATER_RECENT_EPISODES_TOTAL]
    )
    if global_drop_indexes:
        merged = [
            message
            for index, message in enumerate(merged)
            if index not in global_drop_indexes
        ]
    from memory.theater_budget import bound_theater_history
    bounded = bound_theater_history(merged)
    # A known older run intentionally outside the per-story window may be
    # acknowledged without re-entering hot memory; token-budget rejection is
    # still an error for an incoming run that should have been retained.
    if not incoming_evicted_by_run_limit and not any(message is stored_incoming for message in bounded):
        # Reject before persistence: the caller must retain its archive receipt
        # rather than acknowledge a capsule that never entered hot memory.
        raise ValueError("theater_episode_budget_exceeded")
    return bounded, stored_incoming


class CompressedRecentHistoryManager:
    def __init__(
        self,
        max_history_length: int = RECENT_HISTORY_MAX_ITEMS,
        compress_threshold: int = RECENT_COMPRESS_THRESHOLD_ITEMS,
    ):
        self._config_manager = get_config_manager()
        # Fetch relevant variables through get_character_data.
        _, _, _, _, name_mapping, _, _, _, recent_log = self._config_manager.get_character_data()
        self.max_history_length = max_history_length      # Entries retained after compression.
        self.compress_threshold = compress_threshold      # Compress only above this value.
        self.log_file_path = recent_log
        self.name_mapping = name_mapping
        # Do **not** preload here. Both construction sites (memory_server.runtime startup + reload) are
        # async functions on event-loop thread, unsuitable for waiting on other writers' file critical sections
        # or doing multi-MB blocking reads for N characters.
        # This also distinguishes unknown views (name absent from dict) from known-empty views ([]),
        # required by persistence-failure merging.
        self.user_histories = {}
        # user_histories is caller-visible view, potentially already including process-wide pending.
        # Track pending-tail length separately for precise replacement on read failure rather than content deduplication,
        # since consecutive identical user messages are valid.
        self._cached_pending_counts = {}
        # A successful write from another producer invalidates the cached disk
        # baseline even when the next physical read is transiently unavailable.
        self._cached_disk_versions = {}
        # memory.experiences.ExperienceStore, set by whoever builds the memory
        # components. None: summaries are not asked for shared experiences and
        # none are written.
        self.experience_store = None

    # ── Unpersisted-batch ledger ────────────────────────────────────────────────
    def _pending_batches(self, lanlan_name: str) -> list:
        """Return messages that could not be persisted to this character's file."""
        return recent_file.get_recent_pending(self._ensure_path_for_character(lanlan_name))

    def _set_pending_batches(self, lanlan_name: str, messages: list, file_path=None) -> None:
        """Record (or clear) unpersisted messages while the file lock is held."""
        cap = max(2 * self.compress_threshold, RECENT_PENDING_MAX_ITEMS)
        if len(messages) > cap:
            raise RecentHistoryCapacityError(f"Recent history pending limit exceeded ({cap})")
        recent_file.set_recent_pending_unlocked(
            file_path or self._ensure_path_for_character(lanlan_name), messages,
        )

    def _get_default_path(self, lanlan_name: str) -> str:
        """Single place for the default path, avoiding duplicated code."""
        from memory import ensure_character_dir
        return os.path.join(ensure_character_dir(self._config_manager.memory_dir, lanlan_name), 'recent.json')

    def _ensure_path_for_character(self, lanlan_name: str) -> str:
        """Ensure the character has a valid file path; returns the path."""
        if lanlan_name not in self.log_file_path:
            self.log_file_path[lanlan_name] = self._get_default_path(lanlan_name)
            logger.info(f"[RecentHistory] 角色 '{lanlan_name}' 不在配置中，使用默认路径")
        return self.log_file_path[lanlan_name]

    def _capture_recent_operation_admission(self, lanlan_name: str):
        """Freeze the path identity before an operation reaches its first await."""
        file_path = (self.log_file_path or {}).get(lanlan_name)
        if not file_path:
            file_path = os.path.join(
                self._config_manager.memory_dir, lanlan_name, "recent.json",
            )
        return file_path, recent_file.capture_recent_generation(file_path)

    def _reset_history_file_unlocked(self, file_path, lanlan_name, reason):
        """Reset a corrupt/empty recent file to ``[]``.

        The caller MUST already hold ``recent_file.recent_file_lock(file_path)``:
        this is reached from inside the locked read path and ``threading.Lock``
        is not reentrant. Naming follows ``event_log._write_line_unlocked``.
        """
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="reset",
                target=f"memory/{lanlan_name}/recent.json",
            )
            recent_file.write_recent_payload_unlocked(file_path, [])
            logger.warning(f"[RecentHistory] {lanlan_name} 的历史记录文件无效（{reason}），已重置为空列表: {file_path}")
        except MaintenanceModeError:
            raise
        except Exception as reset_error:
            logger.error(f"[RecentHistory] 重置 {lanlan_name} 的历史记录文件失败: {reset_error}", exc_info=True)

    def _backup_corrupt_append_unlocked(self, file_path, lanlan_name, pending, invalid_bytes) -> bool:
        """Allow a stalled boundary to flush only after preserving this exact revision."""
        from utils.character_memory import is_character_write_fenced

        revision = _disk_revision(file_path)
        if not revision:
            pending.corrupt_appends = 0
            return False
        identity = revision, hashlib.sha256(invalid_bytes).hexdigest()
        if identity != pending.corrupt_revision:
            pending.corrupt_revision = identity
            pending.corrupt_appends = 0
        pending.corrupt_appends += 1
        if pending.corrupt_appends < _CORRUPT_APPEND_LIMIT or is_character_write_fenced(lanlan_name):
            return False
        target = f"memory/{lanlan_name}/recent.json"
        try:
            assert_cloudsave_writable(self._config_manager, operation="save", target=target)
            if not recent_file.backup_corrupt_recent_unlocked(file_path, invalid_bytes):
                return False
            assert_cloudsave_writable(self._config_manager, operation="save", target=target)
            return _disk_revision(file_path) == revision and not is_character_write_fenced(lanlan_name)
        except (OSError, UnicodeError, MaintenanceModeError) as exc:
            logger.warning("[RecentHistory] %s 历史备份未完成，保留待写消息: %s", lanlan_name, type(exc).__name__)
            return False

    def _load_history_unlocked(
        self, file_path, lanlan_name, *, require_readable=False, preserve_invalid=False, pending_append=None,
    ) -> tuple[str, list]:
        """Read and parse the recent file. The caller MUST already hold the file lock.

        Strict readers raise RecentHistoryCorruptError on malformed content.
        Writers preserving a boundary receive the usual unreadable status.
        Returns ``(status, history)``:
          ``(RECENT_READ_OK, [...])``       parsed successfully;
          ``(RECENT_READ_MISSING, [])``     the file is absent, or an ordinary
              read attempted recovery of empty / corrupt content;
          ``(RECENT_READ_UNREADABLE, [])``  the bytes could not be read or
              decoded. This is NOT an empty history; callers must not persist
              anything on top of it.
          ``(_RECENT_READ_BACKED_UP, [])``  an ordinary append may now flush its
              pending batch in one atomic write, without an intermediate reset.
        """
        def invalid(reason, *, reset=True):
            if require_readable:
                raise RecentHistoryCorruptError("Cannot verify recent history on disk") from None
            if preserve_invalid:
                return (RECENT_READ_UNREADABLE, [])
            pending = pending_append if pending_append is not None else recent_file.get_recent_pending_unlocked(file_path)
            if pending.replaces_boundary:
                if pending_append is not None and self._backup_corrupt_append_unlocked(
                    file_path, lanlan_name, pending, raw_bytes,
                ):
                    return (_RECENT_READ_BACKED_UP, [])
                return (RECENT_READ_UNREADABLE, [])
            if not reset:
                # Preserve the ordinary read policy for previously unreadable formats.
                return (RECENT_READ_UNREADABLE, [])
            self._reset_history_file_unlocked(file_path, lanlan_name, reason)
            return (RECENT_READ_MISSING, [])

        try:
            try:
                raw_bytes = recent_file.read_recent_text_unlocked(file_path, encoding=None)
            except FileNotFoundError:
                return (RECENT_READ_MISSING, [])

            try:
                raw_content = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return invalid("UTF-8 解码失败", reset=False)
            if not raw_content.strip():
                return invalid("文件为空")

            try:
                file_content = json.loads(raw_content)
            except json.JSONDecodeError:
                raise  # Syntax errors retain the reset fence handling below.
            except (ValueError, RecursionError):
                # Excessive integer digits or nesting can reject otherwise
                # valid JSON. Never reset those bytes on an ordinary read.
                return invalid("JSON 超出解码限制", reset=False)
            if not isinstance(file_content, list):
                return invalid("JSON 根节点不是列表")

            try:
                return (RECENT_READ_OK, messages_from_dict(file_content))
            except (TypeError, ValueError, KeyError):
                return invalid("消息格式无效", reset=False)
        except json.JSONDecodeError as exc:
            # Keep the existing reset fence contract. Syntax errors propagate
            # a blocked reset; empty and non-list reads retain the pending tail.
            logger.debug("[RecentHistory] JSONDecodeError line=%d column=%d", exc.lineno, exc.colno)
            return invalid("JSON 解析失败")
        except RecentHistoryCorruptError:
            raise
        except Exception as e:
            if pending_append is not None:
                pending_append.corrupt_appends = 0
            # Exception text and tracebacks may expose dialogue or private paths.
            detail = type(e).__name__
            if isinstance(e, OSError) and isinstance(e.errno, int):
                detail += f" errno={e.errno}"
            logger.warning(f"读取 {lanlan_name} 的历史记录文件失败: {detail}，本轮视为读不到（不覆盖）")
            return (RECENT_READ_UNREADABLE, [])

    def _cache_history_view(
        self, file_path, lanlan_name, disk_history, pending=(), *, from_cache=False,
    ) -> list:
        """Cache and return a visible disk-plus-pending history view."""
        visible = _history_with_pending(disk_history, pending, None if from_cache else file_path)
        self.user_histories[lanlan_name] = visible
        pending_counts = getattr(self, "_cached_pending_counts", None)
        if pending_counts is None:
            pending_counts = self._cached_pending_counts = {}
        pending_counts[lanlan_name] = len(pending)
        disk_versions = getattr(self, "_cached_disk_versions", None)
        if disk_versions is None:
            disk_versions = self._cached_disk_versions = {}
        disk_versions[lanlan_name] = (
            recent_file.get_recent_content_version_unlocked(file_path)
        )
        return visible

    def _cached_disk_history(self, lanlan_name) -> list:
        """Return the cached disk base without any pending tail already shown."""
        cached = list(self.user_histories.get(lanlan_name, ()))
        pending_count = getattr(self, "_cached_pending_counts", {}).get(lanlan_name, 0)
        if pending_count:
            return cached[:-pending_count]
        return cached

    def _current_cached_disk_history(self, file_path, lanlan_name) -> list:
        """Return the cached disk base only when no successful write superseded it."""
        current_version = recent_file.get_recent_content_version_unlocked(file_path)
        cached_version = getattr(
            self, "_cached_disk_versions", {},
        ).get(lanlan_name)
        if cached_version != current_version:
            return []
        return self._cached_disk_history(lanlan_name)

    def _read_history_locked(
        self, file_path, lanlan_name, expected_generation=None, lock_timeout=None, *, require_readable=False,
    ) -> list:
        """Read one character's history under the file lock. Run me in a worker thread.

        ``lock_timeout`` raises ``recent_file.RecentFileLockTimeout`` instead of
        waiting longer for the lock.
        """
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation, timeout=lock_timeout,
        ) as file_path:
            status, history = self._load_history_unlocked(
                file_path, lanlan_name, require_readable=require_readable,
            )
            pending = recent_file.get_recent_pending_unlocked(file_path)
            if status == RECENT_READ_UNREADABLE:
                if require_readable:
                    # A cached view cannot prove the presence or loss of a settlement marker.
                    raise OSError("Cannot verify recent history on disk")
                # Read failure must never mean empty history; once stored in user_histories, next
                # persistence overwrites all unreadable history with new messages. Retain cached disk baseline,
                # while process-wide pending still represents accepted messages prompts must see.
                return self._cache_history_view(
                    file_path,
                    lanlan_name,
                    self._current_cached_disk_history(file_path, lanlan_name),
                    pending,
                    from_cache=True,
                )
            # Process-wide pending from failed writes is also part of current visible history. Ordinary reads
            # must not erase it from memory whether recent.json is absent or still an old version.
            return self._cache_history_view(
                file_path, lanlan_name, history, pending,
            )

    def _commit_hard_cap_locked(
        self, file_path, lanlan_name, expected_history, new_history,
        expected_generation=None, trim_gate: Future | None = None,
    ) -> str:
        """Persist a precomputed trim only if the locked disk snapshot is unchanged."""
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            status, current = self._load_history_unlocked(file_path, lanlan_name, preserve_invalid=True)
            if status == RECENT_READ_UNREADABLE:
                return 'failed'
            pending = recent_file.get_recent_pending_unlocked(file_path)
            current_visible = _history_with_pending(current, pending, file_path)
            if messages_to_dict(current_visible) != messages_to_dict(expected_history):
                return 'stale'
            # A queued settlement can need this prefix even if the disk
            # snapshot is unchanged. Claim only after CAS so a stale attempt
            # leaves the retry open to cancellation by a newer settlement.
            if trim_gate is not None and not trim_gate.set_running_or_notify_cancel():
                return 'superseded'
            try:
                recent_file.write_recent_payload_unlocked(
                    file_path, messages_to_dict(new_history),
                )
            except Exception as e:
                logger.error(
                    f"[RecentHistory] {lanlan_name} 硬上限裁剪落盘失败: {e}",
                    exc_info=True,
                )
                return 'failed'
            recent_file.set_recent_pending_unlocked(file_path, pending.after_flush(new_history))
            self._cache_history_view(file_path, lanlan_name, new_history)
            return 'committed'

    def _merge_backup_memo_locked(
        self, file_path, lanlan_name, snapshot, memo, expected_generation=None,
        preserved_messages=(),
    ) -> tuple[str, int, int]:
        """Re-read, locate, merge and persist a backup memo in one critical section."""
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            read_status, current = self._load_history_unlocked(file_path, lanlan_name)
            if read_status == RECENT_READ_UNREADABLE:
                return ('failed', 0, 0)
            if not current or not snapshot:
                return ('moot', len(current), len(current))
            capacity, cutoff_idx = _compute_review_capacity(snapshot, current)
            if (
                cutoff_idx is None
                or capacity != len(snapshot)
                or (cutoff_idx - capacity + 1) != 0
            ):
                return ('moot', len(current), len(current))
            try:
                new_history, pending = _write_compressed_prefix_unlocked(
                    file_path, current, cutoff_idx, memo, preserved_messages,
                )
            except Exception as e:
                logger.error(
                    f"[RecentHistory] {lanlan_name} 后台压缩合并落盘失败: {e}",
                    exc_info=True,
                )
                return ('failed', len(current), len(current))
            self._cache_history_view(
                file_path, lanlan_name, new_history, pending,
            )
            return ('merged', len(current), len(new_history))


    def _get_llm(self):
        """Fetch the LLM instance dynamically to support config hot-reload.

        timeout=30 pairs with business-level max_retries=3 + exponential backoff
        (worst case ~127s), covering the "give up" ceiling after the /process
        upstream's 30s timeout.
        max_retries=0 disables the OpenAI SDK's default 2 automatic retries,
        avoiding a 3× blow-up stacked on the business-level retry.
        """
        api_config = self._config_manager.get_model_api_config('memory')
        record_captured_summary_config_signature(
            compute_memory_config_signature_for_manager(api_config, self._config_manager)
        )
        config_error = classify_summary_config_error(api_config)
        if config_error is not None:
            raise SummaryConfigError(config_error)
        from config import LLM_OUTPUT_GUARD_MAX_TOKENS
        return create_chat_llm(
            api_config['model'], api_config['base_url'],
            api_config['api_key'] or None,
            timeout=30, max_retries=0,
            max_completion_tokens=LLM_OUTPUT_GUARD_MAX_TOKENS,  # runaway guard; generous so variable-length summary/JSON isn't truncated
            provider_type=api_config.get('provider_type'),
            api_protocol=api_config.get('api_protocol'),
        )

    async def _aget_llm(self):
        """Build the summary LLM without blocking the event loop on config/OAuth file I/O."""
        if (
            "_get_llm" in self.__dict__
            or type(self)._get_llm is not CompressedRecentHistoryManager._get_llm
        ):
            return self._get_llm()
        return await asyncio.to_thread(self._get_llm)

    def _get_review_llm(self, max_completion_tokens: int = MEMORY_THINKING_OUTPUT_MAX_TOKENS):
        """Fetch the review LLM instance dynamically to support config hot-reload.

        timeout uses MEMORY_LLM_HARD_TIMEOUT_SECONDS (the upstream forwards with
        a 120s hard cap; must be ≤110). Review is a pure background task (after
        the Phase C redesign it holds no locks, never blocks the user path, and
        concurrent runs are harmless), so thinking can remain enabled for the
        judgment-dense work of rewriting history.

        ``extra_body`` overrides the provider-aware factory default (which
        would disable thinking): ``None`` leaves thinking models on their
        native behavior, and endpoints whose native thinking is unbounded get
        the lower-effort form from ``memory_thinking_extra_body``.
        max_retries=0 as above: SDK auto-retry off; the business-layer retry is
        the safety net.
        """
        from config.providers import memory_thinking_extra_body
        api_config = self._config_manager.get_model_api_config('memory')
        return create_chat_llm(
            api_config['model'], api_config['base_url'],
            api_config['api_key'] or None,
            timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS, max_retries=0,
            max_completion_tokens=max_completion_tokens,  # thinking shares this budget with the corrected-dialogue JSON
            extra_body=memory_thinking_extra_body(api_config.get('api_protocol'), max_completion_tokens),
            provider_type=api_config.get('provider_type'),
            api_protocol=api_config.get('api_protocol'),
            # Review thinks on purpose: a chat_template slot must send
            # enable_thinking=true, not the normal-turn false.
            thinking_on=True,
        )

    async def flush_pending_for_rename(self, lanlan_name: str, *, deadline: float) -> None:
        """Make this process's accepted batch visible to the process moving the directory."""
        path, generation = self._capture_recent_operation_admission(lanlan_name)
        # Translate the remaining budget before submission. The loop and worker clocks
        # need not share an epoch, and time queued for a worker counts against both.
        worker_deadline = time.monotonic() + (deadline - asyncio.get_running_loop().time())
        start_gate = Future()

        def _flush():
            if not start_gate.set_running_or_notify_cancel():
                return
            remaining = worker_deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            with recent_file.recent_file_access(
                path, expected_generation=generation, timeout=remaining,
            ) as file_path:
                pending = recent_file.get_recent_pending_unlocked(file_path)
                if not pending and not pending.disk_boundary_id:
                    return
                assert_cloudsave_writable(
                    self._config_manager, operation="save", target=f"memory/{lanlan_name}/recent.json",
                )
                # A release must not reset corrupt history or clear the batch on a failed read.
                try:
                    rows = json.loads(recent_file.read_recent_text_unlocked(file_path))
                except FileNotFoundError:
                    if pending.disk_boundary_id:
                        # A missing file cannot confirm that there was no dialogue.
                        raise RecentHistoryPendingError("Missing history for pending settlement") from None
                    rows = []
                if not isinstance(rows, list):
                    raise RecentHistoryPendingError("Invalid recent history during rename")
                disk_history = messages_from_dict(rows)
                history = _history_with_pending(disk_history, pending, file_path)
                if pending.after_flush(history).disk_boundary_id:
                    # Sync or trimming may have removed the only matching turn.
                    # Rename ends this session. Retire the unverified marker on
                    # this copy and clear the ledger only after persisting any text.
                    pending.clear_disk_boundary()
                payload = messages_to_dict(history)
                if time.monotonic() >= worker_deadline:
                    raise TimeoutError
                if pending or pending.disk_boundary_id:
                    recent_file.write_recent_payload_unlocked(file_path, payload)
                self._set_pending_batches(lanlan_name, [], file_path)
                self._cache_history_view(file_path, lanlan_name, history)

        async with asyncio.timeout_at(deadline):
            await _await_recent_mutation_to_completion(_flush, start_gate=start_gate)

    def _append_and_persist_locked(
        self, file_path, lanlan_name, new_messages, expected_generation=None, boundary_id=None, resume_boundary_id=None,
        recent_context=None,
    ) -> tuple[list, bool]:
        """Read → merge unpersisted batches → append → persist, as one critical section.

        Returns ``(history, persisted)``. ``persisted`` is False when the batch
        only made it into memory; those messages are recorded in ``_pending`` so
        that the next call re-attaches them instead of letting the on-disk copy
        silently win.
        """
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            try:
                if recent_file.is_retired_recent_context_unlocked(file_path, recent_context):
                    # No append, summary or boundary stamp on the new persona's
                    # history. The caller can still finish indexing the old turn.
                    return [], True
                # Split-server pending rows may also require the cutoff. Both
                # reads precede admission, so the connector still owns this batch.
                pending = recent_file.get_recent_pending_unlocked(file_path)
            except (OSError, ValueError) as exc:
                # Malformed JSON, text or cutoff values cannot establish
                # persona ownership either. Retry only before admission.
                raise RecentHistoryContextUnavailableError(
                    exc.errno if isinstance(exc, OSError) else None, "Recent history context unavailable",
                ) from exc
            if recent_context:
                for message in new_messages:
                    # Transient provenance for a refused disk write. Neither
                    # metadata nor messages_to_dict exposes this on disk.
                    message._recent_context = recent_context
            previous_recovery = pending.corrupt_revision, pending.corrupt_appends
            status, history = self._load_history_unlocked(
                file_path, lanlan_name, preserve_invalid=bool(boundary_id or resume_boundary_id),
                pending_append=pending if new_messages else None,
            )
            if (pending.corrupt_revision, pending.corrupt_appends) != previous_recovery:
                # Save progress (including an I/O reset) on the accepted batch
                # before a capacity refusal can discard the new messages.
                recent_file.set_recent_pending_unlocked(file_path, pending)
            pending.extend(new_messages)
            if boundary_id and boundary_id != pending.disk_boundary_id:
                target = _last_dialogue_index(pending)
                _stamp_summary_boundary(pending, boundary_id, target)
                pending.clear_disk_boundary()
                if target is None:
                    disk_target = _last_dialogue_index(history)
                    if status == RECENT_READ_UNREADABLE or disk_target is not None:
                        pending.disk_boundary_id = boundary_id
                        pending.disk_boundary_context = recent_context
                        pending.disk_boundary_anchor = (
                            _disk_revision(file_path) if status == RECENT_READ_UNREADABLE
                            else _dialogue_anchor(history[disk_target], disk_target)
                        )
            if not pending and not pending.disk_boundary_id:
                # An empty settlement can summarize already cached turns. No
                # rewrite is needed and there is no batch to promise to retry.
                if status == RECENT_READ_UNREADABLE:
                    raise OSError("Recent history could not be read for settlement")
                return self._cache_history_view(file_path, lanlan_name, history), True
            if status == RECENT_READ_UNREADABLE:
                # Unreadable disk content is not empty. Writing here would replace
                # all unreadable history with this new batch (exactly how pre-refactor `except Exception: return []`
                # lost it), so skip disk writing entirely this pass.
                self._set_pending_batches(lanlan_name, pending, file_path)
                logger.warning(
                    f"[RecentHistory] {lanlan_name} 历史文件读取失败，本轮不落盘，"
                    f"{len(new_messages)} 条新消息暂存内存等下次补写"
                )
                return (
                    self._cache_history_view(
                        file_path,
                        lanlan_name,
                        self._current_cached_disk_history(file_path, lanlan_name),
                        pending,
                        from_cache=True,
                    ),
                    False,
                )

            recovered = status == _RECENT_READ_BACKED_UP
            # Never transfer an unverified disk marker to a later message.
            # Keep its intent on write failure, retire it only after replacement.
            merged = list(pending) if recovered else _history_with_pending(history, pending, file_path)
            try:
                recent_file.write_recent_payload_unlocked(
                    file_path, messages_to_dict(merged),
                )
            except Exception as e:
                # Persistence failure means target not replaced (_replace_with_busy_retry is atomic_write_text's
                # final statement), so reattaching the full batch to
                # pending cannot duplicate persistence and needs no deduplication heuristics.
                self._set_pending_batches(lanlan_name, pending, file_path)
                self._cache_history_view(file_path, lanlan_name, history, pending)
                logger.error(f"[RecentHistory] 保存历史记录失败: {e}", exc_info=True)
                return (merged, False)

            remaining = recent_file.RecentPending() if recovered else pending.after_flush(merged)
            if resume_boundary_id and remaining.disk_boundary_id == resume_boundary_id:
                # The original row is gone. Retire its intent under the same
                # lock so a later identical turn cannot inherit the lost ID.
                remaining.clear_disk_boundary()
            self._set_pending_batches(lanlan_name, remaining, file_path)
            self._cache_history_view(file_path, lanlan_name, merged)
            return (merged, not (boundary_id and remaining.disk_boundary_id))

    def _upsert_theater_episode_locked(
        self, file_path, lanlan_name, incoming, expected_generation=None,
        archive_request_id="", archive_attempt=None, forget_marker=None,
    ):
        """Replace same-Session capsule and persist within one file critical section."""  # noqa: DOCSTRING_CJK

        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            retracted_attempts, forgotten_stories = (
                _load_theater_retraction_state_unlocked(file_path)
            )
            if archive_request_id and _theater_attempt_is_retracted(
                retracted_attempts,
                archive_request_id,
                archive_attempt,
            ):
                raise TheaterEpisodeRetracted(archive_request_id)
            if _theater_story_write_is_forgotten(
                forgotten_stories,
                str(message_metadata(incoming).get("story_id") or ""),
                forget_marker,
                time.time(),
            ):
                raise TheaterEpisodeRetracted(archive_request_id)
            status, history = self._load_history_unlocked(file_path, lanlan_name)
            pending = recent_file.get_recent_pending_unlocked(file_path)
            if status == RECENT_READ_UNREADABLE:
                logger.warning(
                    f"[RecentHistory] {lanlan_name} 历史文件读取失败，"
                    "剧场单集摘要由归档回执重试"
                )
                # Ordinary pending is flushed without theater merge/tombstone
                # checks or index reconciliation. Never enqueue an archive here;
                # its durable receipt retries through the complete /cache path.
                raise RuntimeError("theater_episode_persist_failed")

            runs = _load_theater_runs_unlocked(file_path)
            current = _history_with_pending(history, pending, file_path)
            for message in current:
                metadata = message_metadata(message)
                story, session = theater_memory_episode_key(message)
                if story and session and _positive_metadata_int(metadata.get("run_index")):
                    record = runs.setdefault(story, {"sessions": {}, "total": 0})
                    record["sessions"].setdefault(session, int(metadata["run_index"]))
                    record["total"] = max(record["total"], int(metadata["run_index"]),
                                          _positive_metadata_int(metadata.get("story_run_count")))
            # Allocate old unnumbered capsules from the same durable registry
            # before allocating incoming, rather than giving both position 1.
            for position, message in enumerate(current):
                if not is_theater_episode_summary(message):
                    continue
                metadata = dict(message_metadata(message))
                if _positive_metadata_int(metadata.get("run_index")):
                    continue
                story, session = theater_memory_episode_key(message)
                record = runs.setdefault(story, {"sessions": {}, "total": 0})
                number = record["sessions"].get(session) or record["total"] + 1
                record["sessions"][session] = number
                record["total"] = max(record["total"], number)
                metadata.update(run_index=number, story_run_count=record["total"])
                current[position] = _copy_message_metadata(message, metadata)
            metadata = dict(message_metadata(incoming))
            story, session = theater_memory_episode_key(incoming)
            record = runs.setdefault(story, {"sessions": {}, "total": 0})
            sessions = record["sessions"]
            number = sessions.get(session) or record["total"] + 1
            sessions[session] = number
            record["total"] = max(record["total"], number)
            metadata.update(run_index=number, story_run_count=record["total"])
            incoming = _copy_message_metadata(incoming, metadata)
            merged, stored_incoming = _merge_theater_episode_summary(
                current,
                incoming,
            )
            try:
                # Write ahead: retry reuses the same number even if recent fails.
                recent_file.write_recent_sidecar_unlocked(file_path, THEATER_RUNS_FILENAME, runs)
                recent_file.write_recent_payload_unlocked(
                    file_path, messages_to_dict(merged),
                )
            except Exception as exc:
                logger.error(
                    f"[RecentHistory] 保存 {lanlan_name} 剧场单集摘要失败: {exc}",
                    exc_info=True,
                )
                # Keep existing ordinary pending intact. Failed archive input
                # must remain solely in the theater's durable retry protocol.
                raise RuntimeError("theater_episode_persist_failed") from exc

            self._set_pending_batches(lanlan_name, pending.after_flush(merged), file_path)
            self._cache_history_view(file_path, lanlan_name, merged)
            return stored_incoming

    async def upsert_theater_episode(
        self, message, lanlan_name, *, archive_request_id="", archive_attempt=None,
        forget_marker=None,
    ):
        """Converge paused/completed states of one Session into one recent memory.

        If archive_request_id hits a retraction tombstone, or script has forgetting tombstone without write's
        current forget_marker (issued before forgetting), raise TheaterEpisodeRetracted without persistence.
        """  # noqa: DOCSTRING_CJK

        if not is_theater_episode_summary(message):
            raise ValueError("theater_episode_summary_required")
        recent_file.strip_summary_boundary_metadata((message,))
        story_id, session_id = theater_memory_episode_key(message)
        if not story_id or not session_id:
            raise ValueError("theater_episode_identity_required")
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        try:
            _, _, _, _, _, _, _, _, recent_log = await self._config_manager.aget_character_data()
            self.log_file_path = recent_log
        except Exception as exc:
            logger.error(f"获取角色配置失败: {exc}")
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="save",
            target=f"memory/{lanlan_name}/recent.json",
        )
        return await _await_recent_mutation_to_completion(
            self._upsert_theater_episode_locked,
            file_path,
            lanlan_name,
            message,
            admission_generation,
            str(archive_request_id or ""),
            archive_attempt,
            str(forget_marker or "") or None,
        )

    def _restore_theater_cache_snapshot_locked(
        self, file_path, lanlan_name, previous, expected, expected_generation=None,
    ):
        """Restore a failed theater cache write only if no later write replaced it."""

        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            status, history = self._load_history_unlocked(file_path, lanlan_name)
            if status == RECENT_READ_UNREADABLE:
                raise RuntimeError("theater_recent_history_unreadable")
            pending = recent_file.get_recent_pending_unlocked(file_path)
            if messages_to_dict(_history_with_pending(history, pending, file_path)) != messages_to_dict(expected):
                raise RuntimeError("theater_recent_history_changed")
            recent_file.write_recent_payload_unlocked(file_path, messages_to_dict(previous))
            self._set_pending_batches(lanlan_name, pending.after_flush(previous), file_path)
            self._cache_history_view(file_path, lanlan_name, previous)

    async def restore_theater_cache_snapshot(self, lanlan_name, previous, expected):
        """Roll back an episode upsert when the time-index transaction fails."""

        file_path, admission_generation = self._capture_recent_operation_admission(lanlan_name)
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="save",
            target=f"memory/{lanlan_name}/recent.json",
        )
        await _await_recent_mutation_to_completion(
            self._restore_theater_cache_snapshot_locked,
            file_path,
            lanlan_name,
            previous,
            expected,
            admission_generation,
        )

    def _forget_theater_story_locked(
        self, file_path, lanlan_name, story_id, expected_generation=None,
    ):
        """Delete specified script capsules within recent.json critical section."""  # noqa: DOCSTRING_CJK

        return self._drop_theater_messages_locked(
            file_path,
            lanlan_name,
            lambda message: (
                is_theater_memory_message(message)
                and str(message_metadata(message).get("story_id") or "") == story_id
            ),
            expected_generation,
        )

    def _retract_theater_episode_locked(
        self, file_path, lanlan_name, story_id, session_id, archive_through_revision,
        expected_generation=None,
    ):
        """Drop only the episode capsule written for one archive range."""

        return self._drop_theater_messages_locked(
            file_path,
            lanlan_name,
            lambda message: is_retracted_theater_episode(
                message, story_id, session_id, archive_through_revision,
            ),
            expected_generation,
            restore_episode=(story_id, session_id, archive_through_revision),
        )

    def _drop_theater_messages_locked(
        self, file_path, lanlan_name, should_drop, expected_generation=None,
        restore_episode=None,
    ):
        """Remove matching messages from recent.json inside its file critical section."""

        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            status, history = self._load_history_unlocked(file_path, lanlan_name)
            if status == RECENT_READ_UNREADABLE:
                raise RuntimeError("theater_recent_history_unreadable")
            pending = recent_file.get_recent_pending_unlocked(file_path)
            current = _history_with_pending(history, pending, file_path)
            retained = (
                restored_theater_history(current, *restore_episode)
                if restore_episode else [message for message in current if not should_drop(message)]
            )
            removed = sum(bool(should_drop(message)) for message in current)
            if not removed:
                self._cache_history_view(file_path, lanlan_name, history, pending)
                return 0
            recent_file.write_recent_payload_unlocked(
                file_path, messages_to_dict(retained),
            )
            self._set_pending_batches(lanlan_name, pending.after_flush(retained), file_path)
            self._cache_history_view(file_path, lanlan_name, retained)
            return removed

    def _record_theater_retraction_locked(
        self, file_path, lanlan_name, entry, expected_generation=None,
    ):
        """Persist one retraction tombstone inside the recent.json critical section."""

        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            now = float(entry["retracted_at"])
            kept = []
            through_attempt = int(entry["through_attempt"])
            entries, forgotten = _load_theater_retraction_state_unlocked(file_path)
            for existing in entries:
                if existing.get("archive_request_id") == entry["archive_request_id"]:
                    previous = existing.get("through_attempt")
                    if isinstance(previous, int) and not isinstance(previous, bool):
                        through_attempt = max(through_attempt, previous)
                    continue
                if _is_fresh_tombstone(existing.get("retracted_at"), now):
                    kept.append(existing)
            kept.append({**entry, "through_attempt": through_attempt})
            _write_theater_retraction_state_unlocked(file_path, kept, forgotten)

    def _record_theater_story_forget_locked(
        self, file_path, lanlan_name, story_id, forgotten_at, forget_marker,
        expected_generation=None,
    ):
        """Persist a story-level forget tombstone inside the recent.json critical section.

        A repeated forget of the same story replaces its tombstone: the new
        marker supersedes the old one, and ``forgotten_at`` (only used for
        retention) restarts from this forget.
        """

        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            entries, forgotten = _load_theater_retraction_state_unlocked(file_path)
            kept = [
                existing for existing in forgotten
                if existing.get("story_id") != story_id
                and _is_fresh_tombstone(existing.get("forgotten_at"), forgotten_at)
            ]
            kept.append({
                "story_id": story_id,
                "forgotten_at": forgotten_at,
                "forget_marker": forget_marker,
            })
            runs = _load_theater_runs_unlocked(file_path)
            runs.pop(story_id, None)
            recent_file.write_recent_sidecar_unlocked(file_path, THEATER_RUNS_FILENAME, runs)
            _write_theater_retraction_state_unlocked(file_path, entries, kept)

    async def record_theater_story_forget(self, lanlan_name, story_id) -> str:
        """Durably drop every later-arriving write of this story issued before now.

        Story forget removes the story's capsules, but an archive request the
        theater timed out on may still be in flight and land afterwards. The
        tombstone is keyed by story rather than by archive attempt, so it also
        covers writes whose receipts the forget has already deleted. Returns the
        fresh forget marker: only writes that carry it are admitted for this
        story from now on, and the theater attaches it only to archive requests
        it issues after this forget completed.
        """

        normalized_story_id = str(story_id or "").strip()
        if not normalized_story_id:
            raise ValueError("theater_story_id_required")
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="save",
            target=f"memory/{lanlan_name}/{THEATER_RETRACTIONS_FILENAME}",
        )
        forget_marker = secrets.token_hex(16)
        await _await_recent_mutation_to_completion(
            self._record_theater_story_forget_locked,
            file_path,
            lanlan_name,
            normalized_story_id,
            time.time(),
            forget_marker,
            admission_generation,
        )
        return forget_marker

    async def record_theater_retraction(
        self,
        lanlan_name,
        *,
        story_id,
        session_id,
        archive_through_revision,
        archive_request_id,
        archive_attempt,
    ):
        """Durably block late writes of the archive attempts a declined archive issued."""

        normalized_request_id = str(archive_request_id or "").strip()
        if not normalized_request_id:
            raise ValueError("theater_archive_request_id_required")
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="save",
            target=f"memory/{lanlan_name}/{THEATER_RETRACTIONS_FILENAME}",
        )
        entry = {
            "archive_request_id": normalized_request_id,
            "through_attempt": max(0, int(archive_attempt or 0)),
            "story_id": str(story_id or ""),
            "session_id": str(session_id or ""),
            "archive_through_revision": int(archive_through_revision),
            "retracted_at": time.time(),
        }
        await _await_recent_mutation_to_completion(
            self._record_theater_retraction_locked,
            file_path,
            lanlan_name,
            entry,
            admission_generation,
        )

    async def retract_theater_episode(
        self, story_id, session_id, archive_through_revision, lanlan_name,
    ):
        """Idempotently drop the episode capsule a declined theater archive wrote."""

        normalized_story_id = str(story_id or "").strip()
        normalized_session_id = str(session_id or "").strip()
        if not normalized_story_id or not normalized_session_id:
            raise ValueError("theater_episode_identity_required")
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="delete",
            target=f"memory/{lanlan_name}/recent.json",
        )
        return await _await_recent_mutation_to_completion(
            self._retract_theater_episode_locked,
            file_path,
            lanlan_name,
            normalized_story_id,
            normalized_session_id,
            int(archive_through_revision),
            admission_generation,
        )

    async def forget_theater_story(self, story_id, lanlan_name):
        """Idempotently remove one script's recent theater memory."""  # noqa: DOCSTRING_CJK

        normalized_story_id = str(story_id or "").strip()
        if not normalized_story_id:
            raise ValueError("theater_story_id_required")
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="delete",
            target=f"memory/{lanlan_name}/recent.json",
        )
        return await _await_recent_mutation_to_completion(
            self._forget_theater_story_locked,
            file_path,
            lanlan_name,
            normalized_story_id,
            admission_generation,
        )

    def _splice_compressed_locked(
        self,
        file_path,
        lanlan_name,
        snapshot,
        memo,
        expected_generation=None,
        preserved_messages=(),
    ) -> str:
        """Replace the compressed head with ``memo`` and persist, as one critical section.

        Re-reads the file inside the lock. The compression LLM ran for seconds to
        minutes; before this refactor the splice was computed from the in-memory
        view taken *before* the LLM call, so every batch persisted during that
        window was overwritten wholesale.
        """
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            status, current = self._load_history_unlocked(file_path, lanlan_name)
            if status == RECENT_READ_UNREADABLE:
                logger.warning(f"[RecentHistory] {lanlan_name} 压缩结果合并时读盘失败，放弃本轮合并")
                return 'failed'
            if not current:
                # Cleared by /new_dialog / user UI: reinserting memo would resurrect
                # deleted content. Same moot criterion as merge_backup_memo.
                logger.info(f"[RecentHistory] {lanlan_name} 压缩期间历史已被清空，丢弃本轮摘要")
                return 'moot'
            capacity, cutoff_idx = _compute_review_capacity(snapshot, current)
            if cutoff_idx is None or capacity != len(snapshot) or cutoff_idx - capacity + 1 != 0:
                # Fail closed unless snapshot is provably current's complete prefix.
                # Count-based fallback with short-fingerprint collisions could cut off tail excluded from compression.
                logger.info(f"[RecentHistory] {lanlan_name} 压缩锚点失配，丢弃本轮摘要")
                return 'moot'
            try:
                # Keep theater capsules outside the memo along with their playthrough counts.
                new_history, pending = _write_compressed_prefix_unlocked(
                    file_path, current, cutoff_idx, memo, preserved_messages,
                )
            except Exception as e:
                logger.error(f"[RecentHistory] {lanlan_name} 压缩结果落盘失败: {e}", exc_info=True)
                return 'failed'
            self._cache_history_view(
                file_path, lanlan_name, new_history, pending,
            )
            return 'merged'

    def _append_keyed_locked(self, file_path, lanlan_name, new_messages, key, expected_generation=None) -> str:
        """Strict keyed append (one critical section). Returns ``'present'``, ``'retired'`` or ``'written'``.

        Unlike :meth:`_append_and_persist_locked` nothing is parked in the
        pending batches: an unreadable file or a failed write raises, so the
        keyed ``/cache`` caller leaves its key ``pending`` and answers 503
        instead of reporting a write that never reached the disk.
        """
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            presence, history, pending = self._keyed_presence_unlocked(file_path, lanlan_name, key)
            if presence != 'absent':
                return presence
            merged = _history_with_pending(history, pending, file_path) + list(new_messages)
            recent_file.write_recent_payload_unlocked(file_path, messages_to_dict(merged))
            # Previously pending batches persisted together with this write.
            self._set_pending_batches(lanlan_name, pending.after_flush(merged), file_path)
            self._cache_history_view(file_path, lanlan_name, merged)
            return 'written'

    def _keyed_presence_unlocked(self, file_path, lanlan_name, key) -> tuple[str, list, list]:
        """``('present'|'retired'|'absent', history, pending)`` of ``key``. The caller holds the file lock.

        The single place both :meth:`keyed_state` and :meth:`append_keyed`
        decide from, so the time-index step and the recent step never judge
        "already written" differently. Raises when the file or the retired-key
        sidecar cannot be read (never guessed as absent).
        """
        status, history = self._load_history_unlocked(file_path, lanlan_name)
        if status == RECENT_READ_UNREADABLE:
            raise RuntimeError(f"recent history of {lanlan_name!r} unreadable")
        pending = recent_file.get_recent_pending_unlocked(file_path)
        if key in recent_file.keyed_entry_keys(messages_to_dict(list(history) + list(pending))):
            return 'present', history, pending
        # Unreadable sidecar means no guessing: raise for keyed-write 503, retain pending for retry.
        if key in recent_file.read_retired_keys_unlocked(file_path):
            return 'retired', history, pending
        return 'absent', history, pending

    def _keyed_state_locked(self, file_path, lanlan_name, key, expected_generation=None) -> str:
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            return self._keyed_presence_unlocked(file_path, lanlan_name, key)[0]

    async def keyed_state(self, lanlan_name, key: str) -> str:
        """``'present'`` / ``'retired'`` / ``'absent'`` for ``key`` in this character's recent file; never writes.

        Raises when the file or its retired-key sidecar cannot be read.
        """
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        return await asyncio.to_thread(
            self._keyed_state_locked, file_path, lanlan_name, key, admission_generation,
        )

    async def append_keyed(self, new_messages, lanlan_name, key: str) -> str:
        """Append a keyed batch unless ``key`` already is (or was) in this character's recent file.

        Returns ``'present'`` (an entry carries ``key``), ``'retired'`` (an
        entry carrying it left the file, see
        :func:`utils.recent_file.retire_removed_keyed_entries`) or
        ``'written'``. Never compresses. Raises when the file cannot be read
        or written: the caller must not take that as written.
        """
        recent_file.strip_summary_boundary_metadata(new_messages)
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        await asyncio.to_thread(
            assert_cloudsave_writable,
            self._config_manager,
            operation="save",
            target=f"memory/{lanlan_name}/recent.json",
        )
        return await _await_recent_mutation_to_completion(
            self._append_keyed_locked,
            file_path,
            lanlan_name,
            list(new_messages),
            key,
            admission_generation,
        )

    async def update_history(
        self, new_messages, lanlan_name, detailed=False, compress=True, on_compress_done=None,
        preempted=None, *, defer_summary=False, boundary_id=None, resume_boundary_id=None,
        recent_context=None,
    ):
        """``preempted``: optional future; once it resolves, a summary in progress is abandoned
        like a failed one (the messages are already persisted and ``on_compress_done`` hands
        the snapshot to background compression). Callers holding the settle lock pass it so a
        cold-start /new_dialog does not wait for the summary LLM (#3601).
        ``defer_summary`` hands off a persisted snapshot before calling the model.
        ``boundary_id`` stamps the last dialogue in the same transaction as the append.
        ``resume_boundary_id`` limits a server-side retry to an already admitted prefix.
        """
        if resume_boundary_id and (boundary_id or new_messages or not defer_summary):
            raise ValueError("A summary retry cannot append or move a boundary")
        # Ordinary writes carry no visit-diary idempotency key (only append_keyed stamps it server-side); strip caller-supplied keys.
        recent_file.strip_idempotency_metadata(new_messages)
        recent_file.strip_summary_boundary_metadata(new_messages)
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        try:
            _, _, _, _, _, _, _, _, recent_log = await self._config_manager.aget_character_data()
            self.log_file_path = recent_log
        except Exception as e:
            logger.error(f"获取角色配置失败: {e}")

        try:
            await asyncio.to_thread(
                assert_cloudsave_writable,
                self._config_manager,
                operation="save",
                target=f"memory/{lanlan_name}/recent.json",
            )
        except MaintenanceModeError as exc:
            # Only this check proves the batch was never admitted. A later fence
            # (for example during compression) can follow a successful append.
            raise RecentHistoryWriteFencedError(exc.mode, operation=exc.operation, target=exc.target) from exc

        persisted = False
        retry_cutoff = None
        try:
            # CS-1: read disk + merge pending batches + append + persist in one critical section.
            # Persist uncompressed state before expensive compress_history: LLM takes seconds to
            # tens of seconds; process crash/task cancellation during it would lose new_messages.
            history, persisted = await _await_recent_mutation_to_completion(
                self._append_and_persist_locked,
                file_path,
                lanlan_name,
                list(new_messages),
                admission_generation,
                boundary_id,
                resume_boundary_id,
                recent_context,
            )
            logger.debug(
                f"[RecentHistory] {lanlan_name} 添加了 {len(new_messages)} 条新消息，"
                f"当前共 {len(history)} 条（已落盘={persisted}）"
            )
            if not persisted:
                if defer_summary:
                    raise RecentHistoryPendingError("Recent history could not be persisted")
                # Like pre-refactor, first persistence failure skips compression (previously exception skipped
                # the whole section). Batch is in _pending; next update_history writes it together
                # with disk contents.
                return

            if resume_boundary_id:
                # A later cache write may already have flushed the pending turn.
                # Never recapture the new tail as part of the old settlement.
                history = history[:summary_boundary_index(history, resume_boundary_id) + 1]

            # Preserve theater capsules unchanged through compression; exclude from trigger count and retained-tail count,
            # or many capsules keep compressed history above threshold, re-compressing and summarizing memo every settle.
            # Without theater messages, exactly equivalent to history[:-max_history_length+1].
            ordinary_indices = [
                index
                for index, message in enumerate(history)
                if not is_theater_memory_message(message)
            ]
            if compress and len(ordinary_indices) > self.compress_threshold:
                compressed_ordinary = len(
                    ordinary_indices[:-self.max_history_length+1]
                )
                cutoff = (
                    ordinary_indices[compressed_ordinary]
                    if compressed_ordinary < len(ordinary_indices)
                    else len(history)
                )
                snapshot = CompressionSnapshot(history[:cutoff])
                preserved_theater = [
                    message
                    for message in snapshot
                    if is_theater_memory_message(message)
                ]
                compression_input = [
                    message
                    for message in snapshot
                    if not is_theater_memory_message(message)
                ]
                if not compression_input or (
                    len(compression_input) == 1
                    and isinstance(compression_input[0], SystemMessage)
                ):
                    # Compressible prefix contains only theater capsules (or existing memo); another summary call only
                    # rewrites memo repeatedly. Use capsule-preserving hard-cap trimming instead.
                    # Unreachable with the shipped constants (threshold 20, keep 10:
                    # the head holds >= threshold - keep + 2 = 12 ordinary messages),
                    # but reachable whenever max_history_length > compress_threshold
                    # (the head shrinks to at most one message, e.g. the memo) or
                    # max_history_length == 1 (the
                    # [:-max_history_length+1] slice is [:0], so the head is empty).
                    trim_status = await self.enforce_hard_cap(lanlan_name, admission_generation)
                    if defer_summary and trim_status == 'failed':
                        raise OSError("Could not persist the recent history trim")
                    return
                if defer_summary:
                    retry_cutoff = cutoff
                    await self._notify_compress_done(
                        on_compress_done, lanlan_name, snapshot, False, detailed, admission_generation,
                        require_registration=True,
                    )
                    return
                # Compression LLM runs **outside lock**: seconds to tens of seconds inside critical section would
                # also block /cache.
                pre_call_config_sig = (
                    await aget_memory_config_signature(getattr(self, "_config_manager", None))
                    if has_summary_failure_state()
                    else ""
                )
                with capture_summary_config_signature() as sig_box:
                    compressed_result = await self._compress_unless_preempted(
                        compression_input,
                        lanlan_name,
                        detailed,
                        preempted,
                    )
                snapshot.config_signature = sig_box[0] or pre_call_config_sig
                if compressed_result is None:
                    logger.warning(
                        f"[RecentHistory] {lanlan_name} 摘要失败，跳过本轮压缩以保留原始历史"
                    )
                    # Best effort: notify upper layer to launch protected background compression after primary failure.
                    # Do **not** hard-trim here: otherwise any transient failure above cap
                    # immediately discards oldest original, while backup uses pre-trim snapshot → mismatched merge
                    # moot → dialogue permanently lost without summary. Trim only after background best effort fails too
                    # (memory_server._run_backup_compress / dead-letter branch),
                    # allowing temporary failures to recover into retained summaries.
                    #
                    # Warning: this callback **must** remain outside every critical section; dead-letter synchronously
                    # calls enforce_hard_cap, which needs same file lock, and threading.Lock
                    # is not reentrant. Moving inside either section deadlocks the worker indefinitely.
                    # Background commit locates using full snapshot, sending only ordinary messages to summary model.
                    await self._notify_compress_done(
                        on_compress_done,
                        lanlan_name,
                        snapshot,
                        False,
                        detailed,
                        admission_generation,
                    )
                else:
                    # CS-2: read disk + locate + splice + persist in one critical section.
                    splice_status = await _await_recent_mutation_to_completion(
                        self._splice_compressed_locked,
                        file_path, lanlan_name, snapshot, compressed_result[0],
                        admission_generation, preserved_theater,
                    )
                    # Only a committed replacement can shorten another settlement's snapshot.
                    if splice_status == 'merged':
                        snapshot.merged_prefix = [compressed_result[0], *preserved_theater]
                    # merged / moot both need no repeat background summary; only read/write failures trigger backup.
                    await self._notify_compress_done(
                        on_compress_done,
                        lanlan_name,
                        snapshot,
                        splice_status != 'failed',
                        detailed,
                        admission_generation,
                    )
                    if splice_status == 'merged':
                        # The memo is on disk and the file lock is released.
                        await self.acommit_compression_experiences(
                            lanlan_name, snapshot, compressed_result, admission_generation,
                        )
        except (recent_file.RecentFileDeletedError, RecentHistoryPendingError, RecentSummaryBoundaryLostError):
            raise
        except Exception as e:
            # A late maintenance fence or failed handoff cannot undo the
            # append. Let the caller finish indexing and signaling this turn.
            if defer_summary and persisted:
                raise RecentSummaryPendingError(SummaryRetry.capture(admission_generation, history, retry_cutoff)) from e
            # Foreground settlement also has to distinguish refusal at the
            # append lock from a failed splice after the text was saved.
            if not persisted and isinstance(
                e, (recent_file.RecentLockDirectoryError, RecentHistoryContextUnavailableError),
            ):
                raise
            if isinstance(e, (MaintenanceModeError, RecentHistoryCapacityError)):
                raise
            logger.error(f"[RecentHistory] 更新历史记录时出错: {e}", exc_info=True)
            if defer_summary:
                raise


    # ── Past-block update metadata (prevent days-old events repeatedly resurfacing in summary;
    #    see config.RECENT_SUMMARY_STALE_HOURS comments).
    # Anchor is not last summary time: summary runs every compression, which would keep
    # stale hints perpetually one hour after latest compression, never establishing a stable every-N-hours
    # past-block update. Record when hint actually injected instead,
    # meaning when LLM actually updated past block; only those turns advance anchor.
    def _summary_meta_path(self, lanlan_name: str) -> str:
        """Side meta file per character, co-located with recent.json
        ({"last_past_block_update_at": ISO}).

        Prefers the directory of ``self.log_file_path[lanlan_name]`` — the
        actual path source of every recent.json read/write in this class (item
        9 of the character_data tuple). If the user's config moved a
        character's recent.json outside memory_dir, the meta file still sits in
        the same directory instead of wandering off (CodeRabbit review catch on
        PR #1316). Before update_history has run, log_file_path may be empty —
        in that case fall back to the memory_dir-based derivation.
        """
        recent_path = (self.log_file_path or {}).get(lanlan_name)
        if recent_path:
            return os.path.join(os.path.dirname(recent_path), 'recent_meta.json')
        from memory import ensure_character_dir
        return os.path.join(
            ensure_character_dir(self._config_manager.memory_dir, lanlan_name),
            'recent_meta.json',
        )

    async def _aread_last_past_block_update_at(self, lanlan_name: str) -> datetime | None:
        path = self._summary_meta_path(lanlan_name)
        if not await asyncio.to_thread(os.path.exists, path):
            return None
        try:
            def _read():
                with open(path, encoding='utf-8') as f:
                    return f.read()
            raw = await asyncio.to_thread(_read)
            data = robust_json_loads(raw)
            if not isinstance(data, dict):
                return None
            # Support legacy last_summary_at key from early in-progress PR #1316 versions.
            # OR fallback: merged version never writes last_summary_at; compatibility serves only
            # developers who ran intermediate commits locally. Next metadata write uses new key
            # and replaces old file.
            ts = data.get('last_past_block_update_at') or data.get('last_summary_at')
            if not ts:
                return None
            return datetime.fromisoformat(ts)
        except Exception:
            return None

    async def _awrite_last_past_block_update_at(self, lanlan_name: str) -> None:
        path = self._summary_meta_path(lanlan_name)
        try:
            await asyncio.to_thread(os.makedirs, os.path.dirname(path), exist_ok=True)
            await atomic_write_json_async(
                path,
                {'last_past_block_update_at': datetime.now().isoformat()},
                indent=2,
                ensure_ascii=False,
            )
        except Exception as e:
            logger.debug(f"[RecentHistory] {lanlan_name}: 写 recent_meta 失败: {e}")

    def _render_message_content(self, msg):
        from utils.tokenize import truncate_head_tail_tokens, truncate_to_tokens

        content = getattr(msg, 'content', '')
        if _is_memo_message(msg):
            return _memo_for_refeed(content)
        half_cap = self._summary_message_half_cap()
        if isinstance(content, str):
            return truncate_head_tail_tokens(content, half_cap, half_cap)
        parts = []
        try:
            for item in content:
                if isinstance(item, dict):
                    parts.append(item.get('text', f"|{item.get('type', '')}|"))
                else:
                    parts.append(str(item))
        except Exception:
            parts = [str(content)]
        return truncate_head_tail_tokens(
            "\n".join(parts),
            half_cap,
            half_cap,
        )

    @staticmethod
    def _summary_message_half_cap():
        return RECENT_PER_MESSAGE_MAX_TOKENS // 2

    def _summary_prompt_locale_text(self, messages):
        from utils.tokenize import truncate_head_tail_tokens

        half_cap = self._summary_message_half_cap()
        user_messages = [
            msg for msg in messages
            if _message_prompt_role(msg) in {'human', 'user'}
        ]
        locale_messages = user_messages or messages
        return "\n".join(
            truncate_head_tail_tokens(
                _message_locale_text(msg),
                half_cap,
                half_cap,
            )
            for msg in locale_messages
        )

    def _render_messages_to_text(self, messages, lanlan_name, *, lang=None):
        """Render messages for summary LLM with head/tail-preserving truncation and role prefixes.  # noqa: DOCSTRING_CJK

        Messages exceeding RECENT_PER_MESSAGE_MAX_TOKENS retain both ends
        (head=tail=half token budget). Long user pastes / occasional AI essays trigger it; each end
        preserves greeting/question and concluding summary/request, dropping middle.
        """
        name_mapping = self.name_mapping.copy()
        name_mapping['ai'] = lanlan_name
        resolved_lang = lang
        lines = []
        for msg in messages:
            role_type = getattr(msg, 'type', '')
            role = name_mapping.get(role_type, role_type)
            playing_game = message_playing_game(msg, role_type)
            prefix = role
            if playing_game is not None:
                if resolved_lang is None:
                    resolved_lang = _detect_recent_prompt_language(
                        self._summary_prompt_locale_text(messages),
                    )
                tag = get_playing_game_context_tag(
                    playing_game[0], playing_game[1], resolved_lang,
                )
                if tag:
                    prefix = f"{role} {tag}"
            lines.append(f"{prefix} | {self._render_message_content(msg)}")
        return "\n".join(lines)

    def _build_summary_prompt(
        self, messages_text, detailed, *, locale_text=None, has_playing_game: bool = False,
    ):
        """Build Stage-1 summary prompt without stale-hint prefix, shared by single compression and segmented map.

        ``{MASTER_NAME}`` is a literal placeholder for master's real name in negative-feedback retention
        section, coexisting with existing ``%s``. Warning: replace master_name **last**:
        user-controlled ``%`` would break earlier ``%`` formatting; embedded
        ``%s`` would be replaced again by earlier ``.replace(\"%s\", ...)`` (codex P2).
        """
        lang = _detect_recent_prompt_language(
            locale_text if locale_text is not None else messages_text,
        )
        master_name = self.name_mapping['human']
        if not detailed:
            prompt = (
                get_recent_history_manager_prompt(lang)
                .replace("%s", messages_text)
                .replace("{MASTER_NAME}", master_name)
            )
        else:
            prompt = (
                (get_detailed_recent_history_manager_prompt(lang) % messages_text)
                .replace("{MASTER_NAME}", master_name)
            )
        if has_playing_game:
            prompt += "\n\n" + get_recent_compress_playing_game_addendum(lang).replace(
                "{MASTER_NAME}", master_name,
            )
        return prompt

    async def _invoke_summary_llm(self, prompt, *, extras=None, failure_out=None):
        """Call summary LLM (3 retries + exponential network/429 backoff); return summary string on success,
        None on failure. Excludes further_compress / memo wrapping / stale anchors, handled by
        compress_history after receiving summary. Single Stage-1 compression and segmented map
        share this method.

        ``extras``: a dict that receives the answer's optional
        ``experiences`` value as the model wrote it (unvalidated), when the
        answer carried one. Whether an answer counts as a summary is decided
        by its ``summary`` key alone, exactly as without ``extras``.

        ``failure_out``: optional dict populated with structured failure
        metadata (``reason``, ``stage``, ``status_code``, ``error_type``) when
        returning ``None``.
        """
        retries = 0
        max_retries = 3
        last_failure: dict | None = None
        while retries < max_retries:
            try:
                # Try parsing response content as JSON.
                set_call_type("memory_compression")
                llm = await self._aget_llm()
                try:
                    response_content = (await llm.ainvoke(prompt)).content  # noqa: LLM_INPUT_BUDGET  # compression prompt built from RECENT_PER_MESSAGE_MAX_TOKENS-capped history.
                finally:
                    await llm.aclose()
                response_content = str(response_content).strip()
                try:
                    summary_json = _parse_llm_json_response(response_content)
                except Exception as parse_exc:
                    last_failure = {
                        "reason": REASON_INVALID_OUTPUT,
                        "stage": "stage1",
                        "error_type": type(parse_exc).__name__,
                    }
                    _safe_print(f'❌ 摘要模型失败：{parse_exc}')
                    retries += 1
                    continue
                # Extract dialogue summary from JSON dict using key agreed in prompt template.
                if isinstance(summary_json, dict) and 'summary' in summary_json:
                    raw_summary = summary_json['summary']
                    # Qwen sometimes returns list/dict instead of string; coerce before use,
                    # or acount_tokens raises TypeError and crashes compression.
                    summary = (
                        raw_summary if isinstance(raw_summary, str)
                        else json.dumps(raw_summary, ensure_ascii=False)
                    )
                    _safe_print(f"💗摘要结果：{summary}")
                    if extras is not None and isinstance(summary_json, dict):
                        extras.pop(SUMMARY_EXPERIENCES_KEY, None)
                        if SUMMARY_EXPERIENCES_KEY in summary_json:
                            extras[SUMMARY_EXPERIENCES_KEY] = summary_json[SUMMARY_EXPERIENCES_KEY]
                    clear_captured_summary_failure(failure_out)
                    return summary
                else:
                    last_failure = {
                        "reason": REASON_INVALID_OUTPUT,
                        "stage": "stage1",
                        "error_type": "MissingSummaryKey",
                    }
                    _safe_print('💥 摘要failed: ', response_content)
                    retries += 1
            except openai_retry_error_types() as e:
                reason = classify_summary_exception(e)
                last_failure = {
                    "reason": reason,
                    "stage": "stage1",
                    "status_code": extract_http_status(e),
                    "error_type": type(e).__name__,
                }
                logger.info(f"ℹ️ 捕获到 {type(e).__name__} 错误")
                if reason in NON_RETRYABLE_REASONS:
                    _safe_print(f'❌ 摘要模型失败（不可重试）：{e}')
                    break
                retries += 1
                if retries >= max_retries:
                    _safe_print(f'❌ 摘要模型失败，已达到最大重试次数: {e}')
                    break
                # Exponential backoff: 1, 2, 4 seconds.
                wait_time = 2 ** (retries - 1)
                _safe_print(f'⚠️ 遇到网络或429错误，等待 {wait_time} 秒后重试 (第 {retries}/{max_retries} 次)')
                await asyncio.sleep(wait_time)
            except Exception as e:
                reason = classify_summary_exception(e)
                last_failure = {
                    "reason": reason,
                    "stage": "stage1",
                    "status_code": extract_http_status(e),
                    "error_type": type(e).__name__,
                }
                _safe_print(f'❌ 摘要模型失败：{e}')
                if _is_non_retryable_client_error(e) or reason in NON_RETRYABLE_REASONS:
                    break
                # Retry parsing failures.
                retries += 1
        info = last_failure or {"reason": REASON_INVALID_OUTPUT, "stage": "stage1"}
        record_captured_summary_failure(
            info["reason"],
            stage=info.get("stage"),
            status_code=info.get("status_code"),
            error_type=info.get("error_type"),
            failure_out=failure_out,
        )
        return None

    def _split_messages_by_budget(self, messages, lanlan_name, *, lang=None):
        """Split messages by rendered cumulative tokens, each ≤ RECENT_COMPRESS_INPUT_BUDGET_TOKENS.
        Never split individual messages, already truncated per message to ≤500 tokens."""
        from utils.tokenize import count_tokens
        budget = RECENT_COMPRESS_INPUT_BUDGET_TOKENS
        chunks, cur, cur_tok = [], [], 0
        for msg in messages:
            t = count_tokens(self._render_messages_to_text([msg], lanlan_name, lang=lang))
            if cur and cur_tok + t > budget:
                chunks.append(cur)
                cur, cur_tok = [], 0
            cur.append(msg)
            cur_tok += t
        if cur:
            chunks.append(cur)
        return chunks

    def _split_texts_by_budget(self, texts):
        """Batch strings by cumulative tokens so each concatenation stays within budget (reduce stage)."""
        from utils.tokenize import count_tokens
        budget = RECENT_COMPRESS_INPUT_BUDGET_TOKENS
        batches, cur, cur_tok = [], [], 0
        for txt in texts:
            tok = count_tokens(txt)
            if cur and cur_tok + tok > budget:
                batches.append(cur)
                cur, cur_tok = [], 0
            cur.append(txt)
            cur_tok += tok
        if cur:
            batches.append(cur)
        return batches

    async def _segmented_compress(self, messages, lanlan_name, detailed, *, locale_text=None):
        """Segmented map-reduce for oversized input: split messages, summarize each, repeatedly
        reduce until concatenation fits budget; return for compress_history's final summary.
        Any segment LLM failure returns None, prompting caller to skip compression."""
        overall_locale = (
            locale_text
            if locale_text is not None
            else self._summary_prompt_locale_text(messages)
        )
        overall_lang = _detect_recent_prompt_language(overall_locale)
        chunks = self._split_messages_by_budget(messages, lanlan_name, lang=overall_lang)
        partials = []
        for chunk in chunks:
            has_user = any(
                _message_prompt_role(msg) in {'human', 'user'}
                for msg in chunk
            )
            chunk_locale = (
                (self._summary_prompt_locale_text(chunk) or overall_locale)
                if has_user
                else overall_locale
            )
            chunk_lang = _detect_recent_prompt_language(chunk_locale)
            chunk_has_game = has_playing_game_context(chunk)
            s = await self._invoke_summary_llm(
                self._build_summary_prompt(
                    self._render_messages_to_text(chunk, lanlan_name, lang=chunk_lang),
                    detailed,
                    locale_text=chunk_locale,
                    has_playing_game=chunk_has_game,
                )
            )
            if s is None:
                return None
            partials.append(s)
        logger.info(
            f"[RecentHistory] {lanlan_name} 分段压缩：{len(messages)} 条原始消息 → {len(chunks)} 段中间摘要"
        )
        # Combined intermediate summaries still over budget → recursively batch/reduce with bounded depth for extremes.
        depth = 0
        while (
            len(partials) > 1
            and await acount_tokens("\n\n".join(partials)) > RECENT_COMPRESS_INPUT_BUDGET_TOKENS
            and depth < 3
        ):
            batches = self._split_texts_by_budget(partials)
            if len(batches) >= len(partials):
                break  # Cannot reduce further (single segment over budget); leave fallback to main path.
            new_partials = []
            for batch in batches:
                s = await self._invoke_summary_llm(
                    self._build_summary_prompt(
                        "\n\n".join(batch),
                        detailed,
                        locale_text=overall_locale,
                    )
                )
                if s is None:
                    return None
                new_partials.append(s)
            partials = new_partials
            depth += 1
        merged = "\n\n".join(partials)
        # If reduction cannot shrink / depth exhausted, merged may remain oversized; truncate to budget,
        # keeping the newest tail so recent context and latest corrections survive.
        if await acount_tokens(merged) > RECENT_COMPRESS_INPUT_BUDGET_TOKENS:
            from utils.tokenize import atruncate_tail_tokens
            merged = await atruncate_tail_tokens(merged, RECENT_COMPRESS_INPUT_BUDGET_TOKENS)
        return merged

    def get_last_compress_failure(self, lanlan_name: str) -> dict | None:
        """Return a copy of the latest compression failure metadata for ``lanlan_name``."""
        failures = getattr(self, "_last_compress_failures", None)
        if not isinstance(failures, dict):
            return None
        entry = failures.get(lanlan_name)
        return dict(entry) if isinstance(entry, dict) else None

    def _set_last_compress_failure(self, lanlan_name: str, failure: dict | None) -> None:
        failures = getattr(self, "_last_compress_failures", None)
        if failure is None:
            if isinstance(failures, dict):
                failures.pop(lanlan_name, None)
            return
        if not isinstance(failures, dict):
            failures = {}
            self._last_compress_failures = failures
        failures[lanlan_name] = dict(failure)

    # detailed: retain as much detail as possible.
    async def compress_history(self, messages, lanlan_name, detailed=False, *, failure_out=None):
        """Summarize ``messages`` into a ``CompressionResult`` memo, or return ``None`` on failure.

        Accepts optional keyword ``failure_out`` to receive structured failure
        metadata without breaking callers that pass the legacy 3 arguments.
        """
        self._set_last_compress_failure(lanlan_name, None)

        def _publish_failure(
            captured: dict,
            default_stage: str,
            *,
            config_signature: str = "",
        ) -> None:
            info = dict(captured) if captured else {"reason": REASON_INVALID_OUTPUT, "stage": default_stage}
            if "reason" not in info:
                info["reason"] = REASON_INVALID_OUTPUT
            if "stage" not in info:
                info["stage"] = default_stage
            sig = str(config_signature or info.get("config_signature") or "").strip()
            if sig:
                info["config_signature"] = sig
            self._set_last_compress_failure(lanlan_name, info)
            record_captured_summary_failure(
                info["reason"],
                stage=info.get("stage"),
                status_code=info.get("status_code"),
                error_type=info.get("error_type"),
                config_signature=sig or None,
                failure_out=failure_out,
            )

        # The summary replaces these messages and is stored as a system memo
        # the screen-history guard does not rewrite: it is made from the
        # replies without source labels, but with every comment kept, so no
        # content the user saw is lost to the summary.
        messages = strip_screen_labels(list(messages))
        locale_text = self._summary_prompt_locale_text(messages)
        lang = _detect_recent_prompt_language(locale_text)
        messages_text = self._render_messages_to_text(messages, lanlan_name, lang=lang)
        was_segmented = False
        captured: dict = {}
        # Oversized input (growing uncompressible backlog) → segmented map-reduce first to reduce
        # per-call input and avoid timeout. Normal input bypasses this path.
        if await acount_tokens(messages_text) > RECENT_COMPRESS_INPUT_BUDGET_TOKENS:
            with capture_summary_failure(captured), capture_summary_config_signature() as seg_sig_box:
                reduced = await self._segmented_compress(
                    messages, lanlan_name, detailed, locale_text=locale_text,
                )
            if reduced is None:
                logger.warning(f"[RecentHistory] {lanlan_name} 分段压缩失败，跳过本轮压缩")
                record_captured_summary_config_signature(seg_sig_box[0])
                _publish_failure(captured, "segmented", config_signature=seg_sig_box[0])
                return None
            if seg_sig_box[0]:
                record_captured_summary_config_signature(seg_sig_box[0])
            messages_text = reduced
            was_segmented = True

        prompt = self._build_summary_prompt(
            messages_text,
            detailed,
            locale_text=locale_text,
            has_playing_game=(not was_segmented and has_playing_game_context(messages)),
        )
        # Shared experiences ride this call: only the final Stage-1 prompt asks
        # for them (never a segment or a reduce step), and only when the user
        # took part in what is being compressed. A span holding a visit diary
        # is not asked either: the diary has its own card, erased with the
        # person it is about, and a card written from its text would not be.
        wants_experiences = (
            getattr(self, "experience_store", None) is not None
            and has_user_participation(messages)
            and not has_keyed_visit_diary(messages)
        )
        if wants_experiences:
            prompt += "\n\n" + await self._experience_addendum(lanlan_name, lang)

        # Past-block time decay: if time since last actual past-block update exceeds
        # RECENT_SUMMARY_STALE_HOURS, prepend hint asking LLM to move clearly
        # stale content into summary's older-events tail. Advance anchor only when hint actually
        # injected, establishing every-N-hours cadence instead of every compression.
        # Affects current summary text only, never persists to reflection/persona.
        stale_hint_injected = False
        first_time_baseline = False
        try:
            last_past_update = await self._aread_last_past_block_update_at(lanlan_name)
            if last_past_update is None:
                # First compression for character: establish baseline anchor without injecting hint this turn.
                first_time_baseline = True
            else:
                gap_hours = (datetime.now() - last_past_update).total_seconds() / 3600.0
                if gap_hours >= RECENT_SUMMARY_STALE_HOURS:
                    hint = get_summary_stale_hint(lang, gap_hours)
                    prompt = hint + "\n\n" + prompt
                    stale_hint_injected = True
        except Exception as e:
            # Time-decay hint is best effort; failure cannot block summary flow.
            logger.debug(f"[RecentHistory] {lanlan_name}: stale hint 注入失败: {e}")

        # Bounded Stage-1 + Stage-2 retry budget: when Stage-1 returns an oversized
        # summary and Stage-2 (further_compress) fails, give Stage-1 at most one
        # fresh attempt to produce a summary within MAX_SUMMARY_TOKENS instead of
        # nesting 3x(3+3)=18 calls across repeated Stage-2 failures.
        summary = None
        experience_ops = []
        stage2_failure: dict = {}
        stage2_sig = ""
        fallback_sig = ""
        for attempt in range(2):
            # One dict per attempt: the experiences kept are those of the
            # Stage-1 answer that ends up adopted, never of a discarded one.
            extras = {} if wants_experiences else None
            captured = {}
            adopted_sig = ""
            # Isolate each sub-call's captured config signature so a later
            # fallback Stage-1 call under a newly saved config cannot overwrite
            # the source signature of an earlier Stage-2 failure.
            with capture_summary_failure(captured), capture_summary_config_signature() as s1_sig_box:
                s = await (
                    self._invoke_summary_llm(prompt, extras=extras) if wants_experiences
                    else self._invoke_summary_llm(prompt)
                )
            if s is None:
                # Repeated stage-1 failure: never generate empty memo, protecting existing memo/uncompressed originals.
                logger.warning(f"[RecentHistory] {lanlan_name} 摘要连续失败，跳过本轮压缩")
                record_captured_summary_config_signature(s1_sig_box[0])
                _publish_failure(captured, "stage1", config_signature=s1_sig_box[0])
                return None
            if await acount_tokens(s) <= MAX_SUMMARY_TOKENS:
                summary = s
                adopted_sig = s1_sig_box[0]
            elif attempt == 0:
                captured = {}
                with capture_summary_failure(captured), capture_summary_config_signature() as s2_sig_box:
                    reduced = await self.further_compress(s)
                if reduced is not None:
                    summary = reduced if isinstance(reduced, str) else json.dumps(reduced, ensure_ascii=False)
                    adopted_sig = s2_sig_box[0] or s1_sig_box[0]
                else:
                    stage2_failure = (
                        dict(captured)
                        if captured
                        else {"reason": REASON_INVALID_OUTPUT, "stage": "stage2"}
                    )
                    stage2_sig = s2_sig_box[0] or s1_sig_box[0]
            else:
                fallback_sig = s1_sig_box[0]
            if summary is not None:
                record_captured_summary_config_signature(adopted_sig)
                if extras:
                    # A malformed list costs the cards only; the summary stands.
                    experience_ops = await asyncio.to_thread(
                        parse_experience_ops, extras.get(SUMMARY_EXPERIENCES_KEY),
                    )
                break
            # Stage-2 failed on attempt 0 → try Stage-1 once more hoping for ≤MAX summary.
        if summary is None:
            logger.warning(f"[RecentHistory] {lanlan_name} 二次压缩连续失败，跳过本轮压缩")
            if fallback_sig and stage2_sig and fallback_sig != stage2_sig:
                # Config switched between Stage-2 (config A) and fallback Stage-1
                # (config B): never attribute A's Stage-2 failure (e.g. 401) to B.
                # Report B's own oversized output failure paired with B's signature.
                record_captured_summary_config_signature(fallback_sig)
                _publish_failure(
                    {
                        "reason": REASON_INVALID_OUTPUT,
                        "stage": "stage1",
                        "error_type": "SummaryTooLong",
                    },
                    "stage1",
                    config_signature=fallback_sig,
                )
            else:
                record_captured_summary_config_signature(stage2_sig)
                _publish_failure(stage2_failure, "stage2", config_signature=stage2_sig)
            return None

        # Advance past-block update anchor best effort: first compression establishes baseline;
        # injected stale hint means LLM actually updated past block this turn. Ordinary compression leaves anchor,
        # maintaining stable every-N-hours hint cadence.
        if first_time_baseline or stale_hint_injected:
            await self._awrite_last_past_block_update_at(lanlan_name)

        # Second return value for upper cache must match summary used by memo_text;
        # raw summary previously made visible memo stage-2 but cached text stage-1.
        from config.prompts.prompts_sys import _loc, MEMORY_MEMO_WITH_SUMMARY
        memo_text = _loc(
            MEMORY_MEMO_WITH_SUMMARY,
            lang,
        ).format(summary=summary)
        self._set_last_compress_failure(lanlan_name, None)
        clear_captured_summary_failure(failure_out)
        return CompressionResult(SystemMessage(content=memo_text), summary, experience_ops)

    async def _experience_addendum(self, lanlan_name, lang):
        """The prompt block asking a summary for shared experiences, with the cards it may update."""
        try:
            catalog = await self.experience_store.aactive_catalog(lanlan_name)
            lines = await asyncio.to_thread(lambda: [render_catalog_line(card) for card in catalog])
        except Exception as e:
            # Without a catalog the model can still create cards; duplicates are caught by title.
            logger.warning(f"[RecentHistory] {lanlan_name} 读取共同经历目录失败: {type(e).__name__}")
            lines = []
        return render_summary_experience_addendum(
            lang, lines, master_name=self.name_mapping['human'], lanlan_name=lanlan_name,
        )

    async def acommit_compression_experiences(
        self, lanlan_name, snapshot, compressed, admission_generation=None,
    ):
        """Write the shared-experience cards of a compression whose memo was just committed.

        Both commit paths call this, and only after their commit returned
        ``'merged'``: the foreground splice in ``update_history`` and the
        background ``merge_backup_memo``. A compression that was preempted,
        failed or found the history changed writes nothing, so no card
        describes a summary that never landed. Runs after the recent file's
        critical section; the store has its own lock and nothing here nests
        the two. Never raises: losing the cards must not undo the commit.

        ``snapshot`` is the compressed span (theater capsules are skipped):
        its fingerprint makes a replay a no-op, and its message times date
        the cards.

        ``admission_generation`` is the recent file's generation the
        compression was admitted under. A character released or deleted
        since then gets no cards: both callers reach this after awaits, and
        the write would otherwise bring the directory back. The store also
        refuses to create that directory for a compression write, which
        covers a deletion landing after this check.
        """
        store = getattr(self, "experience_store", None)
        ops = getattr(compressed, "experience_ops", None)
        if store is None or not ops:
            return
        try:
            if (
                admission_generation is not None
                and recent_file.capture_recent_generation(admission_generation[0]) != admission_generation
            ):
                logger.info(f"[RecentHistory] {lanlan_name} 角色已释放或删除，本轮共同经历不写入")
                return
            span = [message for message in snapshot if not is_theater_memory_message(message)]
            fingerprint, window = await asyncio.to_thread(
                lambda: (span_fingerprint(span), span_event_window(span)),
            )
            # A cancellation (the character being renamed or deleted cancels
            # its background tasks and then moves the directory) waits for a
            # write already handed to a worker thread: the cancel is only
            # reported once nothing can still touch the directory.
            outcome = await _await_recent_mutation_to_completion(
                lambda: store.apply_compression(
                    lanlan_name, ops, fingerprint=fingerprint, event_window=window,
                ),
            )
            logger.info(
                f"[RecentHistory] {lanlan_name} 共同经历：新建 {outcome['created']}，"
                f"更新 {outcome['updated']}{'（重放，跳过）' if outcome['skipped'] else ''}"
            )
        except MaintenanceModeError:
            logger.info(f"[RecentHistory] {lanlan_name} 云存档维护中，本轮共同经历未写入")
        except Exception as e:
            logger.warning(f"[RecentHistory] {lanlan_name} 写入共同经历失败: {type(e).__name__}: {e}")

    async def _compress_unless_preempted(self, messages, lanlan_name, detailed, preempted):
        """Run compress_history, returning None if ``preempted`` resolves first."""
        if preempted is None:
            return await self.compress_history(messages, lanlan_name, detailed)
        if preempted.done():
            logger.info(f"[RecentHistory] {lanlan_name} 有新会话在等待，本轮摘要转后台")
            return None
        compress_task = asyncio.ensure_future(
            self.compress_history(messages, lanlan_name, detailed)
        )
        try:
            await asyncio.wait({compress_task, preempted}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # Cancellation of this caller (or a preemption) must not leave the LLM call running.
            if not compress_task.done():
                compress_task.cancel()
                with suppress(asyncio.CancelledError):
                    await compress_task
        if compress_task.cancelled():
            logger.info(f"[RecentHistory] {lanlan_name} 有新会话在等待，本轮摘要中断并转后台")
            return None
        return compress_task.result()

    async def _notify_compress_done(
        self, callback, lanlan_name, snapshot, ok, detailed, admission_generation,
        *, require_registration=False,
    ):
        """Invoke the best-effort compression callback without blocking the main flow.

        memory_server injects the callback: ok=False starts background
        compression, while ok=True retires only work covered by the splice.
        """
        if callback is None:
            return
        try:
            await callback(
                lanlan_name,
                snapshot,
                ok,
                detailed,
                admission_generation,
            )
        except Exception as e:
            if require_registration:
                raise
            logger.debug(f"[RecentHistory] {lanlan_name} on_compress_done({ok}) 回调异常: {e}")

    async def enforce_hard_cap(
        self, lanlan_name, expected_generation=None, *, expected_prefix=None, trim_gate: Future | None = None,
        notify_alert: bool = False, alert_config_signature: str | None = None,
        abort_on_config_change: bool = False, config_manager=None,
    ) -> Literal['committed', 'skipped', 'failed']:
        """Keep recent-history prompt size bounded as a final fallback.

        When history still exceeds RECENT_HARD_CAP_TOKENS after best-effort
        background compression, discard the oldest uncompressed dialogue text
        while preserving the first memo, when present, and at least the latest
        max_history_length entries. A failed commit needs a retry, whereas
        a redundant, obsolete or superseded trim can safely be skipped.
        """
        if expected_generation is None:
            file_path, admission_generation = self._capture_recent_operation_admission(
                lanlan_name,
            )
        else:
            file_path = expected_generation[0]
            admission_generation = expected_generation
        from utils.tokenize import count_tokens

        def _raw_tokens(msgs):
            # Hard cap counts **actual prompt-injected** tokens, not _render_messages_to_text,
            # which truncates each compression-input message to ≤RECENT_PER_MESSAGE_MAX_TOKENS,
            # severely undercounting long messages and defeating cap on lengthy originals. Count raw content tokens.
            total = 0
            for m in msgs:
                c = getattr(m, 'content', '')
                if isinstance(c, list):
                    c = ' '.join(
                        p.get('text', '') if isinstance(p, dict) else str(p) for p in c
                    )
                elif not isinstance(c, str):
                    c = str(c)
                total += count_tokens(c)
            return total

        scope = expected_prefix.retry_scope if isinstance(expected_prefix, CompressionSnapshot) else None

        def _trim(history):
            # The generation survives a foreground splice. Verify the failed
            # prefix on every read, including a retry after a lost commit race.
            if expected_prefix is not None and not history_has_prefix(history, expected_prefix):
                return None
            # Never spend the old settlement's budget on a later turn. Keep
            # the full disk snapshot for the compare-and-swap below.
            later = []
            if scope is not None:
                if not scope.matches(history):
                    return None
                history, later = history[:scope.length], history[scope.length:]
            # Theater eviction belongs to /cache's locked recent/index commit.
            # Background chat trimming cannot remove capsules without updating
            # their time index. Prompt rendering independently bounds old data.
            ordinary = [message for message in history if not is_theater_memory_message(message)]
            if _raw_tokens(ordinary) <= RECENT_HARD_CAP_TOKENS:
                return None
            # Theater capsules have independent source/playthrough semantics; ordinary-chat hard trimming cannot absorb them.
            # Same predicate as compression and review: every theater memory
            # message is outside the ordinary body and can never be the memo head.
            theater_indices = {
                index
                for index, message in enumerate(history)
                if is_theater_memory_message(message)
            }
            ordinary_indices = [
                index
                for index in range(len(history))
                if index not in theater_indices
            ]
            # Retain first ordinary-history entry if memo; drop only oldest ordinary original text.
            head_indices = (
                {ordinary_indices[0]}
                if ordinary_indices
                and isinstance(history[ordinary_indices[0]], SystemMessage)
                else set()
            )
            body_indices = ordinary_indices[len(head_indices):]
            kept_indices = set(head_indices) | theater_indices
            # Theater has its own allowance and never consumes the chat budget.
            kept_tok = _raw_tokens([history[index] for index in head_indices])
            kept_body_count = 0
            for index in reversed(body_indices):
                msg = history[index]
                mtok = _raw_tokens([msg])
                if (
                    kept_body_count
                    and kept_tok + mtok > RECENT_HARD_CAP_TOKENS
                    and kept_body_count >= self.max_history_length
                ):
                    break
                kept_indices.add(index)
                kept_body_count += 1
                kept_tok += mtok
            # Restore by original indices so theater capsules do not move to history end and change chronology.
            return [
                message
                for index, message in enumerate(history)
                if index in kept_indices
            ] + later

        # Tokenize always outside lock; commit uses full disk snapshot CAS. If new batches arrive, reread
        # and recalculate at most once, never overwriting concurrent append with stale results.
        for _ in range(2):
            try:
                history = await asyncio.to_thread(
                    self._read_history_locked,
                    file_path,
                    lanlan_name,
                    admission_generation,
                    require_readable=scope is not None,
                )
            except recent_file.RecentFileDeletedError:
                return 'skipped'
            if not history:
                return 'skipped'
            new_history = await asyncio.to_thread(_trim, list(history))
            if new_history is None or len(new_history) >= len(history):
                return 'skipped'
            await asyncio.to_thread(
                assert_cloudsave_writable,
                self._config_manager, operation="save",
                target=f"memory/{lanlan_name}/recent.json",
            )
            dropped = len(history) - len(new_history)
            config_sig = ""
            source_unknown = False
            if alert_config_signature is not None:
                config_sig = str(alert_config_signature).strip()
                source_unknown = not bool(config_sig)
            elif notify_alert and dropped > 0:
                config_sig = await aget_memory_config_signature(
                    getattr(self, "_config_manager", None),
                )
            if abort_on_config_change and config_sig:
                cfg_mgr = (
                    config_manager
                    if config_manager is not None
                    else getattr(self, "_config_manager", None)
                )
                live_sig, observed_epoch, observed_gen = (
                    await aread_memory_config_signature_with_observation(cfg_mgr)
                )
                if is_stale_summary_config_observation(
                    config_signature=config_sig,
                    current_config_signature=live_sig,
                    observed_clear_epoch=observed_epoch,
                    observed_config_generation=observed_gen,
                ):
                    if live_sig:
                        reconcile_config_signature(
                            live_sig,
                            observed_clear_epoch=observed_epoch,
                            observed_config_generation=observed_gen,
                        )
                    logger.info(
                        f"[RecentHistory] {lanlan_name} 硬裁剪提交前检测到配置变更，放弃裁剪并保留原文"
                    )
                    return 'skipped'
                if not live_sig and cfg_mgr is not None:
                    logger.info(
                        f"[RecentHistory] {lanlan_name} 硬裁剪提交前无法确认当前配置仍匹配，暂缓裁剪并保留原文"
                    )
                    return 'skipped'

            def _on_hard_cap_commit(status: str) -> None:
                if status != 'committed':
                    return
                logger.warning(
                    f"[RecentHistory] {lanlan_name} 历史超硬上限 {RECENT_HARD_CAP_TOKENS} token，"
                    f"丢弃最旧 {dropped} 条未压缩原文以保证有界"
                )
                if notify_alert and dropped > 0:
                    record_hard_cap_trimmed(
                        lanlan_name,
                        dropped_count=dropped,
                        config_signature=config_sig,
                        source_unknown=source_unknown,
                    )

            try:
                commit_status = await _await_recent_mutation_to_completion(
                    self._commit_hard_cap_locked,
                    file_path,
                    lanlan_name,
                    history,
                    new_history,
                    admission_generation,
                    trim_gate,
                    on_result=_on_hard_cap_commit,
                )
            except recent_file.RecentFileDeletedError:
                return 'skipped'
            if commit_status == 'failed':
                return 'failed'
            if commit_status == 'committed':
                return 'committed'
            if commit_status != 'stale':
                return 'skipped'
        logger.info(f"[RecentHistory] {lanlan_name} 硬上限裁剪期间历史持续变化，跳过本轮")
        return 'skipped'

    async def merge_backup_memo(
        self, lanlan_name, snapshot, memo, expected_generation=None,
        preserved_messages=(),
    ):
        """Merge a background compression memo when its disk snapshot still matches.

        The disk re-read, snapshot match, splice, and write form one file critical
        section. A changed or cleared head makes the result moot instead of
        resurrecting stale content.
        """
        if expected_generation is None:
            file_path, admission_generation = self._capture_recent_operation_admission(
                lanlan_name,
            )
        else:
            file_path = expected_generation[0]
            admission_generation = expected_generation
        try:
            current = await asyncio.to_thread(
                self._read_history_locked,
                file_path,
                lanlan_name,
                admission_generation,
            )
        except recent_file.RecentFileDeletedError:
            return 'moot'
        if not current or not snapshot:
            return 'moot'
        capacity, cutoff_idx = _compute_review_capacity(snapshot, current)
        if cutoff_idx is None or capacity != len(snapshot) or (cutoff_idx - capacity + 1) != 0:
            return 'moot'
        try:
            await asyncio.to_thread(
                assert_cloudsave_writable,
                self._config_manager, operation="save",
                target=f"memory/{lanlan_name}/recent.json",
            )
            status, before_count, after_count = await _await_recent_mutation_to_completion(
                self._merge_backup_memo_locked,
                file_path,
                lanlan_name,
                snapshot,
                memo,
                admission_generation,
                preserved_messages,
            )
        except recent_file.RecentFileDeletedError:
            return 'moot'
        except MaintenanceModeError:
            raise
        except Exception as e:
            logger.error(f"[RecentHistory] {lanlan_name} 后台压缩合并落盘失败: {e}", exc_info=True)
            return 'failed'
        if status != 'merged':
            return status
        logger.info(
            f"[RecentHistory] {lanlan_name} 后台压缩合并完成：history {before_count}→{after_count}"
        )
        return 'merged'

    async def further_compress(self, initial_summary, *, failure_out=None):
        """Stage-2 summary compression when Stage-1 output exceeds MAX_SUMMARY_TOKENS."""
        # Stage-2 output cap: RECENT_SUMMARY_MAX_TOKENS + 100 allowance = 1100 tokens.
        # Prompt asks 700 characters/words: 700 CJK characters ≈1050 tokens (×1.5),
        # 700 English words ≈933 tokens, both below 1100 cap.
        # Still prevent essays; if cap reached, sentence-ending backtracking below preserves semantic boundaries.
        from utils.tokenize import truncate_to_last_sentence_end
        stage2_cap = RECENT_SUMMARY_MAX_TOKENS + 100
        retries = 0
        max_retries = 2
        last_failure: dict | None = None
        while retries < max_retries:
            try:
                # Try parsing response content as JSON.
                set_call_type("memory_compression")
                llm = await self._aget_llm()
                try:
                    response_content = (await llm.ainvoke(
                        # Codex P2: interpolate % before .replace, or % in master_name crashes.
                        (
                            get_further_summarize_prompt(
                                _detect_recent_prompt_language(initial_summary)
                            )
                            % initial_summary
                        )
                        .replace("{MASTER_NAME}", self.name_mapping['human']),
                        max_completion_tokens=stage2_cap,
                    )).content
                finally:
                    await llm.aclose()
                response_content = str(response_content).strip()
                try:
                    summary_json = _parse_llm_json_response(response_content)
                except Exception as parse_exc:
                    last_failure = {
                        "reason": REASON_INVALID_OUTPUT,
                        "stage": "stage2",
                        "error_type": type(parse_exc).__name__,
                    }
                    _safe_print(f'❌ 第二轮摘要模型失败：{parse_exc}')
                    retries += 1
                    continue
                # Extract dialogue summary from JSON dict using key agreed in prompt template.
                if isinstance(summary_json, dict) and 'summary' in summary_json:
                    raw_summary = summary_json['summary']
                    # Normalize Stage-2 consistently with Stage-1 ([memory/recent.py:382](memory/recent.py:382)):
                    # use json.dumps(ensure_ascii=False) for nonstrings rather than
                    # str(), avoiding Python single-quoted repr for lists/dicts and drift in persisted
                    # text/token measurement.
                    summary_text = (
                        raw_summary.strip() if isinstance(raw_summary, str)
                        else json.dumps(raw_summary, ensure_ascii=False)
                    )
                    # stage2_cap reached → LLM may stop mid-sentence (e.g. comma / phrase).
                    # Backtrack to last sentence-ending punctuation (. ! ? 。！？… \n), preserving complete
                    # semantic boundaries of persisted summary. Without any ending punctuation (extremely short text),
                    # truncate_to_last_sentence_end returns ""; fall back to original text
                    # rather than losing summary entirely.
                    sane = truncate_to_last_sentence_end(summary_text)
                    if not sane:
                        sane = summary_text
                    _safe_print(f"💗第二轮摘要结果：{sane}")
                    clear_captured_summary_failure(failure_out)
                    return sane
                else:
                    last_failure = {
                        "reason": REASON_INVALID_OUTPUT,
                        "stage": "stage2",
                        "error_type": "MissingSummaryKey",
                    }
                    _safe_print('💥 第二轮摘要failed: ', response_content)
                    retries += 1
            except openai_retry_error_types() as e:
                reason = classify_summary_exception(e)
                last_failure = {
                    "reason": reason,
                    "stage": "stage2",
                    "status_code": extract_http_status(e),
                    "error_type": type(e).__name__,
                }
                logger.info(f"ℹ️ 捕获到 {type(e).__name__} 错误")
                if reason in NON_RETRYABLE_REASONS:
                    _safe_print(f'❌ 第二轮摘要模型失败（不可重试）：{e}')
                    break
                retries += 1
                if retries >= max_retries:
                    _safe_print(f'❌ 第二轮摘要模型失败，已达到最大重试次数: {e}')
                    break
                # Exponential backoff: 1, 2, 4 seconds.
                wait_time = 2 ** (retries - 1)
                _safe_print(f'⚠️ 遇到网络或429错误，等待 {wait_time} 秒后重试 (第 {retries}/{max_retries} 次)')
                await asyncio.sleep(wait_time)
            except Exception as e:
                reason = classify_summary_exception(e)
                last_failure = {
                    "reason": reason,
                    "stage": "stage2",
                    "status_code": extract_http_status(e),
                    "error_type": type(e).__name__,
                }
                _safe_print(f'❌ 第二轮摘要模型失败：{e}')
                if _is_non_retryable_client_error(e) or reason in NON_RETRYABLE_REASONS:
                    break
                retries += 1
        info = last_failure or {"reason": REASON_INVALID_OUTPUT, "stage": "stage2"}
        record_captured_summary_failure(
            info["reason"],
            stage=info.get("stage"),
            status_code=info.get("status_code"),
            error_type=info.get("error_type"),
            failure_out=failure_out,
        )
        return None

    def get_recent_history(self, lanlan_name):
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        try:
            _, _, _, _, _, _, _, _, recent_log = self._config_manager.get_character_data()
            self.log_file_path = recent_log
        except Exception as e:
            logger.error(f"获取角色配置失败: {e}")

        # Readers must lock too: on Windows, bare open() suffices to make concurrent os.replace raise
        # PermissionError; locking only writers misses over half the failures.
        try:
            return self._read_history_locked(
                file_path, lanlan_name, admission_generation,
            )
        except recent_file.RecentFileDeletedError:
            return []

    async def aget_recent_history(
        self, lanlan_name, *, include_admission=False, lock_timeout=None, require_readable=False,
    ):
        file_path, admission_generation = self._capture_recent_operation_admission(
            lanlan_name,
        )
        deadline = None if lock_timeout is None else time.monotonic() + lock_timeout

        def _read_before_deadline():
            # Measured when the worker actually starts, so a read that queued or waited on
            # the config first does not get a fresh full lock budget and outlive the caller.
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            return self._read_history_locked(
                file_path, lanlan_name, admission_generation, remaining, require_readable=require_readable,
            )

        try:
            # With lock_timeout, one deadline covers everything that can queue on the default
            # executor (the config read and the locked read), not only the lock wait itself.
            async with asyncio.timeout(lock_timeout):
                try:
                    _, _, _, _, _, _, _, _, recent_log = await self._config_manager.aget_character_data()
                    self.log_file_path = recent_log
                except Exception as e:
                    logger.error(f"获取角色配置失败: {e}")

                history = await asyncio.to_thread(_read_before_deadline)
        except recent_file.RecentFileDeletedError:
            history = []
        except recent_file.RecentFileLockTimeout:
            raise
        except TimeoutError as e:
            from utils.stall_report import report_stall
            report_stall(
                f"读取 {lanlan_name} 的近期历史 {lock_timeout}s 内未完成（线程池排队或等锁），放弃等待",
                loop=asyncio.get_running_loop(),
            )
            raise recent_file.RecentFileLockTimeout(
                f"recent history read exceeded {lock_timeout}s: {file_path}"
            ) from e
        if include_admission:
            return history, admission_generation
        return history

    def _commit_review_locked(
        self, file_path, lanlan_name, snapshot, corrected_messages,
        expected_generation=None, source_indexes=None,
        rendered_contents=None, truncated_source_indexes=None,
    ) -> tuple[str, list[dict] | None, str]:
        """Locate the review window, splice the corrected messages in and persist.

        One critical section, run in a worker thread: the current history is
        re-read inside the lock so that batches persisted while the review LLM
        was running are not overwritten.

        Source indices refer to the original review snapshot. Identity metadata
        follows those sources, independently of the final splice positions.
        Entries that were truncated in the review prompt (``truncated_source_indexes``)
        are restored verbatim from ``snapshot`` so review never writes truncated
        content back to disk.

        Returns ``(status, new_fingerprint, detail)`` where status is
        ``'patched'`` / ``'white'`` / ``'failed'`` and detail is a log fragment.
        Persist failures are NOT swallowed — they propagate so that the caller's
        ``except Exception`` maps them to ``('failed', None)`` exactly as before.
        """
        with recent_file.recent_file_access(
            file_path, expected_generation=expected_generation,
        ) as file_path:
            read_status, current = self._load_history_unlocked(file_path, lanlan_name)
            if read_status == RECENT_READ_UNREADABLE:
                # Unreadable disk means cutoff cannot be located. Never report 'white': _mutate_review_white
                # clears last_reviewed_cutoff_tail and review_fail_attempts, deliberately leaving
                # last_review_ts unchanged → all gates pass → every /process reruns entire review
                # LLM forever without breaker. Read-only disk would burn tokens all night.
                return ('failed', None, '提交时读盘失败，无法定位 cutoff')

            review_slots = _compute_review_slots(snapshot, current)
            capacity = len(review_slots)
            cutoff_idx = review_slots[-1] if review_slots else None
            if cutoff_idx is None:
                # Wasted review: cutoff mismatches current history (compressed/cleared).
                return ('white', None, 'review 完成但 cutoff 失配')

            take_count = min(capacity, len(corrected_messages))
            if take_count == 0:
                # Empty corrected (rare empty corrected_dialogue) means deleting the whole
                # review range. Treat as wasted review so next turn rebuilds anchor; neither
                # persist nor update fingerprint, preventing anchor drift outside reviewed range.
                return ('white', None, 'review 输出为空')

            arrival_key = recent_file.RECENT_SYNC_ARRIVAL_META_KEY
            sync_keys = (
                'recent_memory_id', 'recent_memory_time', 'chat_original_source', 'memory_message_id', arrival_key,
            )
            # Only synced projection rows demand a proven source. chat_original_source is on every
            # typed message, so it is carried when proven but never blocks the review.
            projection_keys = ('recent_memory_id', 'recent_memory_time')
            has_sync_identity = any(any(key in message_metadata(current[slot]) for key in projection_keys)
                                    for slot in review_slots)
            try:
                # Unsynced windows keep a bad index as an unknown source instead of failing.
                sources = _resolve_review_sources(
                    snapshot,
                    corrected_messages,
                    source_indexes,
                    strict=has_sync_identity,
                    rendered_contents=rendered_contents,
                )
            except ValueError:
                logger.warning(f"[RecentReview] {lanlan_name}: 模型返回的来源编号无效，同步消息无法对应，放弃本次审阅")
                return ('failed', None, 'invalid_review_sources')
            if has_sync_identity and any(source is None for source in sources):
                logger.warning(
                    f"[RecentReview] {lanlan_name}: {sum(source is None for source in sources)} 条改写消息"
                    f"认不出来源，同步消息无法对应，放弃本次审阅"
                )
                return ('failed', None, 'ambiguous_review_sources')
            first_source = len(snapshot) - capacity
            truncated_set = set(truncated_source_indexes or ())
            original_marker_types = {
                msg.type
                for msg in snapshot
                if _REVIEW_TRUNCATION_SEPARATOR in _review_message_content(msg)
            } if truncated_set else set()
            # A visit diary is known by its idempotency key. The rewritten
            # message has to keep it: later compressions skip a span with a
            # diary when they ask for shared experiences, because a card
            # written from the diary's text would not be erased with the
            # person it is about.
            diary_keys = {
                slot: message_metadata(current[slot]).get(recent_file.RECENT_IDEMPOTENCY_META_KEY)
                for slot in review_slots if has_keyed_visit_diary([current[slot]])
            }
            range_holds_a_diary = bool(diary_keys)
            boundary_key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
            retained = []
            retained_sources = []
            for replacement, source_index in zip(corrected_messages, sources, strict=True):
                if arrival_key in message_metadata(replacement):
                    replacement = _copy_message_metadata(
                        replacement, {k: v for k, v in message_metadata(replacement).items() if k != arrival_key},
                    )
                # Only verified actions and game archives may bypass the live cache
                # filter. Never take the marker from the replacement itself.
                if is_avatar_action_note(replacement) or is_game_archive_tail_message(replacement):
                    replacement = _copy_message_metadata(
                        replacement, {k: v for k, v in message_metadata(replacement).items() if k != "source"},
                    )
                if source_index is not None:
                    # Concurrent compression can already have removed part of this snapshot.
                    if source_index < first_source:
                        continue
                    source_slot = review_slots[source_index - first_source]
                    source = message_metadata(current[source_slot])
                    previous = message_metadata(snapshot[source_index])
                    if any(key in previous and previous[key] != source.get(key) for key in sync_keys):
                        return ('failed', None, 'review_source_changed')
                    orig = snapshot[source_index]
                    archived = is_game_archive_tail_message(orig)
                    if archived != is_game_archive_tail_message(current[source_slot]):
                        return ('failed', None, 'review_source_changed')
                    if source_index in truncated_set:
                        # Oversized message was shown truncated to the review LLM: restore
                        # original full content verbatim instead of writing back a preview.
                        replacement = _copy_message_metadata(orig, message_metadata(orig))
                    else:
                        preserved_kwargs = _preserved_review_additional_kwargs(orig, replacement)
                        if preserved_kwargs:
                            replacement = _copy_message_metadata(
                                replacement,
                                message_metadata(replacement),
                                additional_kwargs=preserved_kwargs,
                            )
                    sync_metadata = {key: source[key] for key in sync_keys if key in source}
                    diary_key = diary_keys.pop(source_slot, None)
                    if diary_key is not None:
                        sync_metadata[recent_file.RECENT_IDEMPOTENCY_META_KEY] = diary_key
                    rep_meta = dict(message_metadata(replacement))
                    had_boundary = boundary_key in rep_meta
                    rep_meta.pop(boundary_key, None)
                    if archived or (is_avatar_action_note(current[source_slot]) and is_avatar_action_note(orig)):
                        sync_metadata["source"] = source["source"]
                    stripped_untrusted_game = False
                    validated_game = (
                        validate_playing_game(source.get(PLAYING_GAME_KEY))
                        if getattr(replacement, 'type', '') in ('human', 'user')
                        else None
                    )
                    if validated_game is not None:
                        canonical, alias = validated_game
                        sync_metadata[PLAYING_GAME_KEY] = {
                            'canonical': canonical,
                            'alias': alias,
                        }
                    elif PLAYING_GAME_KEY in rep_meta and source_index not in truncated_set:
                        rep_meta.pop(PLAYING_GAME_KEY, None)
                        stripped_untrusted_game = True
                    if sync_metadata or stripped_untrusted_game or had_boundary:
                        replacement = _copy_message_metadata(
                            replacement, {**rep_meta, **sync_metadata},
                        )
                else:
                    rep_meta = message_metadata(replacement)
                    if PLAYING_GAME_KEY in rep_meta or boundary_key in rep_meta:
                        cleaned_meta = {
                            k: v for k, v in rep_meta.items() if k not in (PLAYING_GAME_KEY, boundary_key)
                        }
                        replacement = _copy_message_metadata(replacement, cleaned_meta)
                retained.append(replacement)
                retained_sources.append(source_index)
            take_count = min(capacity, len(retained))
            if take_count == 0:
                return ('white', None, 'review sources no longer present')
            final_retained = retained[-take_count:]
            final_sources = retained_sources[-take_count:]
            restored_truncated = (
                sum(1 for source in final_sources if source in truncated_set)
                if truncated_set
                else 0
            )
            if truncated_set:
                unresolved_truncated_types = {
                    snapshot[idx].type
                    for idx in truncated_set
                    if idx >= first_source and idx not in final_sources
                }
                if any(
                    source is None and (
                        msg.type in unresolved_truncated_types
                        or (
                            msg.type not in original_marker_types
                            and _REVIEW_TRUNCATION_SEPARATOR in _review_message_content(msg)
                        )
                    )
                    for msg, source in zip(final_retained, final_sources, strict=True)
                ):
                    logger.warning(
                        f"[RecentReview] {lanlan_name}: 审阅结果含来源不明的截断消息，放弃本次审阅以防原消息受损"
                    )
                    return ('failed', None, 'unresolved_truncated_review_message')
            if range_holds_a_diary and any(source is None for source in final_sources):
                # Judged on what would actually be written, after the cut to
                # capacity. A message of unknown source in a range that held a
                # diary may be the diary, or a copy of it, without its key
                # (the keyed one may even be among those the cut dropped).
                # There is no telling, so nothing of this review is written.
                # Reported as a failure, not as a wasted review: a wasted one
                # may be retried at once, and the same history would get the
                # same answer and pay for the model again on every trigger.
                # A failure backs off and gives up on unchanged input.
                logger.info(f"[RecentReview] {lanlan_name}: 审阅结果里有来源不明的消息，范围内又有串门日记，放弃本次审阅")
                return ('failed', None, 'visit diary not traceable through review')

            # The review may rewrite or remove the very row a failed settlement
            # identified. Carry its marker through the same verified sources.
            pending, boundary_id, target = _prepare_boundary_rewrite_unlocked(file_path, current)
            if target is not None:
                _stamp_summary_boundary(current, boundary_id, target)
            if not _restore_review_boundaries(current, review_slots, first_source, final_retained, final_sources):
                return ('failed', None, 'ambiguous_review_boundary')

            # Keep the existing splice layout, but carry each retained message's own provenance.
            take_count = len(final_retained)
            review_slot_set = set(review_slots)
            replacement_slots = review_slots[-take_count:]
            replacements = dict(zip(
                replacement_slots,
                final_retained,
                strict=True,
            ))
            new_history = []
            patched_end = -1
            for index, message in enumerate(current):
                if index not in review_slot_set:
                    new_history.append(message)
                    continue
                replacement = replacements.get(index)
                if replacement is not None:
                    new_history.append(replacement)
                    patched_end = len(new_history) - 1

            # Fence follows wasted-review checks, matching pre-refactor placement after both early returns;
            # wasted review during maintenance still does not become failed.
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{lanlan_name}/recent.json",
            )
            recent_file.write_recent_payload_unlocked(
                file_path, messages_to_dict(new_history),
            )
            if boundary_id:
                recent_file.set_recent_pending_unlocked(file_path, pending)
            self._cache_history_view(file_path, lanlan_name, new_history, pending)

            # Anchor the persisted replacements, excluding interleaved theater capsules.
            reviewed_prefix = [
                message
                for message in new_history[:patched_end + 1]
                if not is_theater_memory_message(message)
            ]
            fp_messages = reviewed_prefix[-REVIEW_FINGERPRINT_K:]
            new_fingerprint = build_review_fingerprint(fp_messages, k=REVIEW_FINGERPRINT_K)
            detail = (
                f"cutoff_idx={cutoff_idx}, capacity={capacity}, "
                f"corrected={len(corrected_messages)}, take={take_count}, "
                f"history {len(current)}→{len(new_history)}"
            )
            if restored_truncated:
                detail += f", restored_truncated={restored_truncated}"
            return ('patched', new_fingerprint, detail)

    async def review_history(
        self,
        lanlan_name,
        snapshot=None,
        cancel_event=None,
        expected_generation=None,
    ):
        """
        Review the history, finding and fixing contradictions, redundancy,
        logical confusion, or repetition.

        Phase C redesign (snapshot + capacity-based replacement):
        - ``snapshot``: a copy of the history taken at spawn time (list of
          message objects). The LLM input uses the snapshot, not the current
          history — so while the review LLM runs, the user path can keep
          appending messages / triggering compression without interference.
        - On completion, fingerprint-match the snapshot's last K=3 entries to
          locate the cutoff position in the current history; walk back to get
          the capacity (consecutive match length); replace the consecutive
          ``capacity`` slots before the cutoff in the current history with the
          last ``min(capacity, len(corrected))`` entries of corrected; messages
          added after the cutoff stay untouched.
        - Cutoff not found (swallowed by compression / cleared by /new_dialog)
          → drop the whole batch = wasted review → the caller should set the
          fingerprint to None so the next review can start immediately.

        Returns:
            (str, list[dict] | None) tuple:
              ('patched', new_fingerprint) — patched and persisted;
                  new_fingerprint is the K-entry fingerprint of the review
                  region at the tail of the patched new_history, for the caller
                  to write into maint_state (it **must** use this new
                  fingerprint rather than ``build_review_fingerprint(snapshot)``
                  — the review may have rewritten any of the last K entries,
                  and the old fingerprint would never locate again in the new
                  history)
              ('white', None) — cutoff failed to match in the current history; batch dropped
              ('failed', None) — LLM failure / cancelled / empty history / malformed response
        """
        if expected_generation is None:
            file_path, admission_generation = self._capture_recent_operation_admission(
                lanlan_name,
            )
        else:
            file_path = expected_generation[0]
            admission_generation = expected_generation

        # Check cancellation.
        if cancel_event and cancel_event.is_set():
            _safe_print(f"⚠️ {lanlan_name} 的记忆整理被取消（启动前）")
            return ('failed', None)

        # Caller supplies snapshot captured at spawn; fall back to disk for legacy calls.
        if snapshot is None:
            try:
                snapshot = await asyncio.to_thread(
                    self._read_history_locked,
                    file_path,
                    lanlan_name,
                    admission_generation,
                )
            except recent_file.RecentFileDeletedError:
                return ('failed', None)

        # Apply the same fiction boundary to caller snapshots and legacy reads.
        # This filtered snapshot also defines the ordinary-message commit slots.
        snapshot = [message for message in snapshot if not is_theater_memory_message(message)]
        if not snapshot:
            _safe_print(f"{lanlan_name} 的历史记录为空，无需审阅")
            return ('failed', None)

        # Render snapshot into readable text for LLM with per-message token bounds
        # so a single pasted document cannot blow output limits and lock the breaker.
        # Any truncated entry is restored verbatim from snapshot on commit.
        name_mapping = self.name_mapping.copy()
        name_mapping['ai'] = lanlan_name

        def _build_review_inputs():
            parts = []
            rendered_list = []
            truncated_set: set[int] = set()
            for index, msg in enumerate(snapshot):
                if hasattr(msg, 'type') and msg.type in name_mapping:
                    role = name_mapping[msg.type]
                else:
                    role = "unknown"

                content, was_truncated = _render_review_message_content(msg)
                rendered_list.append(content)
                if was_truncated:
                    truncated_set.add(index)
                parts.append(f"[source_index={index}] {role}: {content}\n\n")
            return "".join(parts), rendered_list, truncated_set

        history_text, rendered_contents, truncated_indexes = await asyncio.to_thread(
            _build_review_inputs
        )

        # Check cancellation.
        if cancel_event and cancel_event.is_set():
            _safe_print(f"⚠️ {lanlan_name} 的记忆整理被取消（准备调用LLM前）")
            return ('failed', None)

        retries = 0
        max_retries = 3
        while retries < max_retries:
            # Character reuse / cloud import may replace identity after spawn before first LLM call or
            # during retry backoff. Commit gate protects disk only, not correction_tasks occupancy
            # and wasted LLM calls; check original admission token before each call
            # fail closed。
            if recent_file.capture_recent_generation(file_path) != admission_generation:
                return ('failed', None)
            try:
                # Review history with LLM.
                set_call_type("memory_review")
                prompt = (
                    # Codex P2: % formatting before .replace, or % in master_name
                    # becomes a format specifier and crashes five-argument `% (...)`.
                    (
                        get_history_review_prompt(
                            _detect_recent_prompt_language(
                                _review_prompt_locale_text(snapshot)
                            )
                        )
                        % (self.name_mapping['human'], name_mapping['ai'], history_text, self.name_mapping['human'], name_mapping['ai'])
                    )
                    .replace("{MASTER_NAME}", self.name_mapping['human'])
                )
                # Review budget exceeds shared guard; custom summary models with lower output limits may return
                # 400 before generation. Retry once at shared cap, preserving previously working configurations.
                review_cap = MEMORY_THINKING_OUTPUT_MAX_TOKENS
                review_llm = self._get_review_llm()
                try:
                    try:
                        response = await review_llm.ainvoke(prompt)  # noqa: LLM_INPUT_BUDGET  # review prompt built from RECENT_PER_MESSAGE_MAX_TOKENS-capped history.
                    except Exception as cap_error:
                        if not output_cap_rejected(cap_error):
                            raise
                        logger.info(
                            f"[RecentHistory] {lanlan_name} 记忆整理模型拒绝 {review_cap} 输出额度，"
                            f"改用 {LLM_OUTPUT_GUARD_MAX_TOKENS} 重试"
                        )
                        await aclose_quietly(review_llm, f"{lanlan_name} memory_review")
                        review_cap = LLM_OUTPUT_GUARD_MAX_TOKENS
                        review_llm = self._get_review_llm(review_cap)
                        response = await review_llm.ainvoke(prompt)  # noqa: LLM_INPUT_BUDGET  # same capped prompt, lower output cap.
                finally:
                    await aclose_quietly(review_llm, f"{lanlan_name} memory_review")

                # Check cancellation after LLM call.
                if cancel_event and cancel_event.is_set():
                    _safe_print(f"⚠️ {lanlan_name} 的记忆整理被取消（LLM调用后，保存前）")
                    return ('failed', None)

                if response_hit_output_limit(response, review_cap):
                    _safe_print(
                        f"⚠️ {lanlan_name} 的历史审阅输出达到 token 上限，本轮暂停解析"
                        f"（{describe_output(response)}）"
                    )
                    return ('output_exhausted', None)

                # Ensure response_content is a string and parse safely without truncating
                # embedded markdown code blocks inside JSON string values.
                response_content = str(response.content).strip()
                review_result = _parse_llm_json_response(response_content)

                if not (
                    isinstance(review_result, dict)
                    and 'explanation' in review_result
                    and isinstance(review_result.get('corrected_dialogue'), list)
                ):
                    _safe_print(f"❌ 审阅响应格式错误：{response_content}")
                    return ('failed', None)

                _safe_print(f"记忆整理结果：{review_result['explanation']}")

                # Convert corrected dialogue back to message format. Compression creates SystemMessage
                # summary memos; review should not create them, so discard to protect compression boundary.
                #
                # Normalize content at trust boundary: thinking models sometimes output
                # JSON content as list/dict instead of string. Existing
                # compress_history（[memory/recent.py:329-340](memory/recent.py:329)）
                # paths already handle it; review output is also generated and
                # untrusted, requiring normalization before recent-history write, or downstream recall /
                # prompt building / fingerprint content[:50] slicing receives nonstring
                # data and crashes.
                corrected_messages = []
                source_indexes = []
                for msg_data in review_result['corrected_dialogue']:
                    if not isinstance(msg_data, dict):
                        continue
                    role = msg_data.get('role', 'user')
                    content = msg_data.get('content', '')

                    # Normalize content to str.
                    if not isinstance(content, str):
                        if isinstance(content, list):
                            parts = []
                            for item in content:
                                if isinstance(item, dict):
                                    parts.append(item.get('text', '') or str(item))
                                else:
                                    parts.append(str(item))
                            content = '\n'.join(parts)
                        else:
                            content = str(content)

                    if role in ['system', 'system_message', name_mapping['system']]:
                        # Prompt <要点3> requires retaining/editing memo; filtering would
                        # waste that work, and capacity traversing head SystemMessage leaves this slot
                        # unfilled, making memo disappear on persistence (scenario D).
                        # Accept model system output only when snapshot already begins with SystemMessage,
                        # otherwise history is not compressed and should have no
                        # SystemMessage. Discard hallucinated system messages to avoid injecting false
                        # memos into uncompressed dialogue and polluting downstream.
                        if snapshot and isinstance(snapshot[0], SystemMessage):
                            corrected_messages.append(SystemMessage(content=content))
                        else:
                            continue
                    elif role in ['user', 'human', name_mapping['human']]:
                        corrected_messages.append(HumanMessage(content=content))
                    elif role in ['ai', 'assistant', name_mapping['ai']]:
                        corrected_messages.append(AIMessage(content=content))
                    else:
                        # Default to user message.
                        corrected_messages.append(HumanMessage(content=content))
                    source_index = msg_data.get('source_index')
                    # Keep "omitted" (None) apart from "malformed": a synced window rejects the
                    # latter, while an unsynced one treats it as an unknown source.
                    if 'source_index' in msg_data and type(source_index) is not int:
                        source_index = _MALFORMED_REVIEW_SOURCE
                    source_indexes.append(source_index)

                # Normalize SystemMessage position: if snapshot head is memo,
                # corrected_messages must begin with exactly one SystemMessage.
                # Handle three malformed model outputs:
                # (a) Missing entirely → fall back to snapshot[0].
                # (b) In middle → move to head.
                # (c) Multiple → keep first only.
                # Otherwise head memo boundary breaks, downstream prompt gets misplaced
                # system rows, and middle SystemMessage may even conflict with downstream compression's alien-stop
                # invariant.
                # Note: require nonempty corrected_messages; model empty list means
                # delete the entire range, handled as wasted review below by take_count == 0.
                # Adding snapshot[0] here bypasses that gate, wiping all dialogue
                # except memo.
                if (
                    corrected_messages
                    and snapshot
                    and isinstance(snapshot[0], SystemMessage)
                ):
                    pairs = list(zip(corrected_messages, source_indexes, strict=True))
                    sys_msgs = [pair for pair in pairs if isinstance(pair[0], SystemMessage)]
                    others = [pair for pair in pairs if not isinstance(pair[0], SystemMessage)]
                    if not others:
                        # Model returns only system without dialogue ≡ delete all dialogue,
                        # equivalent to empty list, requiring wasted review. Reset empty for take_count==0
                        # gate below; otherwise normalization inserts one SystemMessage,
                        # making length 1 bypass gate and erasing all dialogue except memo.
                        corrected_messages = []
                        source_indexes = []
                    else:
                        head = sys_msgs[0] if sys_msgs else (snapshot[0], 0)
                        head = (_with_memo_prefix(snapshot[0], head[0]), head[1])
                        corrected_messages = [message for message, _ in [head, *others]]
                        source_indexes = [source for _, source in [head, *others]]

                # ── Phase C: snapshot-based capacity for tail-aligned replacement ──
                # Read current → locate → splice → persist must share **one** critical section; previously
                # two awaits separated them, letting /cache batches arriving between review LLM completion
                # and persistence be overwritten entirely.
                try:
                    commit_status, new_fingerprint, detail = (
                        await _await_recent_mutation_to_completion(
                            self._commit_review_locked,
                            file_path,
                            lanlan_name,
                            snapshot,
                            corrected_messages,
                            admission_generation,
                            source_indexes,
                            rendered_contents,
                            truncated_indexes,
                        )
                    )
                except recent_file.RecentFileDeletedError:
                    return ('failed', None)
                if commit_status == 'white':
                    _safe_print(f"⚠️ {lanlan_name} {detail}（白 review，丢弃）")
                    return ('white', None)
                if commit_status != 'patched':
                    _safe_print(f"❌ {lanlan_name} review 提交失败：{detail}")
                    return ('failed', None)

                _safe_print(f"✅ {lanlan_name} 的记忆已修正：{detail}")
                return ('patched', new_fingerprint)

            except openai_retry_error_types() as e:
                logger.info(f"ℹ️ 捕获到 {type(e).__name__} 错误")
                retries += 1
                if retries >= max_retries:
                    _safe_print(f'❌ 记忆整理失败，已达到最大重试次数: {e}')
                    return ('failed', None)
                # Exponential backoff: 1, 2, 4 seconds.
                wait_time = 2 ** (retries - 1)
                _safe_print(f'⚠️ 遇到网络或429错误，等待 {wait_time} 秒后重试 (第 {retries}/{max_retries} 次)')
                await asyncio.sleep(wait_time)
                # Check cancellation.
                if cancel_event and cancel_event.is_set():
                    _safe_print(f"⚠️ {lanlan_name} 的记忆整理在重试等待期间被取消")
                    return ('failed', None)
            except Exception as e:
                logger.error(f"❌ 历史记录审阅失败：{e}")
                return ('failed', None)

        # If every retry fails.
        _safe_print(f"❌ {lanlan_name} 的记忆整理失败，已达到最大重试次数")
        return ('failed', None)
