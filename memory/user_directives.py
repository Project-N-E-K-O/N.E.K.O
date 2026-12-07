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
UserDirectivesManager — per-character store for explicit user ban-topic
directives ("别再提 X / stop saying X / その話はもう / ...").

Motivation
--------
The current-round LLM sees the user's original words; no intervention needed
here. But on the next session restart (archive-triggered / cold start /
reconnect), that message has long been wiped by ``compress_history`` and the
model steps on the landmine again. So confirmed terms are persisted, and
``_build_initial_prompt_parts`` splices a block into the session's system
prompt at startup (after the long-term memory, before the inner thoughts).

Where entries come from
--------
- ``source="llm"``: the memory server's post-turn task
  (``memory.directive_extraction``) runs the model-free prefilter
  ``has_explicit_ban_cue`` over each ordinary user message and, on a hit, one
  small background model call that confirms the request and distills the term.
- ``source="manual"``: the memory browser.
- ``source="regex"``: written by the retired rule-based extractor. Removed
  once per file by the schema-2 migration in ``_load_unlocked``.

Two things the startup injection alone does not cover, both wired on top of
this module:
- **Mid-session**: the system prompt is built once per session, so a directive
  recorded at turn N does not reach the prompt until the next rebuild.
  ``take_pending_injection`` tells ``main_logic`` (L4) there is something new,
  and it writes the rendered block into the next-session cache. Writers live
  in the memory server while the reader is the main server, so "something
  new" is read from the file itself: any active entry whose ``last_seen_at``
  is newer than what this process already handed out (see
  ``_disk_has_unseen_entries_unlocked``). ``mark_pending_injection`` remains
  for same-process writers. This module cannot inject itself — ``memory``
  (L3) may not import upward.
- **Proactive chat**: its Phase 2 prompt is assembled separately and never went
  through ``_build_initial_prompt``. ``get_active_terms`` feeds both its prompt
  section and its output-side drop gate (``find_directive_term_hits``).

Design notes
--------
- **Dedup key**: ``(kind, _term_key(term))`` (NFKC + casefold). Repeated hits → refresh
  ``last_seen_at`` / ``expire_at`` + ``hit_count += 1``; new entries get stored.
- **Storage**: ``memory/{name}/user_directives.json``. Schema: see ``_default_payload``.
  Capped at ``USER_DIRECTIVE_MAX_STORED`` rows; overflow rotates the
  least-recently-seen out (expired rows go first).
- **TTL**: each record's ``expire_at = last_seen_at + _effective_ttl(hit_count)``
  — the base window scaled by how many times the user has repeated it, capped
  at ``USER_DIRECTIVE_TTL_MAX_SECONDS``. Filtered on read; ``purge_expired``
  rewrites the file (optional; lazy is fine).
- **Prompt injection**: ``render_prompt_block(name, lang)`` returns the
  assembled string (with leading newline), "" when empty. Callers just do
  ``prompt += ...``.
- **Concurrency**: per-character ``threading.Lock``, pattern copied from
  ``memory/cursors.py``. Cross-process consistency comes from re-reading the
  file whenever its ``(mtime_ns, size)`` changes.

What is not stored
----------
- Object-less "闭嘴/换话题/shut up": already in this round's context, the
  model sees it; persisting carries no concrete topic, and pushing such intent
  into the next round's prompt would backfire.
- Plain statements like "我不喜欢西瓜" ("I don't like watermelon"): not an
  explicit ban-topic directive; preference extraction belongs to the
  fact/persona pipeline.
- Terms outside length [2, 40].
"""  # noqa: DOCSTRING_CJK
from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from typing import Any, Dict, Iterable, List, Optional

from config import (
    USER_DIRECTIVE_MAX_ACTIVE,
    USER_DIRECTIVE_MAX_STORED,
    USER_DIRECTIVE_TTL_MAX_SECONDS,
    USER_DIRECTIVE_TTL_SECONDS,
)
from config.prompts.prompts_directives import (
    close_cjk_gaps,
    is_semantically_empty_term,
    render_directives_block,
    term_needs_case_sensitive_match,
)
from utils.config_manager import get_config_manager
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")


# Disk schema version: bump directive semantic changes; _load_unlocked handles legacy files.
# 2: entries written by the retired rule-based extractor (source "regex", or no
#    source at all, which predates the field and was always the extractor)
#    are dropped once when a version-1 file is first read. The version written
#    back is the idempotency marker: a version-2 file is never filtered again.
_SCHEMA_VERSION = 2
_SCHEMA_VERSION_WITHOUT_REGEX = 2
_RETIRED_SOURCE = "regex"
# Which source wins when the same term is recorded again: an entry the user
# typed in by hand must not stay labelled as (and later be cleaned up as)
# something an extractor guessed.
_SOURCE_RANK = {"regex": 0, "llm": 1, "manual": 2}

# Only the memory server writes directive files (post-turn extraction, memory
# browser), so only it rewrites a version-1 file. Other processes (the main
# server) apply the same filter in memory and leave the file alone: the
# per-character lock is process-local, and a second writer could put back a
# stale snapshot over a directive the memory server had just stored.
_ON_DISK_MIGRATION = False


def enable_on_disk_migration() -> None:
    """Mark this process as the directive store's writer (memory server startup)."""
    global _ON_DISK_MIGRATION
    _ON_DISK_MIGRATION = True

_SIDECAR_FILENAME = "user_directives.json"

_SAVE_OK = "ok"
_SAVE_SKIPPED = "skipped"
_SAVE_FAILED = "failed"


def _now() -> float:
    return time.time()


def _default_payload() -> Dict[str, Any]:
    return {"version": _SCHEMA_VERSION, "directives": []}


# Shared storage invariant: stripped terms have length 2..40.
# Both reads and record writes use this helper, dropping legacy
# short/long/nonstring terms on next load to keep disk clean (CodeRabbit Minor).
_TERM_MIN_LEN = 2
_TERM_MAX_LEN = 40


def _normalize_term(raw: Any) -> Optional[str]:
    """Normalize a term: ``str.strip()`` then enforce length ∈ [2, 40], else None."""
    if not isinstance(raw, str):
        return None
    term = raw.strip()
    if not (_TERM_MIN_LEN <= len(term) <= _TERM_MAX_LEN):
        return None
    return term


def _effective_ttl(hit_count: Any) -> float:
    """TTL for a directive repeated ``hit_count`` times, capped at the max.

    Linear in the repeat count: saying it once buys the base window, saying it
    again buys another one, and so on until the cap.
    """
    # Single mentions may reflect temporary emotions; repeated ones indicate stable preferences. Cap growth,
    # or dozens of repeats create permanent personas without a current user-visible deletion UI.
    # Use linear, not exponential growth: exponentials reach 30-day caps by hit_count=5,
    # collapsing meaningful more-repeats/longer-memory distinctions too early.
    try:
        hits = int(hit_count)
    except (TypeError, ValueError):
        hits = 1
    hits = max(1, hits)
    return float(min(USER_DIRECTIVE_TTL_SECONDS * hits, USER_DIRECTIVE_TTL_MAX_SECONDS))


def _normalize_entry(raw: Any) -> Optional[Dict[str, Any]]:
    """Normalize one record read from disk into a dict; invalid / missing fields → None (dropped).

    Backward compat: early versions may have had only ``term`` and
    ``created_at`` — this backfills ``last_seen_at`` / ``expire_at`` /
    ``hit_count`` / ``kind`` / ``locale``.

    ⚠️ Fault tolerance: one dirty record (e.g. ``created_at: "abc"``) must not
    fail the whole file load and reset every valid directive. The whole
    function is wrapped in one try/except; this record returns None for the
    caller to drop while keeping the others (CodeRabbit Minor).
    """
    if not isinstance(raw, dict):
        return None
    try:
        term = _normalize_term(raw.get("term"))
        if term is None:
            return None
        kind = raw.get("kind") or "ban_topic"
        if not isinstance(kind, str):
            kind = "ban_topic"
        locale = raw.get("locale") if isinstance(raw.get("locale"), str) else "und"
        try:
            created_at = float(raw.get("created_at") or 0) or _now()
        except (TypeError, ValueError):
            created_at = _now()
        try:
            last_seen_at = float(raw.get("last_seen_at") or created_at)
        except (TypeError, ValueError):
            last_seen_at = created_at
        # Compute hit_count before expire_at because TTL now depends on it through
        # _effective_ttl; legacy backfills need actual counts, or ten-repeat
        # directives load as one-repeat expirations and instantly lose renewal duration.
        try:
            hit_count = int(raw.get("hit_count") or 1)
        except (TypeError, ValueError):
            hit_count = 1
        hit_count = max(1, hit_count)
        # Backfill missing legacy expire_at from last_seen plus each entry's own TTL.
        try:
            expire_at = float(raw.get("expire_at") or 0) or (
                last_seen_at + _effective_ttl(hit_count)
            )
        except (TypeError, ValueError):
            expire_at = last_seen_at + _effective_ttl(hit_count)
        return {
            "term": term,
            "kind": kind,
            "locale": locale,
            "created_at": created_at,
            "last_seen_at": last_seen_at,
            "expire_at": expire_at,
            "hit_count": max(1, hit_count),
            "source": raw.get("source") or "regex",
            **_written_at_field(raw.get("written_at")),
            **_turn_ids_field(raw.get("turn_ids")),
        }
    except Exception:
        return None


def _written_at_field(raw: Any) -> Dict[str, float]:
    """``{"written_at": x}`` for a usable stored value, else ``{}`` (older files)."""
    if isinstance(raw, bool):
        return {}
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return {}
    return {"written_at": value} if value > 0 else {}


# Removals remembered per character for in-flight confirmations.
_REMOVED_AT_MAX = 64

# A cached read taken within this many seconds of the file's mtime is re-read
# next time (coarse timestamps can hide a second save; see _cache_trusted).
_RACY_WINDOW_SECONDS = 2.0

# Smallest step between two ``written_at`` values of one file. Comfortably
# above float resolution for current epoch seconds (~2.4e-7).
_WRITE_MARK_STEP = 1e-5


# Turns already counted per entry, newest last. An unfinished outbox operation
# can wait for a replay across any number of later turns, so the window is
# sized to the entry's own lifetime rather than to "the last few turns": at
# most one hit per turn and a 30-day lifetime cap make 64 different turns
# hitting one term while an older operation is still pending implausible,
# and the list stays a few hundred bytes per entry.
_TURN_IDS_KEPT = 64


def _turn_ids_field(raw: Any) -> Dict[str, List[str]]:
    """``{"turn_ids": [...]}`` for a usable stored list, else ``{}``."""
    if not isinstance(raw, list):
        return {}
    ids = [item for item in raw if isinstance(item, str) and item][-_TURN_IDS_KEPT:]
    return {"turn_ids": ids} if ids else {}


def _write_mark(entry: Dict[str, Any]) -> float:
    """When ``entry`` was last written; older files only have ``last_seen_at``."""
    try:
        return float(entry.get("written_at") or entry.get("last_seen_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_regex_free_version(raw: Any) -> bool:
    """Whether a file's ``version`` says the schema-2 migration already ran."""
    if isinstance(raw, bool):
        return False
    try:
        return int(raw) >= _SCHEMA_VERSION_WITHOUT_REGEX
    except (TypeError, ValueError):
        return False


# -- Matching a term against generated text (shared by every hard consumer) --
#
# Proactive chat's output gate and recall's shared-experience filter must agree
# on what "the text mentions a banned topic" means; a second, looser matcher
# was hiding memories over plain substrings ("it" inside "favorite"). Lives
# here rather than in main_logic so memory-side consumers can reach it.

# Scripts with/without word boundaries: CJK/kana/Hangul concatenate without spaces, requiring substrings; Latin,
# Cyrillic/Greek use spaces, so substrings collide inside longer words. Banning ``it``
# matches ``favorite`` / ``waiting``, silencing all proactive speech (adversarial review
# dropped 3/3 drafts). If term contains any unspaced-script character, fall back to substrings.
_BOUNDARYLESS_SCRIPT_RE = re.compile(
    r"[⺀-鿿぀-ヿ가-힯\uF900-\uFAFFｦ-ﾟ]"
)

# Word-delimited alphabet: ASCII + extended Latin (Spanish/Portuguese accents) + Greek + Cyrillic.
# ⚠️ Never use ``\b``: Python ``\w`` includes Han, so ``\b`` never fires between
# letters and Han; ``今天work很累`` has ``\w`` on both sides of ``work``,
# and ``\bwork\b`` misses entirely. Mixed-language speech (user says "stop talking about
# work", character says "今天work怎么样") is common. Check neighboring word
# characters from the same script family, not generic \w.
_LATIN_WORD_CHAR = r"0-9A-Za-zÀ-ɏͰ-ϿЀ-ӿ"
_LATIN_EDGE_RE = re.compile(rf"[{_LATIN_WORD_CHAR}]")




def _english_plural_suffix(term: str) -> str:
    """Optional regex suffix for the English plural of ``term``'s last word.

    A ban on "horror movie" also covers "Horror movies", "box" covers
    "boxes". The suffix follows the spelling rule (``es`` after s / x / z /
    ch / sh, ``s`` otherwise, either after o), so "car" never reaches
    "cares" and the boundary rule still keeps "it" out of "item".
    """
    last = term[-1]
    if not (last.isascii() and last.isalpha()):
        return ""
    lowered = term.lower()
    if lowered.endswith(("s", "x", "z", "ch", "sh")):
        return "(?:es)?"
    if lowered.endswith("o"):
        return "(?:s|es)?"
    return "s?"


def _normalize_for_match(text: str) -> str:
    """Compatibility-normalize (NFKC) the copy used for comparison only.

    - Composed and decomposed accents compare equal (``e`` + combining acute
      vs ``é``), or an accented Spanish/Portuguese ban would never match.
    - Full-width and half-width forms compare equal (``ＰＳ５`` vs ``PS5``,
      half-width ``ｶﾀｶﾅ`` vs ``カタカナ``), and compatibility ideographs fold
      to their unified form: these are the same word written differently.
    - Side effect: ``①`` / ``™`` / ``㎏`` / superscript digits fold to plain
      ``1`` / ``TM`` / ``kg`` / digits, which can add a few matches. Acceptable
      here because the hard gates already lean toward blocking (a false hit
      costs one skipped line).

    Stored terms, rendered prompts and logs never see this form.
    """  # noqa: DOCSTRING_CJK
    return unicodedata.normalize("NFKC", text)


def _term_key(term: str) -> str:
    """Identity of a stored term: ``ＰＳ５`` and ``ps5`` are one entry.

    Same folding the hard gates match with, so a term they treat as one word
    is stored, refreshed and removed as one entry.
    """  # noqa: DOCSTRING_CJK
    return _normalize_for_match(term).casefold()


def _term_in_text(term: str, text_prepared: str, *, fold_case: bool = True) -> bool:
    """Whether ``term`` occurs in a text the caller already normalized.

    Latin/Cyrillic/Greek terms match only when not glued to another letter of
    the same family; CJK/kana/hangul are written without spaces and can only
    be matched as substrings.

    ⚠️ ``fold_case`` must agree with how the caller prepared ``text_prepared``:
    True expects a casefolded text, False expects one that kept its case. A
    capitalized term (``US``, ``Us``, ``Her``) is a proper name, and matching it
    case-insensitively would fire on every ordinary ``us`` / ``her`` — see
    ``term_needs_case_sensitive_match``.
    """
    normalized_term = _normalize_for_match(term)
    folded_term = normalized_term.casefold() if fold_case else normalized_term
    if not folded_term:
        return False
    if _BOUNDARYLESS_SCRIPT_RE.search(folded_term):
        return close_cjk_gaps(folded_term) in close_cjk_gaps(text_prepared)
    # ⚠️ Boundaries matter only when both term ends are word-delimited characters. ``my ex`` ends
    # with letters, fine; a punctuation-ended term places lookarounds outside the punctuation,
    # nearly always missing. Fall back to substrings, favoring extra blocking.
    if not (_LATIN_EDGE_RE.match(folded_term[0])
            and _LATIN_EDGE_RE.match(folded_term[-1])):
        return folded_term in text_prepared
    # re already caches compiled patterns; no extra lru_cache.
    plural = _english_plural_suffix(folded_term)
    return re.search(
        rf"(?<![{_LATIN_WORD_CHAR}]){re.escape(folded_term)}{plural}"
        rf"(?![{_LATIN_WORD_CHAR}])",
        text_prepared,
    ) is not None


def find_directive_term_hits(text: str, terms: Iterable[str]) -> List[str]:
    """Banned ``terms`` that ``text`` mentions, in ``terms`` order. Never raises.

    The single matching rule for every hard consumer (proactive output gate,
    shared-experience recall):

    - Traditional/Simplified folded on both sides (``memory.script_fold``): a
      ban typed as "遊戲" must still catch "游戏".
    - Unicode NFKC on both sides, comparison copies only (``_normalize_for_match``).
    - Word boundaries for Latin/Cyrillic/Greek terms (an English plural
      ``s`` / ``es`` on the last word still counts), substrings for scripts
      written without spaces, ignoring whitespace between Han / kana
      characters (``_term_in_text``).
    - Bare referents (``这个`` / ``this`` / ``me``) skipped: matching the most
      common words of a language would silence everything for the directive's
      whole lifetime (``is_semantically_empty_term``).
    - Capitalized pronoun-shaped names (``US`` / ``Her``) matched with case,
      everything else case-insensitively (``term_needs_case_sensitive_match``).
    """  # noqa: DOCSTRING_CJK
    if not isinstance(text, str) or not text.strip():
        return []
    term_list = [t for t in terms or () if isinstance(t, str) and t.strip()]
    if not term_list:
        return []

    def _no_fold(value: str) -> str:
        return value

    # ⚠️ Fallback keeps matching without folding instead of giving up: losing the
    # fold still blocks every same-script hit, while returning [] would push an
    # explicitly banned topic back at the user. The import sits inside the try
    # because narrow entry points are exactly where it can fail.
    try:
        from memory.script_fold import fold_script
        folded = fold_script(_normalize_for_match(text)).casefold()
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("[UserDirectives] script fold unavailable: %s", exc)
        fold_script = _no_fold
        folded = _normalize_for_match(text).casefold()
    # Same order as the term side: NFKC first, then the script fold, or a
    # compatibility form (a Kangxi radical) folds differently on each side.
    cased = fold_script(_normalize_for_match(text))
    hits: List[str] = []
    for term in term_list:
        # Normalize before the referent and case checks: a full-width "ＵＳ"
        # or "ｔｈｉｓ" must be judged as the "US" / "this" it folds to.
        normalized_term = _normalize_for_match(term)
        if is_semantically_empty_term(normalized_term):
            continue
        folded_term = fold_script(normalized_term)
        case_sensitive = term_needs_case_sensitive_match(folded_term)
        if _term_in_text(
            folded_term,
            cased if case_sensitive else folded,
            fold_case=not case_sensitive,
        ):
            hits.append(term)
    return hits


class UserDirectivesManager:
    """Per-character ban-topic store (thread-safe).

    Usage:
        mgr = get_user_directives_manager()
        mgr.record(lanlan_name, locale="zh", kind="ban_topic", term="加班", source="llm")
        block = mgr.render_prompt_block(lanlan_name, lang='zh')
        # concat the block straight onto the system prompt tail

    A single process-wide instance ``_GLOBAL_MANAGER`` (see module tail).
    """  # noqa: DOCSTRING_CJK

    def __init__(self) -> None:
        self._config_manager = get_config_manager()
        self._cache: Dict[str, List[Dict[str, Any]]] = {}
        self._cache_stat: Dict[str, Optional[tuple[int, int, int]]] = {}
        # Wall time each cached read was taken; see ``_cache_trusted``.
        self._cache_read_at: Dict[str, float] = {}
        # Per-file ``write_mark``: the highest ``written_at`` handed out so far.
        self._write_mark: Dict[str, float] = {}
        # Removal counter value of recent removals per character (term
        # casefold, or None for a clear); see ``record(unless_removed_since=...)``.
        self._removed_at: Dict[str, Dict[Optional[str], int]] = {}
        # Increments on every removal / clear (see ``removal_mark``).
        self._removal_seq = 0
        self._locks: Dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # Process-local flags for characters with newly persisted directives not yet injected into live sessions.
        # Store names only, not term lists. Injection requires the complete active
        # list, symmetric with _build_initial_prompt; render_prompt_block
        # computes it fresh. Storing terms adds deduplication/cap handling and
        # conflicts with complete-render semantics over new versus all terms.
        self._pending_injection: set[str] = set()
        self._pending_guard = threading.Lock()
        # Cross-process half of the pending flag: the newest ``last_seen_at``
        # this process has already reported through ``take_pending_injection``,
        # per character. Starts at construction time, because everything
        # older was already on disk when this process could first build a
        # session prompt from it.
        self._injection_origin = _now()
        self._injection_watermark: Dict[str, float] = {}
        # Names retired by ``retire_character``; see ``_write_file_path``.
        self._retired: set[str] = set()

    # ── path / lock ───────────────────────────────────────────

    def _file_path(self, name: str) -> str:
        """Return the storage path for reading; never creates the character directory."""
        return os.path.join(
            str(self._config_manager.memory_dir),
            name,
            _SIDECAR_FILENAME,
        )

    def _write_file_path(self, name: str) -> Optional[str]:
        """Return the save target, or None when fenced, unsafe, or retired-and-absent."""
        from memory import _is_within_memory_root, ensure_character_dir
        from utils.character_memory import is_character_write_fenced

        if is_character_write_fenced(name):
            return None
        memory_dir = self._config_manager.memory_dir
        character_dir = os.path.join(str(memory_dir), name)
        if not _is_within_memory_root(str(memory_dir), name, character_dir):
            return None
        if name in getattr(self, "_retired", ()):
            if not os.path.isdir(character_dir):
                return None
            return os.path.join(character_dir, _SIDECAR_FILENAME)
        return os.path.join(
            ensure_character_dir(memory_dir, name),
            _SIDECAR_FILENAME,
        )

    def _get_lock(self, name: str) -> threading.Lock:
        if name not in self._locks:
            with self._locks_guard:
                if name not in self._locks:
                    self._locks[name] = threading.Lock()
        return self._locks[name]

    @staticmethod
    def _stat_path(path: str) -> Optional[tuple[int, int, int]]:
        """File identity for the read cache: ``(mtime_ns, size, inode)``.

        The inode matters because every save is an atomic replace (a new
        file), while mtime alone can repeat on coarse clocks or file systems
        (Windows ticks ~15.6 ms) and two saves can have the same size. Without
        it, another process's write could hide behind a cached older read.
        """
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def _cache_trusted(self, name: str, disk_stat: Optional[tuple[int, int, int]]) -> bool:
        """Whether the cached read of ``name`` still describes the file.

        Same identity is necessary but not enough: a file system with coarse
        timestamps (Windows ~15.6 ms, FAT 2 s) can give two saves made close
        together the same mtime, and an atomic replace can reuse an inode
        number. So a read taken while the file's mtime was still within
        ``_RACY_WINDOW_SECONDS`` of the read is not trusted ("racily clean",
        the rule git uses for its index); once the file has been quiet for
        that long, the cache is used as before. A cache left by this
        process's own save is always trusted: it is what was written.
        """
        if self._cache_stat.get(name) != disk_stat:
            return False
        if disk_stat is None:
            return True
        read_at = self._cache_read_at.get(name, 0.0)
        return read_at - disk_stat[0] / 1e9 >= _RACY_WINDOW_SECONDS

    def _note_removed(self, name: str, term_key: Optional[str]) -> None:
        """Remember a removal (``None`` = the whole list) for in-flight writers.

        Caller holds the character lock. Process memory only: the requests it
        protects (background confirmations started before the removal) do not
        outlive the process either.
        """
        with self._pending_guard:
            self._removal_seq += 1
            seq = self._removal_seq
        stamps = self._removed_at.setdefault(name, {})
        stamps[term_key] = seq
        if len(stamps) > _REMOVED_AT_MAX:
            for key in sorted(stamps, key=stamps.get)[: len(stamps) - _REMOVED_AT_MAX]:
                stamps.pop(key, None)

    def removal_mark(self) -> int:
        """The current removal counter; pass it later as ``unless_removed_since``.

        A counter, not a clock: a clock with coarse ticks (Windows, ~15.6 ms)
        can give a removal and a request started right after it the same
        stamp. Every removal takes the next number, so "removed after the
        request started" is exact.
        """
        with self._pending_guard:
            return self._removal_seq

    def _removed_since(self, name: str, key: tuple, since: int) -> bool:
        """Whether ``key``'s term, or the whole list, was removed after mark ``since``."""
        stamps = self._removed_at.get(name) or {}
        return any(stamps.get(k, 0) > since for k in (key[1], None))

    def invalidate_cache(self, name: str) -> None:
        """Drop cached directives for ``name`` so the next read reloads from disk."""
        if not name:
            return
        with self._get_lock(name):
            self._cache.pop(name, None)
            self._cache_stat.pop(name, None)

    def evict_character(self, name: str) -> None:
        """Forget a live identity whose file changed underneath us, lifting retirement."""
        if not name:
            return
        with self._get_lock(name):
            self._retired.discard(name)
            self._cache.pop(name, None)
            self._cache_stat.pop(name, None)

    def retire_character(self, name: str) -> None:
        """Drop cache and mark ``name`` retired so late writes do not recreate a deleted dir."""
        if not name:
            return
        with self._get_lock(name):
            self._retired.add(name)
            self._cache.pop(name, None)
            self._cache_stat.pop(name, None)
        with self._pending_guard:
            self._pending_injection.discard(name)

    def revive_character(self, name: str) -> None:
        """Lift retirement for a live character without touching its live cache."""
        if not name:
            return
        with self._get_lock(name):
            self._retired.discard(name)

    # -- Load/save under caller-held locks --

    def _load_unlocked(self, name: str) -> List[Dict[str, Any]]:
        path = self._file_path(name)
        # Taken before the stat: a write landing between the two must count as
        # "after the read", never as already covered by it.
        read_started = time.time()
        disk_stat = self._stat_path(path)
        if name in self._cache and (
            name not in self._cache_stat or self._cache_trusted(name, disk_stat)
        ):
            return self._cache[name]
        directives: List[Dict[str, Any]] = []
        needs_migration = False
        write_mark = 0.0
        if disk_stat is not None:
            try:
                import json
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                items_raw = raw.get("directives") if isinstance(raw, dict) else None
                if isinstance(items_raw, list):
                    for r in items_raw:
                        norm = _normalize_entry(r)
                        if norm is not None:
                            directives.append(norm)
                needs_migration = isinstance(raw, dict) and not _is_regex_free_version(
                    raw.get("version")
                )
                if isinstance(raw, dict):
                    write_mark = _written_at_field(raw.get("write_mark")).get("written_at", 0.0)
            except Exception as exc:  # Corrupt files are nonfatal; restart empty.
                logger.warning(
                    "[UserDirectives] load failed for %s, starting empty: %s",
                    name, exc,
                )
                directives = []
        self._cache[name] = directives
        self._cache_stat[name] = disk_stat
        self._cache_read_at[name] = read_started
        self._write_mark[name] = write_mark
        if needs_migration:
            self._drop_retired_entries_unlocked(name)
        return self._cache[name]

    def _drop_retired_entries_unlocked(self, name: str) -> None:
        """One-time schema-2 migration: drop what the retired regex extractor stored.

        Those terms were cut from casual speech by rules that could not tell an
        idiom from a request (whole half-sentences, "哈哈", ASR fragments), and
        they keep hard-blocking proactive chat and recall for up to 30 days.
        Manual entries and anything the model confirmed stay. The file is
        rewritten as version 2 even when nothing was dropped, which is what
        stops the next read from running this again; if the write does not
        happen (fenced, retired, disk error) the filtered list still serves
        this process and the next start tries again.

        Only the writer process (``enable_on_disk_migration``) saves; other
        processes filter their cache only. Inside the writer every change to
        a character's file holds that character's lock, so the rewrite cannot
        overwrite a directive stored in between.

        Entries recorded by the old extractor and later added again by hand
        were relabelled ``manual`` only from this version on (``record``);
        such an overlap stored before the upgrade still reads as ``regex`` and
        is dropped. Nothing on disk tells the two apart.
        """  # noqa: DOCSTRING_CJK
        entries = self._cache.get(name, [])
        kept = [e for e in entries if e.get("source") != _RETIRED_SOURCE]
        self._cache[name] = kept
        if not _ON_DISK_MIGRATION:
            # Read-only process: the cache stat still points at the version-1
            # file, so a later write by the memory server reloads normally.
            return
        status = self._save_unlocked(name)
        if len(kept) != len(entries):
            # Counts only: the dropped terms are what the user asked not to hear.
            logger.info(
                "[UserDirectives] %s: removed %d rule-extracted directive(s) (save=%s)",
                name, len(entries) - len(kept), status,
            )

    def _save_unlocked(self, name: str, *, raise_on_error: bool = False) -> str:
        # Synchronous on purpose: every caller is either a sync method that the
        # async twins below run through ``asyncio.to_thread``, or a read whose
        # one-time schema migration (``_drop_retired_entries_unlocked``) writes
        # a file of a few hundred bytes once per character.
        path = self._write_file_path(name)
        if path is None:
            logger.info(
                "[UserDirectives] skipped save for %s: write fenced, unsafe, or retired character",
                name,
            )
            if raise_on_error:
                raise PermissionError(f"Character memory write blocked for {name!r}")
            return _SAVE_SKIPPED
        payload = {
            "version": _SCHEMA_VERSION,
            # Highest ``written_at`` ever handed out for this file, kept even
            # when that entry is removed later (see ``record``).
            "write_mark": self._write_mark.get(name, 0.0),
            "directives": self._cache.get(name, []),
        }
        try:
            atomic_write_json(path, payload, indent=2, ensure_ascii=False)  # noqa: ASYNC_BLOCK — Sync by design, see the comment above.
            self._cache_stat[name] = self._stat_path(path)
            # Our own save: the cache is exactly what is on disk. Only reads of
            # another process's writes need the racy-clean check.
            self._cache_read_at[name] = float("inf")
            return _SAVE_OK
        except Exception as exc:
            logger.warning("[UserDirectives] save failed for %s: %s", name, exc)
            if raise_on_error:
                raise
            return _SAVE_FAILED

    # ── public API ────────────────────────────────────────────

    def record(
        self,
        name: str,
        *,
        locale: str,
        kind: str,
        term: str,
        source: str = "manual",
        now: Optional[float] = None,
        said_at: Optional[float] = None,
        unless_removed_since: Optional[int] = None,
        turn_id: Optional[str] = None,
        raise_on_error: bool = False,
    ) -> Dict[str, Any]:
        """Register a directive; an existing ``(kind, _term_key(term))`` hit refreshes it.

        Returns the final persisted dict (with merged/refreshed fields); invalid
        input (term not a str / empty after trim / length out of range) or a
        fenced/retired character returns an empty dict (or raises
        ``PermissionError`` when ``raise_on_error=True``).

        The write boundary goes through ``_normalize_term`` -- sharing the same
        length invariant as ``_normalize_entry``'s read validation, so the
        on-disk state always satisfies ``[_TERM_MIN_LEN, _TERM_MAX_LEN]``.

        ``unless_removed_since`` must be a value returned by ``removal_mark()``
        (a removal counter, not a time): the write is dropped if the term was
        removed, or the list cleared, after that mark was taken.
        """
        if not name:
            return {}
        term_norm = _normalize_term(term)
        if term_norm is None:
            return {}
        term = term_norm
        key = (kind, _term_key(term))
        with self._get_lock(name):
            # ``ts`` is when the user said it (the caller may pass the turn's
            # time, which can be older than an entry written a moment ago).
            # ``written_at`` is when this write lands, taken under the lock: the
            # cross-process pending check compares it, so it must follow the
            # order writes land in, whatever the turns' own times are.
            ts = float(now if now is not None else _now())
            # ``said`` dates the directive (last_seen / TTL); ``ts`` is the
            # commit time and decides what is already expired when rotating. A
            # replayed old turn must not count as alive just because it is
            # dated in the past, nor push out a directive that still is.
            said = float(said_at) if said_at is not None else ts
            if unless_removed_since is not None and self._removed_since(
                name, key, int(unless_removed_since),
            ):
                # The user removed this term (or cleared the list) while the
                # request was being confirmed; putting it back would undo that.
                return {}
            entries = self._load_unlocked(name)
            # Strictly after every write already in the file: Windows clocks
            # tick about every 15.6 ms, and two writes in one tick must still
            # read as two separate events to the pending check.
            # The file-level high-water mark covers entries since removed: a
            # write must never reuse a stamp the reader may already have seen.
            written_at = max(
                _now(),
                max(
                    [self._write_mark.get(name, 0.0)] + [_write_mark(e) for e in entries]
                ) + _WRITE_MARK_STEP,
            )
            self._write_mark[name] = written_at
            prev = [dict(e) for e in entries]
            self._merge_same_key_unlocked(name, entries, key)
            entries = self._cache.get(name, entries)
            target: Optional[Dict[str, Any]] = None
            for e in entries:
                if (e["kind"], _term_key(e["term"])) == key:
                    if turn_id and turn_id in (e.get("turn_ids") or ()):
                        # The same turn again (an outbox replay after a restart):
                        # already counted, so nothing is written. Reported as
                        # "not written" so the caller does not flag a pending
                        # injection or count it as stored. Any merge above
                        # is undone too: the cache must match the file.
                        self._cache[name] = prev
                        return {}
                    hits = int(e.get("hit_count", 1)) + 1
                    # Never moved backwards: an older turn confirmed after a newer
                    # one must not shorten a directive that is already longer-lived.
                    last_seen = max(float(e.get("last_seen_at", 0)), said)
                    e["last_seen_at"] = last_seen
                    # Renewal uses the incremented repeat count; this repetition itself
                    # proves another user reminder and must affect current renewal,
                    # not wait for another future hit. Counted from the newest
                    # mention, whichever order the mentions were confirmed in.
                    e["expire_at"] = max(
                        float(e.get("expire_at", 0)), last_seen + _effective_ttl(hits),
                    )
                    e["hit_count"] = hits
                    e["written_at"] = written_at
                    if turn_id:
                        e["turn_ids"] = (list(e.get("turn_ids") or ()) + [turn_id])[-_TURN_IDS_KEPT:]
                    if _SOURCE_RANK.get(source, 0) > _SOURCE_RANK.get(e.get("source"), 0):
                        e["source"] = source
                    target = e
                    break
            if target is None:
                target = {
                    "term": term,
                    "kind": kind,
                    "locale": locale or "zh",
                    "created_at": said,
                    "last_seen_at": said,
                    "expire_at": said + _effective_ttl(1),
                    "hit_count": 1,
                    "source": source,
                    "written_at": written_at,
                    **({"turn_ids": [turn_id]} if turn_id else {}),
                }
                entries.append(target)
            # Rotate both refreshed and newly inserted entries to enforce storage cap.
            self._rotate_unlocked(name, now=ts)
            try:
                status = self._save_unlocked(name, raise_on_error=raise_on_error)
            except Exception:
                self._cache[name] = prev
                raise
            if status in (_SAVE_SKIPPED, _SAVE_FAILED):
                # Not on disk: the cache must not claim it is (nor remember the
                # turn id), or a retry of the same turn would be taken as done.
                self._cache[name] = prev
                return {}
            return self._report_if_kept(name, target)

    def _merge_same_key_unlocked(
        self, name: str, entries: List[Dict[str, Any]], key: tuple,
    ) -> None:
        """Fold entries that only differ in width into the first one.

        Files written before the key folded width can hold ``ＰＳ５`` and
        ``ps5`` as two entries. When ``key`` is written again they become one,
        keeping the user's first spelling, the summed hits, the longest
        lifetime and every counted turn id, so the refresh lands on the whole
        history. Only the writing path calls this, so readers never rewrite.
        """  # noqa: DOCSTRING_CJK
        same = [e for e in entries if (e["kind"], _term_key(e["term"])) == key]
        if len(same) < 2:
            return
        head, rest = same[0], same[1:]
        turn_ids: List[str] = []
        for e in same:
            for tid in e.get("turn_ids") or ():
                if tid not in turn_ids:
                    turn_ids.append(tid)
        head["hit_count"] = sum(int(e.get("hit_count", 1)) for e in same)
        head["created_at"] = min(float(e.get("created_at", 0)) for e in same)
        head["last_seen_at"] = max(float(e.get("last_seen_at", 0)) for e in same)
        head["expire_at"] = max(float(e.get("expire_at", 0)) for e in same)
        head["source"] = max(
            (e.get("source") for e in same), key=lambda s: _SOURCE_RANK.get(s, 0),
        )
        if turn_ids:
            head["turn_ids"] = turn_ids[-_TURN_IDS_KEPT:]
        dropped = {id(e) for e in rest}
        self._cache[name] = [e for e in entries if id(e) not in dropped]

    def _report_if_kept(
        self, name: str, entry: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Return ``entry`` only if rotate kept it; ``{}`` when it was evicted.

        Caller holds the lock and has already rotated + persisted.
        """
        # Rotation can evict the just-written entry on both new/refresh branches: stable
        # ties retain old order, placing appended new entries at the truncated tail;
        # refresh timestamps may also precede existing ones. Existing cap-sized active
        # sets whose last_seen all >=ts trigger this through
        # NTP/resume/dual-boot timezone clock rollback in Windows desktop usage,
        # or same-millisecond ties.
        #
        # Unconditional success makes arecord -> mark_pending_injection
        # schedule rendering for terms absent from disk/memory,
        # disabling repeated bans in both current and next sessions.
        #
        # Share one helper across both branches. Refresh initially omitted this check
        # because its rotation was added later to fix oversized legacy files,
        # without reevaluating return values, caught as greptile P1.
        if any(item is entry for item in self._cache.get(name, ())):
            return dict(entry)
        # Never print raw banned terms: users explicitly rejected hearing them,
        # e.g. ex-partners/illness/deceased names, and this logger persists to disk. The same
        # proactive gate rule already replaced terms=%s with counts, but this
        # helper reintroduced raw terms, caught by greptile P1. Character name and the
        # diagnostic message suffice without exposing which term.
        logger.warning(
            "[UserDirectives] %s: a directive was rotated out immediately "
            "(store at cap with newer timestamps); not reporting it as recorded",
            name,
        )
        return {}

    def _rotate_unlocked(self, name: str, *, now: float) -> int:
        """Cap the stored list at ``USER_DIRECTIVE_MAX_STORED``, oldest first.

        Returns the number of entries dropped. Caller holds the lock.
        """
        entries = self._cache.get(name)
        if not entries or len(entries) <= USER_DIRECTIVE_MAX_STORED:
            return 0
        # Purge expired entries before last_seen eviction: get_active cannot see dead
        # directives, so letting them displace live user intent substitutes
        # dead data for actual preferences.
        alive = [e for e in entries if float(e.get("expire_at", 0)) > now]
        expired_dropped = len(entries) - len(alive)
        if len(alive) > USER_DIRECTIVE_MAX_STORED:
            # Keep latest N by last_seen_at, matching get_active ordering;
            # injection takes newest while eviction removes least recently mentioned.
            alive.sort(key=lambda e: float(e.get("last_seen_at", 0)), reverse=True)
            alive = alive[:USER_DIRECTIVE_MAX_STORED]
        dropped = len(entries) - len(alive)
        self._cache[name] = alive
        if dropped > expired_dropped:
            logger.info(
                "[UserDirectives] %s: rotated out %d directive(s) over the "
                "%d cap (%d of them already expired)",
                name, dropped, USER_DIRECTIVE_MAX_STORED, expired_dropped,
            )
        return dropped

    # -- Mid-session pending-injection flags --

    def mark_pending_injection(self, name: str) -> None:
        """Flag that ``name`` has fresh directives not yet pushed into a live session."""
        if not name:
            return
        with self._pending_guard:
            self._pending_injection.add(name)

    def take_pending_injection(self, name: str, *, now: Optional[float] = None) -> bool:
        """Consume the pending state for ``name``; True when there was any.

        Two sources, either is enough:
        - the in-process flag set by ``mark_pending_injection``;
        - the file: an active entry written or refreshed by **another process**
          (the memory server's post-turn extraction, the memory browser) since
          this process last reported. See ``_disk_has_unseen_entries_unlocked``.

        Take-once: both are cleared even if the caller then fails to inject.
        A dropped injection costs at most the pre-existing behaviour (the block
        still lands at the next session rebuild), whereas a flag that survives
        a failure would re-inject the same block on every later turn.

        Reads the file (stat, and a parse when it changed); async callers go
        through ``atake_pending_injection``.
        """
        if not name:
            return False
        with self._pending_guard:
            flagged = name in self._pending_injection
            self._pending_injection.discard(name)
        with self._get_lock(name):
            unseen = self._disk_has_unseen_entries_unlocked(name, now=now)
        return flagged or unseen

    async def atake_pending_injection(self, name: str) -> bool:
        """Async twin of ``take_pending_injection``; file checks run off the event loop."""
        import asyncio
        return await asyncio.to_thread(self.take_pending_injection, name)

    def _disk_has_unseen_entries_unlocked(
        self, name: str, *, now: Optional[float] = None,
    ) -> bool:
        """Whether the file holds an active entry newer than this process last reported.

        "Newer" compares each entry's ``written_at`` (when the write landed,
        stamped under the writer's lock; ``last_seen_at`` for older files)
        against a per-character watermark, which then moves up to the newest
        value seen. Not ``last_seen_at``: that is when the user said it, and an
        older turn confirmed after a newer one would carry an older value and
        be missed for good. A watermark rather than a remembered term set, so
        a repeated ban (same term, rewritten) is reported again, as an
        in-process repeat always was; and the watermark follows the entries'
        own stamps rather than the time of this check, so an entry stamped
        just before a check but written just after it is still caught next
        time. Removals and expiries never report: there is nothing new to add.

        Caller holds the character lock.
        """
        entries = self._load_unlocked(name)
        ts = float(now if now is not None else _now())
        newest = max(
            (
                _write_mark(e)
                for e in entries
                if float(e.get("expire_at", 0)) > ts
            ),
            default=0.0,
        )
        mark = self._injection_watermark.get(name)
        if mark is None:
            # First look for this character: anything written at or after this
            # process started counts. ``>=``, because a coarse clock (Windows,
            # ~15.6 ms) can give a write the very same stamp as the start; a
            # duplicate block is harmless, a missed directive is not.
            if newest < self._injection_origin:
                return False
        elif newest <= mark:
            return False
        self._injection_watermark[name] = newest
        return True

    def get_active(
        self,
        name: str,
        *,
        now: Optional[float] = None,
        limit: int = USER_DIRECTIVE_MAX_ACTIVE,
    ) -> List[Dict[str, Any]]:
        """Return up to ``limit`` unexpired records, sorted by last_seen_at descending."""
        if not name:
            return []
        ts = float(now if now is not None else _now())
        with self._get_lock(name):
            entries = self._load_unlocked(name)
            alive = [dict(e) for e in entries if float(e.get("expire_at", 0)) > ts]
        alive.sort(key=lambda e: float(e.get("last_seen_at", 0)), reverse=True)
        if limit and limit > 0:
            alive = alive[:limit]
        return alive

    def purge_expired(self, name: str, *, now: Optional[float] = None) -> int:
        """Lazy cleanup: delete expired entries and persist; returns the number deleted."""
        if not name:
            return 0
        ts = float(now if now is not None else _now())
        with self._get_lock(name):
            entries = self._load_unlocked(name)
            before = len(entries)
            kept = [e for e in entries if float(e.get("expire_at", 0)) > ts]
            removed = before - len(kept)
            if removed:
                prev = list(entries)
                self._cache[name] = kept
                if self._save_unlocked(name) in (_SAVE_SKIPPED, _SAVE_FAILED):
                    self._cache[name] = prev
                    return 0
            return removed

    def get_active_terms(
        self,
        name: str,
        *,
        now: Optional[float] = None,
    ) -> List[str]:
        """Active terms only, newest-first — the shape output-side filters want."""
        return [e["term"] for e in self.get_active(name, now=now) if e.get("term")]

    def render_prompt_block_with_terms(
        self,
        name: str,
        lang: str = "zh",
        *,
        now: Optional[float] = None,
    ) -> tuple[List[str], str]:
        """Return ``(active_terms, rendered_block)`` from a single locked snapshot."""
        terms = self.get_active_terms(name, now=now)
        if not terms:
            return [], ""
        return terms, render_directives_block(terms, lang)

    def render_prompt_block(
        self,
        name: str,
        lang: str,
        *,
        now: Optional[float] = None,
    ) -> str:
        """Render active terms into a system-prompt fragment. Returns "" when empty."""
        _, block = self.render_prompt_block_with_terms(name, lang, now=now)
        return block

    def clear(self, name: str) -> None:
        """Entry point for tests / manual user clearing."""
        if not name:
            return
        with self._get_lock(name):
            if self._stat_path(self._file_path(name)) is None:
                self._cache.pop(name, None)
                self._cache_stat.pop(name, None)
            else:
                self._note_removed(name, None)
                # Load first: the file's write_mark must survive the clear, or
                # a later write in the same clock tick could reuse a stamp a
                # reader already reported (see ``record``).
                self._load_unlocked(name)
                self._cache[name] = []
                if self._save_unlocked(name) in (_SAVE_SKIPPED, _SAVE_FAILED):
                    # Not on disk: drop the cache so the next read shows the
                    # file as it is, not a list that only looks cleared.
                    self._cache.pop(name, None)
                    self._cache_stat.pop(name, None)
        # Clearing all injectable content must clear pending flags too, avoiding empty
        # next-turn injections that waste take semantics.
        with self._pending_guard:
            self._pending_injection.discard(name)

    def remove(self, name: str, term: str, *, raise_on_error: bool = False) -> bool:
        """Remove a specific ban-topic directive by case-insensitive term match."""
        if not name or not isinstance(term, str) or not term.strip():
            return False
        target = _term_key(term.strip())
        with self._get_lock(name):
            entries = self._load_unlocked(name)
            kept = [e for e in entries if _term_key(str(e.get("term") or "")) != target]
            if len(kept) == len(entries):
                return False
            self._note_removed(name, target)
            prev = list(entries)
            self._cache[name] = kept
            try:
                status = self._save_unlocked(name, raise_on_error=raise_on_error)
            except Exception:
                self._cache[name] = prev
                raise
            if status in (_SAVE_SKIPPED, _SAVE_FAILED):
                self._cache[name] = prev
                return False
            return True

    async def aget_active(
        self,
        name: str,
        *,
        now: Optional[float] = None,
        limit: int = USER_DIRECTIVE_MAX_ACTIVE,
    ) -> List[Dict[str, Any]]:
        """Async twin of ``get_active``; runs file read/stat off the event loop."""
        import asyncio
        return await asyncio.to_thread(self.get_active, name, now=now, limit=limit)

    async def aget_active_terms(
        self,
        name: str,
        *,
        now: Optional[float] = None,
    ) -> List[str]:
        """Async twin of ``get_active_terms``; runs disk checks off the event loop."""
        import asyncio
        return await asyncio.to_thread(self.get_active_terms, name, now=now)

    async def arender_prompt_block(
        self,
        name: str,
        lang: str,
        *,
        now: Optional[float] = None,
    ) -> str:
        """Async twin of ``render_prompt_block``; keeps file IO off the event loop."""
        import asyncio
        return await asyncio.to_thread(self.render_prompt_block, name, lang, now=now)

    async def arender_prompt_block_with_terms(
        self,
        name: str,
        lang: str = "zh",
        *,
        now: Optional[float] = None,
    ) -> tuple[List[str], str]:
        """Async twin of ``render_prompt_block_with_terms``; keeps file IO off the event loop."""
        import asyncio
        return await asyncio.to_thread(
            self.render_prompt_block_with_terms, name, lang, now=now,
        )

    async def arecord(
        self,
        name: str,
        *,
        locale: str,
        kind: str,
        term: str,
        source: str = "manual",
        now: Optional[float] = None,
        said_at: Optional[float] = None,
        unless_removed_since: Optional[int] = None,
        turn_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        import asyncio

        def _record_and_mark() -> Dict[str, Any]:
            result = self.record(
                name,
                locale=locale,
                kind=kind,
                term=term,
                source=source,
                now=now,
                said_at=said_at,
                unless_removed_since=unless_removed_since,
                turn_id=turn_id,
                raise_on_error=True,
            )
            if result:
                self.mark_pending_injection(name)
            return result

        return await asyncio.to_thread(_record_and_mark)

    async def aremove(self, name: str, term: str) -> bool:
        import asyncio
        return await asyncio.to_thread(self.remove, name, term, raise_on_error=True)


# -- Process singleton and registration --
# Mirror anti_repeat / startup_greeting_history: retirements recorded before
# the global manager is constructed must survive lazy singleton creation.
_PENDING_RETIREMENTS: set[str] = set()
_GLOBAL_MANAGER: Optional[UserDirectivesManager] = None
_GLOBAL_MANAGER_LOCK = threading.Lock()


def _record_pending_retirement(
    character_names: Iterable[str], *, retired: bool,
) -> Optional[UserDirectivesManager]:
    """Update the pending retirement set and return the singleton under one lock."""
    with _GLOBAL_MANAGER_LOCK:
        for character_name in character_names:
            if not character_name:
                continue
            if retired:
                _PENDING_RETIREMENTS.add(character_name)
            else:
                _PENDING_RETIREMENTS.discard(character_name)
        return _GLOBAL_MANAGER


def evict_cached_user_directives(*character_names: str) -> None:
    """Evict loaded identities and lift retirement without creating the global manager."""
    names = list(dict.fromkeys(character_names))
    manager = _record_pending_retirement(names, retired=False)
    if manager is None:
        return
    for character_name in names:
        manager.evict_character(character_name)


def revive_cached_user_directives(*character_names: str) -> None:
    """Lift retirement for live identities without creating the global manager."""
    names = list(dict.fromkeys(character_names))
    manager = _record_pending_retirement(names, retired=False)
    if manager is None:
        return
    for character_name in names:
        manager.revive_character(character_name)


def retire_cached_user_directives(*character_names: str) -> None:
    """Retire removed identities without creating the global manager."""
    names = list(dict.fromkeys(character_names))
    manager = _record_pending_retirement(names, retired=True)
    if manager is None:
        return
    for character_name in names:
        manager.retire_character(character_name)


def get_user_directives_manager() -> UserDirectivesManager:
    global _GLOBAL_MANAGER
    if _GLOBAL_MANAGER is None:
        with _GLOBAL_MANAGER_LOCK:
            if _GLOBAL_MANAGER is None:
                built = UserDirectivesManager()
                built._retired.update(_PENDING_RETIREMENTS)
                _GLOBAL_MANAGER = built
    return _GLOBAL_MANAGER
