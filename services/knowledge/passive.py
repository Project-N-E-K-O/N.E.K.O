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
2. keywords and meaning agree: a top keyword candidate of its pack whose
   cosine clears the pack's dual bar;
3. the message is close to the card's own text: they share rare passages
   (``TURN_CONTEXT_KNOWLEDGE_RARE_PASSAGES`` of them) and the cosine is at
   least what small talk typically scores against the pack;
4. meaning alone: the best vector match of its pack, clearing the higher
   bar and leading the next match by the calibrated margin.

A keyword match alone never qualifies. Vector bars are calibrated on the
loaded model against small talk (``utils.semantic_calibration``), one pack
at a time: small talk scores far higher against a pack of colloquial lines
than against a manual, and bars shared by both would keep every card of the
manual out. Each card is judged by its own pack's bars; until a pack's
calibration exists only rule 1 applies to it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Collection, Hashable, Mapping, Sequence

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
    TURN_CONTEXT_KNOWLEDGE_RARE_PASSAGES,
    TURN_CONTEXT_LEAD_FLOOR,
    TURN_CONTEXT_LEAD_STEPS,
    TURN_CONTEXT_MAX_ITEMS_PER_KIND,
    TURN_CONTEXT_NAME_MIN_CJK_CHARS,
    TURN_CONTEXT_NAME_MIN_LATIN_CHARS,
    TURN_CONTEXT_RARE_TERM_MIN_CJK_CHARS,
    TURN_CONTEXT_RARE_TERM_MIN_LATIN_CHARS,
    TURN_CONTEXT_SEMANTIC_STEPS,
)
from utils.semantic_calibration import (
    Background,
    ProbeVectors,
    background_from_scores,
    leading_take,
    passive_thresholds,
    probe_best_scores,
)

from .retrieval import SEMANTIC_THRESHOLD, PackMaterial, SemanticMatch, named_in_text
from .store import StoredEntry, VectorSnapshot
from .text import passage_terms, query_tokens
from .topics import TopicGroups, whole_names_only


logger = logging.getLogger(__name__)

# A keyword candidate counts as "keywords agree" only near the top of its
# pack's BM25 order: deep in a 48-row candidate list a shared common word is
# noise.
PASSIVE_LEXICAL_TOP = 8
# Best vector matches kept per pack, below every bar, so the lead of the best
# match over the next one is measured against real neighbours.
# Keep room for translated editions when comparing distinct topics.
PASSIVE_PACK_LEADERS = 24
# Backgrounds kept at once: one per pack and model, with room for the packs
# whose rows are changing while they are being indexed.
MAX_BACKGROUNDS = 512
# A pack whose measurement failed is not measured again for this long, like
# the probes after a failed embedding (``ProbeVectors.retry_after``).
BACKGROUND_RETRY_SECONDS = 600.0


@dataclass(frozen=True, slots=True)
class PassiveHit:
    entry_id: int
    strength: int  # 4 explicit choice, 3 named, 2 keywords or passages + meaning, 1 meaning alone
    score: float
    semantic_chunk: int | None


def _leading_topic(
    matches: Mapping[int, SemanticMatch], topics: TopicGroups, window: Sequence[SemanticMatch],
    threshold: float, lead: float,
) -> int | tuple[str, str] | None:
    distinct = topics.representatives(sorted(matches, key=lambda i: -matches[i].score))
    best = [matches[i].score for i in distinct]
    if len(best) == 1 and len(window) == PASSIVE_PACK_LEADERS:
        # A full window of translations can hide a competing topic just below the cut.
        best.append(min(match.score for match in window))
    if leading_take(best, threshold=threshold, lead=lead, max_take=1):
        return topics.key(distinct[0])
    return None


def _distinct_keyword_topics(
    text: str, entries: Mapping[int, StoredEntry], ranked: Sequence[int], topics: TopicGroups,
    leading: set[int | tuple[str, str]], usable: Collection[int],
) -> set[int | tuple[str, str]]:
    """Which leading topics have a combination of authored cues their rivals do not share."""
    wanted = set(query_tokens(text))
    overlaps = {}
    for i in ranked:
        key = topics.key(i)
        if key not in leading or i not in usable:
            continue
        entry = entries[i]
        forms = [entry.title, *entry.terms.get("alias", ()), *entry.terms.get("recognition", ())]
        overlaps.setdefault(key, set()).update(t for form in forms for t in query_tokens(form) if t in wanted)
    return {
        key for key, words in overlaps.items()
        if words and not any(words <= other for rival, other in overlaps.items() if rival != key)
    }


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
    leading = {topics.key(i) for i in lexical[:PASSIVE_LEXICAL_TOP]}
    if winner not in leading:
        return None
    # If a different edition supplied the keywords, require agreement on
    # the leading topic or wording that distinguishes it from its rivals.
    if (next(iter(matches)) not in lexical_ids[:PASSIVE_LEXICAL_TOP] and topics.key(lexical[0]) != winner
            and winner not in _distinct_keyword_topics(text, entries, lexical_ids, topics, leading, usable)):
        return None
    wanted = set(query_tokens(text))

    questions = {}
    for i, match in matches.items():
        if topics.key(i) != winner or match.score < floor or whole_names_only(entries[i].tags):
            continue
        # The topic's name can identify the subject without identifying the question.
        subject = set(query_tokens(entries[i].title))
        best_overlap = 0.0
        for phrase in entries[i].terms.get("recognition", ()):
            tokens = set(query_tokens(phrase))
            shared = wanted & tokens
            if shared - subject:
                overlap = len(shared) / len(wanted | tokens)
                if overlap > best_overlap:
                    best_overlap = overlap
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


@dataclass(frozen=True, slots=True)
class PackThresholds:
    """One pack's bars: both signals, vector alone with its lead, and the
    cosine a card sharing rare passages with the message must reach."""

    dual: float
    semantic: float
    lead: float
    passage: float


@dataclass(frozen=True, slots=True)
class PackEvidence:
    """What one pack offers for a message, to be judged by its own bars."""

    thresholds: PackThresholds | None
    # The pack's leading keyword candidates and best vector matches, best first.
    lexical: Sequence[int] = ()
    leaders: Sequence[SemanticMatch] = ()


def thresholds_for(material_type: str, background: Background | None) -> PackThresholds | None:
    extra = TURN_CONTEXT_CORPUS_EXTRA_STEPS if material_type == "corpus" else 0.0
    bars = passive_thresholds(
        background,
        floor=TURN_CONTEXT_KNOWLEDGE_FLOOR,
        dual_steps=TURN_CONTEXT_DUAL_STEPS,
        semantic_steps=TURN_CONTEXT_SEMANTIC_STEPS,
        extra_steps=extra,
        lead_steps=TURN_CONTEXT_LEAD_STEPS,
        lead_floor=TURN_CONTEXT_LEAD_FLOOR,
    )
    if bars is None or background is None:
        return None
    return PackThresholds(
        dual=bars.dual,
        semantic=bars.semantic,
        lead=bars.lead,
        # The shared passages are the specific evidence; the vector only has
        # to agree that the card is about more than small talk.
        passage=max(TURN_CONTEXT_KNOWLEDGE_FLOOR, background.base),
    )


_common_passage_terms: list[frozenset[str]] = []


def message_passage_terms(text: str) -> list[str]:
    """Fragments of a chat message that may mark a card's own text.

    Fragments of everyday small talk (the calibration probes) never do,
    however seldom a pack happens to hold them.
    """
    if not _common_passage_terms:
        _common_passage_terms.append(frozenset(passage_terms(
            " ".join(TURN_CONTEXT_CALIBRATION_PROBES),
            cjk_chars=TURN_CONTEXT_RARE_TERM_MIN_CJK_CHARS,
            latin_chars=TURN_CONTEXT_RARE_TERM_MIN_LATIN_CHARS,
        )))
    common = _common_passage_terms[0]
    return [
        term
        for term in passage_terms(
            text,
            cjk_chars=TURN_CONTEXT_RARE_TERM_MIN_CJK_CHARS,
            latin_chars=TURN_CONTEXT_RARE_TERM_MIN_LATIN_CHARS,
        )
        if term not in common
    ]


def select_hits(
    text: str,
    *,
    entries: Mapping[int, StoredEntry],
    usable: Collection[int],
    exact_ids: Sequence[int],
    lexical_ids: Sequence[int],
    packs: Mapping[str, PackEvidence],
    scores: Mapping[int, SemanticMatch],
    topics: TopicGroups | None = None,
    language: str | None = None,
    explicit_ids: Collection[int] = (),
    contrary_ids: Collection[int] = (),
    named_ids: Sequence[int] = (),
    passages: Mapping[int, int] | None = None,
    limit: int = TURN_CONTEXT_MAX_ITEMS_PER_KIND,
) -> list[PassiveHit]:
    """The passive hits among one material type's candidates, strongest first.

    Every id passed must already be of that type, usable and not excluded.
    ``packs`` holds that type's packs; ``scores`` the best-chunk cosine of
    any candidate that has a vector; ``passages`` how many rare passages a
    card shares with the message.
    """
    if topics is None:
        topics = TopicGroups(entries)
    chosen: dict[int, PassiveHit] = {}

    def offer(hit: PassiveHit) -> None:
        current = chosen.get(hit.entry_id)
        if current is None or (hit.strength, hit.score) > (current.strength, current.score):
            chosen[hit.entry_id] = hit

    def cosine(entry_id: int) -> float | None:
        match = scores.get(entry_id)
        return match.score if match is not None else None

    pack_candidates = [
        entry_id
        for evidence in packs.values()
        for entry_id in (*evidence.lexical[:PASSIVE_LEXICAL_TOP], *(match.entry_id for match in evidence.leaders))
    ]
    candidate_ids = list(dict.fromkeys([*exact_ids, *named_ids, *lexical_ids, *pack_candidates]))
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
            offer(PassiveHit(entry_id, 3, cosine(entry_id) or 0.0, None))

    for evidence in packs.values():
        bars = evidence.thresholds
        if bars is None:
            continue
        ranked_words = topics.representatives(evidence.lexical)[:PASSIVE_LEXICAL_TOP]
        lexical_topics = {topics.key(i) for i in ranked_words}
        leaders = {m.entry_id: m for m in evidence.leaders if m.entry_id in usable}
        # One edition qualifying on both signals establishes the topic.
        # To combine weaker evidence from different editions, the rankings
        # must agree on their winner or the wording must distinguish the topic.
        supported = {
            topics.key(i) for i in evidence.lexical[:PASSIVE_LEXICAL_TOP]
            if i in usable and (match := scores.get(i)) is not None and match.score >= bars.dual
        } & lexical_topics
        if ranked_words and leaders and topics.key(ranked_words[0]) == topics.key(next(iter(leaders))):
            supported.add(topics.key(ranked_words[0]))
        unconfirmed = lexical_topics - supported
        if any(m.score >= bars.dual and topics.key(i) in unconfirmed for i, m in leaders.items()):
            supported.update(_distinct_keyword_topics(text, entries, evidence.lexical, topics, lexical_topics, usable))
        for i in dict.fromkeys([*evidence.lexical, *leaders]):
            if i not in usable or topics.key(i) not in supported:
                continue
            score = cosine(i)
            if score is not None and score >= bars.dual:
                offer(PassiveHit(i, 2, score, None))
        leader = _leading_topic(leaders, topics, evidence.leaders, bars.semantic, bars.lead)
        if leader is not None:
            for i, match in leaders.items():
                if topics.key(i) == leader and match.score >= bars.semantic:
                    offer(PassiveHit(i, 1, match.score, match.chunk_index))

    for entry_id, shared in (passages or {}).items():
        entry = entries.get(entry_id)
        if entry is None or entry_id not in usable or shared < TURN_CONTEXT_KNOWLEDGE_RARE_PASSAGES:
            continue
        evidence = packs.get(entry.pack_id)
        bars = evidence.thresholds if evidence is not None else None
        score = cosine(entry_id)
        if bars is not None and score is not None and score >= bars.passage:
            offer(PassiveHit(entry_id, 2, score, None))

    ranked = sorted(chosen, key=lambda i: (-chosen[i].strength, -chosen[i].score))
    ranked = topics.representatives(ranked, language)[:limit]
    if explicit_ids or contrary_ids:
        # Keep the original candidate cut: dropping a conflicting card must
        # not promote a weak runner-up into a newly vacated slot.
        explicit = topics.representatives(sorted(set(explicit_ids).intersection(usable)), language)
        for i in explicit:
            chosen[i] = PassiveHit(i, 4, chosen[i].score if i in chosen else 0.0, None)
        ordered = dict.fromkeys([*explicit, *(i for i in ranked if i not in contrary_ids)])
        # Both lists already chose their locale. Keep an explicit topic's winner first.
        ranked = topics.representatives(ordered)
    return [chosen[i] for i in ranked[:limit]]


class Calibration:
    """Probe vectors per embedding model, and the backgrounds built from them.

    Nothing here blocks a lookup: a missing piece is scheduled in the
    background and the lookup goes on without vector bars this time.
    """

    def __init__(self) -> None:
        self._probes = ProbeVectors()
        self._backgrounds: dict[tuple[Hashable, ...], Background | None] = {}
        # The key last computed per (model, pack): a pack whose rows changed
        # leaves one background behind, not one per reload.
        self._latest: dict[tuple[str, str], tuple[Hashable, ...]] = {}
        self._pending: dict[tuple[Hashable, ...], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        # When a measurement last failed, per key; dropped once it succeeds.
        self._failed_at: dict[tuple[Hashable, ...], float] = {}
        self._worker: asyncio.Task[Any] | None = None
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
        )

    def backgrounds(
        self,
        snapshot: VectorSnapshot | None,
        materials: Mapping[str, PackMaterial],
        run_in_thread: Callable[..., Awaitable[Any]],
        *,
        schedule: bool = True,
    ) -> dict[str, Background | None]:
        """The background of each pack's material in ``snapshot``.

        A pack is missing from the result while its background is not known
        yet; those are computed in the background, one after another. A
        background belongs to the model, its resources and exactly the rows
        it was measured on (``PackMaterial.key``), so reloading the snapshot
        costs nothing for a pack that did not change.

        ``schedule=False`` only reads what is known: a caller holding a
        snapshot that was replaced meanwhile must not have its rows measured
        after the current ones, which would put them back as the pack's
        latest background.
        """
        if snapshot is None or not materials:
            return {}
        probes = self._probes.get(snapshot.model_id)
        if probes is None:
            return {}
        resources = _specification_key(snapshot.specification)
        known: dict[str, Background | None] = {}
        for pack_id, material in materials.items():
            key = (snapshot.model_id, resources, pack_id, material.key)
            if key in self._backgrounds:
                known[pack_id] = self._backgrounds[key]
            elif schedule and key not in self._pending and not self._backing_off(key):
                self._pending[key] = (probes, snapshot.matrix, material.rows)
        if self._pending and (self._worker is None or self._worker.done()):
            self._worker = asyncio.create_task(self._compute_pending(run_in_thread))
            self._tasks.add(self._worker)
            self._worker.add_done_callback(self._tasks.discard)
        return known

    async def _compute_pending(self, run_in_thread: Callable[..., Awaitable[Any]]) -> None:
        while self._pending:
            key = next(iter(self._pending))
            probes, matrix, rows = self._pending[key]
            try:
                result = await run_in_thread(_measure_background, probes, matrix, rows)
            except Exception as exc:
                # Not kept: a lookup asks again once the retry delay is over.
                logger.warning("[Knowledge] calibration failed: %s", type(exc).__name__)
                now = time.monotonic()
                self._failed_at = {
                    failed: at for failed, at in self._failed_at.items()
                    if now - at < BACKGROUND_RETRY_SECONDS
                }
                self._failed_at[key] = now
                continue
            finally:
                self._pending.pop(key, None)
            self._failed_at.pop(key, None)
            model_id, _resources, pack_id, _material = key
            previous = self._latest.get((model_id, pack_id))
            if previous is not None:
                self._backgrounds.pop(previous, None)
            if len(self._backgrounds) >= MAX_BACKGROUNDS:
                self._backgrounds.clear()
                self._latest.clear()
            self._backgrounds[key] = result
            self._latest[(model_id, pack_id)] = key
            if result is not None:
                logger.info(
                    "[Knowledge] passive calibration %s/%s: high=%.3f base=%.3f n=%d",
                    model_id, pack_id, result.high, result.base, result.samples,
                )

    def _backing_off(self, key: tuple[Hashable, ...]) -> bool:
        failed = self._failed_at.get(key)
        return failed is not None and time.monotonic() - failed < BACKGROUND_RETRY_SECONDS

    def cancel(self) -> None:
        self._probes.cancel()
        for task in list(self._tasks):
            task.cancel()


def _specification_key(specification: Mapping[str, Any] | None) -> str:
    """Name the encoder resources a snapshot's vectors were made with."""
    if not specification:
        return ""
    raw = json.dumps(dict(specification), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _measure_background(probes: np.ndarray, matrix: np.ndarray, rows: np.ndarray) -> Background | None:
    if rows.size == 0 or probes.shape[1] != matrix.shape[1]:
        return None
    best = probe_best_scores(probes, matrix[rows])
    return background_from_scores(
        best,
        high_quantile=TURN_CONTEXT_CALIBRATION_HIGH_QUANTILE,
        base_quantile=TURN_CONTEXT_CALIBRATION_BASE_QUANTILE,
        min_samples=TURN_CONTEXT_CALIBRATION_MIN_SAMPLES,
    )
