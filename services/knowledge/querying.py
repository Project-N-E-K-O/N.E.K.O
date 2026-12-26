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


"""Tool and passive knowledge queries over the service's current snapshots.

QueryEngine owns candidate selection and reference rendering. KnowledgeService
continues to own the registry, vectors, embedder, calibration, thread pools and
query leases. Access to that owner is explicit: no snapshot is copied into the
engine and no second lock, worker or persistent state is introduced here.
Embedding admission and snapshot compatibility stay with the runtime; this
module only requests work after candidate eligibility and applies its budget.
"""

from __future__ import annotations

import asyncio
import logging
import random
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Collection, Mapping, Sequence

import numpy as np

from config.turn_context_settings import (
    TURN_CONTEXT_ITEM_MAX_TOKENS,
    TURN_CONTEXT_KNOWLEDGE_RARE_PASSAGES,
    TURN_CONTEXT_QUERY_MAX_CHARS,
    TURN_CONTEXT_RARE_TERM_MAX_DOCS,
)
from .chunking import MAX_HEADER_CHARS, chunk_bodies
from .models import MATERIAL_TYPES
from .passive import (
    PASSIVE_PACK_LEADERS,
    PackEvidence,
    PassiveHit,
    message_passage_terms,
    recognition_bar,
    recognition_candidate,
    select_hits,
    thresholds_for,
)
from .registry import Registry
from .render import (
    RenderCard,
    render_bounded_reference_block,
    render_reference_block,
    render_turn_cards,
)
from .retrieval import (
    LEXICAL_CANDIDATES,
    PackSemantics,
    RankedHit,
    SemanticMatch,
    best_excerpt_index,
    fuse,
    pack_semantic_matches,
    semantic_candidates,
)
from .store import StoredEntry, VectorSnapshot, normalize_vector
from .text import title_key
from .topics import TopicGroups, translation

if TYPE_CHECKING:
    from .service import KnowledgeService

logger = logging.getLogger("N.E.K.O.Knowledge")

DEFAULT_QUERY_BUDGET_MS = 1_500
MIN_QUERY_BUDGET_MS = 50
MAX_QUERY_BUDGET_MS = 5_000
QUERY_RENDER_RESERVE_SECONDS = 0.15
MAX_QUERY_EMBEDDINGS = 2
MAX_RECOGNITION_VECTORS = 256
MAX_QUERY_CHARS = 2_000
MAX_QUERY_LIMIT = 10
PASSIVE_DIAGNOSTIC_RESULTS = frozenset({"matched", "timeout", "busy", "error"})


def query_budget_ms(budget_ms: int) -> int:
    return min(max(int(budget_ms or DEFAULT_QUERY_BUDGET_MS), MIN_QUERY_BUDGET_MS), MAX_QUERY_BUDGET_MS)


def _disabled_in(entry: StoredEntry, registry: Registry) -> bool:
    """Disabled per the index or per the query's registry snapshot.

    A toggle writes the index before the registry; whichever says "disabled"
    wins, so re-enabling never shows an entry before the registry agrees.
    """
    record = registry.packs.get(entry.pack_id)
    return entry.disabled or (record is not None and title_key(entry.title) in record.disabled_titles)


@dataclass(frozen=True, slots=True)
class _PassiveLexical:
    """What the index says about a chat message before any vector is in."""

    excluded_ids: set[int]
    missing_cards: set[str]
    disabled_ids: set[int]
    exact_ids: list[int]
    lexical_ids: list[int]
    named_ids: list[int]
    # Every pack's own leading keyword candidates, best first.
    pack_lexical: Mapping[str, Sequence[int]]
    # Rare passages each card shares with the message (see ``passive``).
    passages: Mapping[int, int]


class QueryEngine:
    """Read one runtime owner while each request retains its registry snapshot."""

    def __init__(self, runtime: KnowledgeService) -> None:
        self._runtime = runtime
        self._recognition_revision: tuple | None = None
        self._recognition_vectors: dict[str, np.ndarray] = {}

    def _allowed_pack_ids(self, registry: Registry, material_type: str) -> list[str]:
        wanted = MATERIAL_TYPES if material_type in ("", "auto", "all") else (material_type,)
        return [
            record.pack_id
            for record in registry.packs.values()
            if record.enabled and record.effective_material_type in wanted and record.pack_id not in self._runtime._broken_packs
        ]

    async def query(
        self,
        *,
        query: str,
        mode: str = "lookup",
        material_type: str = "auto",
        limit: int = 3,
        budget_ms: int = DEFAULT_QUERY_BUDGET_MS,
        language: str | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Look up or sample entries; the result never raises.

        ``result`` is one of matched / miss / timeout / busy / error / disabled
        / unavailable, and ``context`` is the fenced reference block (empty
        unless matched). ``max_tokens`` bounds the whole block for a caller
        with a small transport limit; ``hits`` then lists only the cards shown.
        """
        started = time.monotonic()
        mode = mode if mode in ("lookup", "sample") else "lookup"
        query = str(query or "").strip()[:MAX_QUERY_CHARS]
        limit = min(max(int(limit or 1), 1), MAX_QUERY_LIMIT)
        budget = query_budget_ms(budget_ms) / 1000

        def finish(result: str, **extra: Any) -> dict[str, Any]:
            elapsed = int((time.monotonic() - started) * 1000)
            hits = extra.get("hits") or []
            self._runtime.diagnostics.record_query(
                mode=mode,
                result=result,
                retrieval_mode=extra.get("retrieval_mode", ""),
                hits=len(hits),
                # Imported entry titles can contain original filenames. Keep
                # diagnostics to structural counts and opaque pack identities.
                entry_title="",
                pack_id=hits[0]["pack_id"] if hits else "",
                elapsed_ms=elapsed,
                error_type=extra.get("error_type", ""),
            )
            return {
                "ok": True,
                "result": result,
                "context": extra.get("context", ""),
                "hits": hits,
                "card_ids": [f"{hit['pack_id']}/{title_key(hit['title'])}" for hit in hits],
                "retrieval_mode": extra.get("retrieval_mode", ""),
                "elapsed_ms": elapsed,
            }

        if self._runtime._state != "ready":
            return finish("unavailable")
        if not self._runtime._registry.enabled:
            return finish("disabled")
        if not query:
            return finish("miss")
        # One registry snapshot decides eligibility, vector policy and the
        # labels in the rendered cards, even if a policy changes mid-query.
        registry = self._runtime._registry
        allowed = self._allowed_pack_ids(registry, str(material_type or "auto"))
        if not allowed:
            return finish("miss")
        if self._runtime._query_slots.locked():
            return finish("busy")
        async with self._runtime._query_lease():
            deadline = started + budget
            try:
                async with asyncio.timeout(max(deadline - time.monotonic(), 0.01)):
                    # A pack being replaced (rows newer than this snapshot)
                    # would take sample picks or candidate slots and then be
                    # dropped at rendering, hiding matches of other packs.
                    current = await self._runtime._query_thread(self._runtime._current_packs, allowed, registry)
                    allowed = [pack_id for pack_id in allowed if pack_id in current]
                    if not allowed:
                        return finish("miss")
                    if mode == "sample":
                        ranked = await self._runtime._query_thread(self._sample, query, allowed, limit, registry, language)
                        retrieval_mode = "sample"
                        if not ranked:
                            return finish("miss", retrieval_mode=retrieval_mode)
                        hits, context = await self._runtime._query_thread(
                            self._render, ranked, "", language, registry, max_tokens
                        )
                    else:
                        hits, context, retrieval_mode = await self._lookup(
                            query, allowed, limit, deadline, registry, language, max_tokens
                        )
            except TimeoutError:
                return finish("timeout")
            except Exception as exc:
                logger.warning("[Knowledge] query failed: %s", type(exc).__name__)
                return finish("error", error_type=type(exc).__name__)
        if not hits:
            return finish("miss", retrieval_mode=retrieval_mode)
        return finish("matched", hits=hits, context=context, retrieval_mode=retrieval_mode)

    async def turn_context(
        self,
        *,
        text: str,
        exclude_card_ids: Sequence[str] = (),
        budget_ms: int = DEFAULT_QUERY_BUDGET_MS,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Cards a chat message brings in unasked (passive turn context).

        Only packs whose ``auto_context`` is on take part, under the global
        switch. Knowledge and corpus are chosen separately (``passive``) and
        returned as two sections of bare cards for Main to wrap:
        ``{"knowledge": {"context", "card_ids", "tokens"}, "corpus": {...}}``.
        ``exclude_card_ids`` are cards the session still carries; they are
        left out before anything is ranked. Nothing about the session is kept
        here. The result never raises.
        """
        started = time.monotonic()
        text = str(text or "").strip()[:TURN_CONTEXT_QUERY_MAX_CHARS]
        budget = query_budget_ms(budget_ms) / 1000
        excluded = {str(card_id) for card_id in exclude_card_ids or ()}
        registry = self._runtime._registry
        # Only a completed index check can establish that a row is missing.
        missing_cards: set[str] = set()
        disabled: dict[str, set[str]] = {}

        def revoked(card_id: str) -> bool:
            # Recheck carried cards against current policy even if Main missed
            # a management response. A change can also race this lookup.
            current = self._runtime._registry
            pack_id, _, key = card_id.partition("/")
            record = current.packs.get(pack_id)
            if (not current.enabled or record is None or not record.enabled or not record.auto_context
                    or record.effective_material_type != "knowledge" or pack_id in self._runtime._broken_packs):
                return True
            # Removing one source can leave its pack enabled without adding
            # its old titles to disabled_titles.
            snapshot = registry.packs.get(pack_id)
            if snapshot is None or snapshot.pack_sha256 != record.pack_sha256:
                return True
            if card_id in missing_cards:
                return True
            if pack_id not in disabled:
                disabled[pack_id] = set(record.disabled_titles)
            return key in disabled[pack_id]

        def finish(result: str, **extra: Any) -> dict[str, Any]:
            elapsed = int((time.monotonic() - started) * 1000)
            sections = {
                kind: extra.get(kind) or {"context": "", "card_ids": [], "tokens": 0}
                for kind in MATERIAL_TYPES
            }
            hits = sum(len(section["card_ids"]) for section in sections.values())
            # Runs on every text turn: only outcomes worth a look are kept,
            # so routine misses do not push tool lookups out of the log.
            if result in PASSIVE_DIAGNOSTIC_RESULTS:
                self._runtime.diagnostics.record_query(
                    mode="passive",
                    result=result,
                    retrieval_mode=extra.get("retrieval_mode", ""),
                    hits=hits,
                    entry_title="",
                    pack_id="",
                    elapsed_ms=elapsed,
                    error_type=extra.get("error_type", ""),
                )
            return {
                "ok": True,
                "result": result,
                **sections,
                "revoked_card_ids": sorted(card for card in excluded.union(sections["knowledge"]["card_ids"])
                                           if revoked(card)),
                "retrieval_mode": extra.get("retrieval_mode", ""),
                "elapsed_ms": elapsed,
            }

        if self._runtime._state != "ready":
            return finish("unavailable")
        if not self._runtime._registry.enabled:
            return finish("disabled")
        if not text:
            return finish("miss")
        allowed = [
            pack_id
            for pack_id in self._allowed_pack_ids(registry, "auto")
            if (record := registry.packs.get(pack_id)) is not None and record.auto_context
        ]
        if not allowed:
            return finish("off")
        if self._runtime._query_slots.locked():
            return finish("busy")
        async with self._runtime._query_lease():
            deadline = started + budget
            try:
                async with asyncio.timeout(max(deadline - time.monotonic(), 0.01)):
                    current = await self._runtime._query_thread(self._runtime._current_packs, allowed, registry)
                    allowed = [pack_id for pack_id in allowed if pack_id in current]
                    if not allowed:
                        return finish("miss")
                    picked, retrieval_mode = await self._passive_pick(
                        text, allowed, deadline, registry, excluded, missing_cards, language
                    )
                    if not any(picked.values()):
                        return finish("miss", retrieval_mode=retrieval_mode)
                    sections = await self._runtime._query_thread(
                        self._render_turn_sections, picked, text, language, registry
                    )
            except TimeoutError:
                return finish("timeout")
            except Exception as exc:
                logger.warning("[Knowledge] turn context failed: %s", type(exc).__name__)
                return finish("error", error_type=type(exc).__name__)
        if not any(section["card_ids"] for section in sections.values()):
            return finish("miss", retrieval_mode=retrieval_mode)
        return finish("matched", retrieval_mode=retrieval_mode, **sections)

    async def _passive_pick(
        self,
        text: str,
        allowed: list[str],
        deadline: float,
        registry: Registry,
        excluded: set[str],
        missing_cards: set[str],
        language: str | None = None,
    ) -> tuple[dict[str, list[PassiveHit]], str]:
        """Candidates from every signal, judged per material type and, for
        the vector bars, by each pack's own calibration."""
        model_id = self._runtime._current_model_id()
        snapshot, _snapshot_key = self._runtime._vector_snapshot()
        snapshot = await self._runtime._compatible_vector_snapshot(snapshot)
        vector_packs = [
            pack_id
            for pack_id in allowed
            if (record := registry.packs.get(pack_id)) is not None
            and record.local_embedding
            and (
                snapshot is None
                or snapshot.pack_versions is None
                or snapshot.pack_versions.get(pack_id, record.pack_sha256) == record.pack_sha256
            )
        ]
        type_packs = {
            material_type: [
                pack_id
                for pack_id in allowed
                if registry.packs[pack_id].effective_material_type == material_type
            ]
            for material_type in MATERIAL_TYPES
        }
        embed_task: asyncio.Task[Any] | None = None
        if (
            model_id is not None
            and snapshot is not None
            and snapshot.model_id == model_id
            and set(vector_packs) & set(snapshot.pack_ids)
        ):
            embed_task = self._runtime._start_query_embedding(
                text, limit=MAX_QUERY_EMBEDDINGS, probe_model_id=model_id,
            )
        # Cards the session still carries are left out before any cut, so
        # they cannot take the slots of the next-best cards. Disabled cards
        # stay out of the vector cut and the calibration background too.
        # Shared passages only count together with a vector score: without
        # a query vector on the way they are not looked up at all.
        # Only a type with vectors can use shared passages; its packs without
        # vectors still count as holders when a passage's rarity is judged.
        scored = set(vector_packs) & set(snapshot.pack_ids) if snapshot is not None else set()
        passage_packs = {
            material_type: packs
            for material_type, packs in type_packs.items()
            if scored & set(packs)
        } if embed_task is not None else {}
        lexical = await self._runtime._query_thread(
            self._passive_lexical_search, text, allowed, registry, excluded, passage_packs,
        )
        # Preserve the completed check even if vector scoring or fetching
        # candidates times out before this method can return.
        missing_cards.update(lexical.missing_cards)
        query_vector: np.ndarray | None = None
        if embed_task is not None:
            remaining = deadline - time.monotonic()
            done, _pending = await asyncio.wait(
                {embed_task}, timeout=max(remaining - QUERY_RENDER_RESERVE_SECONDS, 0)
            )
            if embed_task in done and embed_task.exception() is None and embed_task.result():
                blob = normalize_vector(embed_task.result())
                if blob is not None:
                    query_vector = np.frombuffer(blob, dtype="<f4")
        lexical_candidates = list(dict.fromkeys([
            *lexical.exact_ids, *lexical.named_ids, *lexical.lexical_ids,
            *(entry_id for ids in lexical.pack_lexical.values() for entry_id in ids),
            *lexical.passages,
        ]))
        # Every pack is scored on its own: its leaders are never pushed out
        # by another pack's many close cards, and each keyword or passage
        # candidate gets its real score rather than a place in a shared cut.
        semantic_by_type: dict[str, PackSemantics] = {}
        if query_vector is not None:
            # One hop per type: a query cancelled or timed out between them
            # does not go on scanning the other type while holding its slot.
            for material_type, packs in type_packs.items():
                type_vector_packs = [pack_id for pack_id in vector_packs if pack_id in packs]
                if type_vector_packs:
                    semantic_by_type[material_type] = await self._runtime._query_thread(
                        self._passive_semantic_search, snapshot, query_vector,
                        type_vector_packs, lexical.disabled_ids, lexical.excluded_ids,
                        lexical_candidates,
                    )
        candidate_ids = list(dict.fromkeys([
            *lexical_candidates,
            *(
                match.entry_id
                for semantics in semantic_by_type.values()
                for matches in semantics.leaders.values()
                for match in matches
            ),
        ]))
        entries, explicit_ids, contrary_ids = await self._runtime._query_thread(
            self._runtime._store.passive_entries, candidate_ids, text,
        )
        topics = TopicGroups(entries)
        allowed_set = await self._runtime._query_thread(self._runtime._current_packs, allowed, registry)
        picked: dict[str, list[PassiveHit]] = {}
        confirmations: dict[str, tuple[tuple[SemanticMatch, str], float]] = {}
        for material_type in MATERIAL_TYPES:
            type_set = {pack_id for pack_id in type_packs[material_type] if pack_id in allowed_set}
            if not type_set:
                picked[material_type] = []
                continue
            usable = {
                entry_id
                for entry_id, entry in entries.items()
                if entry.pack_id in type_set
                and entry_id not in lexical.excluded_ids
                and not _disabled_in(entry, registry)
                and f"{entry.pack_id}/{title_key(entry.title)}" not in excluded
            }
            semantics = semantic_by_type.get(material_type)
            backgrounds = (
                self._runtime._calibration.backgrounds(
                    snapshot,
                    {
                        pack_id: material
                        for pack_id, material in semantics.materials.items()
                        if pack_id in type_set
                    },
                    self._runtime._thread,
                    # A snapshot replaced during this lookup is read, never measured.
                    schedule=self._runtime._vector_snapshot()[0] is snapshot,
                )
                if semantics is not None
                else {}
            )
            packs = {
                pack_id: PackEvidence(
                    thresholds=thresholds_for(material_type, backgrounds.get(pack_id)),
                    lexical=[i for i in lexical.pack_lexical.get(pack_id, ()) if i in usable],
                    leaders=semantics.leaders.get(pack_id, ()) if semantics is not None else (),
                )
                for pack_id in sorted(type_set)
            }
            picked[material_type] = select_hits(
                text,
                entries=entries,
                usable=usable,
                exact_ids=[entry_id for entry_id in lexical.exact_ids if entry_id in usable],
                named_ids=[entry_id for entry_id in lexical.named_ids if entry_id in usable],
                lexical_ids=[entry_id for entry_id in lexical.lexical_ids if entry_id in usable],
                packs=packs,
                scores=semantics.scores if semantics is not None else {},
                passages=lexical.passages,
                topics=topics,
                language=language,
                explicit_ids=explicit_ids,
                contrary_ids=contrary_ids,
            )
            if picked[material_type] or query_vector is None:
                continue
            asks_question = any("QUESTION MARK" in unicodedata.name(ch, "") for ch in text)
            for pack_id, evidence in packs.items():
                background = backgrounds.get(pack_id)
                bars = evidence.thresholds
                if background is None or bars is None or not evidence.leaders:
                    continue
                candidate = recognition_candidate(
                    text, entries, usable, evidence.leaders, evidence.lexical, topics, language,
                    background.high, bars.lead,
                )
                if candidate is None or candidate[0].entry_id in contrary_ids:
                    continue
                best = confirmations.get(material_type)
                if best is None or candidate[0].score > best[0][0].score:
                    # Keep at most one additional embedding request per material type.
                    confirmations[material_type] = (candidate, background.high if asks_question else bars.semantic)
        if not any(picked.values()) and snapshot is not None and query_vector is not None:
            for material_type, (candidate, high) in confirmations.items():
                picked[material_type] = await self._match_recognition(
                    candidate, query_vector, material_type, high, snapshot, registry, deadline,
                )
        return picked, ("hybrid" if query_vector is not None else "bm25")

    async def _match_recognition(
        self, candidate: tuple[SemanticMatch, str], vector: np.ndarray, material_type: str, confirmation_floor: float,
        snapshot: VectorSnapshot, registry: Registry, deadline: float,
    ) -> list[PassiveHit]:
        """Use spare inference capacity and leave the turn time to render."""
        remaining = deadline - time.monotonic() - QUERY_RENDER_RESERVE_SECONDS
        probes = self._runtime._calibration.probes(snapshot.model_id)
        if remaining <= 0 or probes is None or self._runtime._registry is not registry:
            return []
        body, phrase = candidate
        revision = (self._runtime._registry_snapshot[1], snapshot.model_id, snapshot.specification)
        if revision != self._recognition_revision:
            self._recognition_revision = revision
            self._recognition_vectors.clear()
        question = self._recognition_vectors.get(phrase)
        if question is None:
            task = self._runtime._start_query_embedding(phrase, limit=MAX_QUERY_EMBEDDINGS - 1)
            if task is None:
                return []
            done, _ = await asyncio.wait({task}, timeout=remaining)
            if not done or task.cancelled() or task.exception() is not None:
                return []
            values = task.result()
            if values is None or await self._runtime._compatible_vector_snapshot(snapshot) is None:
                return []
            if (self._runtime._registry is not registry or self._runtime._current_model_id() != snapshot.model_id
                    or self._recognition_revision != revision):
                return []
            blob = normalize_vector(values)
            if blob is None or len(blob) != vector.nbytes:
                return []
            question = np.frombuffer(blob, dtype="<f4")
            if len(self._recognition_vectors) >= MAX_RECOGNITION_VECTORS:
                del self._recognition_vectors[next(iter(self._recognition_vectors))]
            self._recognition_vectors[phrase] = question
        bar = recognition_bar(material_type, probes, question)
        score = float(vector @ question)
        if bar is not None and score >= max(confirmation_floor, bar):
            return [PassiveHit(body.entry_id, 1, score, body.chunk_index)]
        return []

    def _carried_entries(
        self, card_ids: set[str], pack_ids: list[str], registry: Registry,
    ) -> tuple[set[int], set[str]]:
        """Return existing entry IDs and missing card IDs only for the titles checked."""
        if not card_ids:
            return set(), set()
        eligible = set(pack_ids)
        titles: dict[str, list[str]] = {}
        missing: set[str] = set()
        for card_id in card_ids:
            pack_id, _, key = card_id.partition("/")
            if pack_id in eligible and key:
                titles.setdefault(pack_id, []).append(key)
                missing.add(card_id)
        existing: set[int] = set()
        store = self._runtime._store
        # An unpublished replacement can roll back between these reads.
        # Only the revision that supplied the titles can prove a removal.
        with store.read_snapshot():
            # The index's disabled bit can roll back before publication.
            # Only the published disabled_titles policy can revoke a present card.
            for pack_id, key, entry_id in store.entries_by_title(titles, include_translations=True):
                existing.add(entry_id)
                missing.discard(f"{pack_id}/{key}")
            if missing:
                current = self._runtime._current_packs(pack_ids, registry)
                missing = {card for card in missing if card.partition("/")[0] in current}
        return existing, missing

    def _passive_lexical_search(
        self,
        text: str,
        pack_ids: list[str],
        registry: Registry,
        excluded_cards: set[str],
        passage_packs: Mapping[str, Sequence[str]],
    ) -> _PassiveLexical:
        """Exclusions and keyword candidates in one worker-thread hop.

        The entry ids of ``excluded_cards``, the disabled entry ids of
        ``pack_ids`` (index and registry snapshot), then the exact, keyword
        (overall and per pack) and named candidates. With ``passage_packs``
        (the packs of each material type), also the cards sharing rare
        passages with the message; a passage is rare within one type.
        All of it reads the index over one connection.
        """
        store = self._runtime._store
        with store.reading():
            excluded_ids, missing_cards = self._carried_entries(excluded_cards, pack_ids, registry)
            snapshot_disabled = self._snapshot_only_disabled(pack_ids, registry)
            disabled_ids = store.disabled_entry_ids(pack_ids) | snapshot_disabled
            # Disabled index rows are filtered in SQL already.
            excluded = excluded_ids | snapshot_disabled
            exact_ids, lexical_ids, pack_lexical = store.lexical_candidates_by_pack(
                text, pack_ids=pack_ids, limit=LEXICAL_CANDIDATES, exclude_ids=excluded,
            )
            named_ids = store.named_candidates(text, pack_ids=pack_ids, exclude_ids=excluded)
            passages: dict[int, int] = {}
            terms = message_passage_terms(text) if passage_packs else []
            if len(terms) >= TURN_CONTEXT_KNOWLEDGE_RARE_PASSAGES:
                passages = store.rare_passage_counts(
                    terms,
                    pack_groups=list(passage_packs.values()),
                    max_entries=TURN_CONTEXT_RARE_TERM_MAX_DOCS,
                    min_shared=TURN_CONTEXT_KNOWLEDGE_RARE_PASSAGES,
                    exclude_ids=excluded,
                )
        return _PassiveLexical(
            excluded_ids, missing_cards, disabled_ids, exact_ids, lexical_ids, named_ids, pack_lexical, passages,
        )

    def _passive_semantic_search(
        self,
        snapshot: VectorSnapshot | None,
        query_vector: np.ndarray,
        pack_ids: list[str],
        disabled_ids: Collection[int],
        carried_ids: Collection[int],
        candidate_ids: Collection[int],
    ) -> PackSemantics:
        """Vector evidence of one material type, each pack scored on its own."""
        return pack_semantic_matches(
            snapshot,
            query_vector,
            pack_ids=pack_ids,
            disabled_entry_ids=disabled_ids,
            skipped_entry_ids=carried_ids,
            leaders=PASSIVE_PACK_LEADERS,
            entry_ids=candidate_ids,
        )

    def _render_turn_sections(
        self,
        picked: dict[str, list[PassiveHit]],
        text: str,
        language: str | None,
        registry: Registry,
    ) -> dict[str, dict[str, Any]]:
        ids = [hit.entry_id for hits in picked.values() for hit in hits]
        entries = self._runtime._store.fetch_entries(ids)
        current = self._runtime._current_packs([entry.pack_id for entry in entries.values()], registry)
        sections: dict[str, dict[str, Any]] = {}
        for material_type in MATERIAL_TYPES:
            cards: list[RenderCard] = []
            card_ids: list[str] = []
            for hit in picked.get(material_type, ()):
                entry = entries.get(hit.entry_id)
                record = registry.packs.get(entry.pack_id) if entry is not None else None
                if entry is None or record is None or _disabled_in(entry, registry) or entry.pack_id not in current:
                    continue
                bodies = self._excerpt_bodies(entry, hit.semantic_chunk)
                index = best_excerpt_index(text, bodies, hit.semantic_chunk)
                excerpt = bodies[index] if index == 0 else f"... {bodies[index]}"
                cards.append(
                    RenderCard(
                        title=entry.title,
                        material_type=material_type,
                        summary=entry.summary,
                        content=excerpt,
                        source_name=record.source.name,
                        source_license=record.source.license,
                    )
                )
                card_ids.append(f"{entry.pack_id}/{title_key(entry.title)}")
            context, tokens = render_turn_cards(
                cards, language=language, max_tokens_per_card=TURN_CONTEXT_ITEM_MAX_TOKENS
            )
            sections[material_type] = {"context": context, "card_ids": card_ids, "tokens": tokens}
        return sections

    def _sample(
        self, tag: str, allowed: list[str], limit: int, registry: Registry, language: str | None,
    ) -> list[RankedHit]:
        rows = self._runtime._store.entries_with_tag(tag, allowed)
        # Read the versions after the rows: a pack replaced since the query's
        # version check must not displace a valid pick.
        current = self._runtime._current_packs(allowed, registry)
        eligible = {
            row.entry_id: row for row in rows
            if row.pack_id in current and title_key(row.title) not in registry.packs[row.pack_id].disabled_titles
        }
        # Randomize equally preferred editions, then draw uniformly among topics.
        candidates = list(eligible)
        random.shuffle(candidates)
        ids = TopicGroups(eligible).representatives(candidates, language)
        return [
            RankedHit(entry_id=i, score=0.0, exact=False, lexical_rank=None, semantic_score=None)
            for i in random.sample(ids, min(limit, len(ids)))
        ]

    async def _lookup(
        self, query: str, allowed: list[str], limit: int, deadline: float, registry: Registry,
        language: str | None = None, max_tokens: int | None = None,
    ) -> tuple[list[dict[str, Any]], str, str]:
        embed_task: asyncio.Task[Any] | None = None
        model_id = self._runtime._current_model_id()
        snapshot, _snapshot_key = self._runtime._vector_snapshot()
        snapshot = await self._runtime._compatible_vector_snapshot(snapshot)
        # A pack with local vectors turned off is keyword-only, even if
        # vectors from before the switch are still in the snapshot; when no
        # eligible pack has vectors, the query is not embedded at all.
        vector_packs = [
            pack_id
            for pack_id in allowed
            if (record := registry.packs.get(pack_id)) is not None
            and record.local_embedding
            # Vectors read for another version of the pack (it was replaced
            # and the snapshot is still being reloaded) point at entry ids
            # that no longer exist: they would fill the semantic cutoff and
            # then be dropped. Until the reload the pack is keyword-only.
            and (
                snapshot is None
                or snapshot.pack_versions is None
                or snapshot.pack_versions.get(pack_id, record.pack_sha256) == record.pack_sha256
            )
        ]
        if (
            model_id is not None
            and snapshot is not None
            and snapshot.model_id == model_id
            and set(vector_packs) & set(snapshot.pack_ids)
        ):
            # The runtime retains timed-out embeddings and enforces this cap.
            embed_task = self._runtime._start_query_embedding(query, limit=MAX_QUERY_EMBEDDINGS)
        exact_ids, lexical_ids = await self._runtime._query_thread(
            self._lexical_search, query, allowed, registry
        )
        query_vector: np.ndarray | None = None
        if embed_task is not None:
            remaining = deadline - time.monotonic()
            # Leave room for fetching and rendering the cards; a late vector
            # is dropped and the lookup goes on with BM25 alone.
            done, _pending = await asyncio.wait(
                {embed_task}, timeout=max(remaining - QUERY_RENDER_RESERVE_SECONDS, 0)
            )
            if embed_task in done and embed_task.exception() is None and embed_task.result():
                blob = normalize_vector(embed_task.result())
                if blob is not None:
                    query_vector = np.frombuffer(blob, dtype="<f4")
        for attempt in range(2):
            if attempt:
                exact_ids, lexical_ids = await self._runtime._query_thread(
                    self._lexical_search, query, allowed, registry
                )
            semantic = (
                await self._runtime._query_thread(
                    self._semantic_search, snapshot, query_vector, vector_packs, registry
                )
                if query_vector is not None and vector_packs
                else []
            )
            candidate_ids = list(
                dict.fromkeys([*exact_ids, *lexical_ids, *(m.entry_id for m in semantic)])
            )
            entries = await self._runtime._query_thread(self._runtime._store.fetch_entries, candidate_ids)
            # Read the versions after the rows: rows of a pack replaced in
            # between then show a newer version and are left out, never
            # mislabelled.
            allowed_set = await self._runtime._query_thread(self._runtime._current_packs, allowed, registry)
            if attempt or not allowed_set or set(allowed) <= allowed_set:
                break
            # A pack was replaced while candidates were chosen: its rows (or
            # its stale vectors) may have pushed valid matches of other packs
            # below the cutoffs. Choose once more without it.
            allowed = [pack_id for pack_id in allowed if pack_id in allowed_set]
            vector_packs = [pack_id for pack_id in vector_packs if pack_id in allowed_set]
        usable = {
            entry_id
            for entry_id, entry in entries.items()
            if not _disabled_in(entry, registry) and entry.pack_id in allowed_set
        }
        # Coverage scoring scans entry text: keep it off the event loop.
        ranked = await self._runtime._query_thread(
            fuse,
            query,
            exact_ids=exact_ids,
            lexical_ids=lexical_ids,
            semantic=semantic,
            entries=entries,
            usable=usable,
            limit=limit,
            language=language,
        )
        mode = "hybrid" if query_vector is not None else "bm25"
        if not ranked:
            return [], "", mode
        checked_index = self._runtime._store.visibility_revision
        hits, context = await self._runtime._query_thread(self._render, ranked, query, language, registry, max_tokens)
        cutoff = deadline - QUERY_RENDER_RESERVE_SECONDS
        remaining = cutoff - time.monotonic()
        if (remaining > 0 and len(ranked) < limit and max(len(exact_ids), len(lexical_ids)) == LEXICAL_CANDIDATES
                and any(translation(entries[hit.entry_id].tags) for hit in ranked)):
            # A worker already inside SQLite may overrun its cutoff. Keep the
            # rendered first page available even if all query workers are busy.
            try:
                async with asyncio.timeout(remaining):
                    expanded = await self._runtime._query_thread(
                        self._fill_translation_slots, query, list(allowed_set), registry, entries,
                        ranked, limit, language, cutoff,
                    )
                    if len(expanded) > len(ranked):
                        hits, context = await self._runtime._query_thread(
                            self._render, expanded, query, language, registry, max_tokens
                        )
                        ranked = expanded
            except TimeoutError:
                pass
            except sqlite3.OperationalError as exc:
                logger.debug("[Knowledge] optional query refill failed: %s", type(exc).__name__)

            # A cached page may outlive a pack or card opt-out during refill.
            # Keep the query's original labels, but recheck changed packs in
            # the index before returning any of their cached text.
            checked = registry
            while hits:
                live = self._runtime._registry
                if not live.enabled:
                    return [], "", mode
                index = self._runtime._store.visibility_revision
                packs_unchanged = live is checked or all(
                    live.packs.get(hit["pack_id"]) is checked.packs.get(hit["pack_id"]) for hit in hits
                )
                if packs_unchanged and index is not None and index == checked_index:
                    break
                checked = live
                checked_index = index
                hits, context = await self._runtime._query_thread(self._render, ranked, query, language, registry, max_tokens)
        return hits, context, mode

    def _fill_translation_slots(
        self, query: str, allowed: list[str], registry: Registry, entries: Mapping[int, StoredEntry],
        ranked: list[RankedHit], limit: int, language: str | None, deadline: float,
    ) -> list[RankedHit]:
        """If translations crowded a full lexical window, look beyond the topics already returned."""
        store = self._runtime._store
        with store.reading():
            excluded = self._snapshot_only_disabled(allowed, registry)
            batch = ranked
            while len(ranked) < limit and time.monotonic() < deadline:
                # Rejected rows have also had their turn. A full window of
                # weak matches must not hide a qualified row on the next page.
                excluded.update(entries)
                titles: dict[str, list[str]] = {}
                for hit in batch:
                    entry = entries[hit.entry_id]
                    titles.setdefault(entry.pack_id, []).append(title_key(entry.title))
                excluded.update(store.entry_ids_by_title(titles, include_translations=True))
                exact, lexical = store.lexical_candidates(query, pack_ids=allowed, limit=LEXICAL_CANDIDATES, exclude_ids=excluded)
                if time.monotonic() >= deadline:
                    break
                entries = store.fetch_entries(list(dict.fromkeys([*exact, *lexical])))
                current = self._runtime._current_packs(allowed, registry)
                usable = {i for i, e in entries.items() if e.pack_id in current and not _disabled_in(e, registry)}
                batch = fuse(query, exact_ids=exact, lexical_ids=lexical, semantic=[], entries=entries,
                             usable=usable, limit=limit - len(ranked), language=language)
                ranked = [*ranked, *batch]
                if max(len(exact), len(lexical)) < LEXICAL_CANDIDATES:
                    break
        return ranked

    def _snapshot_only_disabled(self, pack_ids: Sequence[str], registry: Registry) -> set[int]:
        """Entries the registry snapshot disables but the index has enabled.

        A re-enable writes the index first, so for a moment the snapshot a
        query holds can still disable entries the index already serves.
        Disabled index rows are filtered in SQL anyway; these few are not.
        """
        return self._runtime._store.entry_ids_by_title(
            {
                pack_id: record.disabled_titles
                for pack_id in pack_ids
                if (record := registry.packs.get(pack_id)) is not None and record.disabled_titles
            },
            enabled_only=True,
        )

    def _lexical_search(
        self, query: str, pack_ids: list[str], registry: Registry
    ) -> tuple[list[int], list[int]]:
        return self._runtime._store.lexical_candidates(
            query,
            pack_ids=pack_ids,
            limit=LEXICAL_CANDIDATES,
            exclude_ids=self._snapshot_only_disabled(pack_ids, registry),
        )

    def _semantic_search(
        self,
        snapshot: VectorSnapshot | None,
        query_vector: np.ndarray,
        pack_ids: list[str],
        registry: Registry,
    ) -> list[SemanticMatch]:
        # Disabled now in the index, or in the query's registry snapshot (a
        # re-enable writes the index first): neither may take a slot.
        excluded = self._runtime._store.disabled_entry_ids(pack_ids) | self._snapshot_only_disabled(
            pack_ids, registry
        )
        return semantic_candidates(
            snapshot, query_vector, allowed_pack_ids=pack_ids, exclude_entry_ids=excluded
        )

    def _render(
        self, ranked: list[RankedHit], query: str, language: str | None, registry: Registry,
        max_tokens: int | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        entries = self._runtime._store.fetch_entries([hit.entry_id for hit in ranked])
        current = self._runtime._current_packs([entry.pack_id for entry in entries.values()], registry)
        live = self._runtime._registry
        cards: list[RenderCard] = []
        hits: list[dict[str, Any]] = []
        for ranked_hit in ranked:
            entry = entries.get(ranked_hit.entry_id)
            record = registry.packs.get(entry.pack_id) if entry is not None else None
            if (entry is None or record is None or entry.pack_id not in current or _disabled_in(entry, registry)
                    or (live is not registry and _disabled_in(entry, live))):
                continue
            # Show the passage that matched, not just the start of the entry.
            bodies = self._excerpt_bodies(entry, ranked_hit.semantic_chunk)
            index = best_excerpt_index(query, bodies, ranked_hit.semantic_chunk)
            excerpt = bodies[index] if index == 0 else f"... {bodies[index]}"
            cards.append(
                RenderCard(
                    title=entry.title,
                    material_type=record.effective_material_type,
                    summary=entry.summary,
                    content=excerpt,
                    source_name=record.source.name,
                    source_license=record.source.license,
                )
            )
            hits.append(
                {
                    "pack_id": entry.pack_id,
                    "title": entry.title,
                    "material_type": record.effective_material_type,
                }
            )
        if max_tokens is None:
            return hits, render_reference_block(cards, language=language)
        block, kept = render_bounded_reference_block(cards, language=language, max_tokens=max_tokens)
        if len(kept) < len(hits):
            logger.info(
                "[Knowledge] %d of %d cards fit the %d token reply budget", len(kept), len(hits), max_tokens,
            )
        return [hits[index] for index in kept], block

    def _excerpt_bodies(self, entry: StoredEntry, semantic_chunk: int | None) -> list[str]:
        """Render the actual token-fitted chunk instead of a different char split."""
        if semantic_chunk is not None:
            inputs = self._runtime._store.entry_embedding_inputs(entry.entry_id)
            bodies = []
            for index, text in enumerate(inputs):
                header = entry.title + ("\n" + entry.summary if index == 0 and entry.summary else "")
                prefix = header[:MAX_HEADER_CHARS] + "\n"
                if not text.startswith(prefix):
                    break
                bodies.append(text[len(prefix):])
            else:
                if bodies:
                    return bodies
        return chunk_bodies(entry.content) or [entry.content]
