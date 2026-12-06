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

"""
Token counting helpers for memory-evidence render budget (RFC §3.6.6).

Why a dedicated module:
- `tiktoken.get_encoding(...)` reads ~1.5 MB encoding files from disk on
  first call. We cache the resulting `Encoding` instance per encoding name
  so subsequent calls (~thousands per render) are pure CPU.
- `Encoding.encode` releases the GIL inside the Rust core (tiktoken 0.5+),
  but the FastAPI event loop still stalls if we call it directly from a
  coroutine. The async twin (`acount_tokens`) hops to `asyncio.to_thread`
  to keep the loop responsive.
- Packaging products (Nuitka / PyInstaller) sometimes ship without the
  `o200k_base.tiktoken` data file. The first time we fall back to a
  heuristic counter we emit a single warning so operators notice — RFC §8
  S13 mandates "no silent heuristic fallback in shipped binaries".
"""
from __future__ import annotations

import asyncio
import logging
import math
import threading
import unicodedata

from config import PERSONA_RENDER_ENCODING
logger = logging.getLogger(__name__)

# Encoder cache keyed by encoding name (e.g. "o200k_base"). Values are
# either the loaded `tiktoken.Encoding` instance or `None` if loading
# failed permanently — caching the failure avoids retrying disk IO on
# every render.
_ENCODERS: dict = {}
_ENCODER_LOCK = threading.Lock()
_MISSING = object()

# One-shot warning latch (per process). Set on the first heuristic
# fallback so we don't spam the log on subsequent calls.
_FALLBACK_WARNED = False

# Bump this string whenever the heuristic formula in
# `_count_tokens_heuristic` changes — the persona/reflection token-count
# cache keys off `tokenizer_identity()`, and a formula change must
# invalidate old heuristic-cached counts. tiktoken identity is keyed by
# the `tiktoken:<encoding>` pair, which already changes automatically if
# someone flips PERSONA_RENDER_ENCODING.
_HEURISTIC_VERSION = "v2"


def _get_encoder(encoding: str, *, cache_failure: bool = True):
    """Return the cached `tiktoken.Encoding` for `encoding`, or `None`
    if tiktoken / the data file is unavailable. Emits a one-shot warning
    on the first failure so packaging issues surface in logs.

    When ``cache_failure`` is False (background startup warmup), exceptions
    are re-raised without caching ``None`` or tripping ``_FALLBACK_WARNED``
    so a transient boot-time network error cannot lock the process into
    heuristic fallback permanently.
    """
    global _FALLBACK_WARNED
    cached = _ENCODERS.get(encoding, _MISSING)
    if cached is not _MISSING:
        return cached
    with _ENCODER_LOCK:
        cached = _ENCODERS.get(encoding, _MISSING)
        if cached is not _MISSING:
            return cached
        try:
            import tiktoken
            try:
                enc = tiktoken.get_encoding(encoding)
            except FileExistsError:
                # On Windows, tiktoken's read_file_cached uses os.rename(tmp, cache_path)
                # and re-raises FileExistsError when TIKTOKEN_CACHE_DIR is explicitly set
                # and a concurrent process finishes writing the same blob first. The cache
                # file now exists on disk, so one retry loads it cleanly.
                enc = tiktoken.get_encoding(encoding)
            _ENCODERS[encoding] = enc
            return enc
        except Exception as e:  # noqa: BLE001 — any failure → fallback path
            if not cache_failure:
                raise
            # Cache the failure so we don't retry per-call. ``None`` is a
            # legal sentinel here because the caller treats it as "use
            # heuristic".
            _ENCODERS[encoding] = None
            if not _FALLBACK_WARNED:
                logger.warning(
                    "tiktoken 不可用 (%s)，降级到启发式 token 计数；如果这是"
                    "打包产物，请检查 Nuitka/PyInstaller 配置是否包含 tiktoken "
                    "encoding 文件",
                    e,
                )
                _FALLBACK_WARNED = True
            return None


def _count_tokens_heuristic(text: str) -> int:
    """Cheap character-class fallback when tiktoken is unavailable.

    The constants are chosen to **over-estimate** rather than under: the
    render budget is a soft cap and rendering a few entries less is
    preferable to silently exceeding the model context window.

    Every character is weighted by its UTF-8 byte length. The tokenizer's
    byte-level fallback vocabulary means this is a conservative upper bound:
    merges can reduce token count, but cannot require more tokens than input
    bytes. This intentionally favors safety over prompt utilization in the
    exceptional no-tiktoken mode.
    """
    if not text:
        # Empty stays 0 — both for math sanity and because callers
        # (count_tokens / acount_tokens) already short-circuit empty.
        # Defensive double-check kept here so direct callers of the
        # heuristic (tests, future callsites) get the same contract.
        return 0
    # Floor of 1 for non-empty text: int() truncated short latin strings
    # (e.g. "ok" → 0.5 → 0), which made score-trim treat them as free
    # and bypass the budget. ceil + clamp avoids that without
    # under-counting longer text.
    return max(1, math.ceil(sum(_heuristic_char_weight(c) for c in text)))


def _heuristic_char_weight(char: str) -> float:
    return float(len(char.encode("utf-8", errors="surrogatepass")))


def count_tokens(text: str, encoding: str = PERSONA_RENDER_ENCODING) -> int:
    """Synchronous token count. Used by tests and migration scripts.

    Production render path uses `acount_tokens` to keep the event loop
    responsive — see module docstring.
    """
    if not text:
        return 0
    enc = _get_encoder(encoding)
    if enc is None:
        return _count_tokens_heuristic(text)
    return len(enc.encode(text, disallowed_special=()))


async def acount_tokens(
    text: str, encoding: str = PERSONA_RENDER_ENCODING,
) -> int:
    """Async twin of `count_tokens` — runs the (Rust-backed but
    GIL-stalling-from-the-loop's-POV) encode in a worker thread."""
    if not text:
        return 0
    return await asyncio.to_thread(count_tokens, text, encoding)


def _trim_incomplete_utf8_suffix(raw_bytes: bytes) -> bytes:
    """Drop a trailing incomplete multi-byte UTF-8 sequence from a valid UTF-8 prefix."""
    end = len(raw_bytes)
    if end == 0:
        return raw_bytes
    lead = end - 1
    while lead > 0 and (raw_bytes[lead] & 0xC0) == 0x80:
        lead -= 1
    b = raw_bytes[lead]
    if b < 0x80:
        expected = 1
    elif (b & 0xE0) == 0xC0:
        expected = 2
    elif (b & 0xF0) == 0xE0:
        expected = 3
    elif (b & 0xF8) == 0xF0:
        expected = 4
    else:
        return raw_bytes[:lead]
    if end - lead < expected:
        return raw_bytes[:lead]
    return raw_bytes


def _trim_leading_utf8_continuations(raw_bytes: bytes) -> bytes:
    """Drop leading UTF-8 continuation bytes (10xxxxxx) from a valid UTF-8 suffix."""
    start = 0
    while start < len(raw_bytes) and (raw_bytes[start] & 0xC0) == 0x80:
        start += 1
    return raw_bytes[start:]


def _decode_prefix_tokens(enc, head_tokens: list[int], max_tokens: int, text: str) -> str:
    """Decode a leading BPE token slice on a clean UTF-8 code-point boundary."""
    if not head_tokens or max_tokens <= 0:
        return ""
    decode_bytes = getattr(enc, "decode_bytes", None)
    if callable(decode_bytes):
        raw_bytes = decode_bytes(head_tokens)
        if isinstance(raw_bytes, (bytes, bytearray)):
            raw_bytes = bytes(raw_bytes)
            trimmed = _trim_incomplete_utf8_suffix(raw_bytes)
            decoded = trimmed.decode("utf-8", errors="replace")
            if len(trimmed) < len(raw_bytes) and decoded and len(enc.encode(decoded, disallowed_special=())) > max_tokens:
                for drop in range(1, len(head_tokens) + 1):
                    sub_raw = bytes(decode_bytes(head_tokens[:-drop]))
                    sub_trimmed = _trim_incomplete_utf8_suffix(sub_raw)
                    decoded = sub_trimmed.decode("utf-8", errors="replace")
                    if not decoded or len(enc.encode(decoded, disallowed_special=())) <= max_tokens:
                        break
            return decoded
    decoded = enc.decode(head_tokens)
    while decoded.endswith("\ufffd") and not text.startswith(decoded):
        decoded = decoded[:-1]
    return decoded


def _decode_suffix_tokens(enc, tail_tokens: list[int], max_tokens: int, text: str) -> str:
    """Decode a trailing BPE token slice on a clean UTF-8 code-point boundary."""
    if not tail_tokens or max_tokens <= 0:
        return ""
    decode_bytes = getattr(enc, "decode_bytes", None)
    if callable(decode_bytes):
        raw_bytes = decode_bytes(tail_tokens)
        if isinstance(raw_bytes, (bytes, bytearray)):
            raw_bytes = bytes(raw_bytes)
            trimmed = _trim_leading_utf8_continuations(raw_bytes)
            decoded = trimmed.decode("utf-8", errors="replace")
            if len(trimmed) < len(raw_bytes) and decoded and len(enc.encode(decoded, disallowed_special=())) > max_tokens:
                for drop in range(1, len(tail_tokens) + 1):
                    sub_raw = bytes(decode_bytes(tail_tokens[drop:]))
                    sub_trimmed = _trim_leading_utf8_continuations(sub_raw)
                    decoded = sub_trimmed.decode("utf-8", errors="replace")
                    if not decoded or len(enc.encode(decoded, disallowed_special=())) <= max_tokens:
                        break
            return decoded
    decoded = enc.decode(tail_tokens)
    while decoded.startswith("\ufffd") and not text.endswith(decoded):
        decoded = decoded[1:]
    return decoded


def truncate_to_tokens(
    text: str,
    max_tokens: int,
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Return ``text`` truncated to at most ``max_tokens`` tokens.

    If ``text`` already fits, it is returned unchanged. Otherwise the
    tiktoken-encoded token sequence is sliced and decoded back on a complete
    UTF-8 code-point boundary so multi-byte CJK/emoji characters never emit
    trailing U+FFFD replacement characters.

    Heuristic fallback: when tiktoken is unavailable, we under-estimate
    `max_tokens` worth of chars by inverting the same per-class density
    used in `_count_tokens_heuristic`, scanning prefix characters until
    the running token estimate hits the cap. We never over-count; if the
    heuristic mis-classifies the budget will be slightly tighter than
    intended, never looser.
    """
    if not text or max_tokens <= 0:
        return "" if max_tokens <= 0 else text
    # Every byte-level BPE token covers at least one UTF-8 byte (and every
    # Unicode code point encodes to at least one UTF-8 byte), so check char
    # length first to avoid encoding long inputs just to reject them.
    if len(text) <= max_tokens and len(text.encode("utf-8", errors="surrogatepass")) <= max_tokens:
        return text
    enc = _get_encoder(encoding)
    if enc is None:
        return _truncate_to_tokens_heuristic(text, max_tokens)
    tokens = enc.encode(text, disallowed_special=())
    if len(tokens) <= max_tokens:
        return text
    return _decode_prefix_tokens(enc, tokens[:max_tokens], max_tokens, text)


async def atruncate_to_tokens(
    text: str,
    max_tokens: int,
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Async twin of `truncate_to_tokens` — see module docstring for why
    the encode hop into a worker thread matters on the FastAPI loop."""
    if not text or max_tokens <= 0:
        return "" if max_tokens <= 0 else text
    return await asyncio.to_thread(truncate_to_tokens, text, max_tokens, encoding)


def truncate_tail_tokens(
    text: str,
    max_tokens: int,
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Return the trailing suffix of ``text`` within ``max_tokens`` tokens.

    If ``text`` already fits, it is returned unchanged. Otherwise keeps the
    newest trailing tokens rather than the oldest prefix — useful for
    chronological summaries or logs where recent context carries the highest
    weight. Heuristic fallback mirrors ``_truncate_to_tokens_heuristic`` in
    reverse so it never over-admits past ``max_tokens``.
    """
    if not text or max_tokens <= 0:
        return "" if max_tokens <= 0 else text
    if len(text) <= max_tokens and len(text.encode("utf-8", errors="surrogatepass")) <= max_tokens:
        return text
    enc = _get_encoder(encoding)
    if enc is None:
        return _truncate_tail_to_tokens_heuristic(text, max_tokens)
    tokens = enc.encode(text, disallowed_special=())
    if len(tokens) <= max_tokens:
        return text
    return _decode_suffix_tokens(enc, tokens[-max_tokens:], max_tokens, text)


async def atruncate_tail_tokens(
    text: str,
    max_tokens: int,
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Async twin of ``truncate_tail_tokens``."""
    if not text or max_tokens <= 0:
        return "" if max_tokens <= 0 else text
    return await asyncio.to_thread(truncate_tail_tokens, text, max_tokens, encoding)


def take_lines_within_token_budget(
    lines: list[str],
    max_tokens: int,
    encoding: str = PERSONA_RENDER_ENCODING,
    separator: str = "\n",
) -> tuple[list[str], int]:
    """Greedy prefix of ``lines`` whose token sum stays within budget.

    Returns ``(kept, dropped_count)``. The budget covers what the caller
    will actually emit — ``separator.join(kept)`` — so the joiner is
    charged too. Counting bare lines undercounts by one token per gap
    (a newline usually costs one; occasionally BPE merges it into the
    neighbouring text and it is free, which is the safe direction). Small,
    but budgets that quietly run over are how this whole area got its
    reputation: pass the separator you are going to join with.

    Always keeps the first line even when it alone exceeds the budget, so
    a caller that ranked its input by relevance still emits its single
    best item instead of an empty block (same forward-progress rule as
    ``main_logic.core.callback_render._select_callbacks_within_token_budget``);
    per-item truncation is the caller's job and is what actually bounds
    that first line.

    Prefix, not skip-and-continue: unlike the persona score-trim, the
    callers here hand over a relevance-ranked list where a line that does
    not fit means the budget is spent, and letting a shorter lower-ranked
    line jump the queue would reorder recall results by length.

    Shared by the two recall renderers (the QQ plugin's
    ``render_relevant_memory`` and the main app's ``recall_memory`` tool
    handler) so their budgets cannot drift apart.
    """
    separator_cost = count_tokens(separator, encoding)
    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        cost = count_tokens(line, encoding) + (separator_cost if kept else 0)
        if kept and used + cost > max_tokens:
            return kept, len(lines) - index
        kept.append(line)
        used += cost
    return kept, 0


_SENTENCE_END_CHARS = '.!?。！？…\n'
"""Sentence-final terminators for `truncate_to_last_sentence_end`. Commas
and other mid-sentence punctuation are intentionally excluded — keeping
text up to a comma would leave the prefix mid-thought; we'd rather drop
the whole partial sentence than ship a half-finished clause. Newline is
included so paragraph-level cuts are also valid sentence boundaries."""


def truncate_to_last_sentence_end(text: str) -> str:
    """Return the prefix of ``text`` up to and including the last
    sentence-terminating punctuation mark (one of ``_SENTENCE_END_CHARS``).

    Returns the original ``text`` unchanged if it already ends with a
    sentence terminator. Returns ``""`` if no terminator is present
    (caller should fall through to the discarded-overflow UX).

    Use case: token-cap (``max_completion_tokens``) truncation can chop
    LLM output mid-sentence. Apply this helper after the cap to reset
    the boundary to the last clean sentence end.
    """
    if not text:
        return text
    if text[-1] in _SENTENCE_END_CHARS:
        return text
    last = max((text.rfind(ch) for ch in _SENTENCE_END_CHARS), default=-1)
    if last < 0:
        return ""
    return text[:last + 1]


# Where `truncate_to_tokens_at_boundary` may end a shortened line. Wide-script
# marks count wherever they stand; ASCII ones only before whitespace, so
# "3.5" is never read as a sentence end (nor "a.m." or "Dr.", see
# _period_continues_sentence).
_WIDE_SENTENCE_ENDS = "。！？…\n"
_WIDE_CLAUSE_BREAKS = "，、；："
_ASCII_SENTENCE_ENDS = ".!?"
_ASCII_CLAUSE_BREAKS = ",;:"
_TRAILING_BREAK_CHARS = " \t,;:，、；："
# A boundary keeping less than this share of what fits is not worth the loss:
# the line is cut at the cap instead (and marked).
_BOUNDARY_MIN_KEEP = 0.5
_CUT_MARK = "…"


_INTRA_WORD_CHARS = "'’"
# Titles that end in a period without ending the sentence ("Dr. Wang");
# a single capital letter (an initial, "J. Smith") counts the same way.
_TITLE_ABBREVIATIONS = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "st", "jr", "sr", "sra", "srta", "dra", "mt", "vs",
})


def _is_wide_char(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _is_hangul(ch: str) -> bool:
    code = ord(ch)
    return (
        0xAC00 <= code <= 0xD7A3      # syllables
        or 0x1100 <= code <= 0x11FF   # jamo
        or 0x3130 <= code <= 0x318F   # compatibility jamo
        or 0xA960 <= code <= 0xA97F   # jamo extended-A
        or 0xD7B0 <= code <= 0xD7FF   # jamo extended-B
    )


def _is_spaced_word_char(ch: str) -> bool:
    """A letter or digit of a script written with spaces between words.

    Wide characters are excluded (CJK text may be cut anywhere) except
    Hangul, which is wide but spaced. An apostrophe inside a word
    ("doesn't") belongs to the word.
    """
    if ch in _INTRA_WORD_CHARS:
        return True
    return ch.isalnum() and (not _is_wide_char(ch) or _is_hangul(ch))


def _period_continues_sentence(text: str, i: int) -> bool:
    """Whether the period at ``text[i]`` sits inside a sentence.

    True before a lowercase word ("a.m. today") and after a title or an
    initial ("Dr. Wang", "J. Smith").
    """
    if text[i + 1:].lstrip()[:1].islower():
        return True
    start = i
    while start > 0 and text[start - 1].isalpha():
        start -= 1
    word = text[start:i]
    return (len(word) == 1 and word.isupper()) or word.lower() in _TITLE_ABBREVIATIONS


def _boundary_cut(head: str, text: str) -> tuple[str, bool]:
    """Where a token-capped prefix ``head`` of ``text`` should end.

    Returns ``(body, ends_sentence)``: the latest sentence end in ``head``,
    else its latest clause break (the mark dropped), else, when the cap
    splits a word of a spaced script, its latest space. Boundaries in the
    first half of ``head`` are ignored, and without a usable one ``head``
    itself is the body.
    """
    floor = len(head) * _BOUNDARY_MIN_KEEP
    clause_at = -1
    for i in range(len(head) - 1, -1, -1):
        if i + 1 < floor:
            break
        ch = head[i]
        before_space = i + 1 < len(text) and text[i + 1].isspace()
        if ch in _WIDE_SENTENCE_ENDS or (
            ch in _ASCII_SENTENCE_ENDS and before_space
            and not (ch == "." and _period_continues_sentence(text, i))
        ):
            return head[:i + 1].rstrip(), True
        if clause_at < 0 and (
            ch in _WIDE_CLAUSE_BREAKS or (ch in _ASCII_CLAUSE_BREAKS and before_space)
        ):
            clause_at = i
    if clause_at >= 0:
        return head[:clause_at].rstrip(_TRAILING_BREAK_CHARS), False
    end = len(head)
    splits_word = (
        0 < end < len(text)
        and _is_spaced_word_char(head[-1]) and _is_spaced_word_char(text[end])
    )
    if splits_word:
        space_at = head.rfind(" ")
        if space_at >= floor:
            return head[:space_at].rstrip(_TRAILING_BREAK_CHARS), False
    return head.rstrip(_TRAILING_BREAK_CHARS), False


def truncate_to_tokens_at_boundary(
    text: str,
    max_tokens: int,
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Cap ``text`` at ``max_tokens`` without leaving half a sentence.

    Text that fits comes back unchanged. Otherwise the cut moves back to the
    last sentence end inside the cap; failing that, to the last clause break
    (comma, semicolon, enumeration comma) or, when the cap splits a word of
    a spaced script, to the last space; failing that it stays at the cap.
    Any cut that does not end a sentence is marked with an ellipsis, so a
    reader (or a model) can tell the line was shortened. Mark included, the
    result never exceeds ``max_tokens``.

    For stored or rendered lines a model reads as statements (profile
    entries, say); plain ``truncate_to_tokens`` remains the tool for raw
    material where a clean edge does not matter.
    """
    if not text or max_tokens <= 0:
        return "" if max_tokens <= 0 else text
    if truncate_to_tokens(text, max_tokens, encoding) == text:
        return text
    mark_cost = count_tokens(_CUT_MARK, encoding)
    if max_tokens <= mark_cost:
        return truncate_to_tokens(text, max_tokens, encoding)
    head = truncate_to_tokens(text, max_tokens - mark_cost, encoding)
    body, ends_sentence = _boundary_cut(head, text)
    result = body if ends_sentence else f"{body}{_CUT_MARK}"
    # BPE may merge differently at the new edge: check, never assume.
    while body and count_tokens(result, encoding) > max_tokens:
        body = truncate_to_tokens(
            body, count_tokens(body, encoding) - 1, encoding,
        ).rstrip(_TRAILING_BREAK_CHARS)
        result = f"{body}{_CUT_MARK}" if body else ""
    return result or truncate_to_tokens(text, max_tokens, encoding)


def truncate_head_tail_tokens(
    text: str,
    head_tokens: int,
    tail_tokens: int,
    *,
    separator: str = "…[省略中段]…",
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Truncate ``text`` keeping head/tail tokens, joined by ``separator``.

    Use case: long user / assistant messages where both opening context
    (greeting / topic) and closing intent (question / conclusion) carry
    semantic weight and a plain ``[:N]`` cut would drop the most important
    half. If ``text`` already fits within ``head_tokens + tail_tokens``,
    it is returned unchanged.

    Token budget semantics: the returned string's total token count is
    guaranteed ``≤ head_tokens + tail_tokens``. The separator is paid for
    out of the head/tail allocation (head shrinks first, then tail) so
    callers passing ``head=tail=N`` can trust the output never exceeds
    ``2N`` tokens — earlier behaviour silently let ``count_tokens(separator)``
    leak past the budget.

    Negative arguments are clamped to 0 so misconfiguration can't bypass
    the budget by passing a sentinel like ``-1``.
    """
    if not text:
        return text
    head_tokens = max(0, head_tokens)
    tail_tokens = max(0, tail_tokens)
    total = head_tokens + tail_tokens
    if total <= 0:
        return ""
    if len(text) <= total and len(text.encode("utf-8", errors="surrogatepass")) <= total:
        return text
    enc = _get_encoder(encoding)
    tokens = None
    if enc is None:
        if _count_tokens_heuristic(text) <= total:
            return text
    else:
        tokens = enc.encode(text, disallowed_special=())
        if len(tokens) <= total:
            return text
    # Reserve room for the separator out of head/tail so the final
    # `head + sep + tail` never exceeds `total`. Bias the deduction
    # toward `head` first (head_alloc shrinks first, then tail) — keeps
    # tail (last sentence / question) intact when budgets are tight.
    if separator:
        sep_tokens = (
            _count_tokens_heuristic(separator)
            if enc is None
            else len(enc.encode(separator, disallowed_special=()))
        )
    else:
        sep_tokens = 0
    if sep_tokens >= total:
        # Pathological: budget can't even fit the separator. Degrade to
        # a plain head-only truncation (better than returning sep alone).
        return truncate_to_tokens(text, total, encoding)
    head_alloc = max(0, head_tokens - sep_tokens)
    tail_alloc = tail_tokens
    if head_alloc + tail_alloc + sep_tokens > total:
        # Sanity: head_alloc was already shaved; if rounding misbehaved
        # take the rest from tail.
        tail_alloc = max(0, total - head_alloc - sep_tokens)
    if enc is None:
        # Heuristic fallback: cut by char position using same weighting
        # as `_count_tokens_heuristic`. Approximate but bounded.
        head_str = _truncate_to_tokens_heuristic(text, head_alloc) if head_alloc else ""
        # For tail, scan from the end using the same logic. The for/else
        # covers both branches: if the budget is exceeded mid-scan we set
        # cut_idx via the break path; if the entire string fits within
        # tail_alloc (rare here since we already returned early when
        # text fits in head+tail) the else clause sets cut_idx = 0.
        if tail_alloc <= 0:
            tail_str = ""
        else:
            running = 0.0
            for i in range(len(text) - 1, -1, -1):
                weight = _heuristic_char_weight(text[i])
                if math.ceil(running + weight) > tail_alloc:
                    cut_idx = i + 1
                    break
                running += weight
            else:
                cut_idx = 0
            tail_str = text[cut_idx:]
        if not head_str and not tail_str:
            return truncate_to_tokens(text, total, encoding) or separator
        return f"{head_str}{separator}{tail_str}"
    assert tokens is not None
    head_tok = tokens[:head_alloc] if head_alloc else []
    tail_tok = tokens[-tail_alloc:] if tail_alloc > 0 else []
    head_str = _decode_prefix_tokens(enc, head_tok, head_alloc, text) if head_tok else ""
    tail_str = _decode_suffix_tokens(enc, tail_tok, tail_alloc, text) if tail_tok else ""
    if not head_str and not tail_str:
        return truncate_to_tokens(text, total, encoding) or separator
    return f"{head_str}{separator}{tail_str}"


async def atruncate_head_tail_tokens(
    text: str,
    head_tokens: int,
    tail_tokens: int,
    *,
    separator: str = "…[省略中段]…",
    encoding: str = PERSONA_RENDER_ENCODING,
) -> str:
    """Async twin of `truncate_head_tail_tokens`."""
    if not text:
        return text
    return await asyncio.to_thread(
        truncate_head_tail_tokens,
        text,
        head_tokens,
        tail_tokens,
        separator=separator,
        encoding=encoding,
    )


def _truncate_to_tokens_heuristic(text: str, max_tokens: int) -> str:
    """Heuristic prefix scan that mirrors `_count_tokens_heuristic`'s
    character-class weighting. Walks the string once and stops just before
    the running estimate would exceed `max_tokens`."""
    running = 0.0
    for i, c in enumerate(text):
        weight = _heuristic_char_weight(c)
        if math.ceil(running + weight) > max_tokens:
            return text[:i]
        running += weight
    return text


def _truncate_tail_to_tokens_heuristic(text: str, max_tokens: int) -> str:
    """Heuristic suffix scan mirroring ``_truncate_to_tokens_heuristic`` from the end."""
    running = 0.0
    for i in range(len(text) - 1, -1, -1):
        weight = _heuristic_char_weight(text[i])
        if math.ceil(running + weight) > max_tokens:
            return text[i + 1:]
        running += weight
    return text


def tokenizer_identity(encoding: str = PERSONA_RENDER_ENCODING) -> str:
    """Short fingerprint of the counter that `count_tokens` currently
    uses, for use as part of a cache key.

    Returns:
        - ``"tiktoken:<encoding>"`` when the real tiktoken encoder is
          loaded (or can be loaded on first call and cached)
        - ``"heuristic:<version>"`` when we're running the character-
          class fallback (tiktoken missing, encoding data file missing,
          etc. — same conditions as `_get_encoder` returning None)

    The key is bucketed per `encoding` so a deployment that changes
    ``PERSONA_RENDER_ENCODING`` also invalidates the old cache
    automatically. The heuristic version string is bumped whenever
    `_count_tokens_heuristic`'s formula changes.

    Cheap: piggybacks on the `_ENCODERS` cache, so after the first
    call it's a single dict lookup.
    """
    enc = _get_encoder(encoding)
    if enc is None:
        return f"heuristic:{_HEURISTIC_VERSION}"
    return f"tiktoken:{encoding}"


def _reset_fallback_warned_for_tests() -> None:
    """Test-only helper: reset the one-shot warning latch so each test can
    assert the warning fires on first heuristic use without leaking state.
    Not part of the public API."""
    global _FALLBACK_WARNED
    with _ENCODER_LOCK:
        _FALLBACK_WARNED = False
        _ENCODERS.clear()


def __getattr__(name: str) -> object:
    """Lazily warm the default tiktoken encoding for background startup warmup."""
    if name == "DEFAULT_ENCODER":
        return _get_encoder(PERSONA_RENDER_ENCODING, cache_failure=False)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
