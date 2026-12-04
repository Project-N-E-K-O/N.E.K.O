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
model steps on the landmine again. So extracted terms are persisted, and
``_build_initial_prompt`` splices a block into the system prompt tail at
startup.

Two things the startup injection alone does not cover, both wired on top of
this module:
- **Mid-session**: the system prompt is built once per session, so a directive
  recorded at turn N does not reach the prompt until the next rebuild (up to
  ~10 user turns away via hot-swap). ``mark_pending_injection`` /
  ``take_pending_injection`` hand the "there is something new" flag to
  ``main_logic`` (L4), which pushes the rendered block into the live session.
  This module cannot do that itself — ``memory`` (L3) may not import upward.
- **Proactive chat**: its Phase 2 prompt is assembled separately and never went
  through ``_build_initial_prompt``. ``get_active_terms`` feeds both its prompt
  section and its output-side drop gate.

Design notes
--------
- **Dispatch entry**: ``dispatch_user_utterance`` fan-out. This module does
  not register itself (``memory`` may not import ``main_logic``);
  ``app/runtime_bindings.py`` registers ``_on_user_utterance`` via
  ``register_user_utterance_sink`` (dedup-on-identity; repeated registration
  doesn't re-fire).
- **Extraction**: ``config.prompts.prompts_directives.extract_directives``
  runs all locales in parallel (mixed Chinese/English speech is common); on a
  hit the term is cleaned by ``_trim_term``.
- **Dedup key**: ``(kind, term.casefold())``. Repeated hits → refresh
  ``last_seen_at`` / ``expire_at`` + ``hit_count += 1``; new entries get stored.
- **Storage**: ``memory/{name}/user_directives.json``. Schema: see ``_DEFAULT_FILE``.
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
  ``memory/cursors.py``.

What is not extracted
----------
- Object-less "闭嘴/换话题/shut up": already in this round's context, the
  model sees it; persisting carries no concrete topic, and pushing such intent
  into the next round's prompt would backfire.
- Plain statements like "我不喜欢西瓜" ("I don't like watermelon"): not an
  explicit ban-topic directive; preference extraction belongs to the
  fact/persona pipeline.

False-positive policy
--------
The regex templates are lenient. Cost of a false kill = the user says an
equivalent sentence once more; cost of a miss = the user gets offended again —
so we lean toward over-killing. Terms are stored only when length ∈ [2, 40];
out-of-range ones are dropped.
"""  # noqa: DOCSTRING_CJK
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

from config import (
    USER_DIRECTIVE_MAX_ACTIVE,
    USER_DIRECTIVE_MAX_STORED,
    USER_DIRECTIVE_TTL_MAX_SECONDS,
    USER_DIRECTIVE_TTL_SECONDS,
)
from config.prompts.prompts_directives import (
    extract_directives,
    render_directives_block,
)
from utils.config_manager import get_config_manager
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")


# Disk schema version: bump directive semantic changes; _load_unlocked handles legacy files.
_SCHEMA_VERSION = 1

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
        }
    except Exception:
        return None


class UserDirectivesManager:
    """Per-character ban-topic store (thread-safe).

    Usage:
        mgr = UserDirectivesManager()
        mgr.record_from_text(lanlan_name, raw_user_text)
        block = mgr.render_prompt_block(lanlan_name, lang='zh')
        # concat the block straight onto the system prompt tail

    A single process-wide instance ``_GLOBAL_MANAGER`` (see module tail); the
    sink is registered on it too.
    """

    def __init__(self) -> None:
        self._config_manager = get_config_manager()
        self._cache: Dict[str, List[Dict[str, Any]]] = {}
        self._cache_stat: Dict[str, Optional[tuple[int, int]]] = {}
        self._locks: Dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # Process-local flags for characters with newly persisted directives not yet injected into live sessions.
        # Store names only, not term lists. Injection requires the complete active
        # list, symmetric with _build_initial_prompt; render_prompt_block
        # computes it fresh. Storing terms adds deduplication/cap handling and
        # conflicts with complete-render semantics over new versus all terms.
        self._pending_injection: set[str] = set()
        self._pending_guard = threading.Lock()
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
    def _stat_path(path: str) -> Optional[tuple[int, int]]:
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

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
        disk_stat = self._stat_path(path)
        if name in self._cache and (
            name not in self._cache_stat or self._cache_stat[name] == disk_stat
        ):
            return self._cache[name]
        directives: List[Dict[str, Any]] = []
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
            except Exception as exc:  # Corrupt files are nonfatal; restart empty.
                logger.warning(
                    "[UserDirectives] load failed for %s, starting empty: %s",
                    name, exc,
                )
                directives = []
        self._cache[name] = directives
        self._cache_stat[name] = disk_stat
        return directives

    def _save_unlocked(self, name: str, *, raise_on_error: bool = False) -> str:
        # Deliberately retain synchronous persistence on the event-loop thread:
        #
        # async _process_stream_data_internal calls
        #   synchronous _publish_user_utterance_to_plugin_bus,
        #   then synchronous fan-out dispatch_user_utterance,
        #   then _on_user_utterance -> record_from_text -> here.
        # dispatch_user_utterance promises synchronous fan-out with third-party plugin
        # handlers in plugin.core.state/quota.dropper. Making this async moves every
        # handler into worker threads, an event-bus architectural tradeoff that one disk
        # write should not decide incidentally.
        #
        # Acceptable cost: write only on actual directive regex matches, such as topic bans,
        # a handful per session with JSON payloads of hundreds of bytes.
        #
        # Future changes should mirror anti_repeat's stage/aflush split: update memory on
        # caller threads so same-turn reads see fresh caches, offload fsync only,
        # and add turn-lifecycle flush points.
        #
        # noqa currently suppresses no warning: check_async_blocking scans depth 1,
        # missing this depth-6 call. Retain searchability and documentation for future
        # deeper guards without renewed archaeology.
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
            "directives": self._cache.get(name, []),
        }
        try:
            atomic_write_json(path, payload, indent=2, ensure_ascii=False)  # noqa: ASYNC_BLOCK — Synchronous fan-out contract, documented above.
            self._cache_stat[name] = self._stat_path(path)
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
        source: str = "regex",
        now: Optional[float] = None,
        raise_on_error: bool = False,
    ) -> Dict[str, Any]:
        """Register a directive; an existing ``(kind, term.casefold())`` hit refreshes it.

        Returns the final persisted dict (with merged/refreshed fields); invalid
        input (term not a str / empty after trim / length out of range) or a
        fenced/retired character returns an empty dict (or raises
        ``PermissionError`` when ``raise_on_error=True``).

        The write boundary goes through ``_normalize_term`` -- sharing the same
        length invariant as ``_normalize_entry``'s read validation, so the
        on-disk state always satisfies ``[_TERM_MIN_LEN, _TERM_MAX_LEN]``.
        """
        if not name:
            return {}
        term_norm = _normalize_term(term)
        if term_norm is None:
            return {}
        term = term_norm
        ts = float(now if now is not None else _now())
        key = (kind, term.casefold())
        with self._get_lock(name):
            entries = self._load_unlocked(name)
            prev = [dict(e) for e in entries]
            target: Optional[Dict[str, Any]] = None
            for e in entries:
                if (e["kind"], e["term"].casefold()) == key:
                    hits = int(e.get("hit_count", 1)) + 1
                    e["last_seen_at"] = ts
                    # Renewal uses the incremented repeat count; this repetition itself
                    # proves another user reminder and must affect current renewal,
                    # not wait for another future hit.
                    e["expire_at"] = ts + _effective_ttl(hits)
                    e["hit_count"] = hits
                    target = e
                    break
            if target is None:
                target = {
                    "term": term,
                    "kind": kind,
                    "locale": locale or "zh",
                    "created_at": ts,
                    "last_seen_at": ts,
                    "expire_at": ts + _effective_ttl(1),
                    "hit_count": 1,
                    "source": source,
                }
                entries.append(target)
            # Rotate both refreshed and newly inserted entries to enforce storage cap.
            self._rotate_unlocked(name, now=ts)
            try:
                status = self._save_unlocked(name, raise_on_error=raise_on_error)
            except Exception:
                self._cache[name] = prev
                raise
            if status == _SAVE_SKIPPED:
                self._cache[name] = prev
                return {}
            return self._report_if_kept(name, target)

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
        # Unconditional success makes record_from_text -> mark_pending_injection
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

    def record_from_text(
        self,
        name: str,
        text: str,
        *,
        now: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Run the full extract → store pipeline over a user text.

        Returns the list of entries written/refreshed this time (empty = no pattern hit).
        """
        if not name or not text:
            return []
        hits = extract_directives(text)
        if not hits:
            return []
        ts = float(now if now is not None else _now())
        out: List[Dict[str, Any]] = []
        for locale, kind, term in hits:
            out.append(
                self.record(
                    name,
                    locale=locale,
                    kind=kind,
                    term=term,
                    source="regex",
                    now=ts,
                )
            )
        # record returns {} for invalid terms; do not mark injection when all were dropped.
        if any(out):
            self.mark_pending_injection(name)
        return out

    # -- Mid-session pending-injection flags --

    def mark_pending_injection(self, name: str) -> None:
        """Flag that ``name`` has fresh directives not yet pushed into a live session."""
        if not name:
            return
        with self._pending_guard:
            self._pending_injection.add(name)

    def take_pending_injection(self, name: str) -> bool:
        """Consume the pending flag for ``name``; True when there was one.

        Take-once: the flag is cleared even if the caller then fails to inject.
        A dropped injection costs at most the pre-existing behaviour (the block
        still lands at the next session rebuild), whereas a flag that survives
        a failure would re-inject the same block on every later turn.
        """
        if not name:
            return False
        with self._pending_guard:
            if name not in self._pending_injection:
                return False
            self._pending_injection.discard(name)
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
                if self._save_unlocked(name) == _SAVE_SKIPPED:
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
                self._cache[name] = []
                if self._save_unlocked(name) == _SAVE_SKIPPED:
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
        target = term.strip().casefold()
        with self._get_lock(name):
            entries = self._load_unlocked(name)
            kept = [e for e in entries if str(e.get("term") or "").casefold() != target]
            if len(kept) == len(entries):
                return False
            prev = list(entries)
            self._cache[name] = kept
            try:
                status = self._save_unlocked(name, raise_on_error=raise_on_error)
            except Exception:
                self._cache[name] = prev
                raise
            if status == _SAVE_SKIPPED:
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


def _on_user_utterance(bucket: str, event: Dict[str, Any]) -> None:
    """user_utterance sink: extract and persist. Errors are swallowed (main_logic
    already does a per-sink try/except inside dispatch; this is one more layer
    of defense).

    Dedup rule: a single ``dispatch_user_utterance`` dispatch fans out to both
    the ``"default"`` bucket and the character-name bucket (see the
    ``dict.fromkeys(("default", self.lanlan_name))`` loop in
    ``main_logic/core.py``). Rules:
      - event["lanlan"] non-empty and not "default" → a real character; the
        "default" bucket counts as the duplicate, skip; only store when
        bucket == event["lanlan"]
      - event["lanlan"] empty / "default" → the dispatch only sent the
        "default" copy (character unconfigured / character literally named
        "default"); bucket=="default" goes through normal processing, so the
        whole message isn't missed (codex P1)
    """
    if not isinstance(event, dict):
        return
    canonical = event.get("lanlan")
    if not isinstance(canonical, str):
        canonical = ""
    if canonical and canonical != "default":
        # Real characters skip duplicate default dispatch and process only character buckets.
        if bucket != canonical:
            return
        record_key = canonical
    else:
        # Missing characters or literal default receive only default dispatch,
        # which must be handled.
        if not bucket:
            return
        record_key = bucket  # Empty lanlan_name can persist only to the default bucket.
    text = ""
    raw = event.get("content")
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, list):
        # Multimodal content lists concatenate text parts.
        parts: List[str] = []
        for p in raw:
            if isinstance(p, dict):
                t = p.get("text")
                if isinstance(t, str):
                    parts.append(t)
            elif isinstance(p, str):
                parts.append(p)
        text = " ".join(parts)
    if not text or not text.strip():
        return
    try:
        get_user_directives_manager().record_from_text(record_key, text)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("[UserDirectives] sink failed: %s", exc)


# Sinks cannot self-register here: memory lies below main_logic under
# check_module_layering, and upward imports of main_logic.agent_event_bus
# trigger LAYER_CYCLE. Export _on_user_utterance only; actual wiring belongs
# in app/runtime_bindings.py, where L6 app may access both L4
# main_logic and L3 memory.
#
# Tests/ad-hoc scripts importing this module therefore do not start sinks automatically;
# manually drive _on_user_utterance(bucket,event) to verify extraction/persistence.
# ``tests/unit/test_user_directives.py::test_user_utterance_sink_records``）；
# Integration registers through app.__init__ -> install_runtime_bindings.
