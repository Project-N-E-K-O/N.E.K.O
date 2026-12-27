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

from memory.message_sources import THEATER_MEMORY_SOURCE, is_theater_memory_message
from utils.llm_client import (
    SQLChatMessageHistory,
    SystemMessage,
    message_metadata,
    messages_from_dict,
    messages_to_dict,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from config import TIME_ORIGINAL_TABLE_NAME, TIME_COMPRESSED_TABLE_NAME
from memory.stop_names import collect_stop_names, strip_stop_names
from utils.asyncio_executor import to_thread_through_cancellation
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable
from utils.config_manager import get_config_manager
from utils.logger_config import get_module_logger
from collections.abc import AsyncIterator, Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
import asyncio
import errno
import json
import os
import re
import sqlite3
import threading
import unicodedata

logger = get_module_logger(__name__, "Memory")

# Two thresholds for ``token_overlap`` (consumed by Stage-2 in memory/facts/write_pipeline.py).
#
# 0.25 is the lower bound worth showing an LLM, **not** the duplicate threshold. Measurements
# cannot separate semantics: '养了一只猫' vs '养了一只狗' scores 0.87 (keep both), whereas
# '用户是一名程序员' vs '用户的职业是程序员' scores only 0.29 (merge them). Thus set it for
# recall: prefer sending unrelated pairs to arbitration (at most one per new fact; stop if rejected)
# over excluding pairs that should merge; the fact_dedup LLM makes the actual decision.
FACT_NEAR_DUP_ARBITRATE_OVERLAP = 0.25
# Guarded asymmetric containment (|A & B| / min(|A|, |B|)) acts strictly as an
# admission fallback when symmetrical Dice drops below FACT_NEAR_DUP_ARBITRATE_OVERLAP
# for short-inside-long correction facts ("lives in Shanghai" vs "moved to
# Hangzhou (previously lived in Shanghai)"). Requires both a minimum shared token
# count and at least 4 shorter-side tokens (filtering 3-char CJK 2/3-gram stubs)
# plus a 0.40 floor, and scores admitted pairs at FACT_NEAR_DUP_ARBITRATE_OVERLAP
# so containment never inflates text_overlap to 1.0 or outranks genuine Dice hits.
FACT_NEAR_DUP_CONTAINMENT_THRESHOLD = 0.40
FACT_NEAR_DUP_CONTAINMENT_MIN_INTERSECTION = 2
FACT_NEAR_DUP_CONTAINMENT_MIN_SHORTER = 4
# Maximum distinct same-entity FTS5 candidates nominated per newly written fact.
# Expanding from 1 to 2 prevents a topically close unrelated fact from masking
# the actual older statement a correction replaces.
FACT_NEAR_DUP_FTS_MAX_CANDIDATES = 2
# Maximum wait for the resolver lock when submitting candidates. aresolve holds it throughout the LLM call
# (with a 60s timeout), and submission is on the request path **after committing** the fact;
# delaying a request a minute for unrelated background arbitration is not worthwhile. Drop it on timeout: a best-effort side path.
FACT_NEAR_DUP_ENQUEUE_TIMEOUT_SECONDS = 5.0


class CharacterEngineAdmissionError(RuntimeError):
    """The character identity is fenced for delete/rename publication."""


class TimeIndexUnavailableError(RuntimeError):
    """The time index could not be opened for this operation."""


def is_structural_index_error(exc: Exception) -> bool:
    """Separate invalid paths, SQL and database files from storage outages."""
    cause = getattr(exc, "orig", exc)
    if isinstance(cause, OSError):
        return cause.errno in {errno.ENOTDIR, errno.EISDIR, errno.ENAMETOOLONG}
    # SQLite extended result codes keep the primary error in the low byte.
    code = getattr(cause, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 0xFF) in {
        sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB,
    }


@dataclass(frozen=True)
class LatestAssistantTexts:
    """Bounded text-only assistant history returned by a read-only query."""

    messages: list[str]
    source_available: bool
    skipped_row_count: int = 0
    # POSITIONALLY ALIGNED with ``messages``: one entry per message, ``None``
    # where that row carries no anti-repeat join key. A compacted list would
    # lose the alignment callers need to tell which analyzed replies are
    # linkable, and a partial set silently misrepresents the scope.
    response_ids: list[str | None] = field(default_factory=list)
    # Aligned the same way: the row's stored time as a naive local datetime,
    # ``None`` for a legacy row without one or a value that does not parse.
    timestamps: list[datetime | None] = field(default_factory=list)


def _coerce_row_timestamp(value: object) -> datetime | None:
    """A stored ``timestamp`` cell as a naive LOCAL datetime, or None if unusable.

    Rows written by this process are naive local time. A value carrying an
    offset (import and migration paths) is converted to local time first:
    dropping the offset alone would keep its foreign wall-clock time and put
    the reply hours away from its neighbours.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            try:
                parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
            except ValueError:
                return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed
    try:
        return parsed.astimezone().replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        # Out of range once shifted (year 1 at +14:00), or before the epoch
        # on Windows, where local conversion goes through the C runtime. One
        # such cell must cost one timestamp, not the whole history read.
        return None


_ANTI_REPEAT_RESPONSE_ID_KEY = "anti_repeat_response_id"
_ANTI_REPEAT_VISIBLE_TEXT_LENGTH_KEY = "anti_repeat_visible_text_length"
# A visible-text length is one reply's character count; 12 digits is already
# absurdly generous and stays far under CPython's int-conversion digit limit
# (4300 by default), which int() raises ValueError past.
_MAX_VISIBLE_LENGTH_DIGITS = 12
# A scan budget bounds the latest-assistant read by ROWS EXAMINED, not only by
# assistant messages found. Without it, a character whose history is mostly
# human/system/malformed rows and holds fewer than `limit` usable assistant
# rows pages through the entire table while holding the per-character engine
# lock. The router's HTTP timeout does not stop the `asyncio.to_thread`
# worker, so a timed-out analysis would keep scanning and keep blocking that
# character's memory reads and writes. Running out of budget degrades into
# "fewer replies analyzed", which the panel already reports.
_LATEST_ASSISTANT_SCAN_BUDGET_FACTOR = 20
_LATEST_ASSISTANT_MIN_SCAN_BUDGET = 2_000
# Reading a page of history is two queries, not one.
#
# The first selects only the ORDERING KEYS, so a window of user turns costs
# almost nothing; the second fetches bodies for that window with the role
# filter pushed into SQL, so a user turn's text is never transferred into this
# process at all. Measured on the reported reproducer: 4.3 MB of user prose was
# being SELECTed, materialized by fetchall() and JSON-parsed to yield one
# 17-character assistant reply.
#
# The split is what keeps the scan budget honest. Putting the filter on the
# single paged query would have made LIMIT count MATCHING rows, so one
# statement could walk an unbounded stretch of history looking for them; the
# key query still pages a fixed number of rows and still advances the cursor
# from the window's last row, whether or not anything in it survives.
# CASE, not "json_valid(...) AND json_extract(...)".
#
# The AND form was reported as raising "malformed JSON" on a damaged legacy
# row, failing the whole insights request with a 503 instead of counting it in
# ``skipped_row_count`` and carrying on. It does NOT reproduce: measured on
# SQLite 3.49.1 across eight query shapes -- plain WHERE, WHERE with ORDER BY
# and LIMIT, a rowid IN list, an indexed range, the extract in the SELECT list,
# through a view, inside an OR, and an aggregate -- every one short-circuits.
#
# Taken anyway, because short-circuit evaluation of AND is not something SQLite
# promises: it is free to reorder the terms of a WHERE clause, and a plan we
# did not think to construct is not a plan that cannot happen. A CASE is
# correct by construction at no cost, which is a better trade than being right
# about the eight plans we tried.
_ASSISTANT_ROW_FILTER = (
    "CASE WHEN json_valid(message)"
    " THEN json_extract(message, '$.type') END = 'ai'"
)
# At most this many rowids per body query. SQLite's bound-parameter ceiling is
# 999 on builds before 3.32, and ``batch_size`` is a caller argument.
_ASSISTANT_BODY_CHUNK = 200
_json1_supported: bool | None = None


def _supports_json1(engine) -> bool:
    """Whether this SQLite build has the JSON1 functions, probed once.

    JSON1 is compiled in by default from SQLite 3.38, but an older build would
    raise on ``json_valid`` and take the whole feature down with it. Falling
    back to an unfiltered body read costs memory on such a build; failing the
    request costs the feature.
    """
    global _json1_supported
    if _json1_supported is None:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT json_valid('{}')")).scalar()
            _json1_supported = True
        except Exception:
            _json1_supported = False
    return _json1_supported

_LEGACY_PROACTIVE_ACTION_NOTE_DELIMITERS: tuple[tuple[str, str, str, str], ...] = (
    ("[给", "放了《", "》— ", "]"),
    ("[給", "放了《", "》— ", "]"),
    ("[Played for ", ': "', '" by ', "]"),
    ("[", "に再生した曲：『", "』— ", "]"),
    ("[", "에게 재생한 곡: 《", "》 — ", "]"),
    ("[Для ", ": «", "» — ", "]"),
    ("[Reprodujo para ", ': "', '" de ', "]"),
    ("[Tocou para ", ': "', '" de ', "]"),
    ("[给", "分享了表情包：《", "》（来自 ", "）]"),
    ("[給", "分享了梗圖：《", "》（來自 ", "）]"),
    ("[Sent ", ' a meme: "', '" (from ', ")]"),
    ("[", "に送ったスタンプ：『", "』（", " より）]"),
    ("[", "에게 보낸 짤: 《", "》 (", " 출처)]"),
    ("[Отправлено для ", ": «", "» (из ", ")]"),
    ("[Envió a ", ' un meme: "', '" (de ', ")]"),
    ("[Enviou a ", ' um meme: "', '" (de ', ")]"),
    ("[给", "分享了《", "》（来自 ", "）]"),
    ("[給", "分享了《", "》（來自 ", "）]"),
    ("[Shared with ", ': "', '" (from ', ")]"),
    ("[", "にシェアした内容：『", "』（", " より）]"),
    ("[", "에게 공유한 내용: 《", "》 (", " 출처)]"),
    ("[Поделено для ", ": «", "» (из ", ")]"),
    ("[Compartió con ", ': "', '" (de ', ")]"),
    ("[Compartilhou com ", ': "', '" (de ', ")]"),
)


def _matches_legacy_proactive_action_note(note: str) -> bool:
    """Return whether a single-line tail matches any legacy proactive action note template.

    Uses linear delimiter lookup instead of multi-wildcard regexes so pathological
    long assistant lines cannot trigger quadratic or cubic regex backtracking.
    """
    if not (note.startswith("[") and note.endswith("]")) or "\r" in note or "\n" in note:
        return False
    note_len = len(note)
    for prefix, sep1, sep2, suffix in _LEGACY_PROACTIVE_ACTION_NOTE_DELIMITERS:
        if not (note.startswith(prefix) and note.endswith(suffix)):
            continue
        body_start = len(prefix)
        body_end = note_len - len(suffix)
        if body_end - body_start < len(sep1) + len(sep2) + 3:
            continue
        body = note[body_start:body_end]
        first_sep = body.find(sep1, 1)
        if first_sep < 0:
            continue
        second_sep = body.rfind(sep2, first_sep + len(sep1) + 1, len(body) - 1)
        if second_sep >= 0:
            return True
    return False


def _strip_legacy_proactive_action_note(content: str) -> str:
    """Remove one recognized history-only note from a legacy assistant record."""
    trimmed = content.rstrip()
    visible, separator, final_line = trimmed.rpartition("\n")
    note = final_line.strip() if separator else trimmed
    if _matches_legacy_proactive_action_note(note):
        return visible.rstrip() if separator else ""
    return content


def _visible_assistant_text(content: str, visible_text_length: int | None) -> str | None:
    """Apply the history-only visible-text boundary to one assistant body.

    Shared by both content shapes so the rule cannot hold for one and not the
    other. A recorded visible length that does not fit rejects the row rather
    than guessing, because over-reading is what would leak the hidden tail.
    """
    if visible_text_length is not None:
        if visible_text_length > len(content):
            return None
        content = content[:visible_text_length]
    else:
        content = _strip_legacy_proactive_action_note(content)
    return content.strip() or None


def _assistant_record_from_stored_message(
    message_raw: object,
) -> tuple[str, str | None] | None:
    """Return assistant text plus its optional local anti-repeat response ID."""
    if isinstance(message_raw, (bytes, bytearray)):
        try:
            message_raw = message_raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(message_raw, str):
        try:
            message_raw = json.loads(message_raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(message_raw, dict) or message_raw.get("type") != "ai":
        return None
    data = message_raw.get("data")
    if not isinstance(data, dict):
        return None

    response_id = None
    visible_text_length = None
    additional_kwargs = data.get("additional_kwargs")
    if isinstance(additional_kwargs, dict):
        raw_response_id = additional_kwargs.get(_ANTI_REPEAT_RESPONSE_ID_KEY)
        if isinstance(raw_response_id, str):
            normalized_response_id = raw_response_id.strip()
            if 0 < len(normalized_response_id) <= 128:
                response_id = normalized_response_id
        # Presence, not truthiness: ``.get()`` cannot tell a MISSING key from one
        # explicitly set to null, and the latter is unusable metadata that must
        # drop the row rather than fall through to the legacy stripper.
        if _ANTI_REPEAT_VISIBLE_TEXT_LENGTH_KEY in additional_kwargs:
            raw_visible_length = additional_kwargs[
                _ANTI_REPEAT_VISIBLE_TEXT_LENGTH_KEY
            ]
            # A digit string longer than CPython's int-conversion limit (4300 by
            # default) passes isdigit() and then raises ValueError, which escaped
            # this per-row parser and failed the WHOLE request — one damaged
            # field blocking analysis of every otherwise valid reply. Bound the
            # field, and treat a present-but-unusable value as a reason to drop
            # the row: falling back to the legacy stripper would risk reading
            # past the visible text and exposing the hidden tail.
            if (
                not isinstance(raw_visible_length, str)
                # isdigit() is NOT an int() predicate: "²" and other
                # superscripts satisfy it and then raise. isdecimal() is the
                # one that matches what int() accepts.
                or not raw_visible_length.isdecimal()
                or len(raw_visible_length) > _MAX_VISIBLE_LENGTH_DIGITS
            ):
                return None
            try:
                visible_text_length = int(raw_visible_length)
            except ValueError:
                # Belt and braces. The predicate above should already cover it,
                # and it has been wrong twice; nothing about a damaged metadata
                # field is worth failing the whole request over.
                return None

    content = data.get("content")
    if isinstance(content, str):
        text_content = _visible_assistant_text(content, visible_text_length)
        return (text_content, response_id) if text_content else None
    if not isinstance(content, list):
        return None

    text_parts: list[str] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text_value = block.get("text")
        if isinstance(text_value, str) and text_value.strip():
            # RAW, not stripped. The recorded length counts characters of
            # the text as it was written -- ``len(full_text)`` before the
            # note was appended (main_logic/core/proactive.py) -- so
            # shortening the body first slides the boundary along by
            # however much came off the front. Measured on a reply opening
            # with two newlines: the slice reached two characters into the
            # history-only note, which is exactly the text this rule exists
            # to keep out. Whitespace-only blocks are still dropped; only
            # the kept text is left intact.
            text_parts.append(text_value)
    joined = "\n".join(text_parts)
    if not joined.strip():
        return None
    # The same visible-text boundary has to apply here. Block-list content is
    # not an edge case: cross_server persists every assistant turn as
    # ``[{"type": "text", ...}]``, so this is the shape almost all stored rows
    # actually have, and leaving it unguarded meant the hidden-text rule the
    # string branch enforces was effectively never enforced at all.
    text_content = _visible_assistant_text(joined, visible_text_length)
    return (text_content, response_id) if text_content else None


def _assistant_text_from_stored_message(message_raw: object) -> str | None:
    """Return assistant text from one LangChain history cell, if present."""
    record = _assistant_record_from_stored_message(message_raw)
    return record[0] if record is not None else None


def _next_readonly_batch(
    stream: Generator[list[tuple[object, object, object]], None, None],
) -> tuple[bool, list[tuple[object, object, object]] | None]:
    """Return a non-StopIteration marker suitable for asyncio futures."""
    try:
        return False, next(stream)
    except StopIteration:
        return True, None


def _alnum_runs(tokens: list[str]) -> list[str]:
    """Cut tokens at the boundaries unicode61 would cut them at.

    A token has to survive SQLite unchanged, because the Dice score is
    computed over these tokens while the *retrieval* runs over whatever
    unicode61 made of them. ``_SPLIT_RE`` keeps characters unicode61
    treats as separators (``/``, ``_``, ``'``), so ``foo/bar`` is stored
    as one token here and indexed as ``foo`` + ``bar`` there: a query for
    ``foo bar`` retrieves the row and then scores 0 against it.

    CJK n-grams are unaffected — every character in them is alphanumeric.
    Tokens made only of punctuation disappear, which also keeps an empty
    quoted term out of the FTS query.
    """
    out: list[str] = []
    for token in tokens:
        run: list[str] = []
        for ch in token:
            if ch.isalnum():
                run.append(ch)
            elif run:
                out.append(''.join(run))
                run = []
        if run:
            out.append(''.join(run))
    return out


def _strip_marks(text: str) -> str:
    """Drop combining marks, keeping everything else composed.

    NFD decomposes Hangul syllables into jamo, so the result is
    re-composed with NFC — otherwise Korean text would tokenize into
    jamo sequences instead of syllables.
    """
    decomposed = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFC", "".join(
        ch for ch in decomposed if not unicodedata.combining(ch)
    ))


def fts_tokens(content: str, stop_names: list[str] | None = None) -> list[str]:
    """Tokens actually stored in / queried against the facts FTS index.

    Both sides of the near-duplicate check run through here, so index
    and query can never disagree about what a token is.

    Three things happen, in order:

    * Traditional characters fold to Simplified. Two renderings of the
      same sentence otherwise share almost no characters at all, which
      makes every character-level overlap score read them as unrelated.
    * Stop-names (master / neko and their nicknames) are stripped.
      They appear in nearly every fact; leaving them in lets two facts
      about entirely different things score as similar.
    * The text is split with the *same* rules as
      ``memory.hybrid_recall._tokenize`` — CJK runs become 2/3-grams,
      Latin runs stay whole. Sharing the rules keeps the dedup side and
      the recall side talking about the same units.

    Latin is lower-cased because unicode61 matches it case-insensitively:
    without this an ``USER LIKES CATS`` row is *retrieved* for a query of
    ``user likes cats`` and then scores 0, so a pair differing only in
    case looks less alike than two unrelated facts.

    Double quotes are dropped up front: a token carrying one would break
    the quoting of the FTS5 query built from it, and dropping it on both
    sides keeps the two in step.

    Combining marks are stripped for the same reason as the case fold:
    unicode61 matches Latin diacritic-insensitively, so ``José`` is
    retrieved for ``Jose`` and would then score 0 against it.

    Raises if the shared tokenizer cannot be imported. There is
    deliberately no fallback splitter: whatever this returns gets
    *persisted*, and a fallback that tokenizes differently would write
    rows the normal tokenizer can never match again — with the backfill
    marker claiming the index is complete.

    Note what raising costs on the write path: ``index_fact`` calls this
    outside its own ``try``, so the error reaches
    ``_apersist_new_facts_locked`` and rolls back the whole batch — the
    facts are not written at all, not merely left unindexed. That is the
    intended trade (the store's existing rule is that an index failure
    must roll back, or a retry hits dedup and reports a false success),
    but it is a heavier failure than "dedup degrades for a while".
    """
    from memory.script_fold import fold_script

    # Lazy import: hybrid_recall loads persona; a hard import-time dependency is invalid
    # for memory-only entrypoints (matching hybrid_recall's own approach).
    #
    # Importing persona separately is necessary: _tokenize **itself** falls back to whitespace splitting
    # if its persona import fails, which likewise indexes an entire Chinese sentence as one
    # token. Load it here first and propagate failures; removing fts_tokens' fallback
    # while leaving the downstream fallback would provide no protection.
    from memory.hybrid_recall import _tokenize
    from memory.persona import _SPLIT_RE  # noqa: F401

    raw = _strip_marks(fold_script(str(content or "")).replace('"', ' ').lower())
    # Stop names must use the **exact same** normalization chain (fold + lowercase + strip combining marks):
    # strip_stop_names uses literal replacement / word boundaries; even slight differences prevent matches
    # forever: configured `José` can never be stripped from text already normalized to `jose`.
    folded_stop_names = [
        _strip_marks(fold_script(n).lower()) for n in (stop_names or [])
    ] or None
    tokens = _alnum_runs(_tokenize(raw, folded_stop_names))
    if tokens:
        return tokens
    # _tokenize starts CJK at 2-grams and requires Latin length >= 2, so facts reduced by normalization
    # to one character (`猫`, or one character left after stripping stop names) yield an empty token list,
    # producing empty indexed content and an early query return; the fact completely bypasses
    # Stage-2. Fall back to individual characters on both sides so it can at least participate in retrieval.
    #
    # Warning: strip stop names before fallback too: tokenizing raw `兰兰猫` directly stores it as one
    # token, defeating name stripping and matching other facts containing the same name.
    residue_source = (
        strip_stop_names(raw, folded_stop_names)
        if folded_stop_names else raw
    )
    residue = _alnum_runs(residue_source.split())
    return residue[:1] if residue else []


def token_overlap(left: list[str], right: list[str]) -> float:
    """Dice coefficient over two token sets — 0.0 (disjoint) .. 1.0 (same set).

    Deliberately not BM25: the caller needs a number it can put a fixed
    threshold on, and BM25 magnitudes move with corpus size and term
    rarity, so a threshold calibrated on one character's history means
    something else on another's. BM25 still does what it is good at —
    ranking the candidate window — it just doesn't get to decide.

    Set semantics, not multiset: a repeated n-gram says the phrase
    recurs inside one fact, which is not evidence about the other fact.
    """
    left_set, right_set = set(left), set(right)
    if not left_set or not right_set:
        return 0.0
    return 2 * len(left_set & right_set) / (len(left_set) + len(right_set))


def _near_dup_components(left: list[str], right: list[str]) -> tuple[float, float, float]:
    """Return ``(score, dice, containment)`` for FTS near-duplicate nomination.

    ``score`` equals Dice whenever ``dice >= FACT_NEAR_DUP_ARBITRATE_OVERLAP``,
    preserving true lexical similarity for ranking and arbitration prompts.
    Only when Dice falls below the threshold does guarded asymmetric containment
    (requiring at least ``FACT_NEAR_DUP_CONTAINMENT_MIN_INTERSECTION`` shared
    tokens, ``FACT_NEAR_DUP_CONTAINMENT_MIN_SHORTER`` tokens on the shorter side,
    and ``containment >= FACT_NEAR_DUP_CONTAINMENT_THRESHOLD``) admit the pair
    at ``FACT_NEAR_DUP_ARBITRATE_OVERLAP`` so a short phrase never receives a
    misleading 1.0 score or outranks genuine paraphrases.
    """
    left_set, right_set = set(left), set(right)
    if not left_set or not right_set:
        return 0.0, 0.0, 0.0
    inter = len(left_set & right_set)
    if inter == 0:
        return 0.0, 0.0, 0.0
    dice = 2 * inter / (len(left_set) + len(right_set))
    shorter = min(len(left_set), len(right_set))
    containment = inter / shorter
    if dice >= FACT_NEAR_DUP_ARBITRATE_OVERLAP:
        return dice, dice, containment
    if (
        inter >= FACT_NEAR_DUP_CONTAINMENT_MIN_INTERSECTION
        and shorter >= FACT_NEAR_DUP_CONTAINMENT_MIN_SHORTER
        and containment >= FACT_NEAR_DUP_CONTAINMENT_THRESHOLD
    ):
        return FACT_NEAR_DUP_ARBITRATE_OVERLAP, dice, containment
    return dice, dice, containment


def near_dup_similarity(left: list[str], right: list[str]) -> float:
    """FTS5 near-duplicate nomination score using Dice with guarded containment admission.

    Nomination only: hits still go to LLM arbitration (``FactDedupResolver``)
    and never cause irreversible auto-discard.
    """
    return _near_dup_components(left, right)[0]


# Bootstraps the per-instance engine-lock guard for instances built through
# __new__ (test fixtures), where __init__ never ran.
_ENGINE_LOCK_BOOTSTRAP = threading.Lock()


class TimeIndexedMemory:
    def __init__(
        self,
        recent_history_manager,
        *,
        engine_admission_check: Callable[[str], bool] | None = None,
        on_engine_opened: Callable[["TimeIndexedMemory"], None] | None = None,
    ):
        self.engines = {}  # Store {character_name: engine}
        self.db_paths = {} # Store {character_name: db_path}
        self._engine_readonly_flags = {}  # Store {character_name: bool}
        self._writable_bootstrapped = set()  # Store characters whose writable initialization is complete.
        # One reentrant lock per character serializes engine initialization and release. See _get_engine_lock.
        self._engine_locks: dict[str, threading.RLock] = {}
        self._engine_locks_guard = threading.Lock()
        # Pure-memory lock synchronizing cross-thread reads/writes of engines,
        # db_paths, _undisposed_pools, _inflight_engine_opens, and
        # _on_engine_opened (never held across SQLite I/O or external callbacks).
        self._state_guard = threading.Lock()
        self._inflight_engine_opens: int = 0
        self._on_engine_opened = on_engine_opened
        # {character_name: {connection_string}}: pools whose dispose failed and still hold file handles.
        # Track by connection string rather than deriving from current db_path: rebuilding after path drift overwrites db_path,
        # making the failed pool's key impossible to recover afterward.
        self._undisposed_pools: dict[str, set[str]] = {}
        self.recent_history_manager = recent_history_manager
        self._engine_admission_check = engine_admission_check
        # Lazy loading: create each character's engine on first access instead of initializing all synchronously in the constructor.
        # (MaintenanceModeError is handled on demand inside _ensure_engine_exists.)

    def _assert_timeindex_writable(self, character_name: str) -> None:
        assert_cloudsave_writable(
            get_config_manager(),
            operation="save",
            target=f"memory/{character_name}/time_indexed.db",
        )

    def _build_sqlite_connection_string(self, db_path: str, *, readonly: bool) -> tuple[str, str]:
        normalized_db_path = os.path.abspath(db_path)
        uri_path = normalized_db_path.replace("\\", "/")
        if readonly:
            sqlite_file_uri = f"file:{uri_path}"
            if os.name == "nt" and not uri_path.startswith("/"):
                sqlite_file_uri = f"file:/{uri_path}"
            return normalized_db_path, f"sqlite:///{sqlite_file_uri}?mode=ro&uri=true"
        if not readonly:
            db_dir = os.path.dirname(normalized_db_path)
            os.makedirs(db_dir, exist_ok=True)
        return normalized_db_path, f"sqlite:///{uri_path}"

    def _resolve_expected_db_path(self, character_name: str, *, readonly: bool) -> str | None:
        """Compute the target path of this character's db under the current memory_dir.

        time_store takes precedence (allowing a character to register its db
        explicitly outside memory_dir), otherwise fall back to
        ``memory_dir/{name}/time_indexed.db``. ``config_manager.memory_dir`` is
        re-read on every call so the path-drift self-check in
        ``_ensure_engine_exists`` can notice in-process memory_dir drift.
        """
        try:
            _, _, _, _, _, _, time_store, _, _ = get_config_manager().get_character_data()
        except Exception as exc:
            logger.warning("[TimeIndexedMemory] get_character_data 失败，回退默认 db_path: %s", exc)
            time_store = {}
        if character_name in time_store:
            return time_store[character_name]
        config_mgr = get_config_manager()
        if readonly:
            return os.path.join(str(config_mgr.memory_dir), character_name, "time_indexed.db")
        from memory import ensure_character_dir
        return os.path.join(ensure_character_dir(config_mgr.memory_dir, character_name), 'time_indexed.db')

    @staticmethod
    def _db_paths_equivalent(left: str, right: str) -> bool:
        try:
            return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))
        except Exception:
            return left == right

    def _get_engine_lock(self, character_name: str) -> threading.RLock:
        """Per-character re-entrant lock guarding engine init and disposal.

        Re-entrant because the in-place repair branches of
        ``_ensure_engine_exists_unlocked`` (db_path drift, readonly → writable
        switch) call ``dispose_engine`` while already holding it.

        Self-sufficient rather than relying on ``__init__``: this class is
        constructed through ``__new__`` in several test fixtures that assign
        attributes by hand, so an accessor that assumed the constructor ran
        would break every one of them on any new field.
        """
        guard = getattr(self, "_engine_locks_guard", None)
        if guard is None:
            with _ENGINE_LOCK_BOOTSTRAP:
                guard = getattr(self, "_engine_locks_guard", None)
                if guard is None:
                    self._engine_locks = getattr(self, "_engine_locks", None) or {}
                    guard = self._engine_locks_guard = threading.Lock()
        with guard:
            return self._engine_locks.setdefault(character_name, threading.RLock())

    def _get_state_guard(self) -> threading.Lock:
        """Return the pure-memory lock guarding engine bookkeeping (safe for __new__)."""
        guard = getattr(self, "_state_guard", None)
        if guard is None:
            with _ENGINE_LOCK_BOOTSTRAP:
                guard = getattr(self, "_state_guard", None)
                if guard is None:
                    guard = self._state_guard = threading.Lock()
        return guard

    def set_on_engine_opened(
        self,
        callback: Callable[["TimeIndexedMemory"], None] | None,
    ) -> None:
        """Attach or replace the callback invoked when an engine open starts or finishes."""
        with self._get_state_guard():
            self._on_engine_opened = callback

    def _notify_engine_opening(self) -> None:
        """Invoke the optional engine-open retracking hook outside _state_guard."""
        with self._get_state_guard():
            callback = getattr(self, "_on_engine_opened", None)
        if callback is not None:
            callback(self)

    def _ensure_engine_exists(
        self,
        character_name: str,
        db_path: str | None = None,
        readonly: bool = False,
        *,
        strict: bool = False,
    ) -> bool:
        """Serialize engine initialization per character.

        ``_ensure_engine_exists_unlocked`` is "read the cached engine → dispose
        it → rebuild", which is not atomic. This PR added a concurrent READER
        (``retrieve_latest_assistant_texts`` runs under ``asyncio.to_thread``
        with ``readonly=True``) alongside the existing writer that ``/cache``
        drives through another thread. Interleaved, the writable branch sees a
        read-only cached engine, disposes it and rebuilds — while the reader is
        still querying the engine that just got disposed.
        """
        with self._get_engine_lock(character_name):
            return self._ensure_engine_exists_unlocked(
                character_name,
                db_path=db_path,
                readonly=readonly,
                strict=strict,
            )

    def _ensure_engine_exists_unlocked(
        self,
        character_name: str,
        db_path: str | None = None,
        readonly: bool = False,
        *,
        strict: bool = False,
    ) -> bool:
        """Ensure the given character's database engine is initialized, meow~"""
        state_guard = self._get_state_guard()
        with state_guard:
            self._inflight_engine_opens = getattr(self, "_inflight_engine_opens", 0) + 1
        try:
            # Dekker publish-before-admission barrier: retrack this generation
            # under the runtime's deferred-manager lock BEFORE checking
            # admission or writability, while holding _get_engine_lock.
            # Any concurrent release_character() either snapshots this
            # generation (and blocks on _get_engine_lock until open completes
            # so it can dispose the handle) or has already fenced admission
            # before this check runs.
            self._notify_engine_opening()
            if (
                self._engine_admission_check is not None
                and not self._engine_admission_check(character_name)
            ):
                logger.debug(
                    "[TimeIndexedMemory] 角色 %s 正在删除或改名，拒绝数据库引擎初始化",
                    character_name,
                )
                raise CharacterEngineAdmissionError(
                    f"character engine admission is fenced: {character_name}"
                )
            if not readonly:
                self._assert_timeindex_writable(character_name)
            with state_guard:
                has_cached = character_name in self.engines and character_name in self.db_paths
                cached_engine = self.engines.get(character_name) if has_cached else None
                cached_db_path = str(self.db_paths[character_name]) if has_cached else ""
                cached_readonly = bool(self._engine_readonly_flags.get(character_name, False))
                cached_bootstrapped = character_name in self._writable_bootstrapped
            if has_cached:
                # Path-drift defense: rare but possible: storage_policy rewrites selected_root during /reload;
                # the new instance has reloaded but an async path still holds the old instance,
                # or a test monkeypatches memory_dir.
                # If cached db_path differs from the target derived from current memory_dir,
                # the old SQLAlchemy engine keeps writing to the old file; the frontend sees a database that never
                # updates (/process's except Exception also swallows SQL errors).
                # Detect drift and dispose so the creation branch below rebuilds using expected.
                expected_db_path = db_path
                if expected_db_path is None:
                    try:
                        expected_db_path = self._resolve_expected_db_path(character_name, readonly=readonly)
                    except Exception as exc:
                        logger.debug("[TimeIndexedMemory] 解析 expected db_path 失败，跳过 drift 检查: %s", exc)
                        expected_db_path = None
                if expected_db_path and not self._db_paths_equivalent(expected_db_path, cached_db_path):
                    logger.warning(
                        "[TimeIndexedMemory] 角色 %s 的 db_path 漂移，dispose 重建：cached=%s expected=%s",
                        character_name, cached_db_path, expected_db_path,
                    )
                    self.dispose_engine(character_name)
                    db_path = expected_db_path
                    # Fall through to the 'create engine' branch below.
                elif not readonly and cached_readonly and not cached_bootstrapped:
                    logger.debug("[TimeIndexedMemory] 角色 %s 当前为只读引擎，切换为可写引擎后再执行迁移", character_name)
                    self.dispose_engine(character_name)
                    if not db_path:
                        db_path = cached_db_path
                else:
                    if readonly or cached_bootstrapped:
                        return True
                    try:
                        normalized_db_path, connection_string = self._build_sqlite_connection_string(
                            cached_db_path,
                            readonly=False,
                        )
                        self._ensure_tables_exist_with(cached_engine, connection_string, character_name)
                        self._check_and_migrate_schema(cached_engine, character_name)
                        with state_guard:
                            self.db_paths[character_name] = normalized_db_path
                            self._writable_bootstrapped.add(character_name)
                            self._engine_readonly_flags[character_name] = False
                        self._notify_engine_opening()
                        return True
                    except Exception as exc:
                        logger.exception(f"补跑角色数据库可写初始化失败: {character_name}")
                        if strict and is_structural_index_error(exc):
                            raise
                        return False

            engine = None
            connection_string = None
            try:
                if not db_path:
                    db_path = self._resolve_expected_db_path(character_name, readonly=readonly)
                    if not db_path:
                        logger.error(f"[TimeIndexedMemory] 角色 '{character_name}' 无法解析 db_path")
                        return False

                normalized_db_path, connection_string = self._build_sqlite_connection_string(
                    db_path,
                    readonly=readonly,
                )
                if readonly and not os.path.isfile(normalized_db_path):
                    return False
                engine = create_engine(connection_string)
                if not readonly:
                    # Complete all initialization/migrations before registering in self.engines,
                    # so a failed engine is not marked 'initialized' and excluded from later repair.
                    self._ensure_tables_exist_with(engine, connection_string, character_name)
                    self._check_and_migrate_schema(engine, character_name)
                with state_guard:
                    if not readonly:
                        self._writable_bootstrapped.add(character_name)
                    else:
                        self._writable_bootstrapped.discard(character_name)
                    self.db_paths[character_name] = normalized_db_path
                    self.engines[character_name] = engine
                    self._engine_readonly_flags[character_name] = readonly
                self._notify_engine_opening()
                return True
            except Exception as exc:
                try:
                    if engine is not None:
                        engine.dispose()
                except Exception as cleanup_exc:
                    logger.debug(
                        "[TimeIndexedMemory] 初始化失败后的 engine.dispose 清理失败: %s",
                        cleanup_exc,
                    )
                try:
                    with state_guard:
                        existing_engine = self.engines.get(character_name)
                        if existing_engine is engine:
                            self.engines.pop(character_name, None)
                            self.db_paths.pop(character_name, None)
                            self._engine_readonly_flags.pop(character_name, None)
                            self._writable_bootstrapped.discard(character_name)
                except Exception as cleanup_exc:
                    logger.debug(
                        "[TimeIndexedMemory] 初始化失败后的缓存回收清理失败(%s): %s",
                        character_name,
                        cleanup_exc,
                    )
                if connection_string:
                    cached_engine = SQLChatMessageHistory._engine_cache.pop(connection_string, None)
                    if cached_engine is not None and cached_engine is not engine:
                        try:
                            cached_engine.dispose()
                        except Exception as cleanup_exc:
                            logger.debug(
                                "[TimeIndexedMemory] 初始化失败后的 SQLChatMessageHistory 引擎清理失败(%s): %s",
                                character_name,
                                cleanup_exc,
                            )
                logger.exception(f"初始化角色数据库引擎失败: {character_name}")
                if strict and is_structural_index_error(exc):
                    raise
                return False
        finally:
            with state_guard:
                self._inflight_engine_opens = max(
                    0, getattr(self, "_inflight_engine_opens", 1) - 1
                )

    async def _aensure_engine_exists(self, character_name: str, db_path: str | None = None) -> bool:
        """Async version: offload the blocking engine creation to the thread pool.

        There used to be an early short-circuit here — ``if character_name in self.engines and character_name in self.db_paths:
        return True`` — keeping the cache-hit check outside the sync
        implementation. That path bypassed the path-drift self-check newly added
        to ``_ensure_engine_exists`` (dispose & rebuild when the cached db_path
        mismatches the expected one derived from the current memory_dir). No
        async caller currently uses this entry, but to keep a future addition
        from silently disabling the drift detection, the short-circuit was
        removed and everything delegates to the sync implementation.
        """
        return await asyncio.to_thread(self._ensure_engine_exists, character_name, db_path)

    def dispose_engine(
        self, character_name: str, *, retain_on_failure: bool = False,
    ) -> bool:
        """Serialize disposal against initialization for the same character.

        Same lock as ``_ensure_engine_exists``: tearing an engine down while
        another thread is halfway through rebuilding it is the other half of the
        race. Re-entrant, so the in-place repair branches can keep calling this
        while already holding it.
        """
        with self._get_engine_lock(character_name):
            return self._dispose_engine_unlocked(
                character_name, retain_on_failure=retain_on_failure
            )

    def _dispose_engine_unlocked(
        self, character_name: str, *, retain_on_failure: bool = False,
    ) -> bool:
        """Dispose one character's cached engines and report whether any were known.

        ``retain_on_failure`` keeps the bookkeeping when a disposal raised, so a
        caller that retries can still reach this generation instead of losing the
        pool that holds the file. It is for the character-release path only.

        The default clears the bookkeeping either way, which is what the in-place
        repair branches of ``_ensure_engine_exists`` (db_path drift, readonly →
        writable switch) rely on: they dispose and then fall through to the
        rebuild branch, so a transient disposal failure must not pin this
        character to the same failing branch forever.
        """
        state_guard = self._get_state_guard()
        with state_guard:
            db_path = self.db_paths.get(character_name)
            engine = self.engines.get(character_name)
            # Connection strings to process: the two derived from current db_path plus previously recorded failures.
            connection_strings: set[str] = set(
                self._undisposed_pools.get(character_name, ())
            )
        released = engine is not None
        errors: list[Exception] = []
        engine_disposed = engine is None
        if db_path:
            normalized_db_path, readonly_connection_string = self._build_sqlite_connection_string(
                str(db_path),
                readonly=True,
            )
            uri_path = normalized_db_path.replace("\\", "/")
            connection_strings.add(readonly_connection_string)
            connection_strings.add(f"sqlite:///{uri_path}")

        def _remember_undisposed(keys: set[str]) -> None:
            if keys:
                with state_guard:
                    self._undisposed_pools.setdefault(character_name, set()).update(keys)

        if engine:
            try:
                engine.dispose()
                engine_disposed = True
                logger.debug(f"[TimeIndexedMemory] 已释放角色 {character_name} 的数据库引擎")
            except Exception as exc:
                # Continue with _engine_cache cleanup below: the pool actually holding file handles is often
                # cached there, so failure at this step must not skip the entire section.
                errors.append(exc)
                _remember_undisposed(connection_strings)
        for connection_string in sorted(connection_strings):
            # Remove cache entries only after confirmed release: removing first means a dispose exception
            # loses the pool permanently; retries cannot find it and its handle remains held until process exit.
            cached_engine = SQLChatMessageHistory._engine_cache.get(connection_string)
            if cached_engine is None:
                with state_guard:
                    pools = self._undisposed_pools.get(character_name)
                    if pools is not None:
                        pools.discard(connection_string)
                continue
            released = True
            if cached_engine is engine:
                if not engine_disposed:
                    continue
            else:
                try:
                    cached_engine.dispose()
                except Exception as exc:
                    errors.append(exc)
                    _remember_undisposed({connection_string})
                    continue
            SQLChatMessageHistory._engine_cache.pop(connection_string, None)
            with state_guard:
                pools = self._undisposed_pools.get(character_name)
                if pools is not None:
                    pools.discard(connection_string)
        with state_guard:
            if not self._undisposed_pools.get(character_name):
                self._undisposed_pools.pop(character_name, None)
            if not (errors and retain_on_failure):
                self.db_paths.pop(character_name, None)
                self.engines.pop(character_name, None)
                self._engine_readonly_flags.pop(character_name, None)
                self._writable_bootstrapped.discard(character_name)
        if errors:
            raise errors[0]
        return released

    def cleanup(self):
        """Clean up all tracked engine resources, including db_paths and undisposed pools."""
        with self._get_state_guard():
            names: set[str] = set()
            for mapping in (
                getattr(self, "engines", None),
                getattr(self, "db_paths", None),
                getattr(self, "_undisposed_pools", None),
            ):
                if mapping:
                    names.update(mapping.keys())
        first_error: Exception | None = None
        for name in sorted(names):
            try:
                self.dispose_engine(name)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                logger.warning(
                    "[TimeIndexedMemory] cleanup 释放角色 %s 引擎失败（继续清理其余角色）: %s",
                    name,
                    exc,
                )
        if first_error is not None:
            raise first_error

    def has_active_engines(self) -> bool:
        """Return whether this generation holds, tracks, or is opening any SQLite engine.

        Reads ``_inflight_engine_opens``, ``engines``, ``db_paths``, and
        ``_undisposed_pools`` under ``_state_guard`` so concurrent worker
        threads creating or disposing engines cannot race iteration or trigger
        premature eviction mid-open.
        """
        with self._get_state_guard():
            if getattr(self, "_inflight_engine_opens", 0) > 0:
                return True
            engines = getattr(self, "engines", None)
            if engines:
                return True
            db_paths = getattr(self, "db_paths", None)
            if db_paths:
                return True
            undisposed = getattr(self, "_undisposed_pools", None)
            if undisposed:
                return any(bool(pools) for pools in undisposed.values())
            return False

    def _ensure_tables_exist_with(self, engine, connection_string: str, character_name: str) -> None:
        """
        Ensure the raw and compressed tables exist, meow~
        Note: this method relies on a side effect of the SQLChatMessageHistory
        constructor (automatic table creation). If the LangChain implementation
        changes in the future, this logic may need adjusting.
        """
        _ = SQLChatMessageHistory(
            connection_string=connection_string,
            session_id="",
            table_name=TIME_ORIGINAL_TABLE_NAME,
        )
        _ = SQLChatMessageHistory(
            connection_string=connection_string,
            session_id="",
            table_name=TIME_COMPRESSED_TABLE_NAME,
        )

        # Verify that the table was actually created, meow~
        with engine.connect() as conn:
            for table in [TIME_ORIGINAL_TABLE_NAME, TIME_COMPRESSED_TABLE_NAME]:
                result = conn.execute(text(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{table}'"))
                if not result.fetchone():
                    logger.error(f"[TimeIndexedMemory] 表 {table} 未能成功创建喵！")

    def _check_and_migrate_schema(self, engine, character_name: str) -> None:
        """Backfill timestamp columns and their read indexes table by table."""
        def has_timestamp(conn, table):
            rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            return any(row[1].lower() == "timestamp" for row in rows)

        migration_errors = []
        for table_name in [TIME_ORIGINAL_TABLE_NAME, TIME_COMPRESSED_TABLE_NAME]:
            table = self._validate_table_name(table_name)
            try:
                with engine.connect() as conn:
                    if not has_timestamp(conn, table):
                        try:
                            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN timestamp DATETIME"))
                        except OperationalError as exc:
                            # Another process may have added the column since our probe.
                            # Keep unrelated SQL errors on the bounded repair path.
                            if (
                                getattr(exc.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_ERROR
                                or not has_timestamp(conn, table)
                            ):
                                raise
                        else:
                            logger.info(f"[TimeIndexedMemory] 已为 {character_name} 的表 {table} 补齐 timestamp 列")
                    # SQLite secondary indexes carry rowid as their implicit
                    # tie-breaker, matching ORDER BY timestamp, rowid in the
                    # paginated reader without requiring a redundant column.
                    index_name = f"idx_{table}_timestamp"
                    conn.execute(text(
                        f"CREATE INDEX IF NOT EXISTS {index_name} "
                        f"ON {table}(timestamp)"
                    ))
                    conn.commit()
            except Exception as exc:
                logger.exception(f"[TimeIndexedMemory] 迁移 {character_name} 表 {table} 失败")
                migration_errors.append((table, exc))
        if migration_errors:
            details = "; ".join(f"{table}: {error}" for table, error in migration_errors)
            summary = f"[TimeIndexedMemory] 角色 {character_name} schema 迁移失败: {details}"
            # Attempt both tables, but keep the original SQLite code for the
            # repair budget even if the other table had a transient failure.
            for _, error in migration_errors:
                if is_structural_index_error(error):
                    error.add_note(summary)
                    raise error
            raise RuntimeError(summary)

    def store_conversation(self, event_id, messages, character_name, timestamp=None, *, strict=False) -> bool:
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            # Keep structural failures visible to the repair budget on writes as well as probes.
            if not self._ensure_engine_exists(character_name, strict=strict):
                if strict:
                    raise TimeIndexUnavailableError(f"time index of {character_name!r} unavailable")
                logger.error(f"严重错误：无法为角色 {character_name} 创建任何数据库连接")
                return False

            if not messages:
                return True

            if timestamp is None:
                timestamp = datetime.now()

            original_table = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
            rows = [
                {
                    "session_id": event_id,
                    "message": SQLChatMessageHistory.serialize_message(msg),
                    "timestamp": timestamp,
                }
                for msg in messages
            ]
            # NOTE: compressed table writes are deprecated; the fact/reflection layer replaces their functionality.
            with self.engines[character_name].connect() as conn:
                conn.execute(
                    text(
                        f"INSERT INTO {original_table} (session_id, message, timestamp) "
                        "VALUES (:session_id, :message, :timestamp)"
                    ),
                    rows,
                )
                conn.commit()
            return True

    async def astore_conversation(self, event_id, messages, character_name, timestamp=None) -> bool:
        return await asyncio.to_thread(
            self.store_conversation, event_id, messages, character_name, timestamp
        )

    def store_conversation_strict(self, event_id, messages, character_name, timestamp=None) -> None:
        """:meth:`store_conversation` that raises instead of logging when nothing can be stored.

        Keyed writes and settlement acknowledgements require a committed row.
        Check the engine once, under the same lock as the insert.
        """
        self.store_conversation(event_id, messages, character_name, timestamp, strict=True)

    async def astore_conversation_strict(self, event_id, messages, character_name, timestamp=None) -> None:
        await asyncio.to_thread(
            self.store_conversation_strict, event_id, messages, character_name, timestamp
        )

    def delete_conversation_strict(self, event_id, character_name) -> None:
        """Roll back one original-index batch; propagate unavailable/write failures.

        Callers must serialize this with writes to the same batch and only
        remove rows they own. Compressed history and other batches are untouched.
        """
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            if not self._ensure_engine_exists(character_name, strict=True):
                raise TimeIndexUnavailableError(f"time index of {character_name!r} unavailable")
            original_table = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
            with self.engines[character_name].begin() as conn:
                conn.execute(
                    text(f"DELETE FROM {original_table} WHERE session_id = :session_id"),
                    {"session_id": event_id},
                )

    async def adelete_conversation_strict(self, event_id, character_name) -> None:
        # A delete left running after a cancelled caller let go of its locks
        # could remove rows the next attempt has already confirmed.
        await to_thread_through_cancellation(self.delete_conversation_strict, event_id, character_name)

    def has_conversation(self, event_id, character_name) -> bool:
        """Whether rows of ``event_id`` exist in the original table (strict: raises when unreadable).

        Rows left without a timestamp (the insert committed, the timestamp
        ``UPDATE`` of :meth:`store_conversation` did not) are completed here
        before answering True: timeframe readers filter on the timestamp, so
        such a row would otherwise count as stored while no reader sees it.
        """
        # A repair probes for an ambiguous commit first. Preserve permanent
        # errors here so the outbox can account for failed attempts.
        if not self._ensure_engine_exists(character_name, strict=True):
            raise TimeIndexUnavailableError(f"time index of {character_name!r} unavailable")
        original_table = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        with self.engines[character_name].connect() as conn:
            row = conn.execute(
                text(f"SELECT 1 FROM {original_table} WHERE session_id = :session_id LIMIT 1"),
                {"session_id": event_id},
            ).fetchone()
            if row is None:
                return False
            missing = conn.execute(
                text(f"SELECT 1 FROM {original_table} WHERE session_id = :session_id AND timestamp IS NULL LIMIT 1"),
                {"session_id": event_id},
            ).fetchone()
            if missing is not None:
                self._assert_timeindex_writable(character_name)
                conn.execute(
                    text(f"UPDATE {original_table} SET timestamp = :timestamp "
                         "WHERE session_id = :session_id AND timestamp IS NULL"),
                    {"timestamp": datetime.now(), "session_id": event_id},
                )
                conn.commit()
        return True

    async def ahas_conversation(self, event_id, character_name) -> bool:
        return await asyncio.to_thread(self.has_conversation, event_id, character_name)

    @staticmethod
    def _parse_serialized_theater_message(serialized_message: object) -> dict | None:
        """Identify old/new theater rows in the time index and return parsed results; return None for non-theater rows or parse failures (prefer retention)."""  # noqa: DOCSTRING_CJK

        try:
            payload = json.loads(str(serialized_message or ""))
            if not isinstance(payload, dict):
                return None
            messages = messages_from_dict([payload])
            if messages and is_theater_memory_message(messages[0]):
                return payload
            return None
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def reconcile_theater_conversations(
        self,
        events_by_story,
        character_name,
        timestamp=None,
    ):
        """Atomically rebuild the time index using recent's bounded theater capsules."""  # noqa: DOCSTRING_CJK

        self._assert_timeindex_writable(character_name)
        if not self._ensure_engine_exists(character_name):
            raise RuntimeError("theater_time_index_unavailable")
        original_table = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        normalized_batches: list[tuple[str, list[str]]] = []
        for event_id, messages in events_by_story.values():
            normalized_event_id = str(event_id or "").strip()
            if not normalized_event_id:
                continue
            normalized_batches.append((
                normalized_event_id,
                [
                    json.dumps(
                        message,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    for message in messages_to_dict(list(messages))
                ],
            ))

        with self.engines[character_name].begin() as conn:
            # Narrow candidates in SQL by stable source tags, then deserialize and revalidate each to avoid full-table scans on every archive.
            rows = conn.execute(
                text(
                    f"SELECT id, session_id, message, timestamp FROM {original_table} "
                    "WHERE message LIKE :source_marker ORDER BY id"
                ),
                {"source_marker": f"%{THEATER_MEMORY_SOURCE}%"},
            ).fetchall()
            existing_events: dict[str, list[tuple[str, object]]] = {}
            theater_row_ids: list[int] = []
            # One parse per row both classifies it and yields its canonical form.
            for row in rows:
                payload = self._parse_serialized_theater_message(row[2])
                if payload is None:
                    continue
                theater_row_ids.append(int(row[0]))
                canonical_message = json.dumps(
                    payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                existing_events.setdefault(str(row[1] or ""), []).append(
                    (canonical_message, row[3])
                )
            if theater_row_ids:
                conn.execute(
                    text(f"DELETE FROM {original_table} WHERE id = :row_id"),
                    [{"row_id": row_id} for row_id in theater_row_ids],
                )
            normalized_events = []
            messages_by_event = {
                str(event_id).strip(): messages
                for event_id, messages in events_by_story.values()
            }
            for event_id, serialized_messages in normalized_batches:
                existing = existing_events.get(event_id, [])
                event_timestamp = timestamp
                if (
                    existing
                    and [message for message, _stored_at in existing]
                    == serialized_messages
                    and existing[0][1] is not None
                ):
                    # Legacy rows without an event clock may retain their known index time.
                    event_timestamp = existing[0][1]
                for message, original in zip(
                    serialized_messages, messages_by_event[event_id], strict=True,
                ):
                    metadata = message_metadata(original)
                    performed_at = metadata.get("performed_at")
                    # The optional clock is used by explicit migration/test callers.
                    # Production archives without a performance clock are unknown,
                    # including legacy rows previously dated by archive time.
                    stored_at = event_timestamp if timestamp is not None else None
                    if "performed_at" in metadata:
                        # Missing clocks on upgraded sessions are unknown, never "now".
                        stored_at = None
                        if isinstance(performed_at, str) and performed_at:
                            try:
                                stored_at = datetime.fromisoformat(performed_at)
                                if stored_at.tzinfo is not None:
                                    stored_at = stored_at.astimezone().replace(tzinfo=None)
                            except ValueError:
                                pass
                    normalized_events.append({
                        "session_id": event_id,
                        "message": message,
                        "timestamp": stored_at,
                    })
            for event in normalized_events:
                conn.execute(
                    text(
                        f"INSERT INTO {original_table} "
                        "(session_id, message, timestamp) "
                        "VALUES (:session_id, :message, :timestamp)"
                    ),
                    event,
                )
        return {
            "removed": len(theater_row_ids),
            "stored": len(normalized_events),
        }

    async def areconcile_theater_conversations(
        self,
        events_by_story,
        character_name,
        timestamp=None,
    ):
        return await asyncio.to_thread(
            self.reconcile_theater_conversations,
            events_by_story,
            character_name,
            timestamp,
        )

    def _validate_table_name(self, table_name: str) -> str:
        """Validate that a table name is legal, guarding against SQL injection, meow~"""
        allowed_tables = {TIME_ORIGINAL_TABLE_NAME, TIME_COMPRESSED_TABLE_NAME}
        if table_name not in allowed_tables:
            raise ValueError(f"不合法的表名: {table_name}")
        return table_name

    def get_last_conversation_time(self, character_name: str) -> datetime | None:
        """Query the timestamp of the given character's last conversation. Returns None when there are no records."""
        try:
            if not self._ensure_engine_exists(character_name, readonly=True):
                return None
        except MaintenanceModeError as exc:
            logger.debug(f"[TimeIndexedMemory] 维护态跳过初始化 {character_name} 的 time_indexed.db: {exc}")
            return None
        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        try:
            with self.engines[character_name].connect() as conn:
                result = conn.execute(
                    text(f"SELECT MAX(timestamp) FROM {table_name}")
                )
                row = result.fetchone()
                if row and row[0]:
                    ts = row[0]
                    if isinstance(ts, str):
                        try:
                            return datetime.fromisoformat(ts)
                        except ValueError:
                            return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S.%f")
                    if isinstance(ts, datetime):
                        return ts
        except Exception as e:
            logger.warning(f"[TimeIndexedMemory] 查询最后对话时间失败: {e}")
        return None

    async def aget_last_conversation_time(self, character_name: str) -> datetime | None:
        return await asyncio.to_thread(self.get_last_conversation_time, character_name)

    def retrieve_summary_by_timeframe(self, character_name, start_time, end_time):
        """[Deprecated] The compressed table is no longer written; fact/reflection replaced it."""
        return []

    async def aretrieve_summary_by_timeframe(self, character_name, start_time, end_time):
        return []

    def retrieve_original_by_timeframe(
        self, character_name, start_time, end_time, limit_rows: int | None = None, strict: bool = False,
    ):
        """Read raw conversation rows within the [start_time, end_time] window.

        Returns ``[(timestamp, session_id, message), ...]`` sorted by timestamp
        ASC — guaranteeing the caller can advance its cursor for drainage based
        on the last row's ts.

        When ``limit_rows`` is not None, a LIMIT is added at the SQL level,
        keeping an overlong fallback window from pulling the whole table into
        memory.

        Lazy loading: first access (e.g. reading right after a restart) needs
        engine registration, otherwise the rebuttal loop silently skips until
        store_conversation triggers table creation. The read path is readonly;
        reads are allowed even in maintenance mode.

        With ``strict`` a read that could not be done raises instead of
        answering ``[]``, for a caller that would take the answer as "nothing
        left to read". A character without a database still has no rows.
        """
        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        sql = (
            f"SELECT timestamp, session_id, message FROM {table_name} "
            f"WHERE timestamp BETWEEN :start_time AND :end_time "
            f"ORDER BY timestamp ASC"
        )
        params: dict = {"start_time": start_time, "end_time": end_time}
        if limit_rows is not None and limit_rows > 0:
            sql += " LIMIT :limit_rows"
            params["limit_rows"] = int(limit_rows)
        # Hold the per-character engine lock across engine lookup and query lifetime
        # so concurrent disposal/rebuild cannot tear down the engine mid-read.
        with self._get_engine_lock(character_name):
            try:
                if not self._ensure_engine_exists(
                    character_name, readonly=True, **({"strict": True} if strict else {}),
                ):
                    path = self._resolve_expected_db_path(character_name, readonly=True) if strict else None
                    if path:
                        try:
                            # isfile() also says no when it may not look.
                            os.stat(path)
                        except FileNotFoundError:
                            return []
                        raise TimeIndexUnavailableError(f"time index of {character_name!r} unavailable")
                    return []
            except MaintenanceModeError as exc:
                if strict:
                    raise
                logger.debug(f"[TimeIndexedMemory] 维护态跳过读取 {character_name} 的历史对话: {exc}")
                return []
            try:
                with self.engines[character_name].connect() as conn:
                    result = conn.execute(text(sql), params)
                    return result.fetchall()
            except Exception as e:
                logger.warning(f"[TimeIndexedMemory] 按时间范围读取原始对话失败: {e}")
                if strict:
                    raise
                return []

    async def aretrieve_original_by_timeframe(
        self, character_name, start_time, end_time, limit_rows: int | None = None, strict: bool = False,
    ):
        return await asyncio.to_thread(
            self.retrieve_original_by_timeframe, character_name, start_time, end_time, limit_rows, strict
        )

    def retrieve_latest_original_since(self, character_name, start_time, limit_rows: int) -> list:
        """The newest ``limit_rows`` raw rows from ``start_time`` on, oldest first.

        ``retrieve_original_by_timeframe`` applies its LIMIT to an ascending scan,
        so a long window hands back its OLDEST rows. A caller that wants what was
        said lately needs the other end. Returns ``[(timestamp, session_id,
        message), ...]``, ``[]`` when the character has no database. A failed read
        raises, so a caller can tell it from a character with nothing to read.
        """
        if limit_rows < 1:
            raise ValueError("limit_rows must be greater than zero")
        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        # Held for the whole read: see retrieve_latest_assistant_texts.
        with self._get_engine_lock(character_name):
            if not self._ensure_engine_exists(character_name, readonly=True):
                return []
            with self.engines[character_name].connect() as conn:
                rows = conn.execute(
                    text(
                        f"SELECT timestamp, session_id, message FROM {table_name} "
                        "WHERE timestamp >= :start_time "
                        "ORDER BY timestamp DESC, rowid DESC LIMIT :limit_rows"
                    ),
                    {"start_time": start_time, "limit_rows": int(limit_rows)},
                ).fetchall()
        rows.reverse()
        return rows

    async def aretrieve_latest_original_since(self, character_name, start_time, limit_rows: int) -> list:
        return await asyncio.to_thread(
            self.retrieve_latest_original_since, character_name, start_time, limit_rows
        )

    def get_original_source_evidence(self, character_name: str, source_ids: list[str]) -> dict[str, tuple[str, int | float]]:
        """Read original role/time evidence by identity, without interpreting message text."""
        if not source_ids:
            return {}
        from memory.long_term_sync import original_message_source
        from memory.message_sources import is_theater_memory_message
        import re
        wanted = {
            value
            for value in source_ids
            if isinstance(value, str) and re.fullmatch(r'(?:sync:[0-9a-f]{32}|desktop:[0-9a-f]{64})', value)
        }
        if not wanted:
            return {}
        table = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        found = {}
        ordered = sorted(wanted)
        # Legacy hashes are derived from originals rather than embedded in them.
        batches = [None] if any(value.startswith('desktop:') for value in wanted) else [
            ordered[offset:offset + 32] for offset in range(0, len(ordered), 32)]
        with self._get_engine_lock(character_name):
            if not self._ensure_engine_exists(character_name, readonly=True):
                return {}
            with self.engines[character_name].connect() as connection:
                for batch in batches:
                    params = {f'source_{index}': f'%{value[5:]}%' for index, value in enumerate(batch or [])}
                    condition = ' WHERE ' + ' OR '.join(f'message LIKE :{key}' for key in params) if params else ''
                    rows = connection.execute(text(f'SELECT timestamp,session_id,message FROM {table}{condition}'), params)
                    for original_time, session_id, serialized in rows:
                        try:
                            stored = json.loads(serialized)
                        except (ValueError, TypeError):
                            # JSONDecodeError subclasses ValueError; this also catches Python 3.11+ int-digit limit ValueError.
                            continue
                        if (not isinstance(stored, dict) or stored.get('type') not in ('human', 'ai')
                                or is_theater_memory_message(stored)):
                            continue
                        try:
                            identity, at = original_message_source(stored, session_id, original_time)
                        except (TypeError, ValueError):
                            continue
                        if identity in wanted and at is not None:
                            found.setdefault(identity, set()).add((stored['type'], at))
        return {identity: next(iter(times)) for identity, times in found.items() if len(times) == 1}

    async def aget_original_source_evidence(self, character_name: str, source_ids: list[str]) -> dict[str, tuple[str, int | float]]:
        return await asyncio.to_thread(self.get_original_source_evidence, character_name, source_ids)

    def retrieve_latest_assistant_texts(
        self,
        character_name: str,
        limit: int,
        *,
        batch_size: int = 256,
    ) -> LatestAssistantTexts:
        """Read the latest text-bearing assistant messages without writing.

        SQLite rows are scanned newest-first so a bounded UI request does not
        materialize the whole history. The returned messages are reversed back
        into chronological order before analysis.

        The per-character engine lock is held for the WHOLE read, not just for
        acquisition: the schema probe and every paging query go through
        ``self.engines[character_name]``, and ``dispose_engine`` takes the same
        lock, so releasing it after acquisition would let a concurrent disposal
        pull the engine out from under a read already in flight — surfacing as
        ``RuntimeError("latest assistant history read failed")``. The work is
        bounded on BOTH axes: at most ``limit`` messages AND a scan budget of
        rows examined, so holding it cannot stall a writer indefinitely even
        for a history whose tail carries almost no assistant rows.
        """
        if limit < 1:
            raise ValueError("limit must be greater than zero")
        if batch_size < 1:
            raise ValueError("batch_size must be greater than zero")
        with self._get_engine_lock(character_name):
            return self._retrieve_latest_assistant_texts_locked(
                character_name, limit, batch_size=batch_size
            )

    def _assistant_bodies_by_rowid(
        self,
        conn,
        table_name: str,
        rowids: list[int],
    ) -> dict[int, object]:
        """Return the stored message for each ASSISTANT row in ``rowids``.

        The role filter runs in SQL when the build supports it, so a user turn's
        body is never transferred into this process. A row missing from the
        result is a row this analysis skips, which is what the caller counts.
        """
        filtered = _supports_json1(conn.engine)
        bodies: dict[int, object] = {}
        for start in range(0, len(rowids), _ASSISTANT_BODY_CHUNK):
            chunk = rowids[start : start + _ASSISTANT_BODY_CHUNK]
            placeholders = ", ".join(f":r{index}" for index in range(len(chunk)))
            sql = (
                f"SELECT rowid, message FROM {table_name} "
                f"WHERE rowid IN ({placeholders})"
            )
            if filtered:
                sql += f" AND {_ASSISTANT_ROW_FILTER}"
            params = {f"r{index}": value for index, value in enumerate(chunk)}
            for row in conn.execute(text(sql), params).fetchall():
                bodies[int(row[0])] = row[1]
        return bodies

    def _retrieve_latest_assistant_texts_locked(
        self,
        character_name: str,
        limit: int,
        *,
        batch_size: int,
    ) -> LatestAssistantTexts:
        """Body of ``retrieve_latest_assistant_texts``; the engine lock is held."""
        try:
            if not self._ensure_engine_exists(character_name, readonly=True):
                return LatestAssistantTexts([], False)
        except MaintenanceModeError:
            return LatestAssistantTexts([], False)

        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        try:
            with self.engines[character_name].connect() as conn:
                columns = conn.execute(
                    text(f"PRAGMA table_info({table_name})")
                ).fetchall()
        except Exception as exc:
            logger.warning(
                "[TimeIndexedMemory] latest assistant schema read failed for %s: %s",
                character_name,
                type(exc).__name__,
            )
            raise RuntimeError("latest assistant history read failed") from exc
        if not columns:
            # PRAGMA table_info returns an EMPTY list for a table that does
            # not exist -- it does not raise -- so an empty or partially
            # restored database read as "a schema with no timestamp column"
            # and the SELECT below then failed against a missing table. That
            # surfaced as a 503, which the panel renders as a retryable
            # error, and no amount of retrying can create the table.
            #
            # No table is exactly what source_available=False already means,
            # and it is the same answer the two branches above give when the
            # engine cannot be opened at all.
            logger.debug(
                "[TimeIndexedMemory] %s has no %s table; reporting no source",
                character_name,
                table_name,
            )
            return LatestAssistantTexts([], False)
        has_timestamp = any(str(row[1]).lower() == "timestamp" for row in columns)

        cursor: tuple[object, int] | None = None
        records: list[tuple[str, str | None]] = []
        record_timestamps: list[datetime | None] = []
        skipped_row_count = 0
        scanned_row_count = 0
        scan_budget = max(
            _LATEST_ASSISTANT_MIN_SCAN_BUDGET,
            limit * _LATEST_ASSISTANT_SCAN_BUDGET_FACTOR,
        )

        while len(records) < limit and scanned_row_count < scan_budget:
            timestamp_expression = "timestamp" if has_timestamp else "NULL"
            sql = (
                f"SELECT {timestamp_expression}, rowid FROM {table_name} "
                "WHERE 1=1"
            )
            params: dict[str, object] = {"page_size": batch_size}
            if cursor is not None:
                cursor_timestamp, cursor_rowid = cursor
                if not has_timestamp:
                    sql += " AND rowid < :cursor_rowid"
                elif cursor_timestamp is None:
                    sql += " AND timestamp IS NULL AND rowid < :cursor_rowid"
                else:
                    sql += (
                        " AND (timestamp IS NULL OR timestamp < :cursor_timestamp "
                        "OR (timestamp = :cursor_timestamp AND rowid < :cursor_rowid))"
                    )
                    params["cursor_timestamp"] = cursor_timestamp
                params["cursor_rowid"] = cursor_rowid
            if has_timestamp:
                # No NULLS LAST: SQLite sorts NULL smallest, so a DESC order
                # already places NULL timestamps last, and the keyword only
                # exists from 3.30.0 (2019). Spelling it cost compatibility with
                # older builds for a clause that changes nothing -- verified
                # identical output for a mixed NULL/non-NULL window.
                sql += " ORDER BY timestamp DESC, rowid DESC LIMIT :page_size"
            else:
                sql += " ORDER BY rowid DESC LIMIT :page_size"

            try:
                with self.engines[character_name].connect() as conn:
                    keys = conn.execute(text(sql), params).fetchall()
                    bodies = (
                        self._assistant_bodies_by_rowid(
                            conn, table_name, [int(key[1]) for key in keys]
                        )
                        if keys
                        else {}
                    )
            except Exception as exc:
                logger.warning(
                    "[TimeIndexedMemory] latest assistant history read failed for %s: %s",
                    character_name,
                    type(exc).__name__,
                )
                raise RuntimeError("latest assistant history read failed") from exc

            if not keys:
                break
            scanned_row_count += len(keys)
            for key in keys:
                message = bodies.get(int(key[1]))
                # Absent because the role filter dropped it, or present and
                # rejected by the parser -- both are rows this analysis skips,
                # and the count has always meant exactly that.
                assistant_record = (
                    None if message is None
                    else _assistant_record_from_stored_message(message)
                )
                if assistant_record is None:
                    skipped_row_count += 1
                    continue
                records.append(assistant_record)
                record_timestamps.append(_coerce_row_timestamp(key[0]))
                if len(records) >= limit:
                    break
            cursor = (keys[-1][0], int(keys[-1][1]))
            if len(keys) < batch_size:
                break
            if scanned_row_count >= scan_budget and len(records) < limit:
                logger.warning(
                    "[TimeIndexedMemory] latest assistant scan budget reached "
                    "for %s after %d rows with %d messages",
                    character_name,
                    scanned_row_count,
                    len(records),
                )

        records.reverse()
        record_timestamps.reverse()
        return LatestAssistantTexts(
            [message for message, _response_id in records],
            True,
            skipped_row_count,
            [response_id for _message, response_id in records],
            record_timestamps,
        )

    async def aretrieve_latest_assistant_texts(
        self,
        character_name: str,
        limit: int,
        *,
        batch_size: int = 256,
    ) -> LatestAssistantTexts:
        return await asyncio.to_thread(
            self.retrieve_latest_assistant_texts,
            character_name,
            limit,
            batch_size=batch_size,
        )

    def _fetch_original_timeframe_page(
        self,
        character_name: str,
        start_time,
        end_time,
        *,
        page_size: int,
        cursor: tuple[object, int] | None,
    ) -> tuple[list[tuple[object, object, object]], tuple[object, int] | None]:
        """Fetch one stable keyset page and close its connection before returning."""
        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        sql = (
            f"SELECT timestamp, rowid, session_id, message FROM {table_name} "
            f"WHERE timestamp BETWEEN :start_time AND :end_time"
        )
        params: dict = {
            "start_time": start_time,
            "end_time": end_time,
            "page_size": page_size,
        }
        if cursor is not None:
            sql += (
                " AND (timestamp > :cursor_timestamp "
                "OR (timestamp = :cursor_timestamp AND rowid > :cursor_rowid))"
            )
            params["cursor_timestamp"], params["cursor_rowid"] = cursor
        sql += " ORDER BY timestamp ASC, rowid ASC LIMIT :page_size"

        # The connection and Result stay entirely inside this call. In
        # particular, async callers run this whole method in ``to_thread`` and
        # only receive the materialized, bounded page after ``__exit__``.
        with self.engines[character_name].connect() as conn:
            result = conn.execute(text(sql), params)
            raw_rows = result.fetchmany(page_size)

        if not raw_rows:
            return [], None
        rows = [(row[0], row[2], row[3]) for row in raw_rows]
        next_cursor = (raw_rows[-1][0], int(raw_rows[-1][1]))
        return rows, next_cursor

    def _has_indexed_timeframe_order(
        self,
        character_name: str,
        start_time,
        end_time,
    ) -> bool:
        """Return whether SQLite can satisfy the keyset order without sorting."""
        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        sql = (
            f"EXPLAIN QUERY PLAN SELECT timestamp, rowid FROM {table_name} "
            "WHERE timestamp BETWEEN :start_time AND :end_time "
            "ORDER BY timestamp ASC, rowid ASC LIMIT 1"
        )
        try:
            with self.engines[character_name].connect() as conn:
                plan = conn.execute(
                    text(sql),
                    {"start_time": start_time, "end_time": end_time},
                ).fetchall()
        except Exception as exc:
            logger.debug(
                "[TimeIndexedMemory] 无法检查时间索引，改用单查询流式读取: %s",
                exc,
            )
            return False
        return not any(
            "USE TEMP B-TREE FOR ORDER BY" in str(row[-1]).upper() for row in plan
        )

    def _iter_readonly_timeframe_stream(
        self,
        character_name: str,
        start_time,
        end_time,
        *,
        batch_size: int,
        limit_rows: int | None,
    ) -> Generator[list[tuple[object, object, object]], None, None]:
        """Fetch bounded batches from one ordered read-only query."""
        table_name = self._validate_table_name(TIME_ORIGINAL_TABLE_NAME)
        sql = (
            f"SELECT timestamp, session_id, message FROM {table_name} "
            "WHERE timestamp BETWEEN :start_time AND :end_time "
            "ORDER BY timestamp ASC, rowid ASC"
        )
        params: dict = {"start_time": start_time, "end_time": end_time}
        if limit_rows is not None and limit_rows > 0:
            sql += " LIMIT :limit_rows"
            params["limit_rows"] = int(limit_rows)
        with self.engines[character_name].connect() as conn:
            result = conn.execute(text(sql), params)
            while True:
                raw_rows = result.fetchmany(batch_size)
                if not raw_rows:
                    return
                yield [(row[0], row[1], row[2]) for row in raw_rows]

    def iter_original_by_timeframe_batches(
        self,
        character_name: str,
        start_time,
        end_time,
        *,
        batch_size: int = 256,
        limit_rows: int | None = None,
    ) -> Iterator[list[tuple[object, object, object]]]:
        """Yield bounded raw-conversation batches in stable chronological order.

        Indexed databases close their connection before each keyset page is
        yielded. A read-only legacy database without that index uses one
        streaming cursor, avoiding a full scan and sort per page. The async
        path confines that cursor to one worker and only returns materialized
        batches across the thread boundary.
        ``limit_rows`` is a total cap across all batches; non-positive values
        retain the list API's historical "no LIMIT" meaning.
        """
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than zero")
        try:
            if not self._ensure_engine_exists(character_name, readonly=True):
                return
        except MaintenanceModeError as exc:
            logger.debug(f"[TimeIndexedMemory] 维护态跳过分批读取 {character_name} 的历史对话: {exc}")
            return

        if not self._has_indexed_timeframe_order(character_name, start_time, end_time):
            stream = self._iter_readonly_timeframe_stream(
                character_name,
                start_time,
                end_time,
                batch_size=batch_size,
                limit_rows=limit_rows,
            )
            try:
                yield from stream
            except Exception as exc:
                logger.warning(f"[TimeIndexedMemory] 单查询流式读取原始对话失败: {exc}")
                raise
            finally:
                stream.close()
            return

        remaining = int(limit_rows) if limit_rows is not None and limit_rows > 0 else None
        cursor: tuple[object, int] | None = None
        while remaining is None or remaining > 0:
            page_size = batch_size if remaining is None else min(batch_size, remaining)
            try:
                rows, cursor = self._fetch_original_timeframe_page(
                    character_name,
                    start_time,
                    end_time,
                    page_size=page_size,
                    cursor=cursor,
                )
            except Exception as exc:
                logger.warning(f"[TimeIndexedMemory] 分批读取原始对话失败: {exc}")
                raise
            if not rows:
                return
            if remaining is not None:
                remaining -= len(rows)
            yield rows

    async def aiter_original_by_timeframe_batches(
        self,
        character_name: str,
        start_time,
        end_time,
        *,
        batch_size: int = 256,
        limit_rows: int | None = None,
    ) -> AsyncIterator[list[tuple[object, object, object]]]:
        """Async batch iterator whose SQLite work is fully contained in workers."""
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than zero")
        try:
            ready = await asyncio.to_thread(
                self._ensure_engine_exists,
                character_name,
                None,
                True,
            )
            if not ready:
                return
        except MaintenanceModeError as exc:
            logger.debug(f"[TimeIndexedMemory] 维护态跳过异步分批读取 {character_name} 的历史对话: {exc}")
            return

        indexed = await asyncio.to_thread(
            self._has_indexed_timeframe_order,
            character_name,
            start_time,
            end_time,
        )
        if not indexed:
            stream = self._iter_readonly_timeframe_stream(
                character_name,
                start_time,
                end_time,
                batch_size=batch_size,
                limit_rows=limit_rows,
            )
            executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="time-index-read",
            )
            loop = asyncio.get_running_loop()
            try:
                while True:
                    done, rows = await loop.run_in_executor(
                        executor,
                        _next_readonly_batch,
                        stream,
                    )
                    if done:
                        return
                    if rows is not None:
                        yield rows
            except Exception as exc:
                logger.warning(f"[TimeIndexedMemory] 异步单查询流式读取原始对话失败: {exc}")
                raise
            finally:
                try:
                    await loop.run_in_executor(executor, stream.close)
                finally:
                    executor.shutdown(wait=True)
            return

        remaining = int(limit_rows) if limit_rows is not None and limit_rows > 0 else None
        cursor: tuple[object, int] | None = None
        while remaining is None or remaining > 0:
            page_size = batch_size if remaining is None else min(batch_size, remaining)
            try:
                rows, cursor = await asyncio.to_thread(
                    self._fetch_original_timeframe_page,
                    character_name,
                    start_time,
                    end_time,
                    page_size=page_size,
                    cursor=cursor,
                )
            except Exception as exc:
                logger.warning(f"[TimeIndexedMemory] 异步分批读取原始对话失败: {exc}")
                raise
            if not rows:
                return
            if remaining is not None:
                remaining -= len(rows)
            yield rows

    # ── FTS5 fact index ─────────────────────────────────────────────

    FACTS_FTS_TABLE = "facts_fts_v2"
    FACTS_FTS_META_TABLE = "facts_fts_meta"
    # v1 (``facts_fts``) stores original text + unicode61, producing one token for a whole Chinese passage,
    # so near-duplicate retrieval never matches (#2703). v2 uses Python-side folding + n-grams, changing
    # both sides' semantics; no old rows are reusable. DROP v1 when creating v2, not to save space but because
    # privacy erasure requires a single index: retaining v1 leaves original text in another table
    # even after delete_fact_from_index.
    _LEGACY_FACTS_FTS_TABLES = ("facts_fts",)

    def _ensure_fts_table(self, character_name: str, readonly: bool = False) -> bool:
        """Ensure the FTS5 virtual table exists.

        The table stores **pre-tokenized** content (see ``fts_tokens``),
        not raw fact text: unicode61 treats a whole run of CJK as one
        token, so raw Chinese is only ever retrievable by an exact
        full-string match. Feeding it space-separated n-grams puts the
        tokenization under our control and keeps the dependency at zero.
        """
        with self._get_engine_lock(character_name):
            if not self._ensure_engine_exists(character_name, readonly=readonly):
                return False
            if readonly:
                try:
                    with self.engines[character_name].connect() as conn:
                        result = conn.execute(
                            text(
                                "SELECT name FROM sqlite_master "
                                "WHERE type='table' AND name = :table_name"
                            ),
                            {"table_name": self.FACTS_FTS_TABLE},
                        )
                        return result.fetchone() is not None
                except Exception as e:
                    logger.debug(f"[TimeIndexedMemory] 只读检查 FTS5 表失败: {e}")
                    return False
            self._assert_timeindex_writable(character_name)
            try:
                with self.engines[character_name].connect() as conn:
                    # fact_id must be UNINDEXED: otherwise the Latin token 'fact' in an OR query
                    # matches every row's id column and turns the candidate set into the entire table.
                    conn.execute(text(
                        f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.FACTS_FTS_TABLE} "
                        f"USING fts5(fact_id UNINDEXED, content, tokenize='unicode61')"
                    ))
                    conn.execute(text(
                        f"CREATE TABLE IF NOT EXISTS {self.FACTS_FTS_META_TABLE} "
                        f"(key TEXT PRIMARY KEY, value TEXT)"
                    ))
                    for legacy in self._LEGACY_FACTS_FTS_TABLES:
                        conn.execute(text(f"DROP TABLE IF EXISTS {legacy}"))
                    conn.commit()
                return True
            except Exception as e:
                logger.warning(f"[TimeIndexedMemory] 创建 FTS5 表失败: {e}")
                return False

    async def a_ensure_fts_table(self, character_name: str) -> None:
        await asyncio.to_thread(self._ensure_fts_table, character_name)

    def index_fact(
        self, character_name: str, fact_id: str, content: str, *, replace: bool = False,
    ) -> bool:
        """Insert (or replace when ``replace=True``) a fact in the FTS5 index.

        What lands in the ``content`` column is the token list from
        ``fts_tokens``, space-joined — never the raw fact text. Nothing
        reads this column back as prose (search returns ids), so the
        stored form is free to be whatever makes matching work.
        Returns True when the index reflects the fact (or already had it in
        insert mode), False when engine/table was unavailable or DB write failed.
        """
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            if not self._ensure_engine_exists(character_name):
                return False
            if not self._ensure_fts_table(character_name):
                return False
            stop_names = collect_stop_names(get_config_manager(), character_name)
            indexed_content = " ".join(fts_tokens(content, stop_names))
            try:
                with self.engines[character_name].connect() as conn:
                    if replace:
                        conn.execute(
                            text(f"DELETE FROM {self.FACTS_FTS_TABLE} WHERE fact_id = :fid"),
                            {"fid": fact_id}
                        )
                    else:
                        # Check for existence first.
                        result = conn.execute(
                            text(f"SELECT fact_id FROM {self.FACTS_FTS_TABLE} WHERE fact_id = :fid"),
                            {"fid": fact_id}
                        )
                        if result.fetchone():
                            return True  # Already indexed.
                    conn.execute(
                        text(f"INSERT INTO {self.FACTS_FTS_TABLE}(fact_id, content) VALUES(:fid, :content)"),
                        {"fid": fact_id, "content": indexed_content}
                    )
                    conn.commit()
                return True
            except Exception as e:
                logger.warning(f"[TimeIndexedMemory] 索引事实失败: {e}")
                return False

    async def aindex_fact(
        self, character_name: str, fact_id: str, content: str, *, replace: bool = False,
    ) -> bool:
        return await asyncio.to_thread(self.index_fact, character_name, fact_id, content, replace=replace)

    # ── v1 → v2 index backfill ──────────────────────────────────────────

    _FTS_BACKFILL_META_KEY = "backfilled_at"

    def fts_index_needs_backfill(self, character_name: str) -> bool:
        """True while the v2 index has never been populated from facts.json.

        The v2 table is created empty (v1's rows are unusable — different
        tokenization on both sides), so without a backfill every fact
        written before the upgrade is invisible to the near-duplicate
        check. An empty table is *not* the signal: a character with no
        facts yet is also empty, and re-scanning it on every write would
        never stop. The marker row is.
        """
        try:
            with self._get_engine_lock(character_name):
                if not self._ensure_engine_exists(character_name, readonly=True):
                    # Even read-only open fails (the db file does not exist or is currently unreadable): treat this
                    # as 'backfill needed'; the write path creates the database, tables, and marker in one convergent pass.
                    # Treating it as 'no backfill needed' would permanently exclude a character without a database
                    # from backfill, even though this is the normal path for brand-new characters.
                    return True
                with self.engines[character_name].connect() as conn:
                    present = {
                        row[0] for row in conn.execute(
                            text(
                                "SELECT name FROM sqlite_master "
                                "WHERE type='table' AND name IN "
                                "(:meta_table, :fts_table)"
                            ),
                            {
                                "meta_table": self.FACTS_FTS_META_TABLE,
                                "fts_table": self.FACTS_FTS_TABLE,
                            },
                        ).fetchall()
                    }
                    # A marker table without an index table (partial repair / manual restore) means the marker is
                    # wrong: trusting it permanently loses historical rows; the next index_fact only creates
                    # an empty table and inserts the current row.
                    if (
                        self.FACTS_FTS_META_TABLE not in present
                        or self.FACTS_FTS_TABLE not in present
                    ):
                        return True
                    row = conn.execute(
                        text(
                            f"SELECT value FROM {self.FACTS_FTS_META_TABLE} "
                            f"WHERE key = :key"
                        ),
                        {"key": self._FTS_BACKFILL_META_KEY},
                    ).fetchone()
                    return row is None
        except MaintenanceModeError:
            raise
        except Exception as e:
            # Report 'backfill needed' if the marker is unreadable, for the same reason as read-only open failure above:
            # reporting no backfill would make the caller mark this process complete, leaving historical facts
            # absent from the index for the rest of the process while Stage-2 appears functional. Requesting
            # backfill costs at most one redundant write attempt (failure returns None without writing
            # a marker), then the next write retries.
            logger.debug(f"[TimeIndexedMemory] 检查 FTS 回填标记失败: {e}")
            return True

    def backfill_fact_index(
        self, character_name: str, rows: list[tuple[object, str]],
    ) -> int | None:
        """Bulk-index ``(fact_id, content)`` pairs, then mark the backfill done.

        Returns the number of rows indexed, or ``None`` if the backfill
        could not run — the caller must not record "done" on a ``None``,
        or a single failed attempt would leave the whole history out of
        the index until the next process start.

        Rows already present are skipped, so a partial previous run (or
        a crash between the inserts and the marker) costs a rescan, not
        duplicate index entries.
        """
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            if not self._ensure_engine_exists(character_name):
                return None
            if not self._ensure_fts_table(character_name):
                return None
            stop_names = collect_stop_names(get_config_manager(), character_name)
            try:
                with self.engines[character_name].connect() as conn:
                    indexed = {
                        r[0] for r in conn.execute(
                            text(f"SELECT fact_id FROM {self.FACTS_FTS_TABLE}")
                        ).fetchall()
                    }
                    # Deduplicate input by fact_id (prefer active rows, which appear first in rows):
                    # an interrupted archive commit can leave the same id in both facts.json and
                    # facts_archive.json. FTS has no uniqueness constraint, so inserting both consumes
                    # two candidate slots and pushes actual near-duplicates out of the window.
                    # Include the type in deduplication keys: id 1 and '1' intentionally identify distinct rows here
                    # (_speaker_trust_fact_id also tags types); merging them permanently excludes
                    # one row from near-duplicate retrieval.
                    seen: set[tuple[str, object]] = set()
                    payload = []
                    for fact_id, content in rows:
                        try:
                            key = (type(fact_id).__name__, fact_id)
                            skip = fact_id is None or fact_id in indexed or key in seen
                        except TypeError:
                            # Unhashable ids (list / dict): the caller already filters via _readable_fact_id;
                            # this is a second defense. A malformed row must not abort the whole
                            # backfill and prevent the marker from ever being written.
                            continue
                        if skip:
                            continue
                        seen.add(key)
                        payload.append({
                            "fid": fact_id,
                            "content": " ".join(fts_tokens(content, stop_names)),
                        })
                    if payload:
                        conn.execute(
                            text(
                                f"INSERT INTO {self.FACTS_FTS_TABLE}(fact_id, content) "
                                f"VALUES(:fid, :content)"
                            ),
                            payload,
                        )
                    conn.execute(
                        text(
                            f"INSERT OR REPLACE INTO {self.FACTS_FTS_META_TABLE}"
                            f"(key, value) VALUES(:key, :value)"
                        ),
                        {
                            "key": self._FTS_BACKFILL_META_KEY,
                            "value": datetime.now().isoformat(),
                        },
                    )
                    conn.commit()
                    return len(payload)
            except Exception as e:
                logger.warning(f"[TimeIndexedMemory] 回填 FTS 索引失败: {e}")
                return None

    def replace_fact_index(self, character_name: str, rows: list[tuple[object, str]]) -> None:
        """Replace only derived fact-search rows after an authoritative snapshot.

        Failures propagate to the memory owner's file rollback and event replay.
        Conversation/archive tables and their ordering remain untouched.
        """
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            if not self._ensure_fts_table(character_name):
                raise OSError('fact_search_index_unavailable')
            stop_names = collect_stop_names(get_config_manager(), character_name)
            seen = set()
            payload = []
            for fact_id, content in rows:
                key = (type(fact_id).__name__, fact_id)
                if key not in seen:
                    seen.add(key)
                    payload.append({'fid': fact_id, 'content': ' '.join(fts_tokens(content, stop_names))})
            with self.engines[character_name].begin() as conn:
                conn.execute(text(f'DELETE FROM {self.FACTS_FTS_TABLE}'))
                if payload:
                    conn.execute(text(f'INSERT INTO {self.FACTS_FTS_TABLE}(fact_id, content) VALUES(:fid, :content)'), payload)
                conn.execute(text(f'INSERT OR REPLACE INTO {self.FACTS_FTS_META_TABLE}(key, value) VALUES(:key, :value)'),
                             {'key': self._FTS_BACKFILL_META_KEY, 'value': datetime.now().isoformat()})

    async def abackfill_fact_index(
        self, character_name: str, rows: list[tuple[object, str]],
    ) -> int | None:
        return await asyncio.to_thread(
            self.backfill_fact_index, character_name, rows,
        )

    def search_similar_facts(
        self, character_name: str, query: str, limit: int = 10,
    ) -> list[tuple[str, float]]:
        """Find textually near-duplicate facts. Returns [(fact_id, overlap), ...].

        ``overlap`` is the ``near_dup_similarity`` score in 0.0..1.0
        (true Dice when >= ``FACT_NEAR_DUP_ARBITRATE_OVERLAP``, or the admission
        floor ``FACT_NEAR_DUP_ARBITRATE_OVERLAP`` for guarded containment hits),
        sorted descending by ``(score, dice, containment)`` — the *higher*,
        the more alike. (The predecessor ``search_facts`` returned raw bm25(),
        which runs the other way and has no fixed scale; the rename is there so
        no caller can keep the old comparison and silently invert its meaning.)

        FTS5 does the retrieval: an OR over the query's tokens, ranked by
        bm25 and cut at ``limit``, so a large history doesn't have to be
        scored row by row in Python. The returned score is then computed
        from the stored token lists, which is what the caller thresholds.
        """
        with self._get_engine_lock(character_name):
            try:
                if not self._ensure_engine_exists(character_name, readonly=True):
                    return []
                if not self._ensure_fts_table(character_name, readonly=True):
                    return []
            except MaintenanceModeError as exc:
                logger.debug(f"[TimeIndexedMemory] 维护态跳过搜索 {character_name} 的 FTS 索引初始化: {exc}")
                return []
            stop_names = collect_stop_names(get_config_manager(), character_name)
            query_tokens = fts_tokens(query, stop_names)
            if not query_tokens:
                # Nothing remains after folding + stripping, probably a name-only query; prevent FTS5
                # from raising a syntax error on an empty query.
                return []
            try:
                # Quote each token separately: FTS5 Boolean keywords (AND / OR / NOT) in bare
                # term positions become operators, and Latin tokens may happen to be these words.
                # Tokens cannot contain `"` (fts_tokens strips it first), so their own contents cannot
                # terminate the quotes. OR joining addresses issue #2703: AND semantics
                # require a rewritten sentence to contain **all** original tokens; one changed word gives zero matches,
                # making the near-duplicate gate ineffective for any rewrite.
                fts_query = ' OR '.join(
                    f'"{t}"' for t in dict.fromkeys(query_tokens)
                )
                with self.engines[character_name].connect() as conn:
                    result = conn.execute(
                        text(
                            f"SELECT fact_id, content, bm25({self.FACTS_FTS_TABLE}) as score "
                            f"FROM {self.FACTS_FTS_TABLE} "
                            f'WHERE {self.FACTS_FTS_TABLE} MATCH :query '
                            f"ORDER BY score LIMIT :limit"
                        ),
                        {"query": fts_query, "limit": limit}
                    )
                    scored_detail = [
                        (row[0], *_near_dup_components(query_tokens, str(row[1] or '').split()))
                        for row in result.fetchall()
                    ]
            except Exception as e:
                logger.debug(f"[TimeIndexedMemory] FTS5 搜索失败（可能是查询为空或语法）: {e}")
                return []
        scored_detail.sort(key=lambda item: (item[1], item[2], item[3]), reverse=True)
        return [(fid, score) for fid, score, _, _ in scored_detail]

    async def asearch_similar_facts(
        self, character_name: str, query: str, limit: int = 10,
    ) -> list[tuple[str, float]]:
        return await asyncio.to_thread(
            self.search_similar_facts, character_name, query, limit,
        )

    def delete_fact_from_index(
        self, character_name: str, fact_id: str, *, strict: bool = False,
    ) -> None:
        """Remove a fact from the FTS5 index.

        ``strict`` is used by privacy erasure: any inability to confirm the
        deletion must abort before the authoritative JSON rows are removed.
        """
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            if not self._ensure_engine_exists(character_name):
                if strict:
                    raise RuntimeError(
                        f"Unable to initialize time index for {character_name}"
                    )
                return
            if not self._ensure_fts_table(character_name):
                if strict:
                    raise RuntimeError(
                        f"Unable to initialize facts FTS index for {character_name}"
                    )
                return
            try:
                with self.engines[character_name].connect() as conn:
                    conn.execute(
                        text(f"DELETE FROM {self.FACTS_FTS_TABLE} WHERE fact_id = :fid"),
                        {"fid": fact_id}
                    )
                    conn.commit()
            except Exception as e:
                if strict:
                    raise RuntimeError(
                        f"Unable to delete fact {fact_id} from FTS index"
                    ) from e
                logger.warning(f"[TimeIndexedMemory] 删除 FTS5 索引失败: {e}")

    async def adelete_fact_from_index(
        self, character_name: str, fact_id: str, *, strict: bool = False,
    ) -> None:
        await asyncio.to_thread(
            self.delete_fact_from_index,
            character_name,
            fact_id,
            strict=strict,
        )

    def rebuild_fact_index(
        self, character_name: str, facts: list[dict],
    ) -> int:
        """Atomically rebuild ``facts_fts_v2`` for ``character_name`` from ``facts``.

        Used after snapshot restore so restored, un-archived, or reverted facts
        immediately match the on-disk ``facts.json`` state for near-duplicate
        checks (instead of retaining stale pre-restore tokens or missing deleted rows).
        """
        with self._get_engine_lock(character_name):
            self._assert_timeindex_writable(character_name)
            if not self._ensure_engine_exists(character_name):
                return 0
            if not self._ensure_fts_table(character_name):
                return 0
            stop_names = collect_stop_names(get_config_manager(), character_name)
            rows: list[tuple[object, str]] = []
            seen_ids: set[tuple[type, object]] = set()
            for f in facts:
                if not isinstance(f, dict):
                    continue
                fid = f.get("id")
                if not isinstance(fid, (str, int, float)) or isinstance(fid, bool) or fid == "":
                    continue
                content = str(f.get("text") or "").strip()
                if not content:
                    continue
                dedup_key = (type(fid), fid)
                if dedup_key in seen_ids:
                    continue
                seen_ids.add(dedup_key)
                rows.append((fid, " ".join(fts_tokens(content, stop_names))))
            try:
                with self.engines[character_name].connect() as conn:
                    conn.execute(text(f"DELETE FROM {self.FACTS_FTS_TABLE}"))
                    for fid, indexed_content in rows:
                        conn.execute(
                            text(
                                f"INSERT INTO {self.FACTS_FTS_TABLE}(fact_id, content) "
                                "VALUES(:fid, :content)"
                            ),
                            {"fid": fid, "content": indexed_content},
                        )
                    conn.commit()
                return len(rows)
            except Exception as e:
                logger.warning(f"[TimeIndexedMemory] 重建 FTS5 索引失败: {e}")
                return 0

    async def arebuild_fact_index(
        self, character_name: str, facts: list[dict],
    ) -> int:
        return await asyncio.to_thread(self.rebuild_fact_index, character_name, facts)
