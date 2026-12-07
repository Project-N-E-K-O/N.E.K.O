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

"""Hybrid ranking: exact surface match, BM25 and cosine, fused with RRF.

Each signal must clear its own bar before it may vote, so an unrelated query
returns nothing instead of the least-bad card:

* an exact title / alias / recognition match always qualifies;
* a BM25 hit qualifies when it covers enough of the query's tokens;
* a vector hit qualifies when its cosine reaches ``SEMANTIC_THRESHOLD``.

Qualified candidates are ordered by reciprocal-rank fusion, with exact matches
pinned in front.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Collection, Iterable, Mapping, Sequence

import numpy as np

from .store import StoredEntry, VectorSnapshot
from .topics import TopicGroups, content_tags, whole_names_only
from .text import (
    coverage_tokens,
    drop_trailing_decoration,
    has_hangul,
    is_cjk_token,
    is_korean_name_suffix,
    loose_surface,
    korean_word_bases,
    search_tokens,
    search_view,
    strict_surface,
    is_name_symbol,
    ordered_runs,
    plain_between_cjk,
    split_cjk,
    unglued_cjk_text,
    unglued_word_runs,
)


RRF_K = 60
LEXICAL_CANDIDATES = 48
SEMANTIC_CANDIDATES = 24
SEMANTIC_THRESHOLD = 0.5
MIN_TOKEN_COVERAGE = 0.6


@dataclass(frozen=True, slots=True)
class RankedHit:
    entry_id: int
    score: float
    exact: bool
    lexical_rank: int | None
    semantic_score: float | None
    # Chunk that carried a vector-only match; lexical matches pick their
    # excerpt by token overlap instead.
    semantic_chunk: int | None = None


@dataclass(frozen=True, slots=True)
class SemanticMatch:
    entry_id: int
    score: float
    chunk_index: int | None


def token_coverage(query: str, entry: StoredEntry) -> float:
    """Share of the query's distinct tokens that also occur in the entry.

    Match whole words, allowing particles on Hangul nouns. Other CJK
    tokens may occur inside a run. The query is bounded like the FTS query.

    Words glued to a symbol count on neither side: "C" does not cover "C++"
    (whose "c" FTS indexes all the same), nor "C++" a plain "C".
    """
    wanted = coverage_tokens(query)
    if not wanted:
        return 0.0
    parts = [entry.title, entry.summary, entry.content, *content_tags(entry.tags)]
    for values in entry.terms.values():
        parts.extend(values)
    haystack = search_view("\n".join(parts))
    words = unglued_word_runs(haystack)
    cjk = unglued_cjk_text(haystack)
    korean = {token for token in wanted if has_hangul(token)}
    present = sum(
        token in cjk if is_cjk_token(token) else token in words for token in wanted if token not in korean
    )
    if korean:
        bases = {base for word in words if has_hangul(word) for base in korean_word_bases(word)}
        for token in korean:
            # Two distinct words can lose a particle and leave the same single
            # syllable. Count such a short noun only if one side spells it out.
            if token in words or token in bases or any(
                base in words or (len(base) > 1 and base in bases) for base in korean_word_bases(token)
            ):
                present += 1
    return present / len(wanted)


def names_in_query(query: str, entry: StoredEntry) -> bool:
    """Whether the query mentions the entry by its title or an alias.

    "Tell me about Python" names the entry "Python" even though most of its
    words are not in the entry; such a BM25 hit qualifies on its own.

    Symbols count: a name that begins or ends with one ("C++", "C#") must
    appear as written, and a query word glued to a symbol ("c++") does not
    name a plain entry ("C").
    """
    query_runs: list[str] | None = None
    query_surface = ""
    names = (entry.title, *entry.terms.get("alias", ()))
    if whole_names_only(entry.tags):
        return any(_is_whole_text(query, name) for name in names)
    for name in names:
        surface = strict_surface(name)
        if not surface:
            continue
        if not loose_surface(name):
            query_surface = query_surface or strict_surface(query)
            if _contains_word(query_surface, surface):
                return True
            continue
        if query_runs is None:
            query_runs = _plain_query_runs(query)
        if _phrase_in(ordered_runs(name), query_runs):
            return True
    return False


def _name_length(name: str) -> tuple[int, int]:
    """CJK characters and other letters/digits in ``name``."""
    view = search_view(name)
    cjk = sum(1 for ch in view if is_cjk_token(ch))
    other = sum(1 for ch in view if ch.isalnum() and not is_cjk_token(ch))
    return cjk, other


def _is_whole_text(text: str, name: str) -> bool:
    """The whole message is ``name``, give or take edge punctuation and quotes."""
    name_loose = loose_surface(name)
    if name_loose and loose_surface(text) == name_loose:
        return True
    name_strict = strict_surface(name)
    return bool(name_strict) and strict_surface(text) == name_strict


def named_in_text(
    text: str, entry: StoredEntry, *, min_cjk_chars: int, min_latin_chars: int
) -> bool:
    """Whether a chat message names the entry: its title, an alias or a
    recognition phrase occurs in it.

    Passive retrieval reads whole chat messages, not queries, so short names
    are held to more: a name with fewer than ``min_cjk_chars`` CJK characters
    and fewer than ``min_latin_chars`` other letters names the entry only when
    it is the whole message. Longer names count wherever they occur as a
    phrase (Latin words on word boundaries, symbols as written).
    """
    query_runs: list[str] | None = None
    text_surface = ""
    names = (entry.title, *entry.terms.get("alias", ()), *entry.terms.get("recognition", ()))
    if whole_names_only(entry.tags):
        return any(_is_whole_text(text, name) for name in names)
    for name in names:
        if not strict_surface(name):
            continue
        if _is_whole_text(text, name):
            return True
        cjk, other = _name_length(name)
        if cjk < min_cjk_chars and other < min_latin_chars:
            continue
        if not loose_surface(name):
            text_surface = text_surface or strict_surface(text)
            if _contains_word(text_surface, strict_surface(name)):
                return True
            continue
        if query_runs is None:
            query_runs = _plain_query_runs(text)
        if _phrase_in(ordered_runs(name), query_runs):
            return True
    return False


def _phrase_in(name_runs: list[str], query_runs: list[str]) -> bool:
    """Whether the name's word runs occur in order and adjacent in the query.

    "New York" is in "trip to new york" but not in "York and New Jersey".
    A CJK run may sit inside a longer one ("cat" in a CJK question), at the
    phrase's edges only.
    """
    count = len(name_runs)
    if not count:
        return False
    for start in range(len(query_runs) - count + 1):
        if all(
            _run_matches(name_runs[k], query_runs[start + k], first=k == 0, last=k == count - 1)
            for k in range(count)
        ):
            return True
    return False


def _run_matches(name_run: str, query_run: str, *, first: bool, last: bool) -> bool:
    if has_hangul(name_run):
        if name_run == query_run:
            return True
        if not last or not query_run.startswith(name_run):
            return False
        return is_korean_name_suffix(query_run[len(name_run):])
    if not is_cjk_token(name_run):
        return name_run == query_run
    if first and last:
        return name_run in query_run
    if first:
        return query_run.endswith(name_run)
    if last:
        return query_run.startswith(name_run)
    return name_run == query_run


def _contains_word(text: str, word: str) -> bool:
    """``word`` occurs in ``text`` with nothing glued to either side.

    Glued means a letter, a digit or a meaningful symbol: "c+++" does not
    contain the name "c++", nor "$$x" the name "$x".
    """

    def free(ch: str) -> bool:
        return not ch.isalnum() and not is_name_symbol(ch)

    start = text.find(word)
    while start != -1:
        end = start + len(word)
        if (start == 0 or free(text[start - 1])) and (end == len(text) or free(text[end])):
            return True
        start = text.find(word, start + 1)
    return False


_GAP = "\x00"  # stands for a left-out word: no name run can match it


def _plain_query_runs(query: str) -> list[str]:
    """Query word runs in order, leaving out words glued to a symbol.

    A word starting or ending with one (".net", "c++") or holding one
    ("at&t", "c++tutorial") is left out whole. A left-out word breaks the
    sequence, so a phrase cannot span it.

    Tildes and emoji after a word are not such symbols: they decorate the
    end of a word or sentence and make no other name, so "python~" is
    judged as "python" (``drop_trailing_decoration``).

    CJK text has no spaces, so there a whole sentence is one such word, and
    a tilde, an emoji or a quote at its end would leave all of it out. A
    word with CJK text is cut at its CJK runs instead (``_spaceless_runs``).
    """
    runs: list[str] = []
    for word in strict_surface(query).split(" "):
        if loose_surface(word) or not any(ch.isalnum() for ch in word):
            runs.extend(ordered_runs(word, unglued=True))
        else:
            runs.extend(_spaceless_runs(word))
    return runs


def _spaceless_runs(word: str) -> list[str]:
    """Runs of a word that has no loose form, cut at its CJK runs.

    A CJK run stays, symbols next to it or not: names are found inside a
    CJK run as substrings, so a symbol after the run makes them another
    name no more than a further CJK character would ("#X#" names X;
    ``token_coverage`` is stricter and counts no run that touches a symbol,
    which only keeps a keyword hit from qualifying). The text between CJK
    runs is judged as a word of its own (``plain_between_cjk``); what is
    glued to a symbol there leaves a gap in its place, as a left-out word
    does between spaces. A word without CJK text is one such stretch, left
    out whole as before.

    Either way the tildes and emoji that trail a word are dropped first, and
    what is left is judged by the same rules: "666~" is "666", "c++~" is
    still "c++".
    """
    view = search_view(word)
    pieces = split_cjk(view)
    if not any(is_cjk for _piece, is_cjk in pieces):
        # The word has no loose form as it is; with nothing to drop it still
        # has none and is left out whole.
        plain = drop_trailing_decoration(view)
        return ordered_runs(plain, unglued=True) if loose_surface(plain) else [_GAP]
    runs: list[str] = []
    for index, (piece, is_cjk) in enumerate(pieces):
        if is_cjk:
            runs.append(piece)
            continue
        if not any(ch.isalnum() for ch in piece):
            continue  # punctuation or symbols alone, as between two words
        piece = drop_trailing_decoration(piece)
        if plain_between_cjk(piece, after_cjk=index > 0, before_cjk=index + 1 < len(pieces)):
            runs.extend(ordered_runs(piece, unglued=True, gap=_GAP))
        else:
            runs.append(_GAP)
    return runs


def semantic_candidates(
    snapshot: VectorSnapshot | None,
    query_vector: np.ndarray | None,
    *,
    allowed_pack_ids: Iterable[str],
    exclude_entry_ids: Collection[int] = (),
    limit: int = SEMANTIC_CANDIDATES,
    threshold: float = SEMANTIC_THRESHOLD,
) -> list[SemanticMatch]:
    """Best-scoring chunk per entry over the allowed packs, best first.

    ``exclude_entry_ids`` (disabled entries) are skipped before the cut to
    ``limit``, so they cannot crowd out entries that may be served. Passive
    retrieval passes its own ``threshold``: it compares a hit with the next
    one down, which may sit below the tool's bar.
    """
    if snapshot is None or query_vector is None:
        return []
    if query_vector.shape[0] != snapshot.matrix.shape[1]:
        return []
    wanted = set(allowed_pack_ids)
    allowed = [index for index, pack_id in enumerate(snapshot.pack_ids) if pack_id in wanted]
    if not allowed:
        return []
    mask = np.isin(snapshot.chunk_pack_index, np.asarray(allowed, dtype=np.int32))
    rows = np.flatnonzero(mask)
    if rows.size == 0:
        return []
    if rows.size * 4 >= mask.size:
        # Most of the matrix: one product over all of it beats copying the rows.
        scores = (snapshot.matrix @ query_vector)[rows]
    else:
        scores = snapshot.matrix[rows] @ query_vector
    entry_ids = snapshot.entry_ids[rows]
    # Compared in float64, as the Python floats of the per-chunk scan were.
    keep = scores.astype(np.float64) >= threshold
    if exclude_entry_ids:
        excluded = np.fromiter((int(entry_id) for entry_id in exclude_entry_ids), dtype=np.int64)
        keep &= ~np.isin(entry_ids, excluded)
    kept = np.flatnonzero(keep)
    if kept.size == 0:
        return []
    chunk_indexes = snapshot.chunk_indexes[rows[kept]] if snapshot.chunk_indexes is not None else None
    return _best_per_entry(scores[kept], entry_ids[kept], chunk_indexes, limit)


def _best_per_entry(
    scores: np.ndarray, entry_ids: np.ndarray, chunk_indexes: np.ndarray | None, limit: int | None
) -> list[SemanticMatch]:
    """Chunk scores (aligned arrays, at least one row) as entries, best first."""
    # Each entry's best chunk, the first of equal ones: chunks by score
    # descending, then by position, and the first row of every entry.
    by_score = np.lexsort((np.arange(scores.size), -scores))
    distinct, first_in_order = np.unique(entry_ids[by_score], return_index=True)
    best_rows = by_score[first_in_order]
    # Entries by best score, ties in the order each entry first appears,
    # as the per-chunk scan this replaces ranked them.
    _same, first_seen = np.unique(entry_ids, return_index=True)
    best_scores = scores[best_rows]
    ranked = np.lexsort((first_seen, -best_scores))[:limit]
    return [
        SemanticMatch(
            int(distinct[position]),
            float(best_scores[position]),
            int(chunk_indexes[best_rows[position]]) if chunk_indexes is not None else None,
        )
        for position in ranked.tolist()
    ]


@dataclass(frozen=True, slots=True)
class PackMaterial:
    """The rows of a vector snapshot one pack may be served from.

    ``key`` names exactly those rows (entry ids and chunk positions), so
    anything computed from them stays valid across snapshot reloads for as
    long as the pack itself did not change.
    """

    rows: np.ndarray
    key: str


@dataclass(frozen=True, slots=True)
class PackSemantics:
    """Vector evidence for one message, pack by pack.

    ``leaders`` holds every pack's best entries (best first); ``scores`` the
    best chunk of each entry asked for by id, whatever its rank.
    """

    materials: Mapping[str, PackMaterial]
    leaders: Mapping[str, Sequence[SemanticMatch]]
    scores: Mapping[int, SemanticMatch]


def pack_semantic_matches(
    snapshot: VectorSnapshot | None,
    query_vector: np.ndarray | None,
    *,
    pack_ids: Iterable[str],
    disabled_entry_ids: Collection[int] = (),
    skipped_entry_ids: Collection[int] = (),
    leaders: int,
    entry_ids: Collection[int] = (),
) -> PackSemantics:
    """Score one message against each of ``pack_ids`` on its own.

    A pack's material is its rows without ``disabled_entry_ids``; its
    leaders and the scores of ``entry_ids`` also leave out
    ``skipped_entry_ids`` (cards the session still carries), which stay in
    the material: what small talk scores against a pack must not change
    with the session. Nothing is cut by a bar here; passive selection
    compares every score with its own pack's bars.
    """
    empty = PackSemantics({}, {}, {})
    if snapshot is None or query_vector is None:
        return empty
    if query_vector.shape[0] != snapshot.matrix.shape[1]:
        return empty
    wanted_packs = set(pack_ids)
    indexes = {pack_id: index for index, pack_id in enumerate(snapshot.pack_ids) if pack_id in wanted_packs}
    if not indexes:
        return empty
    all_scores = snapshot.matrix @ query_vector
    served = np.ones(snapshot.entry_ids.size, dtype=bool)
    if disabled_entry_ids:
        served &= ~np.isin(
            snapshot.entry_ids, np.fromiter((int(i) for i in disabled_entry_ids), dtype=np.int64)
        )
    offered = served
    if skipped_entry_ids:
        offered = served & ~np.isin(
            snapshot.entry_ids, np.fromiter((int(i) for i in skipped_entry_ids), dtype=np.int64)
        )
    asked = (
        np.isin(snapshot.entry_ids, np.fromiter((int(i) for i in entry_ids), dtype=np.int64))
        if entry_ids
        else None
    )
    materials: dict[str, PackMaterial] = {}
    pack_leaders: dict[str, list[SemanticMatch]] = {}
    scores: dict[int, SemanticMatch] = {}
    for pack_id, index in indexes.items():
        in_pack = snapshot.chunk_pack_index == index
        rows = np.flatnonzero(in_pack & served)
        if rows.size == 0:
            continue
        digest = hashlib.blake2b(digest_size=16)
        digest.update(np.ascontiguousarray(snapshot.entry_ids[rows], dtype="<i8").tobytes())
        if snapshot.chunk_indexes is not None:
            digest.update(np.ascontiguousarray(snapshot.chunk_indexes[rows], dtype="<i4").tobytes())
        materials[pack_id] = PackMaterial(rows=rows, key=digest.hexdigest())
        candidates = np.flatnonzero(in_pack & offered)
        if candidates.size == 0:
            continue
        chunk_indexes = snapshot.chunk_indexes[candidates] if snapshot.chunk_indexes is not None else None
        pack_leaders[pack_id] = _best_per_entry(
            all_scores[candidates], snapshot.entry_ids[candidates], chunk_indexes, leaders
        )
        if asked is not None:
            wanted = np.flatnonzero(in_pack & offered & asked)
            if wanted.size:
                chunk_indexes = snapshot.chunk_indexes[wanted] if snapshot.chunk_indexes is not None else None
                for match in _best_per_entry(all_scores[wanted], snapshot.entry_ids[wanted], chunk_indexes, None):
                    scores[match.entry_id] = match
        for match in pack_leaders[pack_id]:
            scores.setdefault(match.entry_id, match)
    return PackSemantics(materials, pack_leaders, scores)


def best_excerpt_index(query: str, bodies: Sequence[str], semantic_chunk: int | None) -> int:
    """Pick the chunk to show: the vector match, else the best token overlap."""
    if semantic_chunk is not None and 0 <= semantic_chunk < len(bodies):
        return semantic_chunk
    wanted = set(search_tokens(query))
    if not wanted or len(bodies) <= 1:
        return 0
    overlaps = [len(wanted & set(search_tokens(body))) for body in bodies]
    return max(range(len(bodies)), key=lambda index: (overlaps[index], -index))


def fuse(
    query: str,
    *,
    exact_ids: Sequence[int],
    lexical_ids: Sequence[int],
    semantic: Sequence[SemanticMatch],
    entries: Mapping[int, StoredEntry],
    usable: set[int],
    limit: int,
    language: str | None = None,
) -> list[RankedHit]:
    """Combine the three signals into at most ``limit`` qualified hits."""
    exact = [entry_id for entry_id in exact_ids if entry_id in usable]
    lexical = [
        entry_id
        for entry_id in lexical_ids
        if entry_id in usable
        and entry_id in entries
        and (
            token_coverage(query, entries[entry_id]) >= MIN_TOKEN_COVERAGE
            or names_in_query(query, entries[entry_id])
        )
    ]
    semantic_scores = {match.entry_id: match.score for match in semantic if match.entry_id in usable}
    semantic_chunks = {match.entry_id: match.chunk_index for match in semantic}
    scores: dict[int, float] = {}
    for rank, entry_id in enumerate(lexical):
        scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank + 1)
    for rank, (entry_id, _score) in enumerate(
        sorted(semantic_scores.items(), key=lambda item: -item[1])
    ):
        scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank + 1)
    lexical_rank = {entry_id: rank for rank, entry_id in enumerate(lexical)}
    exact_set = set(exact)
    ordered = list(dict.fromkeys([
        *exact,
        *sorted(scores, key=lambda entry_id: -scores[entry_id]),
    ]))
    ordered = TopicGroups(entries).representatives(ordered, language)
    return [
        RankedHit(
            entry_id=entry_id,
            score=scores.get(entry_id, 0.0) + (1.0 if entry_id in exact_set else 0.0),
            exact=entry_id in exact_set,
            lexical_rank=lexical_rank.get(entry_id),
            semantic_score=semantic_scores.get(entry_id),
            semantic_chunk=(
                semantic_chunks.get(entry_id)
                if entry_id not in exact_set and entry_id not in lexical_rank
                else None
            ),
        )
        for entry_id in ordered[:limit]
    ]
