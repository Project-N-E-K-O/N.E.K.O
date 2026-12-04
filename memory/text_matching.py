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
"""Shared script-aware tokenization and mention/echo matching helpers.

Single source of truth for full-width script detection, wide/spaced mention
matching (shared by persona/reflection sniffing and pinned facts), and
script-aware echo units (used by weekly behavior review).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from memory.stop_names import strip_stop_names

MENTION_MIN_WORD_CHARS = 4
MENTION_MIN_HITS = 2

# High-frequency 1-3 char English function words filtered out during the
# short-token fallback (only consulted when an entry has no wide bigrams and
# no >= 4-char spaced words, e.g. "Has a cat" or "I use an API").
_SHORT_SPACED_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "did",
    "do", "for", "get", "got", "had", "has", "he", "her", "him", "his",
    "how", "i", "if", "in", "is", "it", "its", "may", "me", "my", "no",
    "not", "now", "of", "off", "on", "one", "or", "our", "out", "own",
    "put", "run", "saw", "say", "see", "she", "so", "the", "to", "too",
    "try", "up", "us", "use", "was", "way", "we", "who", "why", "yes",
    "yet", "you",
})


def is_wide_char(ch: str) -> bool:
    """Return whether a character belongs to a full-width script (CJK, kana, hangul)."""
    return unicodedata.east_asian_width(ch) in ("W", "F")


def normalize_mention_text(
    text: str,
    stop_names: Sequence[str] | None = None,
) -> str:
    """Strip entity stop-names and apply NFKC + casefold normalization."""
    cleaned = strip_stop_names(text, list(stop_names)) if stop_names else text
    return unicodedata.normalize("NFKC", cleaned).casefold()


def extract_ordered_tokens(text_key: str) -> list[str]:
    """Split normalized text into ordered tokens separated at wide/non-wide seams."""
    tokens: list[str] = []
    for run in re.findall(r"\w+", text_key):
        piece = ""
        for ch in run + " ":
            if piece and (is_wide_char(ch) != is_wide_char(piece[-1]) or ch == " "):
                tokens.append(piece)
                piece = ""
            if ch != " ":
                piece += ch
    return tokens


def extract_spaced_words(text_key: str) -> set[str]:
    """Return the set of non-wide whole-word tokens in ``text_key``."""
    return {
        token for token in extract_ordered_tokens(text_key)
        if token and not is_wide_char(token[0])
    }


def extract_mention_keywords(
    text: str,
    stop_names: Sequence[str] | None = None,
    *,
    min_word_chars: int = MENTION_MIN_WORD_CHARS,
) -> set[str]:
    """Extract content pieces an AI reply must repeat to count as mentioning ``text``.

    Uses character bigrams for full-width scripts and whole words of at least
    ``min_word_chars`` characters for spaced scripts. When an entry contains
    only short spaced words (such as ``Has a cat`` or ``I use an API``), falls
    back to non-stopword spaced tokens of length >= 2 so short content words
    still count on whole-word boundaries.
    """
    tokens = extract_ordered_tokens(normalize_mention_text(text, stop_names))
    keywords: set[str] = set()
    for token in tokens:
        if is_wide_char(token[0]):
            keywords.update(token[i:i + 2] for i in range(len(token) - 1))
        elif len(token) >= min_word_chars:
            keywords.add(token)
    if keywords:
        return keywords
    return {
        token for token in tokens
        if not is_wide_char(token[0])
        and len(token) >= 2
        and token not in _SHORT_SPACED_STOPWORDS
    }


def contains_token_sequence(
    needle: Sequence[str],
    haystack: Sequence[str],
) -> bool:
    """Return whether ``needle`` occurs contiguously inside ``haystack``."""
    span = len(needle)
    if span == 0 or span > len(haystack):
        return False
    target = list(needle)
    return any(
        list(haystack[i:i + span]) == target
        for i in range(len(haystack) - span + 1)
    )


def matches_mention_keywords(
    keywords: set[str],
    reply_key: str,
    *,
    reply_words: set[str] | None = None,
    min_hits: int = MENTION_MIN_HITS,
) -> bool:
    """Return whether ``reply_key`` hits enough content pieces from ``keywords``.

    Wide-script bigrams match by substring; spaced-script keywords match whole
    words only so ``exam`` does not match inside ``example``.
    """
    if not keywords:
        return False
    words = reply_words
    hits = 0
    for keyword in keywords:
        if not keyword:
            continue
        if is_wide_char(keyword[0]):
            if keyword in reply_key:
                hits += 1
        else:
            if words is None:
                words = extract_spaced_words(reply_key)
            if keyword in words:
                hits += 1
    return hits >= min(min_hits, len(keywords))


def is_text_mentioned(
    entry_text: str,
    reply_text: str,
    stop_names: Sequence[str] | None = None,
    *,
    min_word_chars: int = MENTION_MIN_WORD_CHARS,
    min_hits: int = MENTION_MIN_HITS,
    reply_key: str | None = None,
    reply_words: set[str] | None = None,
    reply_tokens: list[str] | None = None,
) -> bool:
    """Return whether ``reply_text`` brings up ``entry_text``."""
    if not entry_text or not reply_text:
        return False
    r_key = (
        normalize_mention_text(reply_text, stop_names)
        if reply_key is None
        else reply_key
    )
    keywords = extract_mention_keywords(
        entry_text, stop_names=stop_names, min_word_chars=min_word_chars,
    )
    if keywords:
        return matches_mention_keywords(
            keywords, r_key, reply_words=reply_words, min_hits=min_hits,
        )
    # Stopword-only short phrase fallback (e.g. "I am not ok"): require a
    # contiguous whole-token phrase match of at least 2 tokens.
    entry_tokens = extract_ordered_tokens(
        normalize_mention_text(entry_text, stop_names),
    )
    if len(entry_tokens) < 2:
        return False
    r_tokens = (
        extract_ordered_tokens(r_key)
        if reply_tokens is None
        else reply_tokens
    )
    return contains_token_sequence(entry_tokens, r_tokens)


def script_echo_units(text: str) -> tuple[str, ...]:
    """Split text into script-aware units for non-spaced echo detection.

    Each full-width character counts as one unit while each contiguous
    non-wide alphanumeric run counts as one unit, preventing single Latin
    technical words (such as ``markdown``) from filling an 8-character CJK
    echo window.
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    units: list[str] = []
    buf: list[str] = []
    for ch in folded:
        if not ch.isalnum():
            if buf:
                units.append("".join(buf))
                buf.clear()
            continue
        if is_wide_char(ch):
            if buf:
                units.append("".join(buf))
                buf.clear()
            units.append(ch)
        else:
            buf.append(ch)
    if buf:
        units.append("".join(buf))
    return tuple(units)


def non_wide_echo_spans(
    units: Sequence[str],
    min_chars: int,
) -> set[tuple[str, ...]]:
    """Extract minimal contiguous spans of >=2 non-wide units reaching ``min_chars``.

    Used in non-spaced sessions to catch copied multi-word Latin catchphrases
    (such as ``goodnight sweetie`` or ``I completely understand you``) inside
    longer replies while never firing on a single technical word like
    ``markdown``.
    """
    spans: set[tuple[str, ...]] = set()
    run: list[str] = []

    def _flush() -> None:
        n = len(run)
        if n >= 2:
            for start in range(n - 1):
                chars = len(run[start])
                for end in range(start + 1, n):
                    chars += len(run[end])
                    if chars >= min_chars:
                        spans.add(tuple(run[start : end + 1]))
                        break
        run.clear()

    for unit in units:
        if unit and not is_wide_char(unit[0]):
            run.append(unit)
        else:
            _flush()
    _flush()
    return spans
