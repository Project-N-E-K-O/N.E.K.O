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

"""Passive selection: which cards a chat message brings in unasked.

The query tool answers a question the model chose to ask, so its bars are
loose. Passive turn context answers nobody, so a card goes in only on strong
evidence, judged per material type (knowledge and corpus each take at most
``TURN_CONTEXT_MAX_ITEMS_PER_KIND``):

1. the message names the card (title, alias or recognition phrase;
   ``named_in_text``) - always;
2. keywords and meaning agree: a top keyword candidate whose cosine clears
   the type's dual bar;
3. meaning alone: the best vector match of its type, clearing the higher bar
   and leading the next match by the calibrated margin.

A keyword match alone never qualifies. Vector bars are calibrated on the
loaded model against small talk (``utils.semantic_calibration``); until that
calibration exists only rule 1 applies.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Collection, Mapping, Sequence

import numpy as np

from config.turn_context_settings import (
    TURN_CONTEXT_CALIBRATION_BASE_QUANTILE,
    TURN_CONTEXT_CALIBRATION_BATCH,
    TURN_CONTEXT_CALIBRATION_BATCH_PAUSE_SECONDS,
    TURN_CONTEXT_CALIBRATION_HIGH_QUANTILE,
    TURN_CONTEXT_CALIBRATION_MIN_SAMPLES,
    TURN_CONTEXT_CALIBRATION_PROBES,
    TURN_CONTEXT_CORPUS_EXTRA_STEPS,
    TURN_CONTEXT_DUAL_STEPS,
    TURN_CONTEXT_KNOWLEDGE_FLOOR,
    TURN_CONTEXT_LEAD_FLOOR,
    TURN_CONTEXT_LEAD_STEPS,
    TURN_CONTEXT_MAX_ITEMS_PER_KIND,
    TURN_CONTEXT_NAME_MIN_CJK_CHARS,
    TURN_CONTEXT_NAME_MIN_LATIN_CHARS,
    TURN_CONTEXT_SEMANTIC_STEPS,
)
from utils.semantic_calibration import (
    Background,
    PassiveThresholds,
    ProbeVectors,
    background_from_scores,
    leading_take,
    passive_thresholds,
    probe_best_scores,
)

from .retrieval import SEMANTIC_THRESHOLD, SemanticMatch, named_in_text
from .store import StoredEntry, VectorSnapshot
from .text import query_tokens
from .topics import TopicGroups, whole_names_only


logger = logging.getLogger(__name__)

# A keyword candidate counts as "keywords agree" only near the top of the
# BM25 order: deep in a 48-row candidate list a shared common word is noise.
PASSIVE_LEXICAL_TOP = 8
# Raw vector candidates kept per lookup, below every bar, so the lead of the
# best match over the next one is measured against real neighbours.
PASSIVE_SEMANTIC_CANDIDATES = 24
# Backgrounds kept at once (per vector snapshot, material type and pack set).
MAX_BACKGROUNDS = 16


@dataclass(frozen=True, slots=True)
class PassiveHit:
    entry_id: int
    strength: int  # 4 explicit choice, 3 named, 2 keywords + meaning, 1 meaning alone
    score: float
    semantic_chunk: int | None


def _leading_topic(
    matches: Mapping[int, SemanticMatch], topics: TopicGroups, window: Sequence[SemanticMatch],
    threshold: float, lead: float,
) -> int | tuple[str, str] | None:
    distinct = topics.representatives(sorted(matches, key=lambda i: -matches[i].score))
    best = [matches[i].score for i in distinct]
    if len(best) == 1 and len(window) == PASSIVE_SEMANTIC_CANDIDATES:
        # A full window of translations can hide a competing topic just below the cut.
        best.append(min(match.score for match in window))
    if leading_take(best, threshold=threshold, lead=lead, max_take=1):
        return topics.key(distinct[0])
    return None


def recognition_candidate(
    text: str, entries: Mapping[int, StoredEntry], usable: Collection[int],
    semantic: Sequence[SemanticMatch], lexical_ids: Sequence[int], topics: TopicGroups,
    language: str | None, background_high: float, lead: float,
) -> tuple[SemanticMatch, str] | None:
    """An authored question can confirm a clear document winner with keyword support."""
    matches = {m.entry_id: m for m in semantic if m.entry_id in usable}
    floor = max(SEMANTIC_THRESHOLD, background_high)
    winner = _leading_topic(matches, topics, semantic, floor, lead)
    if winner is None:
        return None
    lexical = topics.representatives(i for i in lexical_ids if i in usable)
    if winner not in {topics.key(i) for i in lexical[:PASSIVE_LEXICAL_TOP]}:
        return None
    wanted = set(query_tokens(text))

    def overlap(phrase: str) -> float:
        tokens = set(query_tokens(phrase))
        return len(wanted & tokens) / max(1, len(wanted | tokens))

    questions = {}
    for i, match in matches.items():
        if topics.key(i) != winner or match.score < floor or whole_names_only(entries[i].tags):
            continue
        phrases = entries[i].terms.get("recognition", ())
        score, phrase = max(((overlap(p), p) for p in phrases), key=lambda pair: pair[0], default=(0, ""))
        if score:
            questions[i] = phrase
    if not questions:
        return None
    i = topics.representatives(questions, language)[0]
    return matches[i], questions[i]


def recognition_bar(material_type: str, probes: np.ndarray, question: np.ndarray) -> float | None:
    """Calibrate question-to-question similarity against the same small-talk probes."""
    if probes.shape[1] != question.size:
        return None
    background = background_from_scores(
        probes @ question, high_quantile=TURN_CONTEXT_CALIBRATION_HIGH_QUANTILE,
        base_quantile=TURN_CONTEXT_CALIBRATION_BASE_QUANTILE, min_samples=TURN_CONTEXT_CALIBRATION_MIN_SAMPLES,
    )
    bars = thresholds_for(material_type, background)
    return bars.dual if bars else None


def thresholds_for(material_type: str, background: Background | None) -> PassiveThresholds | None:
    extra = TURN_CONTEXT_CORPUS_EXTRA_STEPS if material_type == "corpus" else 0.0
    return passive_thresholds(
        background,
        floor=TURN_CONTEXT_KNOWLEDGE_FLOOR,
        dual_steps=TURN_CONTEXT_DUAL_STEPS,
        semantic_steps=TURN_CONTEXT_SEMANTIC_STEPS,
        extra_steps=extra,
        lead_steps=TURN_CONTEXT_LEAD_STEPS,
        lead_floor=TURN_CONTEXT_LEAD_FLOOR,
    )


def select_hits(
    text: str,
    *,
    entries: Mapping[int, StoredEntry],
    usable: Collection[int],
    exact_ids: Sequence[int],
    lexical_ids: Sequence[int],
    semantic: Sequence[SemanticMatch],
    thresholds: PassiveThresholds | None,
    topics: TopicGroups,
    language: str | None = None,
    named_ids: Sequence[int] = (),
    explicit_ids: Collection[int] = (),
    contrary_ids: Collection[int] = (),
    limit: int = TURN_CONTEXT_MAX_ITEMS_PER_KIND,
) -> list[PassiveHit]:
    """The passive hits among one material type's candidates, strongest first.

    All candidates belong to this type. Only usable entries can be returned.
    """
    chosen: dict[int, PassiveHit] = {}
    semantic_by_id = {match.entry_id: match for match in semantic if match.entry_id in usable}

    def offer(hit: PassiveHit) -> None:
        current = chosen.get(hit.entry_id)
        if current is None or (hit.strength, hit.score) > (current.strength, current.score):
            chosen[hit.entry_id] = hit

    candidate_ids = list(dict.fromkeys([*exact_ids, *named_ids, *lexical_ids, *semantic_by_id]))
    exact = set(exact_ids)
    for entry_id in candidate_ids:
        entry = entries.get(entry_id)
        if entry is None or entry_id not in usable:
            continue
        if entry_id in exact or named_in_text(
            text,
            entry,
            min_cjk_chars=TURN_CONTEXT_NAME_MIN_CJK_CHARS,
            min_latin_chars=TURN_CONTEXT_NAME_MIN_LATIN_CHARS,
        ):
            match = semantic_by_id.get(entry_id)
            offer(PassiveHit(entry_id, 3, match.score if match else 0.0, None))

    if thresholds is not None and semantic_by_id:
        ranked_words = topics.representatives(i for i in lexical_ids if i in usable)
        lexical_top = {topics.key(i) for i in ranked_words[:PASSIVE_LEXICAL_TOP]}
        for entry_id, match in semantic_by_id.items():
            if topics.key(entry_id) in lexical_top and match.score >= thresholds.dual:
                offer(PassiveHit(entry_id, 2, match.score, None))
        leader = _leading_topic(semantic_by_id, topics, semantic, thresholds.semantic, thresholds.lead)
        if leader is not None:
            for i, match in semantic_by_id.items():
                if topics.key(i) == leader and match.score >= thresholds.semantic:
                    offer(PassiveHit(i, 1, match.score, match.chunk_index))

    ranked = sorted(chosen, key=lambda i: (-chosen[i].strength, -chosen[i].score))
    ranked = topics.representatives(ranked, language)[:limit]
    if explicit_ids or contrary_ids:
        # Keep the original candidate cut: dropping a conflicting card must
        # not promote a weak runner-up into a newly vacated slot.
        explicit = sorted(set(explicit_ids).intersection(usable))
        for i in explicit:
            chosen[i] = PassiveHit(i, 4, chosen[i].score if i in chosen else 0.0, None)
        ordered = dict.fromkeys([*explicit, *(i for i in ranked if i not in contrary_ids)])
        ranked = topics.representatives(ordered, language)
    return [chosen[i] for i in ranked[:limit]]


class Calibration:
    """Probe vectors per embedding model, and the backgrounds built from them.

    Nothing here blocks a lookup: a missing piece is scheduled in the
    background and the lookup goes on without vector bars this time.
    """

    def __init__(self) -> None:
        self._probes = ProbeVectors()
        self._backgrounds: dict[tuple[Any, ...], Background | None] = {}
        self._pending: set[tuple[Any, ...]] = set()
        self._tasks: set[asyncio.Task[Any]] = set()

    def probes(self, model_id: str | None) -> np.ndarray | None:
        return self._probes.get(model_id)

    def ensure_probes(self, model_id: str | None, embed_batch: Callable[[list[str]], Awaitable[list[Any]]]) -> None:
        """Embed the probe sentences once per model, in the background."""
        self._probes.ensure(
            model_id,
            embed_batch,
            TURN_CONTEXT_CALIBRATION_PROBES,
            batch=TURN_CONTEXT_CALIBRATION_BATCH,
            pause=TURN_CONTEXT_CALIBRATION_BATCH_PAUSE_SECONDS,
            min_samples=TURN_CONTEXT_CALIBRATION_MIN_SAMPLES,
            # A new model makes every background stale.
            on_ready=self._backgrounds.clear,
        )

    def background(
        self,
        snapshot: VectorSnapshot | None,
        snapshot_key: Any,
        pack_ids: Sequence[str],
        material_type: str,
        run_in_thread: Callable[..., Awaitable[Any]],
        excluded_entry_ids: Collection[int] = frozenset(),
    ) -> Background | None:
        """The background of ``pack_ids``' vectors in ``snapshot``, or None
        (computed in the background) when not known yet.

        ``snapshot_key`` names that snapshot for good (the service's vector
        generation and model): an object id could be reused by the next
        snapshot once the old one is collected.
        """
        if snapshot is None or not pack_ids:
            return None
        probes = self._probes.get(snapshot.model_id)
        if probes is None:
            return None
        excluded = frozenset(excluded_entry_ids)
        # Disabling a card changes neither the snapshot nor its generation:
        # the excluded set is part of the key.
        key = (
            snapshot_key, snapshot.model_id, material_type, tuple(sorted(pack_ids)),
            hash(excluded),
        )
        if key in self._backgrounds:
            return self._backgrounds[key]
        if key in self._pending:
            return None
        self._pending.add(key)
        wanted = set(pack_ids)
        allowed = [index for index, pack_id in enumerate(snapshot.pack_ids) if pack_id in wanted]

        def compute() -> Background | None:
            if not allowed or probes.shape[1] != snapshot.matrix.shape[1]:
                return None
            mask = np.isin(snapshot.chunk_pack_index, np.asarray(allowed, dtype=np.int32))
            if excluded:
                mask &= ~np.isin(snapshot.entry_ids, np.fromiter(excluded, dtype=np.int64))
            if not mask.any():
                return None
            best = probe_best_scores(probes, snapshot.matrix[mask])
            return background_from_scores(
                best,
                high_quantile=TURN_CONTEXT_CALIBRATION_HIGH_QUANTILE,
                base_quantile=TURN_CONTEXT_CALIBRATION_BASE_QUANTILE,
                min_samples=TURN_CONTEXT_CALIBRATION_MIN_SAMPLES,
            )

        async def run() -> None:
            try:
                result = await run_in_thread(compute)
            except Exception as exc:
                logger.warning("[Knowledge] calibration failed: %s", type(exc).__name__)
                result = None
            finally:
                self._pending.discard(key)
            if len(self._backgrounds) >= MAX_BACKGROUNDS:
                self._backgrounds.clear()
            self._backgrounds[key] = result
            if result is not None:
                logger.info(
                    "[Knowledge] passive calibration %s/%s: high=%.3f base=%.3f n=%d",
                    snapshot.model_id, material_type, result.high, result.base, result.samples,
                )

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return None

    def cancel(self) -> None:
        self._probes.cancel()
        for task in list(self._tasks):
            task.cancel()
