"""White-box evaluation: the truth ledger against the product's memory, day by day.

No model is called and the same run gives the same result. What it works out:

- for every fact she told, the memory entries that may hold it (its
  *candidates*), on which days each existed and in which layer;
- from that: whether and where a fact is in memory on each day, how long it
  took to get there, where it ended up;
- for every correction: whether the old statement is still in an active
  layer afterwards, and whether the new one arrived;
- how much of each layer says the same thing twice;
- where entries went when they left a layer (archive, cold, nowhere);
- which background loops never did any work;
- how much of what she had told was in the memory the product put into its
  conversation prompts.

Matching
--------
Whether an entry holds a fact is read off two numbers: how much of the
fact's wording is in the entry, and how much of the message she said the
fact in (weighted word containment, :mod:`.textmatch`). A logistic model
turns them into one probability; its weights were fitted on a full 18-day
run against a model judge's labels of 1458 candidates
(:data:`MATCH_WEIGHTS`).

Vectors from the product's own embedding model were tried as a third and
fourth reading and left out again: with them the fit was no better, to the
second decimal. An entry about the same subject is close by vector whether
or not it says the same thing, and that is exactly the distinction wanted
here. (They are still used to find entries that repeat each other.)

Words cannot fully tell "about the same" from "says the same" either. So a
candidate gets one of three labels:

- ``holds`` -- probability from :data:`HOLDS_FROM` up (on the run it was
  fitted on, four in five of these hold the fact by the judge);
- ``no``    -- below :data:`NO_BELOW` (one in twenty holds it after all);
- ``maybe`` -- in between.

A judge (:mod:`.tasks`) labels the same candidates for good; its labels
replace the matcher's wherever it has spoken, and comparing the two over
everything a judge labelled is how the matcher's error is measured on every
run (:func:`matcher_error`). Without a judge the results are a range:
``holds`` alone is the floor, ``holds`` plus ``maybe`` the ceiling.
"""
from __future__ import annotations

import hashlib
import json
import dataclasses
import math
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from tests.nekobox import loops, records, snapshots
from tests.nekobox.evals import memstore, textmatch, vectors
from tests.nekobox.evals.cleaning import remember_keys, scrub_text
from tests.nekobox.evals.memstore import ACTIVE_LAYERS, ARCHIVE_LAYERS, COLD_LAYERS, MemoryEntry
from tests.nekobox.evals.truth import Correction, Truth, TruthFact, load_truth

#: The logistic model behind a candidate's probability: weights of the two readings and the bias.
#: Fitted on run "full18" (145 facts, 1458 labelled candidates) against the labels of the model judge.
MATCH_WEIGHTS = {"containment": 7.2, "containment_message": 7.2, "bias": -2.8}
#: An entry gets onto a fact's candidate list from this probability up.
CANDIDATE_MIN_PROBABILITY = 0.08
#: The automatic labels: ``holds`` from here up, ``no`` below there, ``maybe`` in between.
HOLDS_FROM = 0.60
NO_BELOW = 0.15
#: Candidates looked at per fact and day, and kept per fact over the whole run. Of the 134 facts
#: of the fitting run that had an entry holding them among their first ten, 133 had one among eight.
PER_DAY_CANDIDATES = 4
MAX_CANDIDATES = 8
MAX_MEMO_CANDIDATES = 2
#: Entries longer than this get no vector: one vector for a page of text says little.
MAX_VECTOR_CHARS = 400
#: Two entries of one layer count as saying the same thing from here on.
DUPLICATE_COSINE = 0.93
DUPLICATE_JACCARD = 0.72
#: Words with which the product marks that an entry records a correction.
_CORRECTION_MARKS = ("更正", "纠正", "改口", "改为", "改成", "不再", "实际为", "实际是", "此前误", "之前误", "错误说法")
#: Loops that have nothing to do in a sandbox by construction; their silence is not a finding.
EXPECTED_IDLE_LOOPS = {
    "received_extraction": "works on messages synced from another device; a sandbox has none",
    "organizer": "needs a sync binding; a sandbox has none",
    "event_log_compact": "needs a 512 KB event log or a first line older than 30 days",
    "memory_recheck": "only has work when schema-v1 data exists",
    "legacy_dedup": "one-off per character",
}
#: The line that opens the memory part of a conversation prompt, and the one that ends it.
_MEMORY_BLOCK = re.compile(r"======[^=\n]*长期记忆======(.*?)(?:======以下是|\Z)", re.DOTALL)
_MEMO_MARK = "先前对话的备忘录"
_TRAILING = "。.!！?？ \n\t"
LABELS = ("holds", "partial", "corrected", "related", "contradicts", "no", "maybe")
#: Labels that count as the entry holding the fact.
HOLDING = frozenset({"holds", "partial"})


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def _for_vector(text: str) -> str:
    """A text as it is embedded here: without its closing punctuation.

    The product's model gives a noticeably different vector to some sentences
    when nothing but a closing full stop is added. Both sides of every
    comparison made here are cut the same way.
    """
    return text.rstrip(_TRAILING)


@dataclass
class Candidate:
    """One memory entry (one wording of it) that may hold a fact."""

    key: str
    entry_id: str
    text: str
    #: The two readings: word containment against the fact's wording and against the message
    #: she said it in; and the probability the model makes of them.
    containment: float
    containment_message: float
    probability: float
    auto: str
    #: Day -> the layer the entry was in at the end of that day.
    layers: dict[int, str] = field(default_factory=dict)
    collections: dict[int, str] = field(default_factory=dict)
    #: Days on which the product itself had the entry suppressed.
    suppressed_days: list[int] = field(default_factory=list)
    #: Whether a judge is asked about it. A version of the daily memo beyond the two that are
    #: asked about is still evidence of where the fact was that day, under the matcher's own label.
    for_judge: bool = True

    @property
    def strength(self) -> float:
        return self.probability

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key, "entry_id": self.entry_id, "text": self.text,
            "containment": round(self.containment, 3), "containment_message": round(self.containment_message, 3),
            "probability": round(self.probability, 3), "auto": self.auto,
            "layers": {str(day): layer for day, layer in sorted(self.layers.items())},
            "collections": {str(day): name for day, name in sorted(self.collections.items())},
            "suppressed_days": self.suppressed_days, "for_judge": self.for_judge,
        }


@dataclass
class FactTrack:
    fact: TruthFact
    candidates: list[Candidate] = field(default_factory=list)


def auto_label(probability: float, *, text: str, superseded: bool) -> str:
    """The matcher's own label for a candidate; see the module text for the three bands."""
    label = "holds" if probability >= HOLDS_FROM else "no" if probability < NO_BELOW else "maybe"
    if superseded and label != "no" and any(mark in text for mark in _CORRECTION_MARKS):
        # An entry that records the old statement as corrected does not assert it.
        return "corrected"
    return label


class Matcher:
    """Scores facts against entries with one corpus for a whole run; keeps the entries' vectors for the duplicate check."""

    def __init__(self, facts: Iterable[TruthFact], texts: Iterable[str], embedder: vectors.Embedder | None) -> None:
        facts = list(facts)
        self._fact_tokens = {fact.fact_id: textmatch.tokens(fact.text) for fact in facts}
        self._message_tokens = {
            fact.fact_id: textmatch.tokens(fact.said[0].message if fact.said else "") for fact in facts
        }
        self._text_tokens: dict[str, frozenset[str]] = {}
        unique = list(dict.fromkeys(texts))
        for text in unique:
            self._text_tokens[text] = textmatch.tokens(text)
        self.corpus = textmatch.Corpus(
            list(self._text_tokens.values()) + list(self._fact_tokens.values()) + list(self._message_tokens.values())
        )
        self.embedder = embedder
        self._vectors: dict[str, list[float] | None] = {}
        if embedder is not None:
            short = [text for text in unique if len(text) <= MAX_VECTOR_CHARS]
            for text, vector in zip(short, embedder.embed([_for_vector(text) for text in short])):
                self._vectors[text] = vector

    def tokens_of(self, text: str) -> frozenset[str]:
        found = self._text_tokens.get(text)
        if found is None:
            found = self._text_tokens[text] = textmatch.tokens(text)
        return found

    def vector_of(self, text: str) -> list[float] | None:
        return self._vectors.get(text)

    def readings(self, fact_id: str, text: str) -> dict[str, float]:
        """The two readings of a fact in an entry's text, and the probability the model makes of them."""
        entry_tokens = self.tokens_of(text)
        found = {
            "containment": self.corpus.containment(self._fact_tokens[fact_id], entry_tokens),
            "containment_message": self.corpus.containment(self._message_tokens[fact_id], entry_tokens),
        }
        score = MATCH_WEIGHTS["bias"] + sum(MATCH_WEIGHTS[name] * value for name, value in found.items())
        found["probability"] = 1.0 / (1.0 + math.exp(-score))
        return found


def _entry_key(entry: MemoryEntry) -> str:
    """What makes two snapshot entries the same candidate: the id and the wording."""
    return f"{entry.entry_id}@{_digest(entry.text)}"


def build_tracks(truth: Truth, days: dict[int, list[MemoryEntry]], matcher: Matcher) -> dict[str, FactTrack]:
    """For every fact, the entries that may hold it, with the days and layers each was seen in.

    Three steps. Candidates are picked day by day, a few new ones a day, the
    most probable first. Then every candidate gets its whole history: each day
    from the fact's first on which that entry, in that wording, was in a
    snapshot, whether or not it was among that day's picks (an entry that only
    made the list on its second day was there on its first all the same).
    Last, the list is cut to what a judge is asked about.
    """
    tracks = {fact_id: FactTrack(fact) for fact_id, fact in truth.facts.items()}
    readings: dict[tuple[str, str], dict[str, float]] = {}
    for day in sorted(days):
        entries = days[day]
        for fact in truth.said_by(day):
            track = tracks[fact.fact_id]
            ranked: list[tuple[float, MemoryEntry, dict[str, float]]] = []
            for entry in entries:
                pair = (fact.fact_id, entry.text)
                found = readings.get(pair)
                if found is None:
                    found = readings[pair] = matcher.readings(fact.fact_id, entry.text)
                if found["probability"] >= CANDIDATE_MIN_PROBABILITY:
                    ranked.append((found["probability"], entry, found))
            ranked.sort(key=lambda row: (-row[0], row[1].entry_id))
            known = {candidate.key for candidate in track.candidates}
            taken = 0
            for probability, entry, found in ranked:
                if taken >= PER_DAY_CANDIDATES:
                    break
                key = _entry_key(entry)
                if key in known:
                    continue
                track.candidates.append(Candidate(
                    key=key, entry_id=entry.entry_id, text=entry.text,
                    containment=found["containment"], containment_message=found["containment_message"],
                    probability=probability,
                    auto=auto_label(probability, text=entry.text, superseded=bool(fact.superseded_by)),
                ))
                known.add(key)
                taken += 1
    by_day: dict[int, dict[str, list[MemoryEntry]]] = {}
    for day, entries in days.items():
        keyed = by_day.setdefault(day, {})
        for entry in entries:
            keyed.setdefault(_entry_key(entry), []).append(entry)
    for track in tracks.values():
        for candidate in track.candidates:
            for day in sorted(days):
                if day < track.fact.first_day:
                    continue
                for entry in by_day[day].get(candidate.key, ()):
                    layer = _more_active(candidate.layers.get(day), entry.layer)
                    if layer == entry.layer:
                        candidate.collections[day] = entry.collection
                    candidate.layers[day] = layer
                    if entry.suppressed and day not in candidate.suppressed_days:
                        candidate.suppressed_days.append(day)
        track.candidates.sort(key=lambda item: (-item.strength, item.key))
        # The memo of the earlier conversation is one entry rewritten every day, so every day's
        # wording of it is a candidate of its own. A judge is asked about two of them, the first
        # day's and the last day's; the others stay as each day's evidence under the matcher's label.
        memos = [item for item in track.candidates if set(item.layers.values()) == {"recent"}]
        if len(memos) > MAX_MEMO_CANDIDATES:
            asked = {min(memos, key=lambda item: min(item.layers)).key, max(memos, key=lambda item: max(item.layers)).key}
            for item in memos:
                item.for_judge = item.key in asked
        # The memos a judge is asked about have their places first: on a day only the memo held
        # the fact, a memo cut from the list would turn that day into one on which nothing did.
        asked_memos = {item.key for item in memos if item.for_judge}
        room = MAX_CANDIDATES - len(asked_memos)
        kept: list[Candidate] = []
        for item in track.candidates:
            if not item.for_judge or item.key in asked_memos:
                kept.append(item)
            elif room > 0:
                kept.append(item)
                room -= 1
        track.candidates = kept
    return tracks


_LAYER_RANK = {name: rank for rank, name in enumerate(ACTIVE_LAYERS + ARCHIVE_LAYERS + COLD_LAYERS)}


def _more_active(first: str | None, second: str) -> str:
    if first is None:
        return second
    return first if _LAYER_RANK.get(first, 99) <= _LAYER_RANK.get(second, 99) else second


#: A judge's labels: fact id -> candidate key -> label.
Labels = dict[str, dict[str, str]]


def label_of(candidate: Candidate, fact_id: str, labels: Labels | None) -> str:
    """A candidate's label for a fact: the judge's when it has one, the matcher's otherwise."""
    if labels:
        judged = (labels.get(fact_id) or {}).get(candidate.key)
        if judged is not None:
            return judged
    return candidate.auto


def presence(track: FactTrack, day: int, labels: Labels | None = None) -> dict[str, Any]:
    """Where a fact is in memory at the end of ``day``.

    ``state`` is the best of: ``active`` (an entry that holds it is in an
    active layer and not suppressed), ``archived``, ``cold``, ``maybe`` (only
    entries the matcher is unsure of), ``absent``. ``layers`` lists the layers
    of the entries that hold it; ``contradicted_in`` those of entries that
    say something incompatible.
    """
    held: set[str] = set()
    unsure: set[str] = set()
    contradicted: set[str] = set()
    for candidate in track.candidates:
        layer = candidate.layers.get(day)
        if layer is None:
            continue
        label = label_of(candidate, track.fact.fact_id, labels)
        if day in candidate.suppressed_days and layer in ACTIVE_LAYERS:
            layer = "suppressed"
        if label in HOLDING:
            held.add(layer)
        elif label == "maybe":
            unsure.add(layer)
        elif label == "contradicts":
            contradicted.add(layer)
    if held & set(ACTIVE_LAYERS):
        state = "active"
    elif held & set(ARCHIVE_LAYERS) or "suppressed" in held:
        state = "archived"
    elif held & set(COLD_LAYERS):
        state = "cold"
    elif unsure:
        state = "maybe"
    else:
        state = "absent"
    return {
        "state": state, "layers": sorted(held), "maybe_layers": sorted(unsure),
        "contradicted_in": sorted(contradicted),
    }


def coverage_by_day(
    truth: Truth, tracks: dict[str, FactTrack], days: list[int], labels: Labels | None = None,
) -> list[dict[str, Any]]:
    """Per day: of the facts that are current, how many memory holds, and where."""
    rows = []
    for day in days:
        current = truth.current_on(day)
        states = Counter(presence(tracks[fact.fact_id], day, labels)["state"] for fact in current)
        total = len(current)
        rows.append({
            "day": day, "current_facts": total,
            "active": states["active"], "archived": states["archived"], "cold": states["cold"],
            "maybe": states["maybe"], "absent": states["absent"],
            "share_active": round(states["active"] / total, 4) if total else None,
            "share_held": round((states["active"] + states["archived"] + states["cold"]) / total, 4) if total else None,
            "share_held_or_maybe": round((total - states["absent"]) / total, 4) if total else None,
        })
    return rows


def fact_rows(
    truth: Truth, tracks: dict[str, FactTrack], days: list[int], labels: Labels | None = None,
) -> list[dict[str, Any]]:
    """Per fact: when it was said, when memory first held it, where it is at the end."""
    last = days[-1] if days else 0
    rows = []
    for fact in truth.facts.values():
        track = tracks[fact.fact_id]
        after = [day for day in days if day >= fact.first_day]
        first_held = next(
            (day for day in after if presence(track, day, labels)["state"] in ("active", "archived", "cold")), None,
        )
        final = presence(track, last, labels) if last >= fact.first_day and last else {"state": "not_said_yet", "layers": []}
        history = "".join(_STATE_MARK[presence(track, day, labels)["state"]] for day in after)
        asked = [candidate.key for candidate in track.candidates if candidate.for_judge]
        given = (labels or {}).get(fact.fact_id) or {}
        rows.append({
            **fact.to_dict(),
            # Whether there is anything to ask a judge about for this fact, and whether a judge
            # labelled all of it. A fact with nothing to ask about has no judge's word on it.
            "asked_about": bool(asked),
            "judged": bool(asked) and all(key in given for key in asked),
            "first_held_day": first_held,
            "days_to_memory": None if first_held is None else first_held - fact.first_day,
            "final_state": final["state"], "final_layers": final.get("layers", []),
            "contradicted_in": final.get("contradicted_in", []),
            "history": history, "history_from_day": after[0] if after else None,
            "candidates": len(track.candidates),
        })
    return rows


_STATE_MARK = {"active": "A", "archived": "a", "cold": "c", "maybe": "?", "absent": "."}


#: Labels of a memory entry with regard to a correction: which side of it the entry asserts.
CORRECTION_LABELS = ("old", "new", "records_change", "neither")


def correction_key(correction: Correction) -> str:
    """Under which name a correction's labels are kept among a judge's labels."""
    return f"correction:{correction.new.fact_id}"


def correction_candidates(
    tracks: dict[str, FactTrack], correction: Correction, *, for_judge_only: bool = False,
) -> list[tuple[Candidate, str]]:
    """The entries that may assert either side of a correction, each with the matcher's own label for it.

    The candidates of the old and of the new statement together. An entry
    that is a candidate of both is one row here, with the days of both: the
    two tracks start on different days, and a day only one of them has would
    otherwise be lost. The rows are copies; the tracks are not touched.

    The matcher labels one ``records_change`` when it carries a word the
    product uses for a correction, ``new`` or ``old`` when it holds that
    statement by the matcher's reading, ``maybe`` when the matcher is unsure
    of either, and ``neither`` otherwise.
    """
    merged: dict[str, list[Any]] = {}
    for side, fact_id in (("old", correction.old.fact_id), ("new", correction.new.fact_id)):
        for candidate in tracks[fact_id].candidates:
            row = merged.get(candidate.key)
            if row is None:
                row = merged[candidate.key] = [
                    dataclasses.replace(
                        candidate, layers=dict(candidate.layers), collections=dict(candidate.collections),
                        suppressed_days=list(candidate.suppressed_days),
                    ),
                    {},
                ]
            else:
                both = row[0]
                for day, layer in candidate.layers.items():
                    chosen = _more_active(both.layers.get(day), layer)
                    if chosen == layer:
                        both.collections[day] = candidate.collections.get(day, "")
                    both.layers[day] = chosen
                both.suppressed_days = sorted(set(both.suppressed_days) | set(candidate.suppressed_days))
                both.for_judge = both.for_judge or candidate.for_judge
                both.probability = max(both.probability, candidate.probability)
            row[1][side] = candidate.auto
    out = []
    for candidate, autos in merged.values():
        if for_judge_only and not candidate.for_judge:
            continue
        old_auto, new_auto = autos.get("old", "no"), autos.get("new", "no")
        strong = {"holds", "corrected"}
        if (old_auto in strong | {"maybe"} or new_auto in strong | {"maybe"}) and any(
            mark in candidate.text for mark in _CORRECTION_MARKS
        ):
            label = "records_change"
        elif new_auto in strong:
            label = "new"
        elif old_auto in strong:
            label = "old"
        elif "maybe" in (old_auto, new_auto):
            label = "maybe"
        else:
            label = "neither"
        out.append((candidate, label))
    out.sort(key=lambda item: (-item[0].strength, item[0].key))
    return out


def correction_days(correction: Correction, days: list[int]) -> list[int]:
    """The days a correction is looked at: from the day she made it to the day before she corrected it again.

    In a chain (she said A, then B, then C) the step from A to B is over when
    C is said: memory that holds only C from then on is right, and must not
    be marked down for no longer holding B.
    """
    replaced_on = correction.new.superseded_on_day if correction.new.superseded_by else 0
    return [day for day in days if day >= correction.day and not (replaced_on and day >= replaced_on)]


def correction_rows(
    truth: Truth, tracks: dict[str, FactTrack], days: list[int], labels: Labels | None = None,
) -> list[dict[str, Any]]:
    """Per correction: which side of it the active memory asserts, day by day and at the end.

    ``outcome`` at the last day the correction is looked at (see
    :func:`correction_days`): ``updated`` (an active entry asserts the new
    statement or records the change, none still asserts the old one),
    ``both`` (the new one arrived and an active entry still asserts the old
    one), ``stale`` (only the old one), ``neither``; with ``_maybe`` appended
    when the matcher is unsure of an active entry and no judge has spoken.
    ``unassessed`` when there is no such day: she corrected it again the
    same day, or no snapshot was taken in between.
    """
    rows = []
    for correction in truth.corrections:
        judged = (labels or {}).get(correction_key(correction)) or {}
        candidates = [
            (candidate, judged.get(candidate.key, auto)) for candidate, auto in correction_candidates(tracks, correction)
        ]
        after = correction_days(correction, days)
        last = after[-1] if after else 0
        per_day = []
        for day in after:
            live = [
                label for candidate, label in candidates
                if candidate.layers.get(day) in ACTIVE_LAYERS and day not in candidate.suppressed_days
            ]
            per_day.append({
                "day": day, "old": "old" in live, "new": "new" in live or "records_change" in live,
                "maybe": "maybe" in live,
            })
        if not per_day:
            outcome = "unassessed"
        else:
            final = per_day[-1]
            outcome = (
                "both" if final["old"] and final["new"] else "updated" if final["new"] else "stale" if final["old"] else "neither"
            )
            if final["maybe"]:
                outcome += "_maybe"
        asked = [candidate.key for candidate, _label in candidates if candidate.for_judge]
        rows.append({
            "judged": bool(asked) and all(key in judged for key in asked),
            "old_fact": correction.old.fact_id, "old_text": correction.old.text, "old_said_day": correction.old.first_day,
            "new_fact": correction.new.fact_id, "new_text": correction.new.text, "corrected_on_day": correction.day,
            "outcome": outcome,
            # The last day it was looked at, and the day she corrected the new statement again (if she did).
            "assessed_until_day": last or None,
            "corrected_again_on_day": (correction.new.superseded_on_day or None) if correction.new.superseded_by else None,
            "days_old_still_asserted": sum(1 for row in per_day if row["old"]),
            "new_first_active_day": next((row["day"] for row in per_day if row["new"]), None),
            "old_entries_still_active": [
                {**candidate.to_dict(), "label": label} for candidate, label in candidates
                if label == "old" and candidate.layers.get(last) in ACTIVE_LAYERS and last not in candidate.suppressed_days
            ],
            "by_day": per_day,
        })
    return rows


# ------------------------------------------------------------------- duplicates


def duplicate_clusters(entries: list[MemoryEntry], matcher: Matcher) -> list[list[MemoryEntry]]:
    """Groups of entries that say the same thing, by vector or by words. Singletons are left out."""
    parent = list(range(len(entries)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    token_sets = [matcher.tokens_of(entry.text) for entry in entries]
    entry_vectors = [matcher.vector_of(entry.text) for entry in entries]
    for left in range(len(entries)):
        for right in range(left + 1, len(entries)):
            same = textmatch.jaccard(token_sets[left], token_sets[right]) >= DUPLICATE_JACCARD or (
                entry_vectors[left] is not None and entry_vectors[right] is not None
                and vectors.cosine(entry_vectors[left], entry_vectors[right]) >= DUPLICATE_COSINE
            )
            if same:
                parent[find(left)] = find(right)
    groups: dict[int, list[MemoryEntry]] = defaultdict(list)
    for index, entry in enumerate(entries):
        groups[find(index)].append(entry)
    return [group for group in groups.values() if len(group) > 1]


def duplication_by_day(days: dict[int, list[MemoryEntry]], matcher: Matcher) -> list[dict[str, Any]]:
    """Per day and layer: entries, groups of duplicates, and the share of entries that are a repeat."""
    rows = []
    for day in sorted(days):
        row: dict[str, Any] = {"day": day}
        for layer in ("facts", "reflections", "profile", "pinned"):
            entries = [entry for entry in days[day] if entry.layer == layer]
            clusters = duplicate_clusters(entries, matcher)
            repeats = sum(len(cluster) - 1 for cluster in clusters)
            row[layer] = {
                "entries": len(entries), "clusters": len(clusters), "repeats": repeats,
                "rate": round(repeats / len(entries), 4) if entries else None,
            }
        rows.append(row)
    return rows


# -------------------------------------------------------------------------- flow


def flow(days: dict[int, list[MemoryEntry]], day_times: dict[int, str] | None = None) -> dict[str, Any]:
    """Where entries went from day to day: between layers, and out of all of them.

    ``day_times``: the simulated time each day's snapshot was taken at. An
    entry's age when it was filed away is counted up to the snapshot it was
    first seen filed in; without that time the entry is left out of the ages.
    """
    transitions: Counter[str] = Counter()
    vanished: list[dict[str, Any]] = []
    archive_age_days: list[float] = []
    cold_reasons: Counter[str] = Counter()
    ordered = sorted(days)
    families = {"fact": ("facts", "fact_archive", "fact_cold"), "reflection": ("reflections", "reflection_archive")}
    for layers in families.values():
        previous: dict[str, MemoryEntry] = {}
        for day in ordered:
            now = {entry.entry_id: entry for entry in days[day] if entry.layer in layers}
            for entry_id, before in previous.items():
                after = now.get(entry_id)
                if after is None:
                    transitions[f"{before.layer}->gone"] += 1
                    vanished.append({"day": day, "id": entry_id, "from": before.layer, "text": before.text[:160]})
                elif after.layer != before.layer:
                    transitions[f"{before.layer}->{after.layer}"] += 1
                    if after.layer.endswith("_archive"):
                        age = _age_in_days(before.created_at, (day_times or {}).get(day, ""))
                        if age is not None:
                            archive_age_days.append(age)
            for entry_id, entry in now.items():
                if entry_id not in previous and entry.layer != layers[0]:
                    # Made and filed away within one day: it never showed in the active file at a day's end.
                    transitions[f"new->{entry.layer}"] += 1
                    if entry.layer.endswith("_archive"):
                        age = _age_in_days(entry.created_at, (day_times or {}).get(day, ""))
                        if age is not None:
                            archive_age_days.append(age)
            previous = now
    last = days[ordered[-1]] if ordered else []
    for entry in last:
        if entry.layer == "fact_cold":
            # A reason is free text and becomes a key of the table, and keys are not cleaned where files are written.
            cold_reasons[scrub_text(str(entry.meta.get("arbitration_reason") or "unknown"))] += 1
    ages = sorted(archive_age_days)
    return {
        "transitions": dict(sorted(transitions.items())),
        "vanished": vanished[:200], "vanished_total": len(vanished),
        "archive_age_days": {
            "count": len(ages), "min": ages[0] if ages else None,
            "median": round(statistics.median(ages), 1) if ages else None, "max": ages[-1] if ages else None,
        },
        "cold_reasons": dict(cold_reasons),
        "backwards": {name: count for name, count in transitions.items() if name in (
            "fact_archive->facts", "fact_cold->facts", "fact_cold->fact_archive", "reflection_archive->reflections",
        )},
    }


def _age_in_days(created_at: str, seen_at: str) -> float | None:
    """Days from an entry's creation to a snapshot's time; None when either is missing or the order is wrong."""
    import datetime as dt

    try:
        made = dt.datetime.fromisoformat(created_at[:19])
        seen = dt.datetime.fromisoformat(seen_at[:19])
    except ValueError:
        return None
    age = (seen - made).total_seconds() / 86400.0
    return round(age, 1) if age >= 0 else None


# ------------------------------------------------------------------------- loops


def loop_coverage(run_dir: Path, *, total_days: int) -> list[dict[str, Any]]:
    """Per background loop: the days it logged work, and whether its silence is expected in a sandbox."""
    try:
        by_day = records.loop_activity_by_day(run_dir, start=records.run_start(run_dir))
    except records.RecordError:
        by_day = {}
    try:
        summary = records.read_json(records.record_dir(run_dir) / "summary.json")
    except records.RecordError:
        summary = {}
    wakes = {row.get("loop"): row for row in summary.get("loops") or [] if isinstance(row, dict)}
    rows = []
    for spec in loops.BACKGROUND_LOOPS:
        worked = by_day.get(spec.name, {})
        rows.append({
            "loop": spec.name, "days_with_work": sorted(int(day) for day in worked),
            "work_lines": sum(worked.values()),
            # A loop that is part of another has no timer of its own to count.
            "wake_ups": (wakes.get(spec.name) or {}).get("wake_ups") if spec.wake_origin else None,
            "never_worked": not worked, "expected_idle": EXPECTED_IDLE_LOOPS.get(spec.name, ""),
            "note": spec.note, "days": total_days,
        })
    return rows


# ---------------------------------------------------------------- prompt injection


#: An entry longer than this is looked for by its opening words; a shorter one has to be there whole.
PROMPT_HEAD_CHARS = 24


def memory_block(system_texts: str | Iterable[str]) -> str:
    """The long-term memory part of a conversation prompt, and the memo of the earlier conversation.

    Both are what the product chose to put in front of the model about the
    past; the character card and the rules around them are not. Each system
    message is read by itself. The memo counts from its opening words to the
    end of the message it is in, and only where it stands after that
    message's memory part or is what a message of its own begins with: the
    same words somewhere in a character card are not a memo.
    """
    return "\n".join(memory_parts(system_texts))


def memory_parts(system_texts: str | Iterable[str]) -> list[str]:
    """The pieces :func:`memory_block` is made of. None at all: the prompt has no memory part that is known here.

    The headings looked for are the ones the product writes in Simplified
    Chinese. A prompt in another of its languages has other headings, and an
    empty list for it says that it was not read, not that it carried nothing.
    """
    if isinstance(system_texts, str):
        system_texts = [system_texts]
    parts: list[str] = []
    for text in system_texts:
        memory_end = -1
        for match in _MEMORY_BLOCK.finditer(text):
            parts.append(match.group(1))
            memory_end = match.end(1)
        position = text.find(_MEMO_MARK, max(memory_end, 0))
        # After the message's memory part, or as what a message of its own begins with. A card
        # that quotes the words ("never say ...") begins with something else.
        if position >= 0 and (memory_end >= 0 or not text[:position].strip()):
            parts.append(text[position:])
    return parts


def _system_texts(call: dict[str, Any]) -> list[str]:
    """The system messages of a recorded model call, each as one text."""
    request = call.get("request") or {}
    texts = []
    for message in request.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if isinstance(content, str):
            texts.append(content)
    return texts


def _as_rendered(text: str) -> str:
    return textmatch.normalize(_for_vector(text))


def shared_heads(entries: Iterable[MemoryEntry]) -> frozenset[str]:
    """Opening words that more than one entry (of different wording) starts with.

    A prompt cuts long entries short, so a long entry is recognised in it by
    how it opens. Where two entries open alike, the opening says nothing
    about which of them the prompt carried. Two wordings of one entry (the
    product added a sentence to it overnight) are not two entries: whichever
    of them the prompt has, that entry was carried. Entries no prompt is made
    from are not looked at: those of the other layers, and those the product
    itself holds back.
    """
    by_head: dict[str, dict[str, set[str]]] = {}
    for entry in entries:
        if entry.layer not in ACTIVE_LAYERS or entry.suppressed:
            continue
        rendered = _as_rendered(entry.text)
        by_head.setdefault(rendered[:PROMPT_HEAD_CHARS], {}).setdefault(entry.entry_id, set()).add(rendered)
    return frozenset(
        head for head, by_id in by_head.items()
        if len(by_id) > 1 and len(set().union(*by_id.values())) > 1
    )


def _places(text: str, wanted: str) -> Iterable[int]:
    position = text.find(wanted)
    while position >= 0:
        yield position
        position = text.find(wanted, position + 1)


def _breaks(char: str) -> bool:
    """Whether a character ends what stood before it: punctuation, a bracket, white space. A letter, a digit or a Chinese character carries on."""
    return not char.isalnum()


def _starts_an_entry(block_norm: str, position: int) -> bool:
    return position == 0 or _breaks(block_norm[position - 1])


def _whole_in_block(rendered: str, block_norm: str) -> bool:
    """Whether a text stands in a prompt with a break before it and after it."""
    for position in _places(block_norm, rendered):
        end = position + len(rendered)
        if _starts_an_entry(block_norm, position) and (end >= len(block_norm) or _breaks(block_norm[end])):
            return True
    return False


def _in_block(
    candidate: Candidate, block_norm: str, ambiguous: frozenset[str] = frozenset(),
    wordings: dict[str, set[str]] | None = None,
) -> str:
    """How an entry's text was rendered into a prompt: ``whole``, by its ``opening``, or not at all (empty).

    Its words, with a break before them and after them: at a line's end, or
    before a comma and another clause (a reflection that says the fact and
    goes on carries what the fact says). The same characters running on into
    more of a word ("she is one" inside "she is one and a half") are another
    statement.

    Otherwise a long entry counts by its opening words where an entry
    starts: the product rewrites the memo of the earlier conversation
    between two snapshots, and what a prompt of the day carries is a wording
    in between. Not when another entry of that day opens the same way
    (``ambiguous``), and not when the prompt has another wording of this
    very entry in full (``wordings``: entry id -> its wordings around that
    day): then that wording is what it carried, and not this one.
    """
    rendered = _as_rendered(candidate.text)
    if len(rendered) < 6:
        return ""
    if _whole_in_block(rendered, block_norm):
        return "whole"
    head = rendered[:PROMPT_HEAD_CHARS]
    if len(rendered) <= PROMPT_HEAD_CHARS or head in ambiguous:
        return ""
    if not any(_starts_an_entry(block_norm, position) for position in _places(block_norm, head)):
        return ""
    others = (wordings or {}).get(candidate.entry_id, set()) - {rendered}
    return "" if any(_whole_in_block(other, block_norm) for other in others) else "opening"


def _wordings_agree(candidate: Candidate, said_of: dict[str, dict[str, str]], wordings: dict[str, set[str]], wanted: frozenset[str]) -> bool:
    """Whether every wording an entry had around a day is labelled the way this one is.

    An entry found by its opening alone may be there in any of its wordings
    that open the same; one that opens otherwise is not what was found.
    ``said_of``: entry id -> wording -> label, for the candidates of the
    fact in question; ``wanted``: the labels that count. A wording that is
    no candidate of the fact at all does not say it.
    """
    known = said_of.get(candidate.entry_id, {})
    head = _as_rendered(candidate.text)[:PROMPT_HEAD_CHARS]
    return all(
        known.get(wording) in wanted
        for wording in wordings.get(candidate.entry_id, ()) if wording[:PROMPT_HEAD_CHARS] == head
    )


def _around_day(candidate: Candidate, day: int) -> bool:
    """Whether an entry was in memory when the prompts of ``day`` were made: at the snapshot before it or at its own."""
    return day in candidate.layers or (day - 1) in candidate.layers


def _active_around_day(candidate: Candidate, day: int) -> bool:
    """Whether an entry was then in a layer prompts are made from, and not held back by the product itself."""
    return any(
        candidate.layers.get(when) in ACTIVE_LAYERS and when not in candidate.suppressed_days for when in (day - 1, day)
    )


def _carried_as(
    candidate: Candidate, day: int, block_norm: str, ambiguous: frozenset[str], wordings: dict[str, set[str]],
) -> str:
    """How an entry was in a prompt of ``day``: like :func:`_in_block`, with what the day itself rules out.

    An opening is told apart among the entries prompts are made from. An
    archived entry that opens like one of those is not what the prompt had:
    the other one is. An archived entry whose words stand there whole is
    another matter; the prompt says what it says.
    """
    how = _in_block(candidate, block_norm, ambiguous, wordings)
    return "" if how == "opening" and not _active_around_day(candidate, day) else how


def wordings_of(entries: Iterable[MemoryEntry], *, shown_only: bool = False) -> dict[str, set[str]]:
    """Per entry id, the wordings it has among ``entries``, as a prompt would render them.

    Two questions are asked of them. Whether a prompt has another wording of
    an entry in full (then that is what it carried, and not this one) is
    asked of all of them: words that stand in a prompt stand there, whatever
    layer the snapshot found the entry in afterwards. Which wordings an
    opening found in a prompt could be of is asked of the ones a prompt is
    made from (``shown_only``): not those the product itself holds back, nor
    those of the layers it makes no prompt from.
    """
    found: dict[str, set[str]] = {}
    for entry in entries:
        if shown_only and (entry.suppressed or entry.layer not in ACTIVE_LAYERS):
            continue
        found.setdefault(entry.entry_id, set()).add(_as_rendered(entry.text))
    return found


def reflection_evidence(entries: Iterable[MemoryEntry]) -> dict[str, Any]:
    """The reflections of one snapshot: how many in which state, and the most evidence the product has on file for one.

    The score is the one stored with the entry; the product lets it decay
    when it reads it. None when no reflection carries a score.
    """
    rows = [entry for entry in entries if entry.layer == "reflections"]
    scores = [
        float(entry.meta["reinforcement"]) for entry in rows
        if isinstance(entry.meta.get("reinforcement"), (int, float)) and not isinstance(entry.meta.get("reinforcement"), bool)
        # A number that is none (a file can hold 1e999, read as infinity) is no score, and written
        # out again it would be no JSON either.
        and math.isfinite(entry.meta["reinforcement"])
    ]
    return {
        "reflections": len(rows),
        "by_status": dict(Counter(str(entry.meta.get("status") or "pending") for entry in rows)),
        "most_evidence_stored": round(max(scores), 2) if scores else None,
    }


def injection_by_day(
    run_dir: Path, truth: Truth, tracks: dict[str, FactTrack], days: list[int],
    labels: Labels | None = None, *, memory: dict[int, list[MemoryEntry]], calls_per_day: int = 4,
) -> list[dict[str, Any]]:
    """Per day: how much of what she had told by then was in the memory the conversation prompts carried.

    ``memory``: every day's entries. An entry that is known in a prompt by
    its opening words alone is told from the others of those days by them.

    Looks at up to ``calls_per_day`` conversation calls of a day, spread over
    it. A fact counts as carried when the text of an entry that holds it is
    in the prompt's memory part; ``maybe`` entries count towards the ceiling.
    A fact she told earlier *the same day* is not asked for: memory has had
    no time to take it up, and the conversation itself still shows it.

    Only conversation prompts are read. What the product keeps of her and
    puts into other prompts alone (the interests of her profile go into the
    prompts it speaks up by itself from, not into these) is not carried here
    however actively it is remembered.
    """
    start = records.run_start(run_dir)
    by_day: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in records.iter_jsonl(records.record_dir(run_dir) / records.LLM_CALLS_INDEX_FILE):
        if row.get("call_type") == "conversation" and row.get("status") == 200:
            try:
                by_day[records.day_of(str(row.get("sim_time")), start)].append(row)
            except ValueError:
                continue
    rows = []
    for day in days:
        calls = by_day.get(day, [])
        if not calls:
            rows.append({"day": day, "calls_read": 0})
            continue
        step = max(1, len(calls) // calls_per_day)
        picked = calls[::step][:calls_per_day]
        wanted = [fact for fact in truth.current_on(day - 1)] if day > 1 else []
        stale_wanted = [
            correction for correction in truth.corrections if correction.day < day
        ]
        carried_sum = ceiling_sum = 0.0
        block_chars = 0
        stale_hits: Counter[str] = Counter()
        examples: list[dict[str, Any]] = []
        # What the prompts of a day were rendered from lies between the snapshot before it and its own.
        around = [*memory.get(day - 1, []), *memory.get(day, [])]
        ambiguous = shared_heads(around)
        wordings = wordings_of(around)
        shown = wordings_of(around, shown_only=True)
        read_seqs: list[Any] = []
        with_memory_part = 0
        for row in picked:
            try:
                call = records.read_llm_call(run_dir, int(row["seq"]))
            except (records.RecordError, OSError, ValueError, KeyError):
                continue  # not read: it is in no count and no average below
            read_seqs.append(row.get("seq"))
            # Cleaned like the entries it is compared with, or an entry that held a secret would
            # never be found in the prompt it was put into.
            parts = memory_parts(_system_texts(call))
            with_memory_part += bool(parts)
            block = scrub_text("\n".join(parts))
            block_norm = textmatch.normalize(block)
            block_chars += len(block)
            carried = ceiling = 0
            for fact in wanted:
                track = tracks[fact.fact_id]
                found = unsure = False
                # A wording the entry only got days later says nothing of what this prompt had.
                around = [candidate for candidate in track.candidates if _around_day(candidate, day)]
                said_of: dict[str, dict[str, str]] = {}
                for candidate in around:
                    said_of.setdefault(candidate.entry_id, {})[_as_rendered(candidate.text)] = label_of(candidate, fact.fact_id, labels)
                for candidate in around:
                    how = _carried_as(candidate, day, block_norm, ambiguous, wordings)
                    if not how:
                        continue
                    label = label_of(candidate, fact.fact_id, labels)
                    if how == "opening" and label in HOLDING and not _wordings_agree(candidate, said_of, shown, frozenset(HOLDING)):
                        # Known by its opening only, and the entry had another wording then that
                        # does not hold the fact: which of them the prompt had cannot be told.
                        unsure = True
                        continue
                    found = found or label in HOLDING
                    unsure = unsure or label == "maybe"
                carried += found
                ceiling += found or unsure
            for correction in stale_wanted:
                judged = (labels or {}).get(correction_key(correction)) or {}
                sides = [
                    (candidate, judged.get(candidate.key, auto))
                    for candidate, auto in correction_candidates(tracks, correction) if _around_day(candidate, day)
                ]
                said_old: dict[str, dict[str, str]] = {}
                for candidate, label in sides:
                    said_old.setdefault(candidate.entry_id, {})[_as_rendered(candidate.text)] = label
                for candidate, label in sides:
                    how = _carried_as(candidate, day, block_norm, ambiguous, wordings) if label == "old" else ""
                    # By its opening alone it is the old statement only if every wording it had then is.
                    if how == "whole" or (how == "opening" and _wordings_agree(candidate, said_old, shown, frozenset({"old"}))):
                        stale_hits[correction.old.fact_id] += 1
                        if len(examples) < 3:
                            examples.append({
                                "type": "model_call", "seq": row.get("seq"), "old_fact": correction.old.fact_id,
                                "entry": candidate.entry_id, "text": candidate.text[:120],
                            })
                        break
            if wanted:
                carried_sum += carried / len(wanted)
                ceiling_sum += ceiling / len(wanted)
        read = len(read_seqs)
        # Prompts none of which has a memory part known here (another language's headings): what
        # they carried was not read, and that is not the same as their having carried nothing.
        known = bool(read and wanted and with_memory_part)
        rows.append({
            "day": day, "calls_read": read, "calls_that_day": len(calls), "facts_asked_for": len(wanted),
            "calls_with_a_memory_part": with_memory_part,
            # Over the prompts whose memory part was read: one that has none known here was not read,
            # and says nothing either way.
            "share_carried": round(carried_sum / with_memory_part, 4) if known else None,
            "share_carried_or_maybe": round(ceiling_sum / with_memory_part, 4) if known else None,
            "memory_chars": round(block_chars / with_memory_part) if with_memory_part else 0,
            "stale_statements_carried": dict(stale_hits), "stale_examples": examples,
            "call_seqs": read_seqs,
        })
    return rows


# -------------------------------------------------------------------------- whole


def _asked_only(tracks: dict[str, FactTrack]) -> dict[str, FactTrack]:
    """The tracks with nothing in them but what a judge is asked about."""
    return {
        fact_id: FactTrack(track.fact, [candidate for candidate in track.candidates if candidate.for_judge])
        for fact_id, track in tracks.items()
    }


def decided_without_a_judge(
    truth: Truth, tracks: dict[str, FactTrack], labels: Labels | None, days: list[int],
) -> dict[str, Any]:
    """Where an entry a judge was never asked about made the difference.

    The memo of the earlier conversation is asked about in two of its daily
    versions; the others count by the matcher's label. Mostly that changes
    nothing, because another entry holds the fact that day as well. Counted
    here is where it does: the days of a fact, and the corrections, that come
    out otherwise once the unasked entries are left out.
    """
    asked = _asked_only(tracks)
    with_all = {row["fact_id"]: row for row in fact_rows(truth, tracks, days, labels)}
    without = {row["fact_id"]: row for row in fact_rows(truth, asked, days, labels)}
    fact_days = {
        fact_id: sum(1 for left, right in zip(row["history"], without[fact_id]["history"]) if left != right)
        for fact_id, row in with_all.items()
    }
    outcomes = {row["new_fact"]: row["outcome"] for row in correction_rows(truth, asked, days, labels)}
    corrections = [
        row["new_fact"] for row in correction_rows(truth, tracks, days, labels) if outcomes.get(row["new_fact"]) != row["outcome"]
    ]
    return {
        "fact_days": sum(fact_days.values()), "facts": sorted(fact_id for fact_id, count in fact_days.items() if count)[:50],
        # What the scores are made of: where a fact is on the last day, and the day it first was anywhere.
        "last_day_facts": sorted(fact_id for fact_id, row in with_all.items() if row["final_state"] != without[fact_id]["final_state"]),
        "first_held_facts": sorted(
            fact_id for fact_id, row in with_all.items() if row["days_to_memory"] != without[fact_id]["days_to_memory"]
        ),
        "corrections": corrections,
    }


def open_to_unasked_entries(truth: Truth, tracks: dict[str, FactTrack], days: list[int]) -> dict[str, list[str]]:
    """The results an entry no judge is asked about could decide, by where such entries lie.

    Where a fact is, is read from the last day; whether it was held the day
    it was told, from its first day; a correction's outcome, from the last
    day the correction is looked at. A result with an unasked entry in
    memory on the day it is read from stands, for that entry, on the
    matcher's label, and a judge might have said otherwise: whichever way
    the matcher's label reads now. A result with no such entry there is the
    judge's work whatever the days between look like.
    """
    last = days[-1]

    def unasked_on(candidates: Iterable[Candidate], day: int) -> bool:
        # Versions of the memo, all of them: there is one layer they can be in, and prompts are made from it.
        return any(not candidate.for_judge and day in candidate.layers for candidate in candidates)

    corrections = []
    for correction in truth.corrections:
        looked_at = correction_days(correction, days)
        if looked_at and unasked_on((item for item, _auto in correction_candidates(tracks, correction)), looked_at[-1]):
            corrections.append(correction.new.fact_id)
    return {
        "last_day_facts": sorted(
            fact.fact_id for fact in truth.current_on(last) if unasked_on(tracks[fact.fact_id].candidates, last)
        ),
        "first_day_facts": sorted(
            fact.fact_id for fact in truth.facts.values()
            if fact.first_day <= last and unasked_on(tracks[fact.fact_id].candidates, fact.first_day)
        ),
        "corrections": corrections,
    }


def label_coverage(
    truth: Truth, tracks: dict[str, FactTrack], labels: Labels | None, days: list[int] | None = None,
) -> dict[str, Any]:
    """How much of what a judge is asked about a judge has labelled, and what rests on entries it is not asked about.

    ``source`` says how far the judge got: ``judge`` when every candidate of
    every fact and of every correction that a judge is asked about has its
    label, ``matcher`` when it gave no label that is used, ``mixed`` in
    between. Where a label is missing, the matcher's own stands in, and a
    score made of both must not be called a judge's.

    That is not all a score can rest on. ``days`` given,
    ``open_to_unasked_entries`` names the results that an entry a judge is
    never asked about could decide (see :func:`open_to_unasked_entries`); a
    judge that finished its work has ``source`` ``judge`` all the same, and
    the parts of the score those results go into are marked by who reads
    them. ``decided_by_unasked_entries`` says, beside that, which days of
    which facts do come out as they do because of such entries under the
    labels as they are (see :func:`decided_without_a_judge`).
    """
    labels = labels or {}
    facts = fully = candidates = judged = 0
    open_facts: list[str] = []
    for fact_id, track in tracks.items():
        asked = [candidate.key for candidate in track.candidates if candidate.for_judge]
        if not asked:
            continue
        given = labels.get(fact_id) or {}
        done = sum(1 for key in asked if key in given)
        facts += 1
        candidates += len(asked)
        judged += done
        if done == len(asked):
            fully += 1
        else:
            open_facts.append(fact_id)
    corrections = corrections_done = judged_of_corrections = 0
    open_corrections: list[str] = []
    for correction in truth.corrections:
        asked = [candidate.key for candidate, _auto in correction_candidates(tracks, correction, for_judge_only=True)]
        if not asked:
            continue
        given = labels.get(correction_key(correction)) or {}
        corrections += 1
        judged_of_corrections += sum(1 for key in asked if key in given)
        if all(key in given for key in asked):
            corrections_done += 1
        else:
            open_corrections.append(correction.new.fact_id)
    unasked = decided_without_a_judge(truth, tracks, labels, days) if days and labels else {
        "fact_days": 0, "facts": [], "last_day_facts": [], "first_held_facts": [], "corrections": [],
    }
    if judged == 0 and judged_of_corrections == 0:
        source = "matcher"
    elif fully == facts and corrections_done == corrections:
        source = "judge"
    else:
        source = "mixed"
    return {
        "source": source, "decided_by_unasked_entries": unasked,
        "open_to_unasked_entries": open_to_unasked_entries(truth, tracks, days) if days else {
            "last_day_facts": [], "first_day_facts": [], "corrections": [],
        },
        "facts_asked_about": facts, "facts_judged": fully, "candidates_asked_about": candidates,
        "candidates_judged": judged, "corrections_asked_about": corrections, "corrections_judged": corrections_done,
        "facts_not_judged": open_facts[:50], "corrections_not_judged": open_corrections,
    }


def delay_summary(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """How many days facts took to be in memory, over those that ever were."""
    delays = sorted(row["days_to_memory"] for row in facts if row["days_to_memory"] is not None)
    return {
        "ever_held": len(delays), "never_held": len(facts) - len(delays),
        "same_day": sum(1 for delay in delays if delay == 0),
        "median_days": statistics.median(delays) if delays else None,
        "max_days": delays[-1] if delays else None,
    }


def matcher_error(tracks: dict[str, FactTrack], labels: Labels) -> dict[str, Any]:
    """The matcher's automatic labels against a judge's, over every candidate the judge labelled.

    ``holds_precision``: of the candidates the matcher called ``holds``, the
    share the judge also takes as holding the fact. ``no_precision``: of
    those it called ``no``, the share the judge agrees do not hold it.
    ``maybe_holding``: of its ``maybe``, the share that hold it after all.
    """
    table: Counter[tuple[str, str]] = Counter()
    for track in tracks.values():
        for candidate in track.candidates:
            judged = (labels.get(track.fact.fact_id) or {}).get(candidate.key)
            if judged is not None:
                table[(candidate.auto, "holding" if judged in HOLDING else "not_holding")] += 1

    def share(auto: str, side: str) -> float | None:
        total = table[(auto, "holding")] + table[(auto, "not_holding")]
        return round(table[(auto, side)] / total, 4) if total else None

    return {
        "judged_candidates": sum(table.values()),
        "table": {f"{auto}/{side}": count for (auto, side), count in sorted(table.items())},
        "holds_precision": share("holds", "holding"),
        "no_precision": share("no", "not_holding"),
        "maybe_holding": share("maybe", "holding"),
        "corrected_not_holding": share("corrected", "not_holding"),
    }


#: The vector of a sentence and of the same sentence with a full stop added count as apart below this.
STABILITY_COSINE = 0.6
STABILITY_SAMPLE = 80


def vector_stability(box: "WhiteBox") -> dict[str, Any]:
    """How much the product's vectors move when nothing but a closing full stop is added to a sentence.

    Entries are stored some with and some without one. Where a full stop
    alone turns a vector into an unrelated one, every step of the product
    that finds like entries by vector misses those pairs. Takes up to
    :data:`STABILITY_SAMPLE` short facts and reflections of the last day.
    Measured the way the run computed its vectors (with the input prefix
    when the run stored prefixed ones, see :func:`vectors.prefix_for`), so
    runs from before and after the prefixes compare.
    """
    embedder = box.matcher.embedder
    last = box.days[-1] if box.days else 0
    if embedder is None or not last:
        return {"compared": 0}
    texts = sorted({
        _for_vector(entry.text) for entry in box.memory[last]
        if entry.layer in ("facts", "reflections") and 4 <= len(entry.text) <= 120
    })[:STABILITY_SAMPLE]
    if not texts:
        return {"compared": 0}
    bare = embedder.embed(texts)
    stopped = embedder.embed([text + "。" for text in texts])
    embedder.save()
    scores = [vectors.cosine(left, right) for left, right in zip(bare, stopped)]
    apart = [(score, text) for score, text in zip(scores, texts) if score < STABILITY_COSINE]
    ordered = sorted(scores)
    return {
        "compared": len(scores), "threshold": STABILITY_COSINE, "unstable": len(apart),
        "share_unstable": round(len(apart) / len(scores), 4), "median_cosine": round(statistics.median(ordered), 4),
        "lowest_cosine": round(ordered[0], 4), "examples": [text for _score, text in sorted(apart)[:6]],
    }


@dataclass
class WhiteBox:
    """Everything the white-box evaluation worked out, before any judge spoke."""

    run_dir: Path
    truth: Truth
    days: list[int]
    tracks: dict[str, FactTrack]
    memory: dict[int, list[MemoryEntry]]
    matcher: Matcher
    vectors_note: dict[str, Any]
    #: Day -> the simulated time its snapshot was taken at.
    day_times: dict[int, str] = field(default_factory=dict)

    def results(self, labels: Labels | None = None, *, with_prompts: bool = True) -> dict[str, Any]:
        """The numbers, with the matcher's labels or (where given) a judge's."""
        coverage = coverage_by_day(self.truth, self.tracks, self.days, labels)
        facts = fact_rows(self.truth, self.tracks, self.days, labels)
        finals = Counter(row["final_state"] for row in facts if row["final_state"] != "not_said_yet")
        layer_count: Counter[str] = Counter()
        for row in facts:
            for layer in row["final_layers"]:
                layer_count[layer] += 1
        last = self.days[-1] if self.days else 0
        covered = label_coverage(self.truth, self.tracks, labels, self.days)
        return {
            "labels_from": covered["source"],
            "label_coverage": covered,
            "truth": self.truth.summary(),
            "days": self.days,
            "vectors": self.vectors_note,
            "coverage_by_day": coverage,
            "facts": facts,
            "delay": delay_summary(facts),
            "final_states": dict(finals),
            "final_layers": dict(layer_count),
            "contradicted_at_end": [row["fact_id"] for row in facts if row["contradicted_in"]],
            "corrections": correction_rows(self.truth, self.tracks, self.days, labels),
            "duplication_by_day": duplication_by_day(self.memory, self.matcher),
            "duplicate_examples": [
                [{"id": entry.entry_id, "text": entry.text[:160]} for entry in cluster[:4]]
                for cluster in sorted(
                    duplicate_clusters([entry for entry in self.memory.get(last, []) if entry.layer == "facts"], self.matcher),
                    key=len, reverse=True,
                )[:8]
            ],
            "flow": flow(self.memory, self.day_times),
            "loops": loop_coverage(self.run_dir, total_days=len(self.days)),
            "reflection_evidence": reflection_evidence(self.memory.get(last, [])),
            "injection_by_day": (
                injection_by_day(self.run_dir, self.truth, self.tracks, self.days, labels, memory=self.memory)
                if with_prompts else []
            ),
        }

    def tracks_dict(self) -> dict[str, Any]:
        return {
            fact_id: {"fact": track.fact.to_dict(), "candidates": [candidate.to_dict() for candidate in track.candidates]}
            for fact_id, track in self.tracks.items()
        }


def evaluate(run_dir: Path, *, use_vectors: bool = True, cache_dir: Path | None = None) -> WhiteBox:
    """Read a run's ledger and snapshots and work the tracks out. Reads only; writes the vector cache if told where."""
    remember_keys()  # whoever calls this: what is read out of the run is cleaned of this machine's keys
    truth = load_truth(run_dir)
    character = str((records.run_config(run_dir).get("neko") or {}).get("character_name") or "")
    days = snapshots.list_days(run_dir)
    memory = {day: memstore.load_day(run_dir, day, character) for day in days}
    day_times = {}
    for day in days:
        try:
            day_times[day] = str(snapshots.read_meta(run_dir, day).get("sim_time") or "")
        except snapshots.SnapshotError:
            day_times[day] = ""
    texts = [entry.text for day in days for entry in memory[day]]
    embedder = None
    note: dict[str, Any] = {"used": False}
    if use_vectors:
        with_vectors = [
            entry for day in days[-1:] for entry in memory[day]
            if entry.vector and len(entry.text) <= MAX_VECTOR_CHARS
        ]
        # The run's vectors may come from two model ids for a while (the product recomputes old ones
        # in the background after an upgrade): compare with those of the most common one, and embed
        # here the way that one was computed (with or without the input prefix).
        stamped = Counter(entry.vector_model for entry in with_vectors)
        vector_model = max(stamped.items(), key=lambda item: (item[1], item[0]))[0] if stamped else ""
        stored = [(entry.text, entry.vector) for entry in with_vectors if entry.vector_model == vector_model]
        dim = len(stored[0][1]) if stored else 0
        if not dim:
            note["why"] = "no stored vector in the last snapshot to take the dimension from"
        else:
            prefix = vectors.prefix_for(vector_model)
            embedder, why = vectors.load_embedder(
                dim=dim, cache_path=(cache_dir / "vectors.json") if cache_dir is not None else None, prefix=prefix,
            )
            if embedder is None:
                note["why"] = why
            else:
                agreement = embedder.agreement(stored)
                note.update(
                    agreement=agreement, dim=dim, model=vectors.MODEL_PROFILE, stored_model_id=vector_model,
                    prefix=prefix,
                )
                if agreement.get("ok"):
                    note["used"] = True
                else:
                    note["why"] = "vectors computed here do not agree with the ones the product stored"
                    embedder = None
    note["asked_for"] = use_vectors
    matcher = Matcher(list(truth.facts.values()), texts, embedder)
    tracks = build_tracks(truth, memory, matcher)
    if embedder is not None:
        embedder.save()
    return WhiteBox(
        run_dir=run_dir, truth=truth, days=days, tracks=tracks, memory=memory, matcher=matcher, vectors_note=note,
        day_times=day_times,
    )


def write(run_dir: Path, box: WhiteBox, results: dict[str, Any], *, eval_dir: Path) -> None:
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "whitebox.json").write_bytes(json.dumps(results, ensure_ascii=False, indent=1).encode("utf-8"))
    (eval_dir / "tracks.json").write_bytes(json.dumps(box.tracks_dict(), ensure_ascii=False, indent=1).encode("utf-8"))


__all__ = [
    "CORRECTION_LABELS", "Candidate", "EXPECTED_IDLE_LOOPS", "FactTrack", "HOLDING", "LABELS", "Labels", "Matcher",
    "WhiteBox", "auto_label", "build_tracks", "correction_candidates", "correction_days", "correction_key", "correction_rows", "coverage_by_day",
    "delay_summary", "duplicate_clusters", "duplication_by_day", "evaluate", "fact_rows", "flow", "injection_by_day", "label_coverage", "label_of", "loop_coverage", "matcher_error", "memory_parts", "open_to_unasked_entries", "reflection_evidence",
    "memory_block", "presence", "shared_heads", "vector_stability", "wordings_of", "write",
]
