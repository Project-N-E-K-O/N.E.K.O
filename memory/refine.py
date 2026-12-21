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

"""MemoryRefineEngine — cosine clustering + LLM four-action refine engine.

Phase A-3 of memory enhancements. Drives the PERSONA_REFINE and
REFLECTION_REFINE crons. Cluster members share the same entity (sliced at the
engine layer); reflection-refine clusters may mix in absorbed facts as
read-only information sources (facts cannot be split/discarded/modified —
enforced in code).

Pipeline per pass:
  1. Gather candidate entries (sliced by type/entity)
  2. Cosine adjacency within the same-entity pool → connected components
     (double cap: threshold + topk-per-entry; overflowing clusters truncated
     to CLUSTER_SIZE_MAX by cosine strength)
  3. cluster_hash skip (every member hits the hash + not past
     REVISIT_AFTER_DAYS → skip)
  4. Starvation ordering (min(last_refine_at) within the cluster, None
     treated as '')
  5. Take the first CLUSTERS_PER_PASS clusters and call the LLM
  6. Action application is delegated to the manager (lock + apply + stamp +
     save inside the manager)

Embedding unavailable / not enough candidates → the whole pass is a no-op,
no error.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Awaitable, Callable

from config import (
    MEMORY_LLM_HARD_TIMEOUT_SECONDS,
    MEMORY_REFINE_CLUSTER_SIZE_MAX,
    MEMORY_REFINE_CLUSTERS_PER_PASS,
    MEMORY_REFINE_COSINE_THRESHOLD,
    MEMORY_REFINE_REVISIT_AFTER_DAYS,
    MEMORY_REFINE_TOPK_PER_ENTRY,
)
try:
    from memory.embeddings import (
        decode_valid_cached_embedding,
        get_embedding_service,
        parse_dim_from_model_id,
    )
except ImportError:
    # See ``embedding_worker`` for context. With the disabled-service
    # stub, ``MemoryRefineEngine`` sees ``is_available() == False`` on
    # every pass and short-circuits the cluster scan — the module
    # docstring already calls out the "embedding unavailable → no-op"
    # contract.
    from memory.embeddings_fallback import (
        decode_valid_cached_embedding,
        get_embedding_service,
        parse_dim_from_model_id,
        _warn_once,
    )
    _warn_once(__name__)
from memory._embeddings.ranking import cosine_clusters, run_clusters_off_loop
from utils.file_utils import robust_json_loads
from utils.logger_config import get_module_logger
from utils.token_tracker import set_call_type

logger = get_module_logger(__name__, "Memory")


# Internal markers used to annotate cluster member dicts during processing.
# Stripped before any disk write (managers should not persist these keys).
REFINE_TYPE_KEY = '_refine_type'      # 'persona' | 'reflection' | 'fact'
REFINE_ENTITY_KEY = '_refine_entity'  # 'master' | 'neko' | 'relationship'

# Valid four-action set; apply rejects actions outside this set.
VALID_REFINE_ACTIONS = frozenset({'split', 'merge', 'modify', 'discard'})

_FENCE_OPEN_RE = re.compile(r"(`{3,}|~{3,})([A-Za-z0-9_-]*)[ \t]*\r?\n?")


def _find_closing_fence(
    text: str, start: int, fence_char: str, min_len: int,
) -> tuple[int, int] | None:
    """Find the earliest run of at least ``min_len`` consecutive ``fence_char`` from ``start``."""
    n = len(text)
    i = start
    while i < n:
        idx = text.find(fence_char, i)
        if idx == -1:
            return None
        end = idx + 1
        while end < n and text[end] == fence_char:
            end += 1
        if end - idx >= min_len:
            return idx, end
        i = end
    return None


def _iter_fenced_blocks(text: str) -> list[tuple[int, int, str]]:
    """Return ``(start, end, body)`` for closed CommonMark-style fenced blocks.

    Matches runs of 3+ identical fence characters (`` ` `` or ``~``) and closes
    each block only at the earliest subsequent run of the same character with
    length ``>= len(open_fence)``, consuming the full closing run.
    """
    blocks: list[tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        open_match = _FENCE_OPEN_RE.search(text, pos)
        if open_match is None:
            break
        open_start = open_match.start()
        fence = open_match.group(1)
        fence_char = fence[0]
        if open_start > 0 and text[open_start - 1] == fence_char:
            pos = open_match.end()
            continue
        body_start = open_match.end()
        closed = _find_closing_fence(text, body_start, fence_char, len(fence))
        if closed is None:
            pos = body_start
            continue
        close_start, close_end = closed
        blocks.append((open_start, close_end, text[body_start:close_start]))
        pos = close_end
    return blocks


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """Replace half-open ``(start, end)`` spans in ``text`` with spaces."""
    if not spans:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end in sorted(spans):
        if start > cursor:
            parts.append(text[cursor:start])
        parts.append(" ")
        cursor = max(cursor, end)
    if cursor < len(text):
        parts.append(text[cursor:])
    return "".join(parts)


def _separate_adjacent_closing_braces(text: str) -> str:
    """Insert a space between adjacent ``}`` outside quotes so ``robust_json_loads`` keeps nested objects intact."""
    out: list[str] = []
    quote: str | None = None
    escape = False
    for ch in text:
        if escape:
            out.append(ch)
            escape = False
            continue
        if quote is not None:
            out.append(ch)
            if ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            continue
        if ch == "}" and out and out[-1] == "}":
            out.append(" ")
        out.append(ch)
    return "".join(out)


def _loads_refine_json(fragment: str):
    """Parse ``fragment`` via ``robust_json_loads``, retrying with separated nested ``}}`` if needed."""
    try:
        return robust_json_loads(fragment)
    except json.JSONDecodeError as first_err:
        spaced = _separate_adjacent_closing_braces(fragment)
        if spaced != fragment:
            try:
                return robust_json_loads(spaced)
            except json.JSONDecodeError:
                # Retry failed; fall through to re-raise the original JSONDecodeError.
                pass
        raise first_err


def _skip_non_action_ascii_bracket(fragment: str, start: int) -> int:
    """Return index past a short ASCII non-action bracket like ``[0]``, or ``-1`` to scan it.

    Skips short closed ASCII bracket spans containing at least one non-space,
    non-comma character and no ``{``, ``[``, ``"``, ``'``, or non-ASCII
    characters (such as prose index citations ``[0]``), so they do not burn
    the unfenced scan budget. Returns ``-1`` for ``[]``, ``[,]``, ``[{...}]``,
    unclosed/long brackets, and non-ASCII-prefixed arrays that
    ``robust_json_loads`` can repair.
    """
    limit = min(len(fragment), start + 64)
    has_content = False
    for k in range(start + 1, limit):
        ch = fragment[k]
        if not ch.isascii() or ch in "{[\"'":
            return -1
        if ch == "]":
            return (k + 1) if has_content else -1
        if not ch.isspace() and ch != ",":
            has_content = True
    return -1


def _find_next_action_array_start(fragment: str, pos: int) -> int:
    """Return the index of the next ``[`` that may start a JSON action array, or ``-1``."""
    n = len(fragment)
    while pos < n:
        start = fragment.find("[", pos)
        if start == -1:
            return -1
        skip_to = _skip_non_action_ascii_bracket(fragment, start)
        if skip_to != -1:
            pos = skip_to
            continue
        return start
    return -1


def _scan_unfenced_action_arrays(fragment: str) -> tuple[list[list], bool]:
    """Scan ``fragment`` for balanced JSON action arrays (non-empty list of dicts or ``[]``).

    Skips short ASCII non-action brackets such as ``[0]`` without spending scan
    budget, while still scanning ``[]``, ``[,]``, ``[{...}]``, unclosed/long
    brackets, and non-ASCII-prefixed arrays repairable by ``robust_json_loads``.
    Raises ``json.JSONDecodeError`` if the 64-attempt scan budget is exhausted
    while another candidate bracket start remains in the tail.
    """
    dict_list_candidates: list[list] = []
    empty_list_seen = False
    n = len(fragment)
    i = 0
    attempts = 0
    while i < n and attempts < 64:
        start = _find_next_action_array_start(fragment, i)
        if start == -1:
            i = n
            break
        attempts += 1
        depth = 0
        in_string = False
        escape = False
        end = -1
        for j in range(start, n):
            ch = fragment[j]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    end = j
                    break
        if end == -1:
            i = start + 1
            continue
        candidate = fragment[start : end + 1]
        try:
            parsed = _loads_refine_json(candidate)
        except json.JSONDecodeError:
            i = start + 1
            continue
        i = end + 1
        if isinstance(parsed, list):
            if not parsed:
                empty_list_seen = True
            elif all(isinstance(item, dict) for item in parsed):
                dict_list_candidates.append(parsed)
    if i < n and _find_next_action_array_start(fragment, i) != -1:
        raise json.JSONDecodeError(
            "refine action array scan budget exhausted", fragment, i,
        )
    return dict_list_candidates, empty_list_seen


def parse_refine_json(raw: str):
    """Parse LLM refine output tolerating markdown fences, prose wrappers, and JSON quirks.

    Tries ``robust_json_loads`` directly first so valid JSON strings containing
    triple backticks are never corrupted, then falls back to CommonMark-style
    markdown fence extraction (3+ backticks or tildes, case-insensitive tag)
    and balanced JSON array extraction from prose. Raises ``json.JSONDecodeError``
    when no valid payload can be extracted, when the scan budget is exhausted,
    or when fenced and unfenced action arrays conflict ambiguously.
    """
    text = raw.strip()
    try:
        return _loads_refine_json(text)
    except json.JSONDecodeError as first_err:
        last_err = first_err

    non_list_fallback = None
    has_non_list_fallback = False

    # 1. Strip a single outer markdown fence covering the whole stripped text
    #    (3+ backticks or tildes, case-insensitive tag, matching close >= open).
    outer_open = _FENCE_OPEN_RE.match(text)
    if outer_open is not None:
        fence = outer_open.group(1)
        fence_char = fence[0]
        body = text[outer_open.end():]
        close_re = re.compile(
            rf"\r?\n?[ \t]*{re.escape(fence_char)}{{{len(fence)},}}[ \t]*$"
        )
        inner = close_re.sub("", body, count=1).strip()
        if inner:
            try:
                parsed = _loads_refine_json(inner)
                if isinstance(parsed, list):
                    return parsed
                non_list_fallback = parsed
                has_non_list_fallback = True
            except json.JSONDecodeError:
                # Fall through to inner fenced-block and balanced-array extraction.
                pass

    # 2. Extract fenced code blocks embedded inside surrounding prose.
    #    Collect all fenced list blocks and take the LAST one so an illustrative
    #    example block followed by a final fenced ``[]`` returns ``[]``. Mask
    #    ONLY blocks that parsed as a list (never unparsed/failed blocks) and
    #    fail closed if outside text still contains action arrays (``[]`` or
    #    lists of dicts), while ignoring prose index citations like ``[0]``.
    fenced_lists: list[list] = []
    parsed_list_spans: list[tuple[int, int]] = []
    for start, end, body in _iter_fenced_blocks(text):
        inner = body.strip()
        if not inner:
            continue
        try:
            parsed = _loads_refine_json(inner)
            if isinstance(parsed, list):
                fenced_lists.append(parsed)
                parsed_list_spans.append((start, end))
            elif not has_non_list_fallback:
                non_list_fallback = parsed
                has_non_list_fallback = True
        except json.JSONDecodeError:
            continue
    if fenced_lists:
        outside_text = _mask_spans(text, parsed_list_spans)
        outside_dict_lists, outside_empty_seen = _scan_unfenced_action_arrays(outside_text)
        if outside_dict_lists or outside_empty_seen:
            raise json.JSONDecodeError(
                "ambiguous mixed fenced and unfenced refine action arrays", text, 0,
            )
        return fenced_lists[-1]

    # 3. Extract balanced JSON action arrays embedded in prose without fences.
    dict_list_candidates, empty_list_seen = _scan_unfenced_action_arrays(text)

    if dict_list_candidates and empty_list_seen:
        raise json.JSONDecodeError(
            "ambiguous refine action arrays in prose", text, 0,
        )
    if dict_list_candidates:
        return dict_list_candidates[-1]
    if empty_list_seen:
        return []
    if has_non_list_fallback:
        return non_list_fallback
    raise last_err


def _detect_refine_prompt_language(text: str) -> str:
    from utils.language_utils import (
        detect_prompt_language_with_ascii_fallback,
        get_global_language_full,
    )

    return detect_prompt_language_with_ascii_fallback(
        text,
        ui_language=get_global_language_full(),
    )


def refine_timestamp_key(entry: dict) -> str:
    """Treat non-string timestamps in persisted entries as missing when sorting."""
    stamp = entry.get('last_refine_at')
    return stamp if isinstance(stamp, str) else ''


# ── Annotation helpers (manager-side use) ─────────────────────────────


def annotate_entry(entry: dict, *, type_: str, entity: str) -> dict:
    """Return a copy of ``entry`` with refine metadata attached. Callers
    that build candidate pools use this to tag each row with its type
    (persona / reflection / fact) and entity slice so downstream code
    (cluster + hash + render) can branch without re-deriving them."""
    copy = dict(entry)
    copy[REFINE_TYPE_KEY] = type_
    copy[REFINE_ENTITY_KEY] = entity
    return copy


def normalize_refine_merge(action: dict, fact_ids) -> dict:
    """Read a merge the way the model meant it before the apply checks.

    A fact id listed among a merge's ``source_ids`` is an information source,
    as if listed in ``absorbed_from_fact_ids``: facts are never consumed. A
    merge left with a single entry (the model "merging" one reflection with
    its facts) is that entry's ``modify`` when it has a text to write.
    Anything else, including a malformed ``source_ids`` or ``produce``, comes
    back unchanged for the usual checks.
    """
    if action.get('action') != 'merge':
        return action
    source_ids = action.get('source_ids')
    if not isinstance(source_ids, list) or not all(
        isinstance(sid, str) and sid for sid in source_ids
    ):
        return action
    unique_ids = list(dict.fromkeys(source_ids))
    entry_ids = [sid for sid in unique_ids if sid not in fact_ids]
    listed_fact_ids = [sid for sid in unique_ids if sid in fact_ids]
    if not listed_fact_ids and len(entry_ids) != 1:
        return action
    absorbed = action.get('absorbed_from_fact_ids')
    # Model output: drop non-string ids here, as the apply checks would, so
    # an object or list among them cannot break the dedup below.
    absorbed_ids = list(dict.fromkeys([
        fid for fid in (absorbed if isinstance(absorbed, list) else [])
        if isinstance(fid, str)
    ] + listed_fact_ids))
    if len(entry_ids) == 1:
        produce = action.get('produce')
        if not (
            isinstance(produce, dict)
            and isinstance(produce.get('text'), str)
            and produce['text'].strip()
        ):
            # Nothing to write: leave it a merge, whose checks reject it and
            # keep its entry unstamped for another look.
            return action
        return {
            'action': 'modify',
            'source_id': entry_ids[0],
            'absorbed_from_fact_ids': absorbed_ids,
            'produce': action.get('produce'),
            'reason': action.get('reason') or 'refine_merge_into_one',
        }
    return {
        **action,
        'source_ids': entry_ids,
        'absorbed_from_fact_ids': absorbed_ids,
    }


def strip_refine_metadata(entry: dict) -> dict:
    """Return a copy with refine internal markers removed. Manager apply
    paths use this just before persisting produced entries."""
    copy = dict(entry)
    copy.pop(REFINE_TYPE_KEY, None)
    copy.pop(REFINE_ENTITY_KEY, None)
    return copy


# ── Public engine class ───────────────────────────────────────────────


# Manager-supplied apply callback signature.
# Args: cluster (annotated entries), actions (parsed LLM JSON), cluster_hash.
# Returns: number of successfully applied actions (int), or None in legacy stubs.
# Manager is responsible for lock / save / stamp internally; engine doesn't touch storage.
ApplyFn = Callable[[list[dict], list[dict], str], Awaitable[int | set[str] | None]]

# Manager-supplied failure callback signature.
# Args: cluster (annotated entries), cluster_hash.
# Trigger when _resolve_cluster returns False (empty LLM output / parse failure /
# non-list) or raises (LLM timeout / apply_fn persistence error, etc.). Previously only False
# counted, with exceptions treated as transient (Codex P1, round 3 on PR #1412). Persistent failures
# such as retired model snapshots timing out would retry every 30 minutes forever; exceptions now consume budget too.
# Manager bumps ``refine_attempts`` on each non-fact cluster member (and
# saves persona/reflection file), so the next refine pass can filter
# out entries that repeatedly fail (Site 4 liveness fallback).
FailureFn = Callable[[list[dict], str], Awaitable[None]]


class MemoryRefineEngine:
    """Stateless apart from the embedding service handle and config
    manager. Construct once per refine cron and call refine_persona_pass
    / refine_reflection_pass per character per pass."""

    @staticmethod
    def _cluster_locale_text(cluster: list[dict]) -> str:
        """Return mutable member text without IDs or read-only fact context."""
        return "\n".join(
            str(entry.get('text') or '')
            for entry in cluster
            if entry.get(REFINE_TYPE_KEY) != 'fact'
        )

    def __init__(self, config_manager):
        self._cm = config_manager
        self._service = get_embedding_service()

    # ── public entrypoints ──────────────────────────────────────────

    async def refine_pass(
        self,
        candidates_by_entity: dict[str, list[dict]],
        *,
        apply_fn: ApplyFn,
        scope_label: str,  # for logging: "persona/character" etc.
        failure_fn: FailureFn | None = None,
        max_clusters: int | None = None,
    ) -> dict:
        """Generic pass: candidates are already sliced by entity (each tagged via
        annotate_entry); the engine runs cluster + hash skip + ranking + LLM +
        apply.

        Returns: {'clusters_seen', 'clusters_skipped', 'clusters_resolved',
                  'clusters_failed'}.

        Embedding unavailable → returns zero counts, no-op.

        ``failure_fn``: optional callback, invoked both when ``_resolve_cluster``
        returns False (empty LLM output / parse failure / non-list) **and** when
        it raises (LLM timeout / apply_fn persistence failure, etc.), receiving
        ``(cluster, cluster_hash)``. The manager bumps ``refine_attempts`` in
        the callback; after N attempts the members get filtered out of the next
        candidate gather.

        Why exceptions also count (correcting the earlier design from Codex P1
        round-3 on PR #1412): exceptions used to be treated as "transient,
        don't count", to avoid blaming specific entries for one-off network/IO
        hiccups. But when the "transient" issue is actually **persistent** —
        the summary model snapshot is offline and keeps timing out,
        cloudsave stuck in maintenance, a read-only FS — that uncounted path
        becomes an infinite retry storm, slamming the same poison cluster into
        the LLM every 30min forever. A budget of
        N=``MEMORY_LIVENESS_MAX_ATTEMPTS`` is enough to ride out occasional
        hiccups (dead-letter requires consecutive failures), and once the
        cluster content changes the hash changes and attempts naturally reset
        with new members — so persistent faults converge and occasional jitter
        is harmless.
        """
        zero = {
            'clusters_seen': 0,
            'clusters_skipped': 0,
            'clusters_resolved': 0,
            'clusters_failed': 0,
        }
        if self._service.is_disabled():
            return zero
        if not candidates_by_entity:
            return zero

        # Build all clusters across entities.
        all_clusters: list[tuple[str, list[dict]]] = []
        for entity, entries in candidates_by_entity.items():
            # Off the event loop; see ``run_clusters_off_loop``.
            for cluster in await run_clusters_off_loop(self._compute_clusters, entries):
                cluster = self._drop_own_source_facts(cluster)
                if cluster is not None:
                    all_clusters.append((entity, cluster))

        if not all_clusters:
            return zero

        # Hash-skip filter.
        active: list[tuple[str, list[dict], str]] = []
        skipped = 0
        for entity, cluster in all_clusters:
            cluster_hash = self._cluster_hash(cluster)
            if self._all_stamped_fresh(cluster, cluster_hash):
                skipped += 1
                continue
            active.append((entity, cluster, cluster_hash))

        if not active:
            return {
                'clusters_seen': len(all_clusters),
                'clusters_skipped': skipped,
                'clusters_resolved': 0,
                'clusters_failed': 0,
            }

        # Starvation-first ordering (smallest last_refine_at first).
        active.sort(key=lambda t: self._cluster_starvation_key(t[1]))

        cluster_budget = (
            MEMORY_REFINE_CLUSTERS_PER_PASS
            if max_clusters is None
            else max(0, min(max_clusters, MEMORY_REFINE_CLUSTERS_PER_PASS))
        )
        to_process = active[:cluster_budget]
        resolved = 0
        failed = 0
        for entity, cluster, cluster_hash in to_process:
            # Both _resolve_cluster returning False (empty LLM output / parse failure / non-list)
            # and raising (LLM timeout / apply_fn persistence failure) increment refine_attempts.
            # Persistent failures must consume budget for dead-lettering (see docstring); occasional
            # failures are protected by N attempts plus reset on cluster-content changes.
            cluster_failed = False
            try:
                ok = await self._resolve_cluster(
                    entity, cluster, cluster_hash, apply_fn,
                )
                if ok:
                    resolved += 1
                else:
                    failed += 1
                    cluster_failed = True
            except Exception as e:  # noqa: BLE001 — refine is best-effort
                failed += 1
                cluster_failed = True
                logger.warning(
                    f"[Refine] {scope_label} cluster {cluster_hash} 异常"
                    f"（计入 refine_attempts）: {e}"
                )
            if cluster_failed and failure_fn is not None:
                try:
                    await failure_fn(cluster, cluster_hash)
                except Exception as fe:  # noqa: BLE001 - failure_fn is a fallback; its own failure must not break the main path.
                    logger.warning(
                        f"[Refine] {scope_label} cluster {cluster_hash} "
                        f"failure_fn 异常: {fe}"
                    )
        return {
            'clusters_seen': len(all_clusters),
            'clusters_skipped': skipped,
            'clusters_resolved': resolved,
            'clusters_failed': failed,
        }

    # ── cluster algorithm ───────────────────────────────────────────

    def _compute_clusters(self, entries: list[dict]) -> list[list[dict]]:
        """Same-entity cosine adjacency → connected components.

        Double cap: edges where cosine ≥ MEMORY_REFINE_COSINE_THRESHOLD,
        and each entry retains at most MEMORY_REFINE_TOPK_PER_ENTRY edges
        (strongest first). Clusters larger than MEMORY_REFINE_CLUSTER_SIZE_MAX
        are truncated by per-member max-cosine strength. Singletons dropped.
        """
        if len(entries) < 2:
            return []
        if not self._service.is_available():
            return []
        model_id = self._service.model_id()
        if not model_id:
            return []
        target_dim = parse_dim_from_model_id(model_id)

        import numpy as np

        valid: list[dict] = []
        vecs: list = []
        for e in entries:
            # One decode per entry: the validity check already decodes to
            # verify the dimension, so take its vector instead of decoding
            # the same string a second time.
            v = decode_valid_cached_embedding(e, e.get('text', ''), model_id)
            if v is None:
                continue
            if target_dim is None:
                target_dim = int(v.size)
            elif v.size != target_dim:
                continue
            valid.append(e)
            vecs.append(v)

        if len(valid) < 2:
            return []

        # Vectors are L2-normalized by the embedding service, so dot
        # product == cosine. Per-row top-K edges above threshold, then
        # connected components; see ``cosine_clusters`` for the exact rules.
        groups = cosine_clusters(
            np.stack(vecs),
            threshold=MEMORY_REFINE_COSINE_THRESHOLD,
            topk=MEMORY_REFINE_TOPK_PER_ENTRY,
            size_max=MEMORY_REFINE_CLUSTER_SIZE_MAX,
        )
        return [[valid[i] for i in indices] for indices in groups]

    @staticmethod
    def _drop_own_source_facts(cluster: list[dict]) -> list[dict] | None:
        """Drop the facts a cluster member already rests on.

        A reflection clusters with the very facts it was synthesized from
        (``counted_fact_ids``, falling back to ``source_fact_ids``; same
        wording, cosine near 1). A batch fact a line holds but never counted
        stays: a refine may still take it in. The ones it rests on add nothing a
        merge or modify could use, so they leave the cluster. If that leaves a
        single member, there is nothing to refine: the model could only
        rephrase it, or discard it as a copy of its own source, and the
        cluster is skipped without a model call (``None``). A cluster with two
        or more members, or one member and a fact it does not rest on yet,
        goes on. Persona entries carry no facts, so their clusters pass
        unchanged.
        """
        from memory.evidence import counted_fact_ids

        own: set[str] = set()
        for e in cluster:
            if e.get(REFINE_TYPE_KEY) != 'fact':
                own |= counted_fact_ids(e)
        if not own:
            return cluster
        kept = [
            e for e in cluster
            if not (e.get(REFINE_TYPE_KEY) == 'fact' and e.get('id') in own)
        ]
        if len(kept) == len(cluster):
            return cluster
        return kept if len(kept) >= 2 else None

    # ── cluster_hash + skip ─────────────────────────────────────────

    @staticmethod
    def _cluster_hash(cluster: list[dict]) -> str:
        """sha1(sorted member ids). fact entries excluded — they're
        immutable info sources and shouldn't invalidate the hash by
        moving in/out of clusters."""
        ids = sorted(
            str(e.get('id', '')) for e in cluster
            if e.get(REFINE_TYPE_KEY) != 'fact' and e.get('id')
        )
        return hashlib.sha1('|'.join(ids).encode('utf-8')).hexdigest()[:16]

    @staticmethod
    def _all_stamped_fresh(cluster: list[dict], cluster_hash: str) -> bool:
        """True ⇔ every non-fact member stamped on this exact cluster_hash
        within REVISIT_AFTER_DAYS. Any None / stale / mismatch ⇒ False
        ⇒ cluster goes back through LLM."""
        cutoff = datetime.now() - timedelta(days=MEMORY_REFINE_REVISIT_AFTER_DAYS)
        for e in cluster:
            if e.get(REFINE_TYPE_KEY) == 'fact':
                continue
            if e.get('last_refine_cluster_hash') != cluster_hash:
                return False
            last_at = e.get('last_refine_at')
            if not last_at:
                return False
            try:
                if datetime.fromisoformat(last_at) < cutoff:
                    return False
            except (ValueError, TypeError):
                return False
        return True

    @staticmethod
    def _cluster_starvation_key(cluster: list[dict]) -> str:
        """Cluster sort key: smallest non-fact last_refine_at first.
        Empty string sorts before any ISO timestamp, so unstamped members
        push the cluster to the front of the queue."""
        timestamps = (
            refine_timestamp_key(e)
            for e in cluster
            if e.get(REFINE_TYPE_KEY) != 'fact'
        )
        return min(timestamps, default='')

    # ── LLM call + parse + delegate ────────────────────────────────

    async def _resolve_cluster(
        self,
        entity: str,
        cluster: list[dict],
        cluster_hash: str,
        apply_fn: ApplyFn,
    ) -> bool:
        """Render cluster, call LLM, parse JSON, and hand off to ``apply_fn``.

        Returns ``True`` when the apply call succeeded (including explicit
        ``[]`` no-ops stamped by ``apply_fn``); ``False`` on any prep / LLM /
        parse failure or when non-empty actions all fail apply validation
        (``applied == 0``), so ``failure_fn`` increments ``refine_attempts``.
        """
        cluster_text = self._render_cluster(cluster)
        if not cluster_text:
            return False

        from config.prompts.prompts_memory import get_memory_refine_prompt
        from memory.thinking_llm import ainvoke_thinking

        from utils.prompt_fence import fence_safe, render_prompt_template

        template = get_memory_refine_prompt(
            _detect_refine_prompt_language(self._cluster_locale_text(cluster))
        )
        prompt = render_prompt_template(
            template,
            {
                'ENTITY': entity,
                'CLUSTER': fence_safe(cluster_text),
            },
        )

        # Refinement resembles persona correction: irreversible split/merge/modify/discard operations
        # directly persist persona/reflection changes, warranting thinking
        # and a long timeout. Match PersonaManager.resolve_corrections
        # call configuration.
        set_call_type("memory_refine")
        api_config = await self._cm.aget_model_api_config('memory')
        # Enable thinking explicitly, as for correction; see memory.thinking_llm for budgets and fallback.
        resp, _ = await ainvoke_thinking(  # noqa: LLM_INPUT_BUDGET  # prompt assembled from token-capped memory components (refine clusters bounded upstream).
            api_config, prompt,
            timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS,
            call_label=f"memory_refine cluster_hash={cluster_hash}",
        )

        content = resp.content
        raw = (content if isinstance(content, str) else str(content or "")).strip()
        if not raw:
            logger.warning(f"[Refine] LLM 返回空 (cluster_hash={cluster_hash})")
            return False
        try:
            actions = parse_refine_json(raw)
        except json.JSONDecodeError as e:
            raw_digest = hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:12]
            logger.warning(
                f"[Refine] LLM JSON 解析失败 (cluster_hash={cluster_hash}): "
                f"{type(e).__name__}; len={len(raw)}; sha1={raw_digest}"
            )
            return False
        if not isinstance(actions, list):
            logger.warning(
                f"[Refine] LLM 输出非 list (cluster_hash={cluster_hash}): {type(actions)}"
            )
            return False

        # Manager owns lock / apply / stamp / save.
        applied = await apply_fn(cluster, actions, cluster_hash)
        if actions and applied == 0:
            # Non-empty actions where apply rejected every single one mean
            # semantic garbage (or stale/protected targets). apply_fn deliberately
            # refrains from stamping so the cluster is not skipped for 30 days;
            # returning False here bumps refine_attempts via failure_fn and stops
            # an infinite 30-min thinking-LLM retry storm (mirrors scoped_refine).
            # Explicit `applied == 0` stays backwards-compatible with legacy test
            # stubs returning None, while `actions == []` (valid no-op) returns True.
            logger.warning(
                f"[Refine] LLM 输出 {len(actions)} 条 action 全部无效 "
                f"(cluster_hash={cluster_hash})，按失败计入 refine_attempts"
            )
            return False
        return True

    @staticmethod
    def _render_cluster(cluster: list[dict]) -> str:
        """Render cluster members as numbered lines for the LLM prompt.

        Each line carries enough metadata for the LLM to choose actions:
        - persona: just id + text
        - reflection: id + relation_type + temporal_scope + text
        - fact: id + importance + text (the prompt already states fact
          is read-only, no explicit marker added per design)
        """
        lines = []
        for i, e in enumerate(cluster):
            etype = e.get(REFINE_TYPE_KEY, 'unknown')
            text = e.get('text', '')
            eid = e.get('id', '')
            if not text or not eid:
                continue
            if etype == 'fact':
                imp = e.get('importance', 5)
                lines.append(f"[{i}] (fact id={eid}, importance={imp}) {text}")
            elif etype == 'reflection':
                rt = e.get('relation_type') or 'uncategorized'
                ts = e.get('temporal_scope') or 'unknown'
                lines.append(
                    f"[{i}] (reflection id={eid}, relation_type={rt}, "
                    f"temporal_scope={ts}) {text}"
                )
            else:  # persona
                lines.append(f"[{i}] (persona id={eid}) {text}")
        return "\n".join(lines)
