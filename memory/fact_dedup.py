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
FactDedupResolver — vector-aware deduplication of newly-written facts.

The flow is intentionally LLM-arbitrated, NOT auto-merge on cosine
threshold:

  1. The embedding-worker sweep computes a vector for each fact and,
     while it has both old and new vectors in hand, scans for
     cosine > FACT_DEDUP_COSINE_THRESHOLD against existing facts of
     the same entity.  Hits go into ``facts_pending_dedup.json``.
     The queue is **ids-only**: fact text never lands in the sidecar
     file. Scoped (group/member-derived) fact text must not exist in
     any store outside facts.json itself — the queue used to carry
     denormalized ``candidate_text`` / ``existing_text`` copies, which
     both leaked member content into a second plaintext file and went
     stale when the authoritative row was edited between enqueue and
     resolve.
  2. The idle-maintenance loop periodically calls ``aresolve(name)``,
     which re-reads the current text for each queued id pair from
     facts.json (a row that disappeared meanwhile is consumed via the
     stale-pair path) and batches the queue into one LLM call asking
     the model to classify each (candidate, existing) pair as
     ``merge`` / ``replace`` / ``keep_both``.
  3. Decisions are applied to facts.json under the FactStore's
     existing per-character file lock, then processed queue items
     are removed.

Why an LLM is in the loop:

  * Cosine alone can't distinguish "主人喜欢猫" (the user likes cats) from
    "主人讨厌猫" (the user hates cats).
    Both surface forms vary by 1 token but ride opposite poles.
  * Hash-based dedup remains the first line of defence (catches exact
    repeats, no LLM cost). Everything past that arrives here as a
    *candidate*, from either of two detectors:

      - the embedding sweep above (cosine), and
      - the FTS5 near-duplicate check in ``memory/facts/write_pipeline.py`` (character
        n-gram overlap), which enqueues its hits instead of dropping the
        new fact — "养了一只猫" / "养了一只狗" ("got a cat" / "got a
        dog") is the highest textual overlap two facts can plausibly
        have and must still end in keep_both.

    The two detectors overlap on purpose and rarely agree at the edges;
    ``aenqueue_candidates`` dedups by id pair, so a pair both find is
    arbitrated once.

The FTS detector needs no vectors, so a character with the
EmbeddingService disabled still gets paraphrase consolidation here —
what it loses is the *paraphrase* class the embedding sweep is for
("对猫咪很感兴趣" / "最近养了只猫", "very interested in cats" /
"recently got a cat"), which shares almost no surface text and only a
vector can reach.
"""  # noqa: DOCSTRING_CJK
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from memory.facts import (
    _fact_scoped_identity,
    _readable_fact_id,
    _speaker_trust_fact_id,
    iter_near_dup_pending,
    safe_importance,
    safe_int_field,
)
from memory.temporal import to_naive_local
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable
from utils.file_utils import (
    atomic_write_json_async,
    read_json_async,
    robust_json_loads,
)

if TYPE_CHECKING:
    from memory.facts import FactStore


def _created_at_instant(value: object) -> datetime | None:
    """Parse an ISO timestamp as a comparable UTC instant."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc)
    except (OverflowError, TypeError, ValueError):
        return None


def _recorded_before(first: dict, second: dict) -> bool:
    """Whether ``first`` was recorded strictly before ``second``.

    Unknown or equal times decide nothing: the pair then keeps the roles it
    was queued with.
    """
    one = _created_at_instant(first.get('created_at'))
    other = _created_at_instant(second.get('created_at'))
    return one is not None and other is not None and one < other


def _event_window_instant(value: object) -> datetime | None:
    """Parse one event boundary without dropping extreme aware values."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    # Imported boundaries may sit at datetime.min/max with an offset whose UTC
    # conversion overflows. The shared normalizer preserves a comparable local
    # instant normally and falls back to the explicit wall clock at the edge.
    return to_naive_local(parsed)


def _has_distinct_event_windows(first: dict, second: dict) -> bool:
    """Return True when facts describe different, at least partly explicit windows."""
    def _explicit_window(entry: dict) -> tuple[datetime | None, datetime | None]:
        start = _event_window_instant(entry.get('event_start_at'))
        end = _event_window_instant(entry.get('event_end_at'))
        created = _event_window_instant(entry.get('created_at'))
        # Fact extraction synthesizes start=created_at for timeless facts.
        # It is storage metadata, not an event boundary.  Imported start-only
        # windows remain explicit when they differ from created_at; any end is
        # likewise always explicit.
        if not entry.get('event_when_raw') and end is None and start == created:
            start = None
        return start, end

    first_window = _explicit_window(first)
    second_window = _explicit_window(second)
    return (
        any(
            boundary is not None
            for boundary in (*first_window, *second_window)
        )
        and first_window != second_window
    )


def _queue_identity(item: dict) -> tuple:
    """Identify one queued pair inside its arbitration domain."""
    def _typed_id(value: object) -> str | None:
        return None if value is None else _speaker_trust_fact_id(value)

    return (
        _typed_id(item.get('candidate_id')),
        _typed_id(item.get('existing_id')),
        item.get('subject_key'),
        item.get('scope'),
        item.get('candidate_subject_kind'),
        item.get('candidate_subject_id'),
        item.get('candidate_scope'),
        item.get('existing_subject_kind'),
        item.get('existing_subject_id'),
        item.get('existing_scope'),
    )


def _fact_dedup_domain(entry: dict) -> tuple | None:
    """Return the queue domain for a live fact row."""
    from memory.scopes import is_legacy_private_entry, subject_from_entry

    subject = subject_from_entry(entry)
    if subject is not None:
        if (
            subject.kind == 'group_participant'
            and subject.scope == f"{subject.kind}:{subject.subject_id}"
            and ':' in subject.subject_id
        ):
            group_prefix = subject.subject_id.rsplit(':', 1)[0]
            arbitration_key = f"@group_participant_arbitration:{group_prefix}"
            return arbitration_key, arbitration_key
        return subject.key, subject.scope
    if is_legacy_private_entry(entry):
        return None, None
    return None


def _pair_can_share_dedup(first: dict, second: dict) -> bool:
    """Allow cross-participant pairing only for deterministic corrections."""
    from memory.scopes import subject_from_entry

    first_subject = subject_from_entry(first)
    second_subject = subject_from_entry(second)
    if (
        first_subject is None
        or second_subject is None
        or first_subject.kind != 'group_participant'
        or second_subject.kind != 'group_participant'
    ):
        return True
    if (
        first_subject.kind,
        first_subject.subject_id,
        first_subject.scope,
    ) == (
        second_subject.kind,
        second_subject.subject_id,
        second_subject.scope,
    ):
        return True
    if _fact_dedup_domain(first) != _fact_dedup_domain(second):
        return False
    from memory.speaker_trust import deterministic_relation
    return deterministic_relation(
        str(first.get('text') or ''),
        str(second.get('text') or ''),
    ) == 'correction'


def _find_queued_fact(
    rows_by_id: dict[str, list[dict]], item: dict, side: str,
) -> dict | None:
    """Resolve a queued id to exactly one row in the queued scope."""
    fid = _readable_fact_id({'id': item.get(f'{side}_id')})
    if fid is None:
        return None
    typed_id = _speaker_trust_fact_id(fid)
    rows = rows_by_id.get(typed_id, [])
    identity_fields = (
        item.get(f'{side}_subject_kind'),
        item.get(f'{side}_subject_id'),
        item.get(f'{side}_scope'),
    )
    if all(value is not None for value in identity_fields):
        expected = (
            typed_id,
            *identity_fields,
        )
        rows = [row for row in rows if _fact_scoped_identity(row) == expected]
    elif 'subject_key' in item:
        domain = item.get('subject_key'), item.get('scope')
        rows = [row for row in rows if _fact_dedup_domain(row) == domain]
    return rows[0] if len(rows) == 1 else None

logger = logging.getLogger(__name__)


def _detect_fact_dedup_prompt_language(
    text: str,
    *,
    ui_language: str,
) -> str:
    from utils.language_utils import detect_prompt_language_with_ascii_fallback

    return detect_prompt_language_with_ascii_fallback(
        text,
        ui_language=ui_language,
    )


def cosine_similarity(left, right) -> float:
    """Load the optional vector implementation only when detection runs."""
    try:
        from memory.embeddings import cosine_similarity as implementation
    except ImportError:
        from memory.embeddings_fallback import (
            _warn_once,
            cosine_similarity as implementation,
        )
        _warn_once(__name__)
    return implementation(left, right)


# Cosine cutoff for "candidate is *probably* a paraphrase". 0.85 is the design
# number from the P2 plan: it was calibrated so a paraphrase pair clears the
# bar while an antonym pair ("主人喜欢猫" / "主人讨厌猫", likes/hates cats) does not.
#
# ⚠️ This comment used to quote absolute scores (≈0.88 paraphrase / ≈0.78
# antonym) as if they were current. They were measured on the embedding
# profile of the time and were never re-taken after the model changed, so
# they no longer describe what this deployment emits — re-measure before
# citing any number here. What the threshold rests on is the *ordering*
# (paraphrase > antonym), not those two values. Lower values flood the LLM,
# higher ones miss real paraphrases; retune against freshly measured pairs on
# the profile you actually ship, and note that Matryoshka truncation makes the
# scale dimension-dependent (see memory/_embeddings/hardware.py).
FACT_DEDUP_COSINE_THRESHOLD = 0.85

# Cap how many candidate pairs go into a single LLM call. The prompt
# scales linearly with batch size, and the LLM's reliability degrades
# past ~20 simultaneous classifications. Excess items wait for the
# next aresolve tick.
FACT_DEDUP_BATCH_LIMIT = 20

# Cap how many pairs we enqueue from a single sweep. A pathological
# new fact that's near-duplicate of 50 existing rows would otherwise
# stuff the queue with N pairs, all about the same row. Bounded so
# the queue stays interpretable.
FACT_DEDUP_PAIRS_PER_NEW = 3


class FactDedupResolver:
    """Co-resident with FactStore. Owns the pending_dedup queue file
    and the LLM-arbitrated resolve path.

    Concurrency model: per-character asyncio.Lock guards the queue
    file (multiple writers — embedding-worker enqueue + resolve-loop
    consume).  FactStore's own threading.Lock guards facts.json, so
    apply_decision delegates to FactStore's save path rather than
    writing the file directly."""

    @staticmethod
    def _locale_text(batch_texts: list[tuple[str, str]]) -> str:
        """Return only user-authored fact text for prompt locale detection."""
        return "\n".join(
            f"{candidate_text}\n{existing_text}"
            for candidate_text, existing_text in batch_texts
        )

    def __init__(self, fact_store: "FactStore") -> None:
        self._fact_store = fact_store
        self._config_manager = fact_store._config_manager
        self._alocks: dict[str, asyncio.Lock] = {}
        self._alocks_guard = threading.Lock()

    def rebind_fact_store(self, fact_store: "FactStore") -> None:
        """Swap the FactStore reference *in place*, keeping ``_alocks``.

        /reload rebuilds FactStore for the new core_config but the
        pending_dedup queue is on disk per-character — both old and new
        FactStores resolve to the same file path through
        ``ensure_character_dir``. If reload also rebuilt the resolver,
        the old resolver's per-character locks would be orphaned and a
        mid-reload ``aresolve`` running under the old instance could
        race a fresh ``aenqueue_candidates`` on the new instance,
        corrupting the queue file. Rebinding instead preserves the
        single lock dict so the entire reload window remains
        serialised on the same asyncio.Locks (CodeRabbit PR-956 Major).
        """
        self._fact_store = fact_store
        self._config_manager = fact_store._config_manager

    # ── lock helper ──────────────────────────────────────────────────

    def _get_alock(self, name: str) -> asyncio.Lock:
        """Per-character asyncio.Lock; lazy + DCL-guarded.

        Same shape as PersonaManager._get_alock. asyncio.Lock binds to
        the running loop on first acquire (CPython 3.10+), so the
        threading.Lock here only protects the dict-mutation race —
        not loop binding.
        """
        if name not in self._alocks:
            with self._alocks_guard:
                if name not in self._alocks:
                    self._alocks[name] = asyncio.Lock()
        return self._alocks[name]

    # ── file paths ───────────────────────────────────────────────────

    def _pending_path(self, name: str) -> str:
        from memory import ensure_character_dir
        return os.path.join(
            ensure_character_dir(self._config_manager.memory_dir, name),
            'facts_pending_dedup.json',
        )

    # ── queue I/O ────────────────────────────────────────────────────

    async def aload_pending(self, name: str) -> list[dict]:
        path = self._pending_path(name)
        if not await asyncio.to_thread(os.path.exists, path):
            return []
        try:
            data = await read_json_async(path)
            if isinstance(data, list):
                return data
        except (json.JSONDecodeError, OSError):
            # Corrupt queue file — treat as empty. The next enqueue
            # rebuilds it; we'd rather lose pending dedup work than
            # crash the resolver.
            pass
        return []

    async def _asave_pending(self, name: str, items: list[dict]) -> bool:
        """Persist the pending queue. Returns True on success, False if
        cloudsave is in maintenance mode (write skipped). Callers MUST
        propagate the False — reporting an enqueue/resolve as
        successful when the on-disk queue isn't actually updated would
        silently drop work across the maintenance window
        (CodeRabbit PR-956 Major)."""
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/facts_pending_dedup.json",
            )
        except MaintenanceModeError as exc:
            logger.debug(
                "[FactDedup] %s: 维护态跳过 facts_pending_dedup.json 写入: %s",
                name, exc,
            )
            return False
        await atomic_write_json_async(
            self._pending_path(name), items, indent=2, ensure_ascii=False,
        )
        return True

    async def aenqueue_candidates(
        self, name: str, pairs: list[dict], *, on_persisted=None,
    ) -> int:
        """Append candidate (candidate_id, existing_id, …) pairs to
        the queue. Returns count actually appended (de-duped against
        existing pending items by id pair plus arbitration domain).

        Each pair dict must contain:
          * candidate_id / existing_id — stable fact ids
          * cosine — scoring transparency (debugging + threshold tuning)

        The queue is ids-only by design: fact TEXT is deliberately not
        persisted here. The authoritative copy lives in facts.json;
        ``_aresolve_locked`` re-reads it by id when assembling the LLM
        prompt. A text copy in this sidecar would put scoped (group /
        member-derived) content in a second plaintext file — the same
        content whose extraction / dead-letter logs only ever print
        domain markers and lengths.

        The id-pair dedup matters because an oscillating worker (e.g.
        re-embed under a new model_id) would otherwise re-enqueue the
        same pair on every sweep.
        """
        if not pairs:
            return 0
        from memory.scopes import subject_from_entry

        async with self._get_alock(name):
            # Candidate detection runs outside this lock. A scoped forget may
            # therefore delete its source facts after detection but before
            # enqueue. Revalidate both ids against the live store so a stale
            # worker cannot reintroduce forgotten text after the queue purge.
            has_scoped_pairs = any(
                p.get('subject_key') is not None or p.get('scope') is not None
                for p in pairs
            )
            live_facts_by_id: dict[str, list[dict]] = {}
            if has_scoped_pairs or on_persisted is not None:
                live_facts = await self._fact_store.aload_facts(name)
                for row in live_facts:
                    if isinstance(row, dict) and (fid := _readable_fact_id(row)) is not None:
                        live_facts_by_id.setdefault(_speaker_trust_fact_id(fid), []).append(row)
            existing = await self.aload_pending(name)
            # Scrub plaintext residue from old-schema entries. Even with no new pairs due to
            # complete deduplication, rewrite queues whenever scrub changes content;
            # otherwise plaintext remains on disk until another genuine write.
            scrubbed = False
            for it in existing:
                if 'candidate_text' in it or 'existing_text' in it:
                    it.pop('candidate_text', None)
                    it.pop('existing_text', None)
                    scrubbed = True
            existing_keys = {
                _queue_identity(it) for it in existing
            }
            now_iso = datetime.now().isoformat()
            appended = 0
            for p in pairs:
                key = _queue_identity(p)
                pair_rows = [
                    _find_queued_fact(live_facts_by_id, p, side)
                    for side in ('candidate', 'existing')
                ]
                real_subject_forget_active = any(
                    (
                        subject := subject_from_entry(row or {})
                    ) is not None
                    and self._fact_store._subject_forget_is_active(
                        name, subject,
                    )
                    for row in pair_rows
                )
                if (
                    key in existing_keys
                    or (
                        on_persisted is not None
                        and not any(
                            entry.get('existing_id') == p.get('existing_id')
                            for entry in iter_near_dup_pending(pair_rows[0])
                        )
                    )
                    or key[0] is None
                    or key[1] is None
                    or self._fact_store._subject_forget_fields_are_active(
                        name, p.get('subject_key'), p.get('scope'),
                    )
                    or real_subject_forget_active
                    or (
                        pair_rows[0] is not None
                        and pair_rows[1] is not None
                        and not _pair_can_share_dedup(
                            pair_rows[0], pair_rows[1],
                        )
                    )
                    or (
                        (
                            p.get('subject_key') is not None
                            or p.get('scope') is not None
                        )
                        and (
                            pair_rows[0] is None
                            or pair_rows[1] is None
                        )
                    )
                ):
                    continue
                queued = {
                    'candidate_id': p.get('candidate_id'),
                    'existing_id': p.get('existing_id'),
                    'entity': p.get('entity'),
                    'subject_key': p.get('subject_key'),
                    'scope': p.get('scope'),
                    'cosine': float(p.get('cosine', 0.0)),
                    'queued_at': now_iso,
                }
                for field in (
                    'candidate_subject_kind', 'candidate_subject_id',
                    'candidate_scope', 'existing_subject_kind',
                    'existing_subject_id', 'existing_scope',
                    # FTS near-duplicate evidence (#2703) measures textual overlap, not
                    # cosine; store separately without mislabeling, and let prompt detector
                    # types choose which metric to report.
                    'text_overlap', 'detector',
                ):
                    if p.get(field) is not None:
                        queued[field] = p[field]
                existing.append(queued)
                existing_keys.add(key)
                appended += 1
            if scrubbed and not appended:
                if not await self._asave_pending(name, existing):
                    return 0
            if appended:
                if not await self._asave_pending(name, existing):
                    # Maintenance-mode skip: the queue file was NOT
                    # written, so we have to tell the caller the
                    # appended pairs aren't durable. The worker treats
                    # the return as "progress" — a stale True here
                    # would mark the next sweep as "queue advanced"
                    # and leave the candidates only in this process's
                    # memory until restart drops them.
                    return 0
                logger.info(
                    "[FactDedup] %s: 入队 %d 对候选（队列总长 %d）",
                    name, appended, len(existing),
                )
            if on_persisted is not None:
                # Keep resolution behind the durable handoff acknowledgement. Lock order is resolver -> facts.
                await on_persisted()
        return appended

    async def aforget_subject(self, name: str, subject) -> dict:
        """Purge queued text for one exact subject under the resolver lock.

        Holding the same lock as ``aresolve`` waits for any in-flight LLM
        decision before returning. Old queue rows without explicit subject
        fields are matched through their still-live fact ids, before the route
        deletes those facts.
        """
        from memory.scopes import coerce_subject, entry_matches_subject

        memory_subject = coerce_subject(subject)
        if memory_subject is None:
            raise ValueError("aforget_subject requires an explicit subject")
        async with self._get_alock(name):
            path = self._pending_path(name)
            pending: list = []
            if await asyncio.to_thread(os.path.exists, path):
                try:
                    data = await read_json_async(path)
                except (json.JSONDecodeError, OSError) as exc:
                    raise RuntimeError(
                        f"facts_pending_dedup unreadable during forget: {exc}"
                    ) from exc
                if not isinstance(data, list):
                    raise RuntimeError(
                        "facts_pending_dedup is not a list during forget"
                    )
                pending = data

            facts_path = self._fact_store._facts_path(name)
            facts: list = []
            if await asyncio.to_thread(os.path.exists, facts_path):
                try:
                    facts_data = await read_json_async(facts_path)
                except (json.JSONDecodeError, OSError) as exc:
                    raise RuntimeError(
                        f"facts state unreadable during dedup forget: {exc}"
                    ) from exc
                if not isinstance(facts_data, list):
                    raise RuntimeError(
                        "facts state is not a list during dedup forget"
                    )
                facts = facts_data
            subject_fact_ids = {
                _speaker_trust_fact_id(fid)
                for row in facts
                if (
                    isinstance(row, dict)
                    and (fid := _readable_fact_id(row)) is not None
                    and entry_matches_subject(row, memory_subject)
                )
            }
            from memory.archive_shards import read_fact_archive_sync

            archive_path = self._fact_store._facts_archive_path(name)
            try:
                archive_data = await asyncio.to_thread(
                    read_fact_archive_sync,
                    self._fact_store._character_dir(name),
                    strict=True,
                    legacy_path=archive_path,
                )
            except RuntimeError as exc:
                raise RuntimeError(
                    f"facts_archive unreadable during dedup forget: {exc}"
                ) from exc
            subject_fact_ids.update(
                _speaker_trust_fact_id(fid)
                for row in archive_data
                if (
                    isinstance(row, dict)
                    and (fid := _readable_fact_id(row)) is not None
                    and entry_matches_subject(row, memory_subject)
                )
            )
            from memory import cold_store
            try:
                cold_stubs = await cold_store.astatus(
                    self._fact_store._character_dir(name),
                )
            except cold_store.ColdStoreUnreadable as exc:
                raise RuntimeError(
                    f"cold facts unreadable during dedup forget: {exc}"
                ) from exc
            subject_fact_ids.update(
                _speaker_trust_fact_id(fid)
                for row in cold_stubs
                if (
                    isinstance(row, dict)
                    and (fid := _readable_fact_id(row)) is not None
                    and entry_matches_subject(row, memory_subject)
                )
            )

            def _matches(item: object) -> bool:
                if not isinstance(item, dict):
                    return False
                if (
                    item.get('subject_key') == memory_subject.key
                    and item.get('scope') == memory_subject.scope
                ):
                    return True
                for raw_id in (item.get('candidate_id'), item.get('existing_id')):
                    fid = _readable_fact_id({'id': raw_id})
                    if fid is not None and _speaker_trust_fact_id(fid) in subject_fact_ids:
                        return True
                return False

            kept: list = []
            scrubbed = False
            for item in pending:
                if _matches(item):
                    continue
                if isinstance(item, dict):
                    item = dict(item)
                    if 'candidate_text' in item or 'existing_text' in item:
                        item.pop('candidate_text', None)
                        item.pop('existing_text', None)
                        scrubbed = True
                kept.append(item)
            removed = len(pending) - len(kept)
            if (
                (removed or scrubbed)
                and not await self._asave_pending(name, kept)
            ):
                raise RuntimeError(
                    "facts_pending_dedup not writable during forget"
                )
        return {'pending_dedup': removed}

    # ── candidate detection ──────────────────────────────────────────

    @staticmethod
    def detect_candidates(
        facts: list[dict],
        *,
        threshold: float = FACT_DEDUP_COSINE_THRESHOLD,
        per_fact_limit: int = FACT_DEDUP_PAIRS_PER_NEW,
        only_for_ids: set[str | tuple[object, str, str, str]] | None = None,
    ) -> list[dict]:
        """Pure function: scan facts for cosine > threshold pairs.

        ``only_for_ids`` constrains the *candidate* (newer) side so
        the worker can pass the scoped identities it just embedded — we don't want
        to repeatedly scan the entire history on every sweep, only
        check the new arrivals against existing rows.

        Pairs are entity-scoped: ``主人喜欢猫`` ("the user likes cats",
        entity=master) should not collide with ``关系融洽`` ("harmonious
        relationship", entity=relationship) even if the embeddings happen
        to be close. Cross-entity overlap is weird enough that we'd rather
        defer it to manual review.

        Pairs are absorbed-aware on the existing side: an existing
        fact already absorbed into a reflection is skipped. Re-merging
        a paraphrase into an absorbed fact would resurrect it from the
        archive path, which is worse than the duplicate.
        """  # noqa: DOCSTRING_CJK
        def _bucket_key(f: dict) -> tuple | None:
            """Entity + subject boundary; None → excluded from dedup.

            Scoped facts all share entity == subject.kind (e.g. every
            group's facts have entity='group_chat'), so entity alone
            would merge/replace rows ACROSS groups/members. The subject
            (key, scope) pair keeps dedup inside one boundary; legacy
            rows keep their pre-scope behaviour. Corrupt subject rows
            are excluded from every read path, so pairing against them
            would resurrect invisible data — skip them entirely.
            """
            entity = f.get('entity') or 'master'
            domain = _fact_dedup_domain(f)
            return (entity, *domain) if domain is not None else None

        results: list[dict] = []
        scoped_only_for_ids = {
            item for item in (only_for_ids or set())
            if isinstance(item, tuple) and len(item) == 4
        }
        bare_only_for_ids = {
            item for item in (only_for_ids or set()) if isinstance(item, str)
        }

        def _is_fresh(fact: dict) -> bool:
            identity = _fact_scoped_identity(fact)
            return (
                identity in scoped_only_for_ids
                or str(fact.get('id')) in bare_only_for_ids
            )

        # Pre-bucket by entity + subject so the inner loop only walks
        # rows inside the same dedup boundary.
        by_entity: dict[tuple, list[dict]] = {}
        fact_order: dict[tuple[object, str, str, str], int] = {}
        for index, f in enumerate(facts):
            if not isinstance(f, dict):
                continue
            identity = _fact_scoped_identity(f)
            if identity is not None:
                fact_order[identity] = index
            bucket = _bucket_key(f)
            if bucket is None:
                continue
            by_entity.setdefault(bucket, []).append(f)

        for f in facts:
            if not isinstance(f, dict):
                continue
            cid = f.get('id')
            if cid is None:
                continue
            candidate_identity = _fact_scoped_identity(f)
            if only_for_ids is not None and not _is_fresh(f):
                continue
            if f.get('absorbed'):
                # Already folded into a reflection — merging or
                # replacing now would create an inconsistency between
                # the absorbed marker and the row's continued
                # existence in active facts.
                continue
            cvec = f.get('embedding')
            cmodel = f.get('embedding_model_id')
            if not cvec or not cmodel:
                # Cannot dedup without an embedding or its model_id —
                # skip; the worker will retry on its next sweep once
                # the vector triple is filled.
                continue
            bucket = _bucket_key(f)
            if bucket is None:
                continue
            entity = f.get('entity') or 'master'
            collected = 0
            # Sort siblings by cosine descending so we capture the
            # strongest pair first; the per_fact_limit cap then keeps
            # the queue interpretable when N rows are all near.
            scored: list[tuple[float, dict]] = []
            for sib in by_entity.get(bucket, ()):
                sid = sib.get('id')
                sibling_identity = _fact_scoped_identity(sib)
                if sid is None or sibling_identity == candidate_identity:
                    continue
                # Same-batch deduplication (CodeRabbit PR-956 Major):
                # when both rows are in the fresh ``only_for_ids`` batch,
                # the outer loop visits this pair from BOTH sides
                # (cid=a/sid=b and cid=b/sid=a). Without a guard, the
                # queue gets (a,b) AND (b,a), wasting
                # FACT_DEDUP_PAIRS_PER_NEW / FACT_DEDUP_BATCH_LIMIT
                # budget and letting traversal order decide which row
                # plays "candidate" for the LLM's replace semantics.
                # Keep one direction, but preserve the candidate/newer
                # contract: created_at is authoritative and authored list
                # order breaks same-timestamp ties.  ID text is hash-random
                # within one timestamp and must not decide chronology.
                if (only_for_ids is not None
                        and _is_fresh(sib)
                        and _is_fresh(f)):
                    candidate_instant = _created_at_instant(f.get('created_at'))
                    sibling_instant = _created_at_instant(sib.get('created_at'))
                    if (
                        candidate_instant is not None
                        and sibling_instant is not None
                        and candidate_instant != sibling_instant
                    ):
                        candidate_is_newer = candidate_instant > sibling_instant
                    else:
                        candidate_is_newer = (
                            fact_order.get(candidate_identity, -1)
                            > fact_order.get(sibling_identity, -1)
                        )
                    if not candidate_is_newer:
                        continue
                if sib.get('absorbed'):
                    continue
                if not _pair_can_share_dedup(f, sib):
                    continue
                svec = sib.get('embedding')
                if not svec:
                    continue
                # Cross-model_id comparison is meaningless: a 64d INT8
                # vector and a 128d FP32 vector live in different
                # embedding spaces even when the dim happens to match
                # (different quantisation schemes ⇒ different scale +
                # axes). cosine_similarity already returns 0.0 on
                # length mismatch, but same-dim/different-quant pairs
                # would otherwise produce numerically valid cosines
                # against semantically incomparable vectors. Skip
                # until the next sweep so backfill catches up
                # (CodeRabbit PR-956 Major).
                if sib.get('embedding_model_id') != cmodel:
                    continue
                cos = cosine_similarity(cvec, svec)
                if cos < threshold:
                    continue
                scored.append((cos, sib))
            scored.sort(key=lambda x: x[0], reverse=True)
            for cos, sib in scored:
                if collected >= per_fact_limit:
                    break
                # Privacy-preserving ids-only pairs omit text; resolution reads current facts.json
                # by ID, preventing member-derived plaintext in queue files.
                results.append({
                    'candidate_id': cid,
                    'existing_id': sib.get('id'),
                    'candidate_subject_kind': f.get('subject_kind'),
                    'candidate_subject_id': f.get('subject_id'),
                    'candidate_scope': f.get('scope'),
                    'existing_subject_kind': sib.get('subject_kind'),
                    'existing_subject_id': sib.get('subject_id'),
                    'existing_scope': sib.get('scope'),
                    'entity': entity,
                    # Enqueue isolation domains with pairs, legacy None/None; resolution batches
                    # one domain, never mixing cross-domain fact text in one prompt.
                    'subject_key': bucket[1],
                    'scope': bucket[2],
                    'cosine': cos,
                })
                collected += 1
        return results

    # ── resolve loop ─────────────────────────────────────────────────

    async def aresolve(self, name: str, *, prompt_locale_resolver=None) -> int:
        """Process one batch of pending items via a single LLM call.

        Returns the number of items resolved (i.e. removed from the
        queue this round). On LLM failure, the queue is preserved
        intact so the next tick retries — failures here are transient
        by definition (otherwise the model would never resolve them).

        Concurrency: holds the per-character lock for the whole
        load → LLM → apply → save sequence. The LLM call is the long
        leg; concurrent enqueue calls block on the lock. That's
        intentional — the alternative (release lock during LLM call)
        introduces a TOCTOU between deciding which queue items we're
        about to remove and removing them, which would lose new pairs
        that landed mid-call.
        """
        if not await self._fact_store.aretry_pending_near_dups(name):
            return 0
        async with self._get_alock(name):
            if any(isinstance(row, dict) and row.get('_near_dup_pending') for row in await self._fact_store.aload_facts(name)):
                return 0
            return await self._aresolve_locked(
                name,
                prompt_locale_resolver=prompt_locale_resolver,
            )

    async def _aresolve_locked(self, name: str, *, prompt_locale_resolver=None) -> int:
        from config import MEMORY_LIVENESS_MAX_ATTEMPTS
        from config.prompts.prompts_memory import get_fact_dedup_prompt
        from utils.language_utils import get_global_language_full
        from utils.llm_client import create_chat_llm_async
        from utils.token_tracker import set_call_type

        pending = await self.aload_pending(name)
        if not pending:
            return 0

        # IDs-only migration scrubs old candidate_text/existing_text plaintext copies,
        # derived from member content, immediately on discovery and rewrites queues.
        # Waiting until consumption leaves unscheduled tail entries' plaintext
        # on disk until dead-letter. Maintenance-write failures are tolerable:
        # memory is scrubbed for current prompts, and later rounds retry rewriting.
        scrubbed = False
        for it in pending:
            if 'candidate_text' in it or 'existing_text' in it:
                it.pop('candidate_text', None)
                it.pop('existing_text', None)
                scrubbed = True
        if scrubbed:
            await self._asave_pending(name, pending)
            logger.info(
                "[FactDedup] %s: 队列明文字段 scrub 完成（ids-only 迁移）", name,
            )

        # Liveness: filter dead-letter pairs at MEMORY_LIVENESS_MAX_ATTEMPTS,
        # defensively because _abump_dedup_attempts_and_dead_letter_locked normally
        # removes threshold entries immediately.
        #
        # One batch locks one isolation domain, symmetric with corrections batch_domain:
        # legacy private chat is one domain, each subject key/scope another. Other-domain
        # pairs remain FIFO-queued for later rounds. New entries use subject_key/scope;
        # legacy queue entries resolve domains from live facts.
        #
        # Read current prompt text from facts.json by ID. If either row disappeared through
        # absorbed archival/previous merges/subject archival, dequeue it using existing
        # disappeared-row semantics without any prompt exposure, failing closed.
        from memory.scopes import subject_from_entry

        rows = await self._fact_store.aload_facts(name)
        facts_by_id: dict[str, list[dict]] = {}
        for row in rows:
            if isinstance(row, dict) and (fid := _readable_fact_id(row)) is not None:
                facts_by_id.setdefault(_speaker_trust_fact_id(fid), []).append(row)

        def _classify_domain(it: dict) -> tuple | None:
            if 'subject_key' in it:
                return (it.get('subject_key'), it.get('scope'))
            for side in ('candidate', 'existing'):
                row = _find_queued_fact(facts_by_id, it, side)
                if row is None:
                    continue
                domain = _fact_dedup_domain(row)
                if domain is not None:
                    return domain
            return None

        batch: list[dict] = []
        # Store batch-parallel candidate/existing text separately, never transiently on
        # items: failure paths persist batch items with resolve_attempts,
        # and attached text would undo ids-only persistence.
        batch_texts: list[tuple[str, str]] = []
        # The prompt calls its candidate the newer record. A queued candidate is
        # usually the newer one, but not always: a fact synced from another device,
        # or embedded late, is queued against rows written after it. Such a pair is
        # shown, and then applied, with its two records exchanged.
        shown_reversed: set[int] = set()
        stale_keys: set[tuple] = set()
        batch_domain: tuple | None = None
        for it in pending:
            if safe_int_field(it, 'resolve_attempts') >= MEMORY_LIVENESS_MAX_ATTEMPTS:
                continue
            cand_row = _find_queued_fact(facts_by_id, it, 'candidate')
            exist_row = _find_queued_fact(facts_by_id, it, 'existing')
            if cand_row is None or exist_row is None:
                stale_keys.add(_queue_identity(it))
                continue
            if any(
                (subject := subject_from_entry(row)) is not None
                and self._fact_store._subject_forget_is_active(name, subject)
                for row in (cand_row, exist_row)
            ):
                stale_keys.add(_queue_identity(it))
                continue
            if not _pair_can_share_dedup(cand_row, exist_row):
                stale_keys.add(_queue_identity(it))
                continue
            domain = _classify_domain(it)
            if domain is None:
                stale_keys.add(_queue_identity(it))
                continue
            if batch_domain is None:
                batch_domain = domain
            elif domain != batch_domain:
                continue
            texts = (cand_row.get('text', '') or '', exist_row.get('text', '') or '')
            if _recorded_before(cand_row, exist_row):
                shown_reversed.add(len(batch))
                texts = texts[::-1]
            batch.append(it)
            batch_texts.append(texts)
            if len(batch) >= FACT_DEDUP_BATCH_LIMIT:
                break
        if stale_keys:
            kept = [
                it for it in pending
                if _queue_identity(it) not in stale_keys
            ]
            # Maintenance persistence failure is tolerable; rediscover/discard next round.
            await self._asave_pending(name, kept)
            logger.info(
                "[FactDedup] %s: 出队 %d 对行已消失/无法归域的陈旧候选",
                name, len(stale_keys),
            )
        if not batch:
            return 0
        prompt_ui_language = get_global_language_full()
        if prompt_locale_resolver is not None and batch_domain[0] is not None:
            from memory.scopes import MemoryScopeError, MemorySubject

            subject_key, subject_scope = batch_domain
            subject_kind, separator, subject_id = subject_key.partition(':')
            if separator:
                try:
                    batch_subject = MemorySubject.create(
                        subject_kind,
                        subject_id,
                        scope=subject_scope,
                    )
                except MemoryScopeError:
                    batch_subject = None
                if batch_subject is not None:
                    try:
                        selected_locale = await prompt_locale_resolver(
                            batch_subject,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[FactDedup] %s: scoped prompt locale 解析失败，"
                            "回退到全局 locale: %s",
                            name,
                            exc,
                        )
                        selected_locale = None
                    if selected_locale:
                        prompt_ui_language = selected_locale
        def _evidence(item: dict) -> str:
            """Name the metric that actually produced this pair.

            An FTS pair has no cosine (vectors may not even be enabled);
            printing its text overlap under the ``cosine=`` label would
            hand the model a number that means something else.
            """
            # Tolerate bad values: outside try, manually string-valued text_overlap could
            # escape _aresolve_locked without incrementing resolve_attempts or
            # dead-lettering, permanently blocking the queue head. Match same-file
            # resolve_attempts safe_int_field handling.
            def _num(value: object) -> float | None:
                try:
                    return float(value)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    return None

            if item.get('detector') == 'shared_source':
                # Not a similarity score: the two were extracted from the same chat lines.
                return "extracted_from_same_messages"
            overlap = _num(item.get('text_overlap'))
            if overlap is not None:
                return f"text_overlap={overlap:.3f}"
            return f"cosine={_num(item.get('cosine')) or 0.0:.3f}"

        pairs_text = "\n".join(
            f"[{i}] candidate: {cand_text}"
            f" | existing: {exist_text}"
            f" | {_evidence(item)}"
            for i, (item, (cand_text, exist_text)) in enumerate(
                zip(batch, batch_texts)
            )
        )
        from utils.prompt_fence import fence_safe, render_prompt_template

        prompt = render_prompt_template(
            get_fact_dedup_prompt(
                _detect_fact_dedup_prompt_language(
                    self._locale_text(batch_texts),
                    ui_language=prompt_ui_language,
                )
            ),
            {
                'PAIRS': fence_safe(pairs_text),
                'COUNT': str(len(batch)),
            },
        )

        try:
            set_call_type("memory_fact_dedup")
            api_config = await self._config_manager.aget_model_api_config('memory')
            # timeout=60 holds FactDedup locks but blocks only background embedding enqueue,
            # without affecting user paths.
            # max_retries=0 disables SDK retries; no business retries exist here, so one call is final.
            from config import LLM_OUTPUT_GUARD_MAX_TOKENS
            llm = await create_chat_llm_async(
                api_config['model'],
                api_config['base_url'], api_config['api_key'],
                timeout=60, max_retries=0,
                max_completion_tokens=LLM_OUTPUT_GUARD_MAX_TOKENS,  # runaway guard; generous so the dedup-decisions JSON isn't truncated
                provider_type=api_config.get('provider_type'),
                api_protocol=api_config.get('api_protocol'),
            )
            try:
                resp = await llm.ainvoke(prompt)  # noqa: LLM_INPUT_BUDGET  # dedup prompt assembled from FACT_DEDUP_BATCH_LIMIT-capped fact pairs.
            finally:
                await llm.aclose()
            raw = resp.content.strip()
            if raw.startswith("```"):
                raw = raw.replace("```json", "").replace("```", "").strip()
            results = robust_json_loads(raw)
            if not isinstance(results, list):
                logger.warning(
                    "[FactDedup] %s: LLM 返回非数组 (%s)，跳过本轮",
                    name, type(results).__name__,
                )
                # Parse failures count as attempts too; identical inputs repeat failures,
                # matching exception handling.
                await self._abump_dedup_attempts_and_dead_letter_locked(name, batch)
                return 0
        except Exception as e:
            logger.warning("[FactDedup] %s: LLM 调用失败: %s", name, e)
            # Liveness fallback increments resolve_attempts for this batch, discarding
            # threshold entries through MEMORY_LIVENESS_MAX_ATTEMPTS dead-lettering.
            # Otherwise poisonous safety-filter/oversized/unparseable pairs occupy
            # queue heads forever. aresolve already holds _get_alock;
            # use the locked variant without reacquisition.
            await self._abump_dedup_attempts_and_dead_letter_locked(name, batch)
            return 0

        applied, processed_keys = await self._aapply_decisions(
            name,
            batch,
            results,
            shown_reversed=shown_reversed,
            prompt_texts=batch_texts,
        )

        # CodeRabbit: LLM lists whose decisions consume no pairs, all actions rejected
        # for unknown actions/missing indexes/invalid formats, leave processed_keys
        # empty, so remaining filtering removes nothing. The same head batch
        # feeds LLM garbage again next tick, deadlocking permanently;
        # count an attempt just like exceptions/nonlists.
        if not processed_keys:
            logger.warning(
                "[FactDedup] %s: LLM 输出 %d 条 action 全部无效（unknown action / "
                "invalid index / conflict）, batch 无任何 pair 消费，按 attempt 失败计",
                name, len(results),
            )
            await self._abump_dedup_attempts_and_dead_letter_locked(name, batch)
            return 0

        # Read-modify-write the queue so concurrent enqueue calls
        # that landed during the LLM call survive — same shape as
        # PersonaManager._resolve_corrections_locked's processed-keys
        # filter at the end.  ``processed_keys`` comes from
        # _aapply_decisions and explicitly excludes pairs whose LLM
        # decision was malformed (unknown action) — those stay queued
        # for retry rather than being silently dropped (CodeRabbit
        # PR-957 Major).
        current = await self.aload_pending(name)
        remaining = [
            it for it in current
            if _queue_identity(it) not in processed_keys
        ]
        if not await self._asave_pending(name, remaining):
            # Maintenance-mode skip: queue cleanup didn't land on disk
            # so reporting `applied` as progress would mislead the
            # caller into thinking the queue shrunk. facts.json was
            # already saved by _aapply_decisions, so the next resolve
            # tick will see the (now-stale) queue entries hit the
            # disappeared-row branch and consume them harmlessly —
            # data loss is bounded to "queue file lags facts.json by
            # one tick". Returning 0 makes the worker back off to
            # POLL_INTERVAL_SECONDS rather than ACTIVE_INTERVAL,
            # which is the right cadence for a maintenance window
            # (CodeRabbit PR-956 Major).
            return 0
        if applied:
            logger.info(
                "[FactDedup] %s: 处理 %d 对，剩余队列 %d 条",
                name, applied, len(remaining),
            )
        return applied

    async def _abump_dedup_attempts_and_dead_letter_locked(
        self, name: str, batch_items: list[dict],
    ) -> None:
        """Liveness fallback when the aresolve LLM fails (caller MUST hold _get_alock).

        Bumps ``resolve_attempts`` for this batch's pending pairs; pairs whose
        total reaches ``MEMORY_LIVENESS_MAX_ATTEMPTS`` are removed from the queue
        with a WARN.

        Why: a poison pair (LLM can never parse it / safety filter / oversized
        prompt) sends the queue head into the same prompt with the same failure
        every tick → the whole dedup pipeline deadlocks for that character
        forever. The caller already holds _get_alock, so no `async with` here;
        this matches ``_aapply_decisions`` / ``aload_pending`` /
        ``_asave_pending`` all running inside the lock in ``_aresolve_locked``.
        """
        from config import MEMORY_LIVENESS_MAX_ATTEMPTS
        if not batch_items:
            return
        bumped_keys = {
            _queue_identity(it) for it in batch_items
        }
        bumped_keys = {
            key for key in bumped_keys if key[0] is not None and key[1] is not None
        }
        if not bumped_keys:
            return
        current = await self.aload_pending(name)
        kept: list[dict] = []
        dropped = 0
        for it in current:
            key = _queue_identity(it)
            if key in bumped_keys:
                new_attempts = safe_int_field(it, 'resolve_attempts') + 1
                if new_attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS:
                    dropped += 1
                    logger.warning(
                        "[FactDedup] %s: dead-letter pair (%s, %s) resolve %d 次失败 ≥ %d，丢弃",
                        name, key[0], key[1], new_attempts, MEMORY_LIVENESS_MAX_ATTEMPTS,
                    )
                    continue
                it['resolve_attempts'] = new_attempts
            kept.append(it)
        if not await self._asave_pending(name, kept):
            logger.debug(
                "[FactDedup] %s: 维护态跳过 dedup attempts 写盘", name,
            )
        elif dropped:
            logger.info(
                "[FactDedup] %s: dead-letter 丢弃 %d 对 dedup pair，剩余队列 %d 条",
                name, dropped, len(kept),
            )

    # Whitelist of action vocabulary the LLM may return. Anything
    # outside this set (case mismatch, trailing whitespace, localised
    # synonym) is treated as malformed and the queue entry is
    # preserved for retry — the alternative is silently dropping a
    # paraphrase pair the next batch can no longer surface (CodeRabbit
    # PR-957 Major).
    _VALID_ACTIONS = frozenset({'merge', 'replace', 'keep_both'})

    async def _aapply_decisions(
        self, name: str, batch: list[dict], results: list[dict],
        *,
        shown_reversed: frozenset[int] | set[int] = frozenset(),
        prompt_texts: list[tuple[str, str]] | None = None,
    ) -> tuple[int, set[tuple]]:
        """Translate LLM decisions into facts.json mutations.

        Decision vocabulary:
          * ``merge``    — drop the candidate, bump existing.importance
                           by +1 (capped at 10), append candidate_id
                           to existing.merged_from_ids
          * ``replace``  — drop the existing, keep the candidate
                           (paraphrase but the new wording is better)
          * ``keep_both``— no mutation, just clear from queue (LLM
                           judged they're not actually duplicates)

        Decisions referencing ids that no longer exist (e.g. a
        concurrent /process absorbed them) are silently skipped —
        the next sweep will re-enqueue if the situation recurs.

        Conflict avoidance (Codex PR-957 P1): if the LLM returns
        reciprocal decisions in the same batch — e.g. ``merge`` for
        (c1, e1) (drop c1) and ``replace`` for (e1, c1) (drop e1) —
        a naive "remove all ids in ids_to_remove at the end" would
        delete BOTH facts and leave the user with nothing.  The
        defensive guard is an in-loop check: if either side of the
        current pair is already scheduled for removal by a prior
        decision, skip this decision entirely.  The earlier decision
        wins (LLM ordering matters); the conflicting pair is still
        consumed (so the next round doesn't keep flagging it).

        Returns ``(applied_count, processed_pair_keys)``.  The set
        contains the full scoped pair keys for queue entries the caller should
        *remove* — exactly the entries we
        applied or consumed via the conflict guard, NOT the ones we
        skipped due to malformed LLM output (those stay queued for
        retry).
        """
        if not results:
            return 0, set()
        live_facts = await self._fact_store.aload_facts(name)
        # Decisions are staged away from FactStore's shared cache.  The
        # archive transaction validates the original survivor snapshots and
        # publishes these copies only after it owns the persistence lock.
        facts = [dict(f) if isinstance(f, dict) else f for f in live_facts]
        rows_by_id: dict[str, list[dict]] = {}
        for fact in facts:
            if isinstance(fact, dict) and (fid := _readable_fact_id(fact)) is not None:
                rows_by_id.setdefault(_speaker_trust_fact_id(fid), []).append(fact)
        originals_by_identity = {
            identity: dict(fact)
            for fact in live_facts
            if (identity := _fact_scoped_identity(fact)) is not None
        }
        applied = 0
        identities_to_remove: set[tuple[str, str, str, str]] = set()
        archive_specs: dict[tuple[str, str, str, str], dict] = {}
        mutated_survivor_identities: set[tuple[str, str, str, str]] = set()
        processed_pairs: set[tuple] = set()
        seen_pairs: set[tuple] = set()
        for r in results:
            if not isinstance(r, dict):
                continue
            try:
                idx = int(r.get('index', -1))
            except (TypeError, ValueError):
                continue
            if not (0 <= idx < len(batch)):
                continue
            item = batch[idx]
            # Defend against the LLM returning the same pair twice with
            # different actions (small-model output instability).
            # Without this guard, a `keep_both` first then `merge`
            # second would still apply the merge — the merge branch's
            # `cand_id in ids_to_remove` check only catches conflicts
            # *between different pairs*, not against an earlier
            # decision on the SAME pair (CodeRabbit PR-956 Major).
            cand_id_dedup = item.get('candidate_id')
            exist_id_dedup = item.get('existing_id')
            pair_key = _queue_identity(item)
            if pair_key in seen_pairs:
                logger.info(
                    "[FactDedup] %s: 跳过重复决策 cand=%s exist=%s (LLM 在同一批次返回多次)",
                    name, cand_id_dedup, exist_id_dedup,
                )
                continue
            seen_pairs.add(pair_key)
            action = r.get('action')
            # Strict whitelist (CodeRabbit PR-957 Major): unknown
            # action ⇒ leave the queue entry alone so the next round
            # gets a fresh chance.  Without this, "MERGE" / "merge "
            # / a localised synonym would silently drop into the
            # else-branch, then get cleared from the queue by the
            # caller's `processed_keys` filter — losing the
            # arbitration entirely.  Defensive normalisation
            # (lowercase + strip) gives the LLM a tiny grace margin
            # without opening the door to genuine garbage.
            if isinstance(action, str):
                action_norm = action.strip().lower()
            else:
                action_norm = None
            if action_norm not in self._VALID_ACTIONS:
                logger.warning(
                    "[FactDedup] %s: LLM 返回未知 action=%r，pair (%s,%s) 保留队列待下轮重试",
                    name, action, item.get('candidate_id'), item.get('existing_id'),
                )
                continue
            action = action_norm
            cand_id = item.get('candidate_id')
            exist_id = item.get('existing_id')
            cand = _find_queued_fact(rows_by_id, item, 'candidate')
            existing = _find_queued_fact(rows_by_id, item, 'existing')
            if idx in shown_reversed:
                # The model judged this pair with the two records exchanged (the
                # newer one as its candidate). The rows are exchanged here too, so
                # merge and replace keep their full meaning, provenance and
                # importance included, instead of one being renamed into the other.
                cand_id, exist_id = exist_id, cand_id
                cand, existing = existing, cand
            if cand is None or existing is None:
                # One side disappeared between enqueue and resolve —
                # not an error, just stale; consume the queue entry
                # so it doesn't keep blocking subsequent batches.
                processed_pairs.add(pair_key)
                continue
            if prompt_texts is not None and 0 <= idx < len(prompt_texts):
                shown_cand_text, shown_exist_text = prompt_texts[idx]
                live_cand_text = cand.get('text', '') or ''
                live_exist_text = existing.get('text', '') or ''
                if live_cand_text != shown_cand_text or live_exist_text != shown_exist_text:
                    logger.info(
                        "[FactDedup] %s: 跳过陈旧决策 cand=%s exist=%s (推理期间事实文本已被修改)",
                        name, cand_id, exist_id,
                    )
                    processed_pairs.add(pair_key)
                    continue
            cand_identity = _fact_scoped_identity(cand)
            exist_identity = _fact_scoped_identity(existing)
            if cand_identity is None or exist_identity is None:
                processed_pairs.add(pair_key)
                continue
            from memory.speaker_trust import (
                deterministic_relation,
                preferred_by_trust,
                provenance_of_entries,
                same_provenance_source,
                stable_speaker_id,
            )
            cand_speaker = cand.get('speaker_id')
            exist_speaker = existing.get('speaker_id')
            cand_speaker_id = stable_speaker_id(cand_speaker)
            exist_speaker_id = stable_speaker_id(exist_speaker)
            cand_trust = cand.get('speaker_trust')
            exist_trust = existing.get('speaker_trust')
            preference = None
            if (
                cand.get('speaker_provenance_mixed') is not True
                and existing.get('speaker_provenance_mixed') is not True
                and cand_speaker_id is not None
                and exist_speaker_id is not None
                and cand_speaker_id != exist_speaker_id
                # Different account != different person. Canonical write
                # routing puts one person's two accounts in the same subject
                # and the same dedup domain, so "arbitrate against yourself"
                # goes from theoretical to routine — and the base tier is NOT
                # aggregated across accounts, so the same person can hold 1.0
                # on QQ and 0.32 on a tier-less channel, a 0.68 gap against a
                # 0.15 margin. Without this guard their own older statement
                # deterministically overrides their own newer one.
                # ``is not True`` so "unknown" still arbitrates as today.
                and same_provenance_source(existing, cand) is not True
                and isinstance(cand_trust, (int, float))
                and not isinstance(cand_trust, bool)
                and isinstance(exist_trust, (int, float))
                and not isinstance(exist_trust, bool)
                and deterministic_relation(
                    str(existing.get('text') or ''),
                    str(cand.get('text') or ''),
                ) == 'correction'
                and not _has_distinct_event_windows(existing, cand)
            ):
                preference = preferred_by_trust(
                    exist_trust, cand_trust,
                )
            if preference == 'old' and action == 'replace':
                logger.info(
                    "[FactDedup] %s: trust 仲裁保留 existing=%s(%s)，覆盖模型 replace",
                    name, exist_id, exist_speaker,
                )
                action = 'merge'
            elif preference == 'new' and action == 'merge':
                logger.info(
                    "[FactDedup] %s: trust 仲裁保留 candidate=%s(%s)，覆盖模型 merge",
                    name, cand_id, cand_speaker,
                )
                action = 'replace'

            # Private-chat source trust guard (aligned with legacy_dedup and
            # exact-dedup monotonic upgrade): an ai_disclosure must never
            # overwrite a higher-trust user_observation via replace.
            from memory.scopes import is_legacy_private_entry
            cand_source = cand.get('source') or 'user_observation'
            exist_source = existing.get('source') or 'user_observation'
            is_private_pair = (
                is_legacy_private_entry(existing)
                and is_legacy_private_entry(cand)
            )
            source_trust_protected = False
            if (
                preference is None
                and action == 'replace'
                and exist_source == 'user_observation'
                and (
                    (is_private_pair and cand_source == 'ai_disclosure')
                    or cand_source == 'messenger_note'
                )
            ):
                logger.info(
                    "[FactDedup] %s: source 信任保护保留 user_observation existing=%s，覆盖 %s replace=%s",
                    name, exist_id, cand_source, cand_id,
                )
                action = 'merge'
                source_trust_protected = True

            def _fold_survivor_provenance(
                survivor: dict, absorbed: dict,
            ) -> None:
                # Must match what `provenance_of_entries` WRITES (and what
                # `_reconcile_existing_provenance` / the rollback path pop).
                # Leaving `speaker_entity_id` behind is worse than cosmetic: a
                # survivor marked `speaker_provenance_mixed` would keep a stale
                # entity id, and `same_provenance_source` checks entity
                # equality BEFORE anything else — so an already-mixed row would
                # start reading back as "same person".
                provenance_keys = (
                    'speaker_id', 'speaker_label', 'speaker_trust',
                    'speaker_entity_id', 'speaker_provenance_mixed',
                )
                folded = provenance_of_entries((survivor, absorbed))
                known_ids = [
                    stable_speaker_id(row.get('speaker_id'))
                    for row in (survivor, absorbed)
                ]
                attributed_ids = {value for value in known_ids if value}
                mixed = (
                    survivor.get('speaker_provenance_mixed') is True
                    or absorbed.get('speaker_provenance_mixed') is True
                    or (bool(attributed_ids) and None in known_ids)
                    # Two account strings only mean "mixed" when they are two
                    # PEOPLE. ``is False`` (not ``is not True``): "unknown"
                    # must not be recorded as known-mixed, and
                    # ``provenance_of_entries`` already keeps the survivor's
                    # own provenance verbatim in that case.
                    or (
                        len(attributed_ids) > 1
                        and same_provenance_source(survivor, absorbed) is False
                    )
                )
                for key in provenance_keys:
                    survivor.pop(key, None)
                if mixed:
                    survivor['speaker_provenance_mixed'] = True
                else:
                    survivor.update(folded)
            # Reciprocal-pair guard: an earlier decision in this batch
            # already scheduled one side for removal. Honouring this
            # decision too would either delete both facts (merge after
            # replace) or mutate a row about to vanish.  Treat as
            # consumed so the queue entry clears, but skip the apply.
            if (
                cand_identity in identities_to_remove
                or exist_identity in identities_to_remove
            ):
                logger.info(
                    "[FactDedup] %s: 跳过冲突决策 cand=%s exist=%s (一方已被前一决策处理)",
                    name, cand_id, exist_id,
                )
                processed_pairs.add(pair_key)
                applied += 1
                continue
            if action == 'merge' and cand_identity in mutated_survivor_identities:
                logger.info(
                    "[FactDedup] %s: 延后链式合并 cand=%s exist=%s (候选项在本批已作为存活方被更新，留待下轮仲裁)",
                    name, cand_id, exist_id,
                )
                continue
            if action == 'merge':
                # Bump importance and record provenance on the existing
                # row, then schedule the candidate for removal. The
                # cap-at-10 mirrors _apersist_new_facts' clamp so a
                # parade of paraphrases can't grow importance unbounded.
                merged = list(existing.get('merged_from_ids') or [])
                if cand_id not in merged:
                    merged.append(cand_id)
                existing['merged_from_ids'] = merged
                cur_imp = safe_importance(existing)
                low_trust_merges_into_user = (
                    exist_source == 'user_observation'
                    and (
                        (is_private_pair and cand_source == 'ai_disclosure')
                        or cand_source == 'messenger_note'
                    )
                )
                if preference != 'old' and not source_trust_protected and not low_trust_merges_into_user:
                    bumped = min(10, cur_imp + 1)
                    if (
                        is_private_pair
                        and cand_source == 'user_observation'
                        and bumped < 5
                        and safe_importance(cand, 5) >= 5
                    ):
                        # A user statement with importance >= 5 merged into a weak clue (< 4)
                        # must graduate the survivor out of the weak-clue / skip-Stage-2 band.
                        bumped = safe_importance(cand, 5)
                    existing['importance'] = min(10, bumped)
                # A trust-arbitrated correction is replacement semantics even
                # when the surviving side is represented by ``merge``.  The
                # rejected contradiction is not corroborating provenance;
                # keep the selected winner attributable for later disputes.
                # Preserve live-note rendering eligibility on the survivor when a corroborated
                # (non-contradiction) scoped merge involves an unabsorbed messenger_note, even
                # when source-trust protection converted a replace into a merge.
                if (
                    not is_private_pair
                    and preference != 'old'
                    and not existing.get('absorbed')
                    and (
                        exist_source == 'messenger_note'
                        or existing.get('messenger_note') is True
                        or (
                            not cand.get('absorbed')
                            and (cand_source == 'messenger_note' or cand.get('messenger_note') is True)
                        )
                    )
                ):
                    existing['messenger_note'] = True
                if preference != 'old' and not source_trust_protected:
                    _fold_survivor_provenance(existing, cand)
                    if exist_source == 'messenger_note' and cand_source == 'user_observation':
                        # Higher-trust user observation corroborated a scoped messenger note:
                        # monotonically upgrade survivor source without reopening Stage-2 on scoped rows,
                        # while preserving live-note rendering eligibility until absorbed.
                        existing['messenger_note'] = True
                        existing['source'] = 'user_observation'
                    if is_private_pair:
                        from memory.long_term_sync import merge_fact_source_evidence
                        cand_proof = {
                            k: cand[k]
                            for k in ('source_message_ids', 'source_created_at')
                            if k in cand
                        }
                        # A user candidate only still needs Stage-2 if it was never
                        # judged (either signal_processed=False, or skipped as a weak
                        # clue with importance < 5). If Path A already judged cand
                        # (importance >= 5 and signal_processed=True) before idle dedup,
                        # do not reopen Stage-2 on the survivor and double-count signals.
                        cand_needs_stage2 = (
                            not cand.get('signal_processed', False)
                            or safe_importance(cand, 5) < 5
                        )
                        if exist_source == 'ai_disclosure' and cand_source == 'user_observation':
                            # User paraphrase corroborated an earlier AI disclosure:
                            # monotonically upgrade to user_observation, replace AI
                            # message citations with the user's proof (or clear if none),
                            # and reopen Stage-2 only when cand has not been judged yet.
                            existing['source'] = 'user_observation'
                            existing.pop('source_message_ids', None)
                            existing.pop('source_created_at', None)
                            if cand_proof.get('source_message_ids'):
                                existing.update(merge_fact_source_evidence({}, cand_proof))
                            if (
                                cand_needs_stage2
                                and safe_importance(existing, 5) >= 5
                                and not isinstance(existing.get('external_import'), dict)
                                and not isinstance(cand.get('external_import'), dict)
                            ):
                                existing['signal_processed'] = False
                        else:
                            if cand_proof.get('source_message_ids') and (
                                cand_source == 'user_observation'
                                or exist_source == 'ai_disclosure'
                            ):
                                merged_proof = merge_fact_source_evidence(existing, cand_proof)
                                existing.pop('source_created_at', None)
                                existing.update(merged_proof)
                            # Weak clue (importance < 5) graduated to >= 5 via user corroboration:
                            # reopen Stage-2 for private non-imported user_observation facts only
                            # when the corroborating candidate has not already been judged.
                            if (
                                exist_source == 'user_observation'
                                and cand_source == 'user_observation'
                                and cand_needs_stage2
                                and cur_imp < 5
                                and safe_importance(existing, 5) >= 5
                                and not isinstance(existing.get('external_import'), dict)
                                and not isinstance(cand.get('external_import'), dict)
                            ):
                                existing['signal_processed'] = False
                mutated_survivor_identities.add(exist_identity)
                identities_to_remove.add(cand_identity)
                archive_specs[cand_identity] = {
                    'reason': 'fact_dedup_merge',
                    'superseded_by': exist_id,
                }
                processed_pairs.add(pair_key)
                applied += 1
            elif action == 'replace':
                # Mirror image: drop existing, keep candidate. Carry
                # the existing's merged_from chain forward so we don't
                # lose provenance back to its earlier paraphrases.
                merged = list(cand.get('merged_from_ids') or [])
                for mid in (existing.get('merged_from_ids') or []):
                    if mid not in merged:
                        merged.append(mid)
                if exist_id not in merged:
                    merged.append(exist_id)
                cand['merged_from_ids'] = merged
                # Importance: max of the two so a "replace" doesn't
                # silently demote a high-importance row.
                cur = safe_importance(cand)
                if preference != 'new':
                    old = safe_importance(existing)
                    cand['importance'] = max(cur, old)
                    if (
                        not is_private_pair
                        and not cand.get('absorbed')
                        and not existing.get('absorbed')
                        and (exist_source == 'messenger_note' or existing.get('messenger_note') is True)
                    ):
                        cand['messenger_note'] = True
                if (
                    is_private_pair
                    and cand_source == 'user_observation'
                    and cur < 5
                    and safe_importance(cand, 5) >= 5
                    and not isinstance(cand.get('external_import'), dict)
                ):
                    cand['signal_processed'] = False
                # ``replace`` selects the candidate assertion rather than
                # corroborating it with the rejected row. Keep the selected
                # author's provenance; the loser remains traceable through
                # merged_from_ids and the archive record below.
                mutated_survivor_identities.add(cand_identity)
                identities_to_remove.add(exist_identity)
                archive_specs[exist_identity] = {
                    'reason': 'fact_dedup_replace',
                    'superseded_by': cand_id,
                }
                processed_pairs.add(pair_key)
                applied += 1
            else:  # keep_both
                # No mutation, just count it as resolved so the queue
                # entry is consumed.
                processed_pairs.add(pair_key)
                applied += 1

        if identities_to_remove:
            survivor_identities = (
                mutated_survivor_identities - identities_to_remove
            )
            facts_by_identity = {
                identity: fact
                for fact in facts
                if (identity := _fact_scoped_identity(fact)) is not None
            }
            await self._fact_store.aarchive_arbitrated_facts(
                name,
                archive_specs,
                survivor_updates={
                    identity: facts_by_identity[identity]
                    for identity in survivor_identities
                },
                expected_survivors={
                    identity: originals_by_identity[identity]
                    for identity in survivor_identities
                },
                expected_losers={
                    identity: originals_by_identity[identity]
                    for identity in identities_to_remove
                },
            )
        elif applied:
            # Even pure keep_both rounds may have nudged nothing on
            # facts.json, but we still need a save if importance was
            # bumped on a merge above (handled by the ids_to_remove
            # branch). The else here is no-op for the no-mutation case.
            pass
        return applied, processed_pairs
