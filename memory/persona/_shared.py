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
"""Shared persona constants and text matching helpers."""

from __future__ import annotations

import re
import unicodedata

from memory.stop_names import strip_stop_names
from utils.logger_config import get_module_logger


logger = get_module_logger("memory.persona", "Memory")

SUPPRESS_MENTION_LIMIT = 2
SUPPRESS_WINDOW_HOURS = 5
SUPPRESS_COOLDOWN_HOURS = 5
SIMILARITY_THRESHOLD = 0.6
AUTO_CONFIRM_DAYS = 3

_MENTION_MIN_WORD_CHARS = 4
_MENTION_MIN_HITS = 2

_SPLIT_RE = re.compile(
    r'[，。、！？；：\u201c\u201d\u2018\u2019（）()\[\]{}<>《》【】\s,.!?;:\-\u2014\u2026\xb7\u3000]+'
)


def _extract_keywords(text: str, stop_names: list[str] | None = None) -> set[str]:
    """Extract keywords and n-grams from CJK and Latin text."""
    if stop_names:
        text = strip_stop_names(text, stop_names)
    segments = _SPLIT_RE.split(text)
    keywords: set[str] = set()

    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        # Keep the ASCII fast path and CJK-ratio threshold below consistent with
        # hybrid_recall._tokenize; update both together.
        if seg.isascii():
            if len(seg) >= 2:
                keywords.add(seg)
            continue
        cjk_count = sum(
            1 for ch in seg
            if '\u4e00' <= ch <= '\u9fff'
            or '\u3040' <= ch <= '\u30ff'
            or '\uac00' <= ch <= '\ud7af'
        )
        if cjk_count > len(seg) / 2:
            for n in (2, 3):
                for i in range(len(seg) - n + 1):
                    keywords.add(seg[i:i + n])
        elif len(seg) >= 2:
            keywords.add(seg)

    return keywords


def _is_wide_char(ch: str) -> bool:
    """Return whether a character belongs to a full-width script (CJK, kana, hangul)."""
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _extract_mention_pieces(
    text: str,
    stop_names: list[str] | None = None,
) -> tuple[set[str], set[str]]:
    """Extract wide-script bigrams and spaced whole words for mention matching."""
    cleaned = (strip_stop_names(text, stop_names) if stop_names else text).casefold()
    wide_pieces: set[str] = set()
    spaced_words: set[str] = set()
    for run in re.findall(r"\w+", cleaned):
        piece = ""
        for ch in run + " ":
            if piece and (_is_wide_char(ch) != _is_wide_char(piece[-1]) or ch == " "):
                if _is_wide_char(piece[-1]):
                    wide_pieces.update(piece[i:i + 2] for i in range(len(piece) - 1))
                elif len(piece) >= _MENTION_MIN_WORD_CHARS:
                    spaced_words.add(piece)
                piece = ""
            if ch != " ":
                piece += ch
    return wide_pieces, spaced_words


def _extract_spaced_words(text_key: str) -> set[str]:
    """Extract all non-wide whole-word tokens from a normalized haystack."""
    words: set[str] = set()
    for run in re.findall(r"\w+", text_key):
        piece = ""
        for ch in run + " ":
            if piece and (_is_wide_char(ch) != _is_wide_char(piece[-1]) or ch == " "):
                if not _is_wide_char(piece[-1]):
                    words.add(piece)
                piece = ""
            if ch != " ":
                piece += ch
    return words


def _extract_ordered_tokens(text_key: str) -> list[str]:
    """Split a normalized text into ordered wide/non-wide word tokens."""
    tokens: list[str] = []
    for run in re.findall(r"\w+", text_key):
        piece = ""
        for ch in run + " ":
            if piece and (_is_wide_char(ch) != _is_wide_char(piece[-1]) or ch == " "):
                tokens.append(piece)
                piece = ""
            if ch != " ":
                piece += ch
    return tokens


def _contains_token_sequence(needle: list[str], haystack: list[str]) -> bool:
    """Return whether ``needle`` appears contiguously inside ``haystack``."""
    span = len(needle)
    if span == 0 or span > len(haystack):
        return False
    return any(
        haystack[i:i + span] == needle
        for i in range(len(haystack) - span + 1)
    )


def _is_mentioned(
    fact_text: str,
    response_text: str,
    stop_names: list[str] | None = None,
) -> bool:
    """Return whether a response mentions a persona fact or confirmed reflection.

    Requires at least ``_MENTION_MIN_HITS`` distinct content pieces (or all of
    them for very short entries) so a single common bigram or word does not
    falsely trigger suppression, and matches spaced scripts on whole words.
    When an entry contains only short tokens (for example ``I use an API``),
    falls back to a whole-token phrase match so verbatim repeats still count.
    """
    if not fact_text or not response_text:
        return False
    wide_pieces, spaced_words = _extract_mention_pieces(
        fact_text, stop_names=stop_names,
    )
    haystack = (
        strip_stop_names(response_text, stop_names)
        if stop_names
        else response_text
    ).casefold()
    total = len(wide_pieces) + len(spaced_words)
    if total == 0:
        cleaned_fact = (
            strip_stop_names(fact_text, stop_names)
            if stop_names
            else fact_text
        ).casefold()
        fact_tokens = _extract_ordered_tokens(cleaned_fact)
        if not fact_tokens:
            return False
        if len(fact_tokens) == 1 and len(fact_tokens[0]) < 2:
            return False
        return _contains_token_sequence(
            fact_tokens,
            _extract_ordered_tokens(haystack),
        )
    hits = sum(1 for piece in wide_pieces if piece in haystack)
    if spaced_words:
        haystack_words = _extract_spaced_words(haystack)
        hits += sum(1 for word in spaced_words if word in haystack_words)
    return hits >= min(_MENTION_MIN_HITS, total)
