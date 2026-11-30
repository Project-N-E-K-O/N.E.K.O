# -*- coding: utf-8 -*-
"""Unit tests for memory.fact_dedup.FactDedupResolver — vector-aware
fact deduplication via LLM arbitration.

Covers four contracts:

  1. ``detect_candidates`` returns entity-scoped, absorbed-aware,
     cosine-thresholded (candidate, existing) pairs and respects the
     per-fact cap so a pathological row can't flood the queue.
  2. ``aenqueue_candidates`` deduplicates by (candidate_id, existing_id)
     so an oscillating worker (e.g. re-embed under a new model_id)
     can't grow the queue unboundedly with the same pair.
  3. ``aresolve`` translates LLM ``merge`` / ``replace`` / ``keep_both``
     decisions into facts.json mutations correctly: merge bumps
     importance + records candidate id under merged_from_ids, replace
     promotes the candidate and carries provenance forward, keep_both
     leaves both rows untouched.
  4. The whole pipeline degrades correctly when the LLM call fails —
     queue stays intact for the next tick, no facts are lost.

We do NOT exercise the real LLM. The resolve-path tests stub
`utils.llm_client.create_chat_llm` the same way PR #941's
test_persona_version_history.py does."""
from __future__ import annotations

import asyncio
import json

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory.fact_dedup import (
    FACT_DEDUP_BATCH_LIMIT,
    FACT_DEDUP_COSINE_THRESHOLD,
    FACT_DEDUP_PAIRS_PER_NEW,
    FactDedupResolver,
    _created_at_instant,
    _has_distinct_event_windows,
)
from memory.facts import _merge_archive_entries


# ── helpers ──────────────────────────────────────────────────────────


def _cold_rows(directory):
    """Arbitration losers live in cold storage (memory/cold_store.py), not facts_archive.json."""
    from memory import cold_store
    return cold_store.read_full(str(directory))


def test_archive_merge_preserves_arbitration_marker_from_crash_duplicate():
    existing = [{
        "id": "loser",
        "text": "old archived copy",
        "arbitration_archived_at": "2026-08-01T00:00:00",
        "arbitration_reason": "fact_dedup_merge",
        "superseded_by": "winner",
    }]
    incoming = [{
        "id": "loser",
        "text": "newer active copy",
        "subject_archived_at": "2026-08-02T00:00:00",
    }]

    assert _merge_archive_entries(existing, incoming) == [{
        "id": "loser",
        "text": "newer active copy",
        "subject_archived_at": "2026-08-02T00:00:00",
        "arbitration_archived_at": "2026-08-01T00:00:00",
        "arbitration_reason": "fact_dedup_merge",
        "superseded_by": "winner",
    }]


def test_archive_merge_distinguishes_scalar_id_types_in_one_scope():
    subject_fields = {
        "subject_kind": "group_chat",
        "subject_id": "qq:7788",
        "scope": "group_chat:qq:7788",
    }
    existing = [
        {"id": True, "text": "boolean id", **subject_fields},
        {"id": 1, "text": "integer id", **subject_fields},
    ]
    incoming = [
        {"id": 1.0, "text": "float id", **subject_fields},
        {"id": "1", "text": "string id", **subject_fields},
    ]

    merged = _merge_archive_entries(existing, incoming)

    assert [(type(row["id"]), row["id"], row["text"]) for row in merged] == [
        (bool, True, "boolean id"),
        (int, 1, "integer id"),
        (float, 1.0, "float id"),
        (str, "1", "string id"),
    ]


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    cm.aget_character_data = AsyncMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_character_data = MagicMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_model_api_config = MagicMock(return_value={
        "model": "fake", "base_url": "http://fake", "api_key": "sk-fake",
    })
    cm.aget_model_api_config = AsyncMock(side_effect=lambda mt, **_: cm.get_model_api_config(mt))
    return cm


def _install_resolver(tmpdir: str):
    """Build a FactStore + FactDedupResolver bound to ``tmpdir`` so
    facts.json and facts_pending_dedup.json round-trip through real
    file I/O — that's the contract the queue depends on for crash-
    recovery."""
    from memory.facts import FactStore

    cm = _mock_cm(tmpdir)
    with patch("memory.facts.get_config_manager", return_value=cm):
        fs = FactStore()
        fs._config_manager = cm
    resolver = FactDedupResolver(fs)
    resolver._config_manager = cm
    return fs, resolver


def _fact(fid: str, text: str, *, entity: str = "master",
          embedding: list[float] | None = None,
          importance: int = 5,
          absorbed: bool = False,
          merged_from_ids: list[str] | None = None) -> dict:
    return {
        "id": fid,
        "text": text,
        "entity": entity,
        "importance": importance,
        "tags": [],
        "hash": fid + "h",
        "created_at": "2026-04-25T10:00:00",
        "absorbed": absorbed,
        "merged_from_ids": merged_from_ids or [],
        "embedding": list(embedding) if embedding is not None else None,
        "embedding_text_sha256": "sha-" + fid if embedding else None,
        "embedding_model_id": (
            "local-text-retrieval-v1-128d-int8"
            if embedding else None
        ),
    }


def _make_llm_mock(payload):
    resp = MagicMock()
    resp.content = json.dumps(payload)

    async def _ainvoke(*_a, **_k):
        return resp

    async def _aclose():
        return None

    llm = MagicMock()
    llm.ainvoke = _ainvoke
    llm.aclose = _aclose
    return llm


# ── detect_candidates ────────────────────────────────────────────────


def test_detect_candidates_emits_pair_above_threshold():
    """The bread-and-butter case: two near-identical embeddings under
    the same entity surface as a candidate pair."""
    a_vec = [1.0, 0.0, 0.0, 0.0]
    b_vec = [0.99, 0.05, 0.05, 0.05]
    facts = [
        _fact("f1", "主人喜欢猫", embedding=a_vec),
        _fact("f2", "主人对猫咪很感兴趣", embedding=b_vec),
    ]
    pairs = FactDedupResolver.detect_candidates(facts)
    assert len(pairs) >= 1
    pair = next(p for p in pairs if p["candidate_id"] == "f1")
    assert pair["existing_id"] == "f2"
    assert pair["entity"] == "master"
    assert pair["cosine"] > FACT_DEDUP_COSINE_THRESHOLD


def test_detect_candidates_below_threshold_no_pair():
    """Cosine < threshold implies no pair. Keeps \"主人喜欢猫\" / \"主人讨厌猫\"
    style polarity flips out of the queue (they ride opposite halves
    of the embedding space ≈0.78 in practice)."""  # noqa: DOCSTRING_CJK
    a_vec = [1.0, 0.0, 0.0]
    b_vec = [0.0, 1.0, 0.0]
    facts = [
        _fact("f1", "主人喜欢猫", embedding=a_vec),
        _fact("f2", "主人讨厌猫", embedding=b_vec),
    ]
    assert FactDedupResolver.detect_candidates(facts) == []


@pytest.mark.asyncio
async def test_group_participants_share_only_their_groups_arbitration_domain(
    tmp_path,
):
    """Different speakers in one group can conflict, but groups stay isolated."""
    from memory.scopes import MemorySubject

    same_group_a = MemorySubject.group_participant("qq", "7788", "1001")
    same_group_b = MemorySubject.group_participant("qq", "7788", "2002")
    other_group = MemorySubject.group_participant("qq", "8899", "3003")
    rows = [
        {
            **_fact("a", "小明喜欢猫", entity="group_participant",
                    embedding=[1.0, 0.0]),
            **same_group_a.as_entry_fields(),
        },
        {
            **_fact("b", "小明不喜欢猫", entity="group_participant",
                    embedding=[0.99, 0.05]),
            **same_group_b.as_entry_fields(),
        },
        {
            **_fact("c", "小明不喜欢猫", entity="group_participant",
                    embedding=[0.99, 0.05]),
            **other_group.as_entry_fields(),
        },
    ]
    rows[0].update(speaker_id="qq:1001", speaker_trust=0.2)
    rows[1].update(speaker_id="qq:2002", speaker_trust=0.8)
    rows[2].update(speaker_id="qq:3003", speaker_trust=0.8)

    pairs = FactDedupResolver.detect_candidates(rows, only_for_ids={
        ("a", same_group_a.kind, same_group_a.subject_id, same_group_a.scope),
    })
    assert [(pair["candidate_id"], pair["existing_id"]) for pair in pairs] == [
        ("a", "b"),
    ]
    assert pairs[0]["subject_key"] == "@group_participant_arbitration:qq:7788"
    assert pairs[0]["scope"] == pairs[0]["subject_key"]

    fs, resolver = _install_resolver(str(tmp_path))
    await _seed_facts(fs, "Neko", rows)
    assert await resolver.aenqueue_candidates("Neko", pairs) == 1
    model = _make_llm_mock([{"index": 0, "action": "replace"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model), \
            patch("memory.facts.logger.info") as log_info:
        assert await resolver.aresolve("Neko") == 1
    assert any(
        "仲裁归档 fact=a" in str(call.args[0])
        and "superseded_by=b" in str(call.args[0])
        for call in log_info.call_args_list
    )
    active = await fs.aload_facts("Neko")
    assert {row["id"] for row in active} == {"b", "c"}
    survivor = next(row for row in active if row["id"] == "b")
    assert survivor["speaker_id"] == "qq:2002"
    assert survivor["speaker_trust"] == pytest.approx(0.8)


def test_detect_candidates_distinguishes_same_id_across_participant_scopes():
    from memory.scopes import MemorySubject

    first = MemorySubject.group_participant("qq", "7788", "1001")
    second = MemorySubject.group_participant("qq", "7788", "2002")
    rows = [
        {
            **_fact("shared", "成员甲喜欢猫", entity="group_participant",
                    embedding=[1.0, 0.0]),
            **first.as_entry_fields(),
        },
        {
            **_fact("shared", "成员甲不喜欢猫", entity="group_participant",
                    embedding=[1.0, 0.0]),
            **second.as_entry_fields(),
        },
    ]
    fresh = {
        ("shared", first.kind, first.subject_id, first.scope),
        ("shared", second.kind, second.subject_id, second.scope),
    }

    pairs = FactDedupResolver.detect_candidates(rows, only_for_ids=fresh)

    assert len(pairs) == 1
    assert pairs[0]["candidate_subject_id"] == second.subject_id
    assert pairs[0]["existing_subject_id"] == first.subject_id


@pytest.mark.asyncio
async def test_group_participant_paraphrases_stay_in_each_participant_scope(
    tmp_path,
):
    from memory.scopes import MemorySubject

    first = MemorySubject.group_participant("qq", "7788", "1001")
    second = MemorySubject.group_participant("qq", "7788", "2002")
    rows = [
        {
            **_fact("a", "小明喜欢猫", entity="group_participant",
                    embedding=[1.0, 0.0]),
            **first.as_entry_fields(),
        },
        {
            **_fact("b", "小明喜欢猫", entity="group_participant",
                    embedding=[0.99, 0.05]),
            **second.as_entry_fields(),
        },
    ]
    pair = {
        "candidate_id": "a", "existing_id": "b",
        "candidate_subject_kind": first.kind,
        "candidate_subject_id": first.subject_id,
        "candidate_scope": first.scope,
        "existing_subject_kind": second.kind,
        "existing_subject_id": second.subject_id,
        "existing_scope": second.scope,
        "entity": "group_participant",
        "subject_key": "@group_participant_arbitration:qq:7788",
        "scope": "@group_participant_arbitration:qq:7788",
        "cosine": 0.99,
    }

    assert FactDedupResolver.detect_candidates(rows, only_for_ids={
        ("a", first.kind, first.subject_id, first.scope),
    }) == []

    fs, resolver = _install_resolver(str(tmp_path))
    await _seed_facts(fs, "Neko", rows)
    assert await resolver.aenqueue_candidates("Neko", [pair]) == 0

    # Upgrade safety: consume an already-persisted invalid pair without
    # exposing the two participants' texts to the LLM.
    assert await resolver._asave_pending("Neko", [pair])
    llm_factory = AsyncMock()
    with patch("utils.llm_client.create_chat_llm_async", llm_factory):
        assert await resolver.aresolve("Neko") == 0
    llm_factory.assert_not_awaited()
    assert await resolver.aload_pending("Neko") == []


def test_detect_candidates_respects_entity_scope():
    """master + relationship entries don't collide even with identical
    embeddings — cross-entity dedup is too risky to defer to vectors."""
    same_vec = [1.0, 0.0, 0.0]
    facts = [
        _fact("f1", "主人喜欢猫", entity="master", embedding=same_vec),
        _fact("f2", "他们关系融洽", entity="relationship", embedding=same_vec),
    ]
    assert FactDedupResolver.detect_candidates(facts) == []


def test_detect_candidates_skips_absorbed_existing():
    """An absorbed fact has already been folded into a reflection; we
    don't want to resurrect it via a paraphrase merge."""
    same_vec = [1.0, 0.0, 0.0]
    facts = [
        _fact("f1", "新表述", embedding=same_vec),
        _fact("f2", "旧表述", embedding=same_vec, absorbed=True),
    ]
    assert FactDedupResolver.detect_candidates(facts) == []


def test_detect_candidates_skips_self():
    """A row never collides with itself (cosine = 1 trivially)."""
    facts = [_fact("f1", "x", embedding=[1.0, 0.0])]
    assert FactDedupResolver.detect_candidates(facts) == []


def test_detect_candidates_skips_when_model_id_differs():
    """During a backfill that flips embedding_dim or quantization, two
    rows transiently coexist with vectors from different
    embedding_model_ids. Comparing them via cosine_similarity would
    either crash on dim mismatch or — more insidiously — produce a
    numerically valid but semantically incomparable score, falsely
    flagging the pair (CodeRabbit PR-956 Major). detect_candidates
    must skip cross-model_id sibs and let the next sweep retry once
    backfill catches up."""
    same_vec = [1.0, 0.0, 0.0]
    f1 = _fact("f1", "x", embedding=same_vec)
    f2 = _fact("f2", "y", embedding=same_vec)
    # Force a model_id mismatch — emulates one row reembedded under a
    # new config while the other still has the legacy vector.
    f2["embedding_model_id"] = "local-text-retrieval-v1-256d-fp32"
    assert FactDedupResolver.detect_candidates([f1, f2]) == []


def test_detect_candidates_skips_when_candidate_lacks_model_id():
    """A row whose embedding triple is half-stamped (vector but no
    model_id, e.g. legacy data before P2 schema add) is still
    invalid for cosine — no anchor for the alignment check."""
    f1 = _fact("f1", "x", embedding=[1.0, 0.0])
    f2 = _fact("f2", "y", embedding=[1.0, 0.0])
    f1["embedding_model_id"] = None
    assert FactDedupResolver.detect_candidates([f1, f2]) == []


def test_detect_candidates_only_for_ids_filters_candidate_side():
    """only_for_ids constrains the *candidate* (newer) side so the
    worker doesn't repeatedly scan the entire history on every sweep
    — only the rows it just embedded count as candidates."""
    same_vec = [1.0, 0.0, 0.0]
    facts = [
        _fact("f1", "old", embedding=same_vec),
        _fact("f2", "old paraphrase", embedding=same_vec),
        _fact("f3", "new", embedding=same_vec),
    ]
    # Only f3 is "new"; f1/f2 should never appear as candidate side.
    pairs = FactDedupResolver.detect_candidates(
        facts, only_for_ids={"f3"},
    )
    assert all(p["candidate_id"] == "f3" for p in pairs)


def test_detect_candidates_same_batch_pair_keeps_newer_candidate_direction():
    """When two fresh rows in the same batch collide, the queue should
    receive ONE pair, not both (a,b) and (b,a). Without the canonical
    direction guard the LLM's `replace` semantics would degenerate to
    "whichever the outer loop visited first" (CodeRabbit PR-956 Major)."""
    same_vec = [1.0, 0.0, 0.0]
    facts = [
        _fact("alpha", "a", embedding=same_vec),
        _fact("beta", "b", embedding=same_vec),
    ]
    pairs = FactDedupResolver.detect_candidates(
        facts, only_for_ids={"alpha", "beta"},
    )
    assert len(pairs) == 1
    p = pairs[0]
    # Same timestamp: later authored row is candidate, regardless of ID text.
    assert (p["candidate_id"], p["existing_id"]) == ("beta", "alpha")


def test_detect_candidates_same_batch_prefers_created_at_over_id_text():
    same_vec = [1.0, 0.0, 0.0]
    newer = _fact("zzz", "newer", embedding=same_vec)
    older = _fact("aaa", "older", embedding=same_vec)
    newer["created_at"] = "2026-04-25T10:00:01"
    older["created_at"] = "2026-04-25T10:00:00"
    pairs = FactDedupResolver.detect_candidates(
        [newer, older], only_for_ids={"aaa", "zzz"},
    )
    assert [(p["candidate_id"], p["existing_id"]) for p in pairs] == [
        ("zzz", "aaa"),
    ]


def test_detect_candidates_compares_offset_timestamps_as_instants():
    same_vec = [1.0, 0.0, 0.0]
    newer = _fact("newer", "newer", embedding=same_vec)
    older = _fact("older", "older", embedding=same_vec)
    newer["created_at"] = "2026-04-25T03:00:00+00:00"
    older["created_at"] = "2026-04-25T10:00:00+08:00"

    pairs = FactDedupResolver.detect_candidates(
        [newer, older], only_for_ids={"newer", "older"},
    )

    assert [(p["candidate_id"], p["existing_id"]) for p in pairs] == [
        ("newer", "older"),
    ]


@pytest.mark.parametrize("value", [
    "0001-01-01T00:00:00+14:00",
    "9999-12-31T23:59:59-14:00",
])
def test_created_at_instant_rejects_utc_conversion_overflow(value):
    assert _created_at_instant(value) is None


def test_distinct_event_windows_preserves_extreme_explicit_boundary():
    explicit = {
        "created_at": "2026-04-25T10:00:00",
        "event_start_at": "0001-01-01T00:00:00+14:00",
        "event_when_raw": {"start": {"offset": -1, "unit": "year"}},
    }
    undated = {
        "created_at": "2026-04-25T10:00:00",
        "event_start_at": "2026-04-25T10:00:00",
    }

    assert _has_distinct_event_windows(explicit, undated)


def test_detect_candidates_cross_batch_pair_unaffected_by_canonical_guard():
    """The canonical-direction guard only kicks in when BOTH ids are in
    ``only_for_ids``. A fresh row paired with an already-embedded
    sibling must always produce the (fresh, existing) pair regardless
    of lexical order on the ids."""
    same_vec = [1.0, 0.0, 0.0]
    # `zzz` is the fresh one but lexically larger than `aaa`.
    facts = [
        _fact("aaa", "old", embedding=same_vec),
        _fact("zzz", "fresh", embedding=same_vec),
    ]
    pairs = FactDedupResolver.detect_candidates(
        facts, only_for_ids={"zzz"},
    )
    assert len(pairs) == 1
    assert pairs[0]["candidate_id"] == "zzz"
    assert pairs[0]["existing_id"] == "aaa"


@pytest.mark.parametrize("falsey_id", [0, False])
def test_detect_candidates_accepts_falsey_scalar_ids(falsey_id):
    candidate = _fact("candidate", "fresh", embedding=[1.0, 0.0, 0.0])
    candidate["id"] = falsey_id
    existing = _fact("existing", "old", embedding=[1.0, 0.0, 0.0])

    pairs = FactDedupResolver.detect_candidates([candidate, existing])

    assert any(
        type(pair["candidate_id"]) is type(falsey_id)
        and pair["candidate_id"] == falsey_id
        for pair in pairs
    )


def test_detect_candidates_per_fact_limit_caps_collisions():
    """A pathological row near 5 existing rows must not produce 5
    pairs — the cap keeps the queue interpretable."""
    same_vec = [1.0, 0.0, 0.0]
    facts = [_fact("f0", "candidate", embedding=same_vec)]
    for i in range(8):
        facts.append(_fact(f"e{i}", f"existing {i}", embedding=same_vec))
    pairs = FactDedupResolver.detect_candidates(
        facts, only_for_ids={"f0"},
    )
    assert len(pairs) == FACT_DEDUP_PAIRS_PER_NEW


def test_detect_candidates_skips_rows_without_embedding():
    """A row whose embedding hasn't been computed yet can't participate
    — the warmup worker will retry on its next sweep."""
    facts = [
        _fact("f1", "x", embedding=[1.0, 0.0]),
        _fact("f2", "y", embedding=None),
    ]
    assert FactDedupResolver.detect_candidates(facts) == []


# ── aenqueue_candidates ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_aenqueue_candidates_appends_and_persists(tmp_path):
    """Append round-trips through atomic_write_json + read_json so
    crash-recovery works (queue file IS the source of truth)."""
    _, resolver = _install_resolver(str(tmp_path))
    appended = await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "f1", "existing_id": "f2",
        "candidate_text": "a", "existing_text": "b",
        "entity": "master", "cosine": 0.91,
    }])
    assert appended == 1
    pending = await resolver.aload_pending("小天")
    assert len(pending) == 1
    assert pending[0]["candidate_id"] == "f1"
    assert pending[0]["cosine"] == pytest.approx(0.91)
    assert pending[0]["queued_at"]


@pytest.mark.asyncio
async def test_aenqueue_scoped_numeric_ids_use_typed_identity(tmp_path):
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    subject = MemorySubject.group_chat("qq", "7788")
    fields = subject.as_entry_fields()
    candidate = {**_fact("numeric-1", "numeric candidate"), **fields}
    existing = {**_fact("numeric-2", "numeric existing"), **fields}
    candidate["id"] = 1
    existing["id"] = 2
    await _seed_facts(fs, "小天", [
        candidate, existing,
    ])
    pair = {
        "candidate_id": 1,
        "existing_id": 2,
        "subject_key": subject.key,
        "scope": subject.scope,
        "cosine": 0.99,
    }
    for side in ("candidate", "existing"):
        pair.update({
            f"{side}_subject_kind": subject.kind,
            f"{side}_subject_id": subject.subject_id,
            f"{side}_scope": subject.scope,
        })

    assert await resolver.aenqueue_candidates("小天", [pair]) == 1
    pending = await resolver.aload_pending("小天")
    assert [(row["candidate_id"], row["existing_id"]) for row in pending] == [
        (1, 2),
    ]


@pytest.mark.asyncio
async def test_aenqueue_dedups_same_pair_across_calls(tmp_path):
    """Re-enqueue of the same (candidate_id, existing_id) pair must
    no-op — otherwise an oscillating worker (re-embed under new
    model_id) would grow the queue unboundedly with duplicates."""
    _, resolver = _install_resolver(str(tmp_path))
    pair = {
        "candidate_id": "f1", "existing_id": "f2",
        "candidate_text": "a", "existing_text": "b",
        "entity": "master", "cosine": 0.91,
    }
    await resolver.aenqueue_candidates("小天", [pair])
    appended2 = await resolver.aenqueue_candidates("小天", [pair])
    assert appended2 == 0
    pending = await resolver.aload_pending("小天")
    assert len(pending) == 1


@pytest.mark.asyncio
async def test_aenqueue_skips_rows_with_missing_ids(tmp_path):
    """Defensive: malformed pair (no candidate_id) shouldn't pollute
    the queue or crash."""
    _, resolver = _install_resolver(str(tmp_path))
    appended = await resolver.aenqueue_candidates("小天", [
        {"candidate_id": None, "existing_id": "f2"},
        {"candidate_id": "f1", "existing_id": None},
    ])
    assert appended == 0
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_scoped_forget_purges_pending_text_and_rejects_stale_enqueue(
    tmp_path,
):
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    target = MemorySubject.participant("qq", "1001")
    other = MemorySubject.participant("qq", "1002")
    target_rows = [
        {**_fact("t1", "forgotten one"), **target.as_entry_fields()},
        {**_fact("t2", "forgotten two"), **target.as_entry_fields()},
    ]
    other_rows = [
        {**_fact("o1", "keep one"), **other.as_entry_fields()},
        {**_fact("o2", "keep two"), **other.as_entry_fields()},
    ]
    await _seed_facts(fs, "小天", target_rows + other_rows)
    target_pair = {
        "candidate_id": "t1", "existing_id": "t2",
        "candidate_text": "forgotten one", "existing_text": "forgotten two",
        "entity": "participant", "subject_key": target.key,
        "scope": target.scope, "cosine": 0.99,
    }
    other_pair = {
        "candidate_id": "o1", "existing_id": "o2",
        "candidate_text": "keep one", "existing_text": "keep two",
        "entity": "participant", "subject_key": other.key,
        "scope": other.scope, "cosine": 0.99,
    }
    assert await resolver.aenqueue_candidates(
        "小天", [target_pair, other_pair],
    ) == 2

    assert await resolver.aforget_subject("小天", target) == {
        "pending_dedup": 1,
    }
    pending = await resolver.aload_pending("小天")
    assert any(
        item.get("candidate_id") == "o1"
        and "candidate_text" not in item
        and "existing_text" not in item
        for item in pending if isinstance(item, dict)
    )
    assert not any(
        item.get("subject_key") == target.key
        and item.get("scope") == target.scope
        for item in pending if isinstance(item, dict)
    )

    # The route's fact tombstone is already open while queue purge and fact
    # deletion are separate awaits. A stale embedding sweep entering in that
    # exact gap must be rejected even though both fact ids are still live.
    await fs.abegin_subject_forget("小天", target)
    assert await resolver.aenqueue_candidates("小天", [target_pair]) == 0
    await fs.aend_subject_forget("小天", target)

    with patch("memory.facts.assert_cloudsave_writable"):
        await fs.aforget_subject("小天", target)
    assert await resolver.aenqueue_candidates("小天", [target_pair]) == 0


@pytest.mark.asyncio
async def test_participant_arbitration_uses_real_subject_forget_gate(tmp_path):
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    target = MemorySubject.group_participant("qq", "7788", "1001")
    other = MemorySubject.group_participant("qq", "7788", "2002")
    rows = [
        {
            **_fact("t1", "成员甲喜欢猫", entity="group_participant",
                    embedding=[1.0, 0.0]),
            **target.as_entry_fields(),
        },
        {
            **_fact("o1", "成员甲不喜欢猫", entity="group_participant",
                    embedding=[0.99, 0.05]),
            **other.as_entry_fields(),
        },
    ]
    await _seed_facts(fs, "小天", rows)
    pairs = FactDedupResolver.detect_candidates(rows, only_for_ids={"t1"})
    assert pairs[0]["subject_key"].startswith(
        "@group_participant_arbitration:",
    )

    await fs.abegin_subject_forget("小天", target)
    assert await resolver.aenqueue_candidates("小天", pairs) == 0
    await fs.aend_subject_forget("小天", target)

    assert await resolver.aenqueue_candidates("小天", pairs) == 1
    await fs.abegin_subject_forget("小天", target)
    llm_factory = MagicMock()
    with patch("utils.llm_client.create_chat_llm", llm_factory):
        assert await resolver.aresolve("小天") == 0
    llm_factory.assert_not_called()
    assert await resolver.aload_pending("小天") == []
    await fs.aend_subject_forget("小天", target)


@pytest.mark.asyncio
async def test_scoped_forget_purges_legacy_archive_only_dedup_rows(tmp_path):
    from pathlib import Path

    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    target = MemorySubject.participant("qq", "1001")
    other = MemorySubject.participant("qq", "1002")
    await _seed_facts(fs, "小天", [
        {**_fact("o1", "keep one"), **other.as_entry_fields()},
        {**_fact("o2", "keep two"), **other.as_entry_fields()},
    ])
    archive_path = Path(fs._facts_archive_path("小天"))
    archive_path.write_text(json.dumps([
        {**_fact("t1", "forgotten one"), **target.as_entry_fields()},
        {**_fact("t2", "forgotten two"), **target.as_entry_fields()},
    ], ensure_ascii=False), encoding="utf-8")
    legacy_target_pair = {
        "candidate_id": "t1", "existing_id": "t2",
        "candidate_text": "forgotten one", "existing_text": "forgotten two",
        "entity": "participant", "cosine": 0.99,
    }
    other_pair = {
        "candidate_id": "o1", "existing_id": "o2",
        "candidate_text": "keep one", "existing_text": "keep two",
        "entity": "participant", "subject_key": other.key,
        "scope": other.scope, "cosine": 0.99,
    }
    assert await resolver._asave_pending(
        "小天", [legacy_target_pair, other_pair],
    )

    assert await resolver.aforget_subject("小天", target) == {
        "pending_dedup": 1,
    }
    expected_other = dict(other_pair)
    expected_other.pop("candidate_text")
    expected_other.pop("existing_text")
    assert await resolver.aload_pending("小天") == [expected_other]


# ── aresolve: action handling ────────────────────────────────────────


async def _seed_facts(fs, name: str, facts: list[dict]) -> None:
    """Write facts straight to the in-memory store and flush to disk."""
    fs._facts[name] = list(facts)
    await fs.asave_facts(name)


@pytest.mark.asyncio
async def test_aresolve_merge_drops_candidate_and_bumps_importance(tmp_path):
    """merge ⇒ keep existing, drop candidate, importance += 1 (capped at 10),
    candidate id appended to existing.merged_from_ids."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "对猫咪很感兴趣", embedding=[1.0, 0.0])
    existing = _fact("e1", "主人喜欢猫", embedding=[0.99, 0.05], importance=4)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": cand["text"], "existing_text": existing["text"],
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == 1
    facts = await fs.aload_facts("小天")
    ids = {f["id"] for f in facts}
    assert ids == {"e1"}  # candidate removed
    survivor = next(f for f in facts if f["id"] == "e1")
    assert survivor["importance"] == 5  # 4 + 1
    assert "c1" in (survivor.get("merged_from_ids") or [])
    assert "speaker_provenance_mixed" not in survivor
    # Queue is empty after resolve.
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aresolve_merge_folds_speaker_provenance(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "paraphrase", embedding=[1.0, 0.0])
    cand.update(speaker_id="qq:1001", speaker_trust=0.3)
    existing = _fact("e1", "original", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:1001", speaker_trust=0.8)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": cand["text"], "existing_text": existing["text"],
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        assert await resolver.aresolve("小天") == 1
    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["speaker_id"] == "qq:1001"
    assert survivor["speaker_trust"] == pytest.approx(0.3)


@pytest.mark.asyncio
async def test_aresolve_merge_marks_mixed_speaker_provenance(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "paraphrase", embedding=[1.0, 0.0])
    cand.update(speaker_id="qq:2002", speaker_trust=0.9)
    existing = _fact("e1", "original", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:1001", speaker_trust=0.3)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": cand["text"], "existing_text": existing["text"],
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        assert await resolver.aresolve("小天") == 1
    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["speaker_provenance_mixed"] is True
    assert "speaker_id" not in survivor
    assert "speaker_trust" not in survivor


@pytest.mark.asyncio
async def test_aresolve_merge_caps_importance_at_ten(tmp_path):
    """A parade of paraphrase merges shouldn't grow importance above
    the documented 1..10 range — same clamp as _apersist_new_facts."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0])
    existing = _fact("e1", "y", embedding=[0.99, 0.05], importance=10)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        await resolver.aresolve("小天")
    survivor = next(f for f in await fs.aload_facts("小天") if f["id"] == "e1")
    assert survivor["importance"] == 10


@pytest.mark.parametrize(
    ("action", "candidate_importance", "existing_importance", "survivor_id", "expected"),
    [
        ("merge", 4, "unknown", "e1", 6),
        ("replace", "unknown", "invalid", "c1", 5),
    ],
)
@pytest.mark.asyncio
async def test_aresolve_parses_malformed_persisted_importance(
    tmp_path,
    action,
    candidate_importance,
    existing_importance,
    survivor_id,
    expected,
):
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact(
        "c1", "new", embedding=[1.0, 0.0],
        importance=candidate_importance,
    )
    existing = _fact(
        "e1", "old", embedding=[0.99, 0.05],
        importance=existing_importance,
    )
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "new", "existing_text": "old",
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": action}])

    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        assert await resolver.aresolve("小天") == 1

    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["id"] == survivor_id
    assert survivor["importance"] == expected


@pytest.mark.asyncio
async def test_aresolve_replace_keeps_candidate_and_carries_provenance(tmp_path):
    """replace ⇒ keep candidate, drop existing. Existing's
    merged_from_ids chain transfers to candidate so we don't lose the
    earlier paraphrase trail."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "新表述", embedding=[1.0, 0.0], importance=6)
    existing = _fact(
        "e1", "旧表述", embedding=[0.99, 0.05], importance=4,
        merged_from_ids=["older_id"],
    )
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "新表述", "existing_text": "旧表述",
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "replace"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == 1
    facts = await fs.aload_facts("小天")
    assert {f["id"] for f in facts} == {"c1"}
    survivor = next(f for f in facts if f["id"] == "c1")
    # Importance: max of the two (don't silently demote a strong row)
    assert survivor["importance"] == 6
    chain = set(survivor.get("merged_from_ids") or [])
    assert "older_id" in chain
    assert "e1" in chain


@pytest.mark.asyncio
async def test_aresolve_keep_both_leaves_facts_untouched(tmp_path):
    """keep_both ⇒ both rows survive intact, queue cleared.
    This is the safety-net branch for "high cosine but actually
    different" decisions."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "主人喜欢猫", embedding=[1.0, 0.0], importance=5)
    existing = _fact("e1", "主人讨厌狗", embedding=[0.95, 0.05], importance=3)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": cand["text"], "existing_text": existing["text"],
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "keep_both"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == 1
    facts = await fs.aload_facts("小天")
    assert {f["id"] for f in facts} == {"c1", "e1"}
    # Importance unchanged on both
    assert next(f for f in facts if f["id"] == "c1")["importance"] == 5
    assert next(f for f in facts if f["id"] == "e1")["importance"] == 3
    # Queue is consumed even though no mutation happened
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aresolve_uses_scoped_batch_prompt_locale(tmp_path):
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    subject = MemorySubject.group_chat("qq", "7788")
    cand = _fact("c1", "好", embedding=[1.0, 0.0])
    existing = _fact("e1", "嗯", embedding=[0.99, 0.05])
    cand.update(subject.as_entry_fields())
    existing.update(subject.as_entry_fields())
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1",
        "existing_id": "e1",
        "entity": "master",
        "subject_key": subject.key,
        "scope": subject.scope,
        "cosine": 0.99,
    }])
    observed_subjects = []

    async def resolve_locale(actual_subject):
        observed_subjects.append(actual_subject)
        return "zh-TW"

    fake_llm = _make_llm_mock([{"index": 0, "action": "keep_both"}])
    with patch(
        "utils.llm_client.create_chat_llm_async",
        AsyncMock(return_value=fake_llm),
    ), patch(
        "config.prompts.prompts_memory.get_fact_dedup_prompt",
        return_value="{PAIRS}",
    ) as get_prompt:
        await resolver.aresolve(
            "小天",
            prompt_locale_resolver=resolve_locale,
        )

    assert observed_subjects == [subject]
    get_prompt.assert_called_once_with("zh-TW")


@pytest.mark.asyncio
async def test_aresolve_falls_back_when_scoped_locale_resolver_fails(
    tmp_path, caplog,
):
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    subject = MemorySubject.group_chat("qq", "7788")
    cand = _fact("c1", "好", embedding=[1.0, 0.0])
    existing = _fact("e1", "嗯", embedding=[0.99, 0.05])
    cand.update(subject.as_entry_fields())
    existing.update(subject.as_entry_fields())
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1",
        "existing_id": "e1",
        "entity": "master",
        "subject_key": subject.key,
        "scope": subject.scope,
        "cosine": 0.99,
    }])

    async def fail_locale(_subject):
        raise UnicodeDecodeError("utf-8", b"x", 0, 1, "invalid")

    fake_llm = _make_llm_mock([{"index": 0, "action": "keep_both"}])
    with patch(
        "utils.language_utils.get_global_language_full",
        return_value="zh-TW",
    ), patch(
        "utils.llm_client.create_chat_llm_async",
        AsyncMock(return_value=fake_llm),
    ), patch(
        "config.prompts.prompts_memory.get_fact_dedup_prompt",
        return_value="{PAIRS}",
    ) as get_prompt:
        resolved = await resolver.aresolve(
            "小天",
            prompt_locale_resolver=fail_locale,
        )

    assert resolved == 1
    get_prompt.assert_called_once_with("zh-TW")
    assert "scoped prompt locale" in caplog.text
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aresolve_reciprocal_pair_does_not_delete_both(tmp_path):
    """Codex PR-957 P1: if the LLM emits reciprocal decisions on the
    same two facts (merge for (c1,e1) AND replace for (e1,c1)) in one
    batch, a naive removal pass would drop BOTH rows. The defensive
    guard must keep the first decision and skip the second."""
    fs, resolver = _install_resolver(str(tmp_path))
    a = _fact("c1", "x", embedding=[1.0, 0.0])
    b = _fact("e1", "y", embedding=[0.99, 0.05])
    await _seed_facts(fs, "小天", [a, b])
    await resolver.aenqueue_candidates("小天", [
        {
            "candidate_id": "c1", "existing_id": "e1",
            "candidate_text": "x", "existing_text": "y",
            "entity": "master", "cosine": 0.99,
        },
        {
            "candidate_id": "e1", "existing_id": "c1",
            "candidate_text": "y", "existing_text": "x",
            "entity": "master", "cosine": 0.99,
        },
    ])
    # First decision: merge (c1, e1) → drop c1, keep e1.
    # Second decision: replace (e1, c1) — would drop e1 + keep c1
    # if applied naively. With the guard, it must skip (because c1
    # is already in ids_to_remove from the first decision).
    fake_llm = _make_llm_mock([
        {"index": 0, "action": "merge"},
        {"index": 1, "action": "replace"},
    ])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        await resolver.aresolve("小天")
    facts = await fs.aload_facts("小天")
    # First-decision-wins: merge(c1,e1) ran ⇒ c1 is dropped, e1 keeps
    # provenance to c1 + importance bump.  The second decision
    # (replace(e1,c1)) is silently skipped via the reciprocal guard
    # because c1 is already in ids_to_remove.  Asserting only "≥1
    # survivor" would also accept "wrong row deleted" or "both kept",
    # neither of which matches the documented contract (CodeRabbit
    # PR-956 Minor).
    assert {f["id"] for f in facts} == {"e1"}
    survivor = next(f for f in facts if f["id"] == "e1")
    assert "c1" in (survivor.get("merged_from_ids") or [])
    # importance bumped from default 5 → 6 (capped at 10 elsewhere).
    assert survivor["importance"] == 6


@pytest.mark.asyncio
async def test_aresolve_unknown_action_preserves_queue_for_retry(tmp_path):
    """CodeRabbit PR-957 Major: an LLM that returns an action outside
    the {merge, replace, keep_both} whitelist (case mismatch, trailing
    whitespace, localised synonym, hallucinated word) used to fall
    into the keep_both branch AND get cleared from the queue, silently
    losing the arbitration. The fix: strict whitelist + queue
    preservation so the next round gets a fresh chance."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0])
    existing = _fact("e1", "y", embedding=[0.99, 0.05], importance=4)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])
    # LLM returns "MERGE" (uppercase) instead of "merge" — the strict
    # whitelist+normalise lets this through (we lowercase + strip), but
    # genuine garbage like "FOOBAR" must NOT be silently consumed.
    fake_llm = _make_llm_mock([{"index": 0, "action": "FOOBAR"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        resolved = await resolver.aresolve("小天")
    # No mutation applied — both rows survive intact, importance unchanged.
    facts = await fs.aload_facts("小天")
    assert {f["id"] for f in facts} == {"c1", "e1"}
    assert next(f for f in facts if f["id"] == "e1")["importance"] == 4
    # Queue entry MUST still be there for the next round to retry.
    pending = await resolver.aload_pending("小天")
    assert len(pending) == 1
    assert (pending[0]["candidate_id"], pending[0]["existing_id"]) == ("c1", "e1")
    # `applied` count is 0 — nothing was actually decided.
    assert resolved == 0


@pytest.mark.asyncio
async def test_aresolve_dedupes_repeated_pair_from_llm(tmp_path):
    """Small models occasionally emit the same pair twice with conflicting
    actions. Without a same-pair guard, the second decision overwrote
    the first — e.g. ``keep_both`` then ``merge`` would still drop the
    candidate, despite the first arbitration explicitly preserving it.
    Only the first decision is honoured (CodeRabbit PR-956 Major)."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0], importance=5)
    existing = _fact("e1", "y", embedding=[0.99, 0.05], importance=5)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])
    # LLM hallucinates two decisions for the same (c1,e1) pair: a
    # benign keep_both first, then a destructive merge. Without the
    # guard, the merge would still drop c1 even though keep_both
    # already resolved the pair.
    fake_llm = _make_llm_mock([
        {"index": 0, "action": "keep_both"},
        {"index": 0, "action": "merge"},
    ])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        await resolver.aresolve("小天")
    facts = await fs.aload_facts("小天")
    # Both rows survive — merge from the duplicated decision was ignored.
    assert {f["id"] for f in facts} == {"c1", "e1"}
    # Importance unchanged (no merge applied).
    assert next(f for f in facts if f["id"] == "e1")["importance"] == 5
    # Queue entry consumed exactly once.
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aresolve_normalises_case_and_whitespace_in_action(tmp_path):
    """The whitelist accepts a tiny normalisation grace margin
    (lowercase + strip) so a model that emits "MERGE" or "merge "
    isn't rejected for trivial formatting. Exercises the contract
    documented in `_VALID_ACTIONS`."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0])
    existing = _fact("e1", "y", embedding=[0.99, 0.05], importance=4)
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])
    # "  MERGE  " — extra whitespace + uppercase should normalise to "merge"
    fake_llm = _make_llm_mock([{"index": 0, "action": "  MERGE  "}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == 1
    facts = await fs.aload_facts("小天")
    assert {f["id"] for f in facts} == {"e1"}  # candidate dropped per merge
    assert next(f for f in facts if f["id"] == "e1")["importance"] == 5
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aresolve_skips_decision_for_disappeared_row(tmp_path):
    """If a fact in the queue has been deleted between enqueue and
    resolve (e.g. concurrent absorbed-archive sweep), the decision
    silently no-ops — better than crashing the whole batch."""
    fs, resolver = _install_resolver(str(tmp_path))
    # Only the existing survives; candidate "c1" is absent from disk.
    existing = _fact("e1", "x", embedding=[1.0, 0.0], importance=5)
    await _seed_facts(fs, "小天", [existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "x",
        "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        # Resolved count is 0 because the merge couldn't apply (cand missing).
        resolved = await resolver.aresolve("小天")
    assert resolved == 0
    survivor = next(f for f in await fs.aload_facts("小天") if f["id"] == "e1")
    assert survivor["importance"] == 5  # untouched
    # Queue entry IS still removed — staleness shouldn't keep it
    # blocking the next batch.
    pending = await resolver.aload_pending("小天")
    assert all(p["candidate_id"] != "c1" for p in pending)


# ── aresolve: failure modes ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_aresolve_llm_failure_preserves_queue(tmp_path):
    """LLM call raises ⇒ queue is intact for the next tick. Losing
    pending dedup work is worse than skipping a round."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0])
    existing = _fact("e1", "y", embedding=[0.99, 0.05])
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])

    class _BoomLLM:
        async def ainvoke(self, *_a, **_k):
            raise RuntimeError("simulated network failure")

        async def aclose(self):
            return None

    with patch("utils.llm_client.create_chat_llm", return_value=_BoomLLM()):
        resolved = await resolver.aresolve("小天")
    assert resolved == 0
    # Both facts still present, queue still has the pair.
    assert {f["id"] for f in await fs.aload_facts("小天")} == {"c1", "e1"}
    pending = await resolver.aload_pending("小天")
    assert len(pending) == 1


@pytest.mark.asyncio
async def test_aresolve_empty_queue_is_noop(tmp_path):
    """No pending pairs ⇒ early-out without an LLM call. Critical for
    the idle loop to be cheap when nothing's queued."""
    fs, resolver = _install_resolver(str(tmp_path))

    # Patch create_chat_llm to a mock that records calls; assert it's
    # never invoked because aresolve must early-out before calling.
    create_llm = MagicMock()
    with patch("utils.llm_client.create_chat_llm", create_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == 0
    assert create_llm.call_count == 0


def test_fact_dedup_prompt_has_all_five_locales_with_placeholders():
    """The prompt is sent to a multilingual model — all five locales
    must be present and each must include both placeholders the
    resolver substitutes (PAIRS, COUNT). A missing locale would silently
    fall back to zh via _loc; a missing placeholder would let the LLM
    see literal {PAIRS} / {COUNT} text and produce garbage."""
    from config.prompts.prompts_memory import FACT_DEDUP_PROMPT, get_fact_dedup_prompt
    expected_locales = {"zh", "en", "ja", "ko", "ru"}
    assert set(FACT_DEDUP_PROMPT.keys()) >= expected_locales
    for lang in expected_locales:
        rendered = (
            get_fact_dedup_prompt(lang)
            .replace("{PAIRS}", "X")
            .replace("{COUNT}", "1")
        )
        # No leftover unsubstituted placeholders.
        assert "{PAIRS}" not in rendered, lang
        assert "{COUNT}" not in rendered, lang


@pytest.mark.asyncio
async def test_aresolve_batch_limit_caps_in_flight_pairs(tmp_path):
    """Resolve only processes BATCH_LIMIT items per call so the LLM
    prompt stays within sane bounds; remainder waits for next tick."""
    fs, resolver = _install_resolver(str(tmp_path))
    facts = []
    pending_pairs = []
    for i in range(FACT_DEDUP_BATCH_LIMIT + 5):
        facts.append(_fact(f"c{i}", f"cand {i}", embedding=[1.0, 0.0]))
        facts.append(_fact(f"e{i}", f"exist {i}", embedding=[1.0, 0.0]))
        pending_pairs.append({
            "candidate_id": f"c{i}", "existing_id": f"e{i}",
            "candidate_text": "x", "existing_text": "y",
            "entity": "master", "cosine": 0.99,
        })
    await _seed_facts(fs, "小天", facts)
    await resolver.aenqueue_candidates("小天", pending_pairs)
    # LLM responds keep_both for every batch item — easiest
    # decision with no facts.json mutations to assert against.
    response = [
        {"index": i, "action": "keep_both"}
        for i in range(FACT_DEDUP_BATCH_LIMIT)
    ]
    fake_llm = _make_llm_mock(response)
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == FACT_DEDUP_BATCH_LIMIT
    pending = await resolver.aload_pending("小天")
    assert len(pending) == 5  # remaining queued pairs

    # Second tick clears the rest.
    response2 = [
        {"index": i, "action": "keep_both"} for i in range(5)
    ]
    fake_llm2 = _make_llm_mock(response2)
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm2):
        resolved2 = await resolver.aresolve("小天")
    assert resolved2 == 5
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aenqueue_returns_zero_in_maintenance_mode(tmp_path):
    """When cloudsave is in maintenance mode `_asave_pending` skips the
    write, so reporting `appended` to the worker would mark the pairs
    as durable — but they only live in this process's heap and are
    lost on restart. `aenqueue_candidates` must collapse the return
    to 0 so the worker treats the maintenance window as "no progress"
    rather than silently dropping work (CodeRabbit PR-956 Major)."""
    from utils.cloudsave_runtime import MaintenanceModeError
    fs, resolver = _install_resolver(str(tmp_path))

    def _raise_maintenance(*_a, **_k):
        raise MaintenanceModeError("read_only", operation="save", target="x")
    with patch(
        "memory.fact_dedup.assert_cloudsave_writable",
        side_effect=_raise_maintenance,
    ):
        appended = await resolver.aenqueue_candidates("小天", [{
            "candidate_id": "c1", "existing_id": "e1",
            "candidate_text": "x", "existing_text": "y",
            "entity": "master", "cosine": 0.99,
        }])
    assert appended == 0
    # And the queue file genuinely didn't land on disk — `aload_pending`
    # is empty, not "appended-but-not-saved".
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
async def test_aresolve_returns_zero_when_queue_save_fails_in_maintenance(tmp_path):
    """Symmetric to enqueue: if facts.json was written but the queue
    cleanup is skipped, returning `applied` would convince the worker
    to re-enter ACTIVE_INTERVAL drumming on the same maintenance
    window. Returning 0 routes through the longer POLL_INTERVAL
    backoff, the right cadence for "wait for maintenance to clear"
    (CodeRabbit PR-956 Major)."""
    from utils.cloudsave_runtime import MaintenanceModeError
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0])
    existing = _fact("e1", "y", embedding=[0.99, 0.05], importance=4)
    await _seed_facts(fs, "小天", [cand, existing])
    # Enqueue while writes are still allowed.
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])

    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    # First call (during enqueue setup) wasn't patched, so the queue
    # is on disk. Now flip maintenance ON before resolve runs.
    call_count = {"n": 0}

    def _flaky_assert(*_a, **_k):
        # First write inside _aapply_decisions (facts.json) is allowed;
        # the subsequent _asave_pending(remaining) trips maintenance.
        # FactStore's write goes through utils.file_utils, not via
        # assert_cloudsave_writable, so we only need to trip the
        # resolver's call site.
        call_count["n"] += 1
        if call_count["n"] >= 1:
            raise MaintenanceModeError("read_only", operation="save", target="x")

    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm), \
            patch("memory.fact_dedup.assert_cloudsave_writable", side_effect=_flaky_assert):
        resolved = await resolver.aresolve("小天")
    assert resolved == 0


@pytest.mark.asyncio
async def test_aapply_decisions_evicts_fact_cache_on_save_failure(tmp_path):
    """Mirror of `asave_persona`'s round-7 contract from PR #936:
    `_aapply_decisions` does `facts[:] = [...]` on the FactStore's
    in-memory list before calling `asave_facts`. If the save raises
    after the mutation, the cache holds the post-mutation state but
    disk does not — the next `aload_facts` would return divergent
    data, and a paraphrase that the LLM said to drop would silently
    resurrect (or vice versa) on whichever side won the race. The
    fix lives in `FactStore.save_facts` itself: any exception now
    evicts `_facts[name]` so the next read pulls fresh from disk
    (CodeRabbit PR-956 Major)."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "x", embedding=[1.0, 0.0])
    existing = _fact("e1", "y", embedding=[0.99, 0.05], importance=4)
    await _seed_facts(fs, "小天", [cand, existing])
    # Enqueue while writes are still allowed.
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "x", "existing_text": "y",
        "entity": "master", "cosine": 0.99,
    }])

    # Patch atomic_write_json (used inside save_facts) to raise on the
    # facts.json write. The pending_dedup write goes through
    # atomic_write_json_async which is a different symbol — the queue
    # save path is unaffected.
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm), \
            patch("memory.facts.atomic_write_json",
                  side_effect=OSError("disk full simulation")):
        with pytest.raises(OSError):
            await resolver.aresolve("小天")

    # Cache was evicted on the failure ⇒ next read goes to disk and
    # returns the *original* state (c1 + e1 both present, importance
    # unchanged). Without eviction, the cache would return the
    # mutated post-merge state with c1 missing and e1.importance=5.
    assert "小天" not in fs._facts
    facts = await fs.aload_facts("小天")
    assert {f["id"] for f in facts} == {"c1", "e1"}
    e1 = next(f for f in facts if f["id"] == "e1")
    assert e1["importance"] == 4  # untouched


@pytest.mark.asyncio
async def test_low_trust_candidate_cannot_replace_high_trust_fact(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明不喜欢猫", embedding=[1.0, 0.0])
    candidate.update(speaker_id="qq:1001", speaker_trust=0.3)
    existing = _fact("e1", "小明喜欢猫", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:2002", speaker_trust=0.8)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "replace"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1
    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["e1"]
    assert active[0]["speaker_id"] == "qq:2002"
    assert active[0]["speaker_trust"] == pytest.approx(0.8)
    assert active[0]["importance"] == 5
    assert active[0].get("speaker_provenance_mixed") is not True
    assert not (tmp_path / "Neko" / "facts_archive.json").exists()
    archived = _cold_rows(tmp_path / "Neko")
    loser = next(fact for fact in archived if fact["id"] == "c1")
    assert loser["superseded_by"] == "e1"
    assert loser["arbitration_reason"] == "fact_dedup_merge"
    assert loser["text"] == "小明不喜欢猫"
    fs._facts.pop("Neko", None)
    original_load_facts = fs.load_facts

    def _load_only_before_lock(name):
        assert not fs._get_lock(name).locked()
        return original_load_facts(name)

    fs.load_facts = _load_only_before_lock
    # Restoring goes through cold storage: a copy under a new id, the cold row stays.
    [back] = await fs.arestore_cold_facts("Neko", lambda row: row["id"] == "c1")
    assert back["restored_from"] == "c1" and back["text"] == "小明不喜欢猫"
    assert {fact["id"] for fact in await fs.aload_facts("Neko")} == {back["id"], "e1"}
    assert [fact["id"] for fact in _cold_rows(tmp_path / "Neko")] == ["c1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate_speaker", ["QQ:1001", "legacy-user"])
async def test_invalid_or_same_canonical_speaker_cannot_drive_trust_arbitration(
    tmp_path, candidate_speaker,
):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明不喜欢猫", embedding=[1.0, 0.0])
    candidate.update(speaker_id=candidate_speaker, speaker_trust=0.3)
    existing = _fact("e1", "小明喜欢猫", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:1001", speaker_trust=0.8)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "replace"}])

    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1

    assert [fact["id"] for fact in await fs.aload_facts("Neko")] == ["c1"]


@pytest.mark.asyncio
async def test_arbitration_archive_preserves_non_dict_legacy_rows(tmp_path):
    fs, _resolver = _install_resolver(str(tmp_path))
    await _seed_facts(fs, "Neko", [
        _fact("c1", "loser", embedding=[1.0, 0.0]),
        _fact("e1", "survivor", embedding=[0.99, 0.05]),
    ])
    fs._facts["Neko"].append("legacy row")

    assert await fs.aarchive_arbitrated_facts(
        "Neko", {"c1": {"reason": "mutation_guard"}},
    ) == 1
    active = await fs.aload_facts("Neko")
    assert "legacy row" in active
    assert [row["id"] for row in active if isinstance(row, dict)] == ["e1"]


@pytest.mark.asyncio
async def test_arbitration_archive_preserves_scalar_id_type(tmp_path):
    from memory.scopes import MemorySubject

    fs, _resolver = _install_resolver(str(tmp_path))
    subject = MemorySubject.group_chat("qq", "7788")
    fields = subject.as_entry_fields()
    integer_fact = {
        "id": 1, "text": "integer loser", "created_at": "2026-08-01",
        **fields,
    }
    string_fact = {
        "id": "1", "text": "string survivor", "created_at": "2026-08-01",
        **fields,
    }
    await _seed_facts(fs, "Neko", [integer_fact, string_fact])
    integer_identity = (1, subject.kind, subject.subject_id, subject.scope)

    assert await fs.aarchive_arbitrated_facts(
        "Neko", {integer_identity: {"reason": "typed-id-test"}},
        expected_losers={integer_identity: integer_fact},
    ) == 1
    active = await fs.aload_facts("Neko")
    assert [(fact["id"], fact["text"]) for fact in active] == [
        ("1", "string survivor"),
    ]


@pytest.mark.asyncio
async def test_arbitration_uses_full_identity_for_duplicate_ids_across_scopes(
    tmp_path,
):
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    target_candidate_subject = MemorySubject.group_participant(
        "qq", "target", "1001",
    )
    target_existing_subject = MemorySubject.group_participant(
        "qq", "target", "1002",
    )
    foreign_candidate_subject = MemorySubject.group_participant(
        "qq", "target", "2001",
    )
    foreign_existing_subject = MemorySubject.group_participant(
        "qq", "target", "2002",
    )
    target_candidate = {
        **_fact("c1", "小明不喜欢猫", embedding=[1.0, 0.0]),
        **target_candidate_subject.as_entry_fields(),
    }
    target_existing = {
        **_fact("e1", "小明喜欢猫", embedding=[0.99, 0.05]),
        **target_existing_subject.as_entry_fields(),
    }
    foreign_candidate = {
        **_fact("c1", "小红不喜欢猫", embedding=[1.0, 0.0]),
        **foreign_candidate_subject.as_entry_fields(),
    }
    foreign_existing = {
        **_fact("e1", "小红喜欢猫", embedding=[0.99, 0.05]),
        **foreign_existing_subject.as_entry_fields(),
    }
    await _seed_facts(fs, "Neko", [
        target_candidate, target_existing,
        foreign_candidate, foreign_existing,
    ])
    archive_path = tmp_path / "Neko" / "facts_archive.json"
    archive_path.write_text(json.dumps([{
        **foreign_candidate,
        "arbitration_archived_at": "2026-08-01T00:00:00",
    }]), encoding="utf-8")
    assert await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "group_participant",
        "subject_key": "@group_participant_arbitration:qq:target",
        "scope": "@group_participant_arbitration:qq:target",
        "candidate_subject_kind": target_candidate_subject.kind,
        "candidate_subject_id": target_candidate_subject.subject_id,
        "candidate_scope": target_candidate_subject.scope,
        "existing_subject_kind": target_existing_subject.kind,
        "existing_subject_id": target_existing_subject.subject_id,
        "existing_scope": target_existing_subject.scope,
        "cosine": 0.99,
    }]) == 1

    model = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1

    active = await fs.aload_facts("Neko")
    active_by_subject = {
        (fact["subject_id"], fact["id"]): fact for fact in active
    }
    assert (target_candidate_subject.subject_id, "c1") not in active_by_subject
    assert active_by_subject[
        (target_existing_subject.subject_id, "e1")
    ]["merged_from_ids"] == ["c1"]
    assert active_by_subject[
        (foreign_candidate_subject.subject_id, "c1")
    ]["text"] == "小红不喜欢猫"
    assert active_by_subject[
        (foreign_existing_subject.subject_id, "e1")
    ]["text"] == "小红喜欢猫"
    # The earlier loser still waits in facts_archive.json; the new one went cold.
    archived = json.loads(
        archive_path.read_text(encoding="utf-8")
    ) + _cold_rows(tmp_path / "Neko")
    assert [(fact["subject_id"], fact["id"]) for fact in archived] == [
        (foreign_candidate_subject.subject_id, "c1"),
        (target_candidate_subject.subject_id, "c1"),
    ]


@pytest.mark.asyncio
async def test_high_trust_candidate_overrides_model_merge_and_archives_old(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明喜欢猫", embedding=[1.0, 0.0])
    candidate.update(speaker_id="qq:2002", speaker_trust=0.8)
    existing = _fact(
        "e1", "小明不喜欢猫", embedding=[0.99, 0.05], importance=9,
    )
    existing.update(speaker_id="qq:1001", speaker_trust=0.3)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1
    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["c1"]
    assert active[0]["speaker_id"] == "qq:2002"
    assert active[0]["speaker_trust"] == pytest.approx(0.8)
    assert active[0]["importance"] == 5
    assert active[0].get("speaker_provenance_mixed") is not True
    archived = _cold_rows(tmp_path / "Neko")
    assert next(fact for fact in archived if fact["id"] == "e1")[
        "superseded_by"
    ] == "c1"


@pytest.mark.asyncio
async def test_synthesized_fact_starts_do_not_disable_trust_arbitration(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明不喜欢猫", embedding=[1.0, 0.0])
    candidate.update(
        speaker_id="qq:2002", speaker_trust=0.8,
        created_at="2026-06-01T00:00:00",
        event_start_at="2026-06-01T00:00:00",
        event_end_at=None, event_when_raw=None,
    )
    existing = _fact("e1", "小明喜欢猫", embedding=[0.99, 0.05])
    existing.update(
        speaker_id="qq:1001", speaker_trust=0.3,
        created_at="2026-01-01T00:00:00",
        event_start_at="2026-01-01T00:00:00",
        event_end_at=None, event_when_raw=None,
    )
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "merge"}])

    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1

    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["c1"]


@pytest.mark.asyncio
async def test_trust_does_not_collapse_distinct_temporal_fact_states(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明不喜欢猫", embedding=[1.0, 0.0])
    candidate.update(
        speaker_id="qq:1001",
        speaker_trust=0.3,
        event_start_at="2026-06-01T00:00:00",
        event_end_at=None,
    )
    existing = _fact("e1", "小明喜欢猫", embedding=[0.99, 0.05])
    existing.update(
        speaker_id="qq:2002",
        speaker_trust=0.8,
        event_start_at="2026-01-01T00:00:00",
        event_end_at="2026-01-31T00:00:00",
    )
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "replace"}])

    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1

    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["c1"]
    archived = _cold_rows(tmp_path / "Neko")
    assert next(fact for fact in archived if fact["id"] == "e1")[
        "superseded_by"
    ] == "c1"


@pytest.mark.asyncio
async def test_trust_preserves_bounded_episode_against_undated_state(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明不喜欢猫", embedding=[1.0, 0.0])
    candidate.update(
        speaker_id="qq:1001",
        speaker_trust=0.3,
        event_start_at="2026-06-01T00:00:00",
        event_end_at="2026-06-30T00:00:00",
    )
    existing = _fact("e1", "小明喜欢猫", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:2002", speaker_trust=0.8)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "replace"}])

    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1

    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["c1"]
    archived = _cold_rows(tmp_path / "Neko")
    assert next(fact for fact in archived if fact["id"] == "e1")[
        "superseded_by"
    ] == "c1"


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed_side", ["candidate", "existing"])
async def test_mixed_residual_provenance_cannot_drive_fact_trust_arbitration(
    tmp_path, mixed_side,
):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明喜欢猫", embedding=[1.0, 0.0])
    candidate.update(speaker_id="qq:2002", speaker_trust=0.8)
    existing = _fact("e1", "小明不喜欢猫", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:1001", speaker_trust=0.3)
    {"candidate": candidate, "existing": existing}[mixed_side][
        "speaker_provenance_mixed"
    ] = True
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "merge"}])

    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1

    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["e1"]
    assert active[0]["speaker_provenance_mixed"] is True
    archived = _cold_rows(tmp_path / "Neko")
    assert [fact["id"] for fact in archived] == ["c1"]


@pytest.mark.asyncio
async def test_trust_does_not_override_complementary_replace(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact(
        "c1", "Alice lives in Tokyo near Shibuya", embedding=[1.0, 0.0],
    )
    candidate.update(speaker_id="qq:1001", speaker_trust=0.3)
    existing = _fact("e1", "Alice lives in Tokyo", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:2002", speaker_trust=0.8)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "replace"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1
    active = await fs.aload_facts("Neko")
    assert [fact["id"] for fact in active] == ["c1"]
    assert active[0]["speaker_id"] == "qq:1001"
    assert active[0]["speaker_trust"] == pytest.approx(0.3)
    assert active[0].get("speaker_provenance_mixed") is not True


@pytest.mark.asyncio
async def test_corrupt_archive_aborts_arbitration_without_active_loss(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "candidate", embedding=[1.0, 0.0])
    existing = _fact("e1", "existing", embedding=[0.99, 0.05])
    await _seed_facts(fs, "Neko", [candidate, existing])
    (tmp_path / "Neko" / "facts_archive.json").write_text(
        "not-json", encoding="utf-8",
    )
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        with pytest.raises(RuntimeError, match="facts_archive unreadable"):
            await resolver.aresolve("Neko")
    assert "Neko" not in fs._facts
    active = await fs.aload_facts("Neko")
    assert {fact["id"] for fact in active} == {"c1", "e1"}


@pytest.mark.asyncio
async def test_arbitration_stages_survivor_until_archive_lock(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "candidate", embedding=[1.0, 0.0])
    existing = _fact("e1", "existing", embedding=[0.99, 0.05], importance=4)
    await _seed_facts(fs, "Neko", [candidate, existing])
    (tmp_path / "Neko" / "facts_archive.json").write_text(
        "not-json", encoding="utf-8",
    )
    original_archive = fs.aarchive_arbitrated_facts
    archive_entered = asyncio.Event()
    allow_archive = asyncio.Event()

    async def _paused_archive(name, specs, **kwargs):
        archive_entered.set()
        await allow_archive.wait()
        return await original_archive(name, specs, **kwargs)

    fs.aarchive_arbitrated_facts = _paused_archive
    batch = [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }]
    task = asyncio.create_task(resolver._aapply_decisions(
        "Neko", batch, [{"index": 0, "action": "merge"}],
    ))
    await archive_entered.wait()
    live = await fs.aload_facts("Neko")
    assert next(row for row in live if row["id"] == "e1")["importance"] == 4
    await fs.asave_facts("Neko")
    allow_archive.set()
    with pytest.raises(RuntimeError, match="facts_archive unreadable"):
        await task
    fs._facts.pop("Neko", None)
    durable = await fs.aload_facts("Neko")
    assert next(row for row in durable if row["id"] == "e1")["importance"] == 4


@pytest.mark.asyncio
async def test_concurrent_forget_archive_mismatch_invalidates_mutated_cache(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明喜欢猫", embedding=[1.0, 0.0])
    candidate.update(speaker_id="qq:2002", speaker_trust=0.8)
    existing = _fact("e1", "小明不喜欢猫", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:1001", speaker_trust=0.3)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])

    original_archive = fs.aarchive_arbitrated_facts

    async def _forget_before_archive(name, specs, **kwargs):
        fs._facts[name][:] = [
            fact for fact in fs._facts[name] if fact.get("id") != "e1"
        ]
        return await original_archive(name, specs, **kwargs)

    fs.aarchive_arbitrated_facts = _forget_before_archive
    model = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        with pytest.raises(RuntimeError, match="archive mismatch"):
            await resolver.aresolve("Neko")

    assert "Neko" not in fs._facts
    reloaded = await fs.aload_facts("Neko")
    by_id = {fact["id"]: fact for fact in reloaded}
    assert set(by_id) == {"c1", "e1"}
    assert by_id["e1"]["importance"] == 5
    assert by_id["e1"].get("merged_from_ids") == []


@pytest.mark.asyncio
async def test_concurrent_loser_provenance_drift_aborts_trust_override(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "小明喜欢猫", embedding=[1.0, 0.0])
    candidate.update(speaker_id="qq:2002", speaker_trust=0.8)
    existing = _fact("e1", "小明不喜欢猫", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:1001", speaker_trust=0.3)
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])

    original_archive = fs.aarchive_arbitrated_facts

    async def _reconcile_loser_before_archive(name, specs, **kwargs):
        loser = next(row for row in fs._facts[name] if row.get("id") == "e1")
        loser.pop("speaker_id")
        loser.pop("speaker_trust")
        loser["speaker_provenance_mixed"] = True
        await fs.asave_facts(name)
        return await original_archive(name, specs, **kwargs)

    fs.aarchive_arbitrated_facts = _reconcile_loser_before_archive
    model = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        with pytest.raises(RuntimeError, match="loser mismatch"):
            await resolver.aresolve("Neko")

    reloaded = await fs.aload_facts("Neko")
    by_id = {fact["id"]: fact for fact in reloaded}
    assert set(by_id) == {"c1", "e1"}
    assert by_id["e1"]["speaker_provenance_mixed"] is True
    assert not (tmp_path / "Neko" / "facts_archive.json").exists()


# -- IDs-only queue (privacy boundary: no member-derived raw text in sidecars). --


def _read_queue_file_raw(tmp_path, name: str = "小天") -> str:
    """Read the pending-dedup sidecar as raw text (disk truth, not API)."""
    import os
    path = os.path.join(str(tmp_path), name, "facts_pending_dedup.json")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()


@pytest.mark.asyncio
async def test_queue_file_on_disk_never_contains_fact_text(tmp_path):
    """The privacy contract this PR closes: the sidecar queue must be
    ids-only. Scoped (member-derived) fact text may exist ONLY in
    facts.json — the extraction / dead-letter logs already print just
    domain markers and lengths, and a plaintext copy in the queue file
    undid that. Assert against the RAW file: an implementation that
    strips in memory but persists text would still pass an API-level
    check."""
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    subject = MemorySubject.group_chat("qq", "12345")
    member_text_a = "群成员小明说自己住在幸福路 42 号"
    member_text_b = "小明提到过自己的家庭住址在幸福路"
    a = {**_fact("s1", member_text_a, embedding=[1.0, 0.0]),
         **subject.as_entry_fields()}
    b = {**_fact("s2", member_text_b, embedding=[0.99, 0.05]),
         **subject.as_entry_fields()}
    await _seed_facts(fs, "小天", [a, b])

    pairs = FactDedupResolver.detect_candidates([a, b])
    assert pairs, "sanity: cosine 应产生候选对"
    # detect_candidates returns no text fields itself.
    for p in pairs:
        assert "candidate_text" not in p
        assert "existing_text" not in p
    appended = await resolver.aenqueue_candidates("小天", pairs)
    assert appended >= 1

    raw = _read_queue_file_raw(tmp_path)
    assert "幸福路" not in raw
    assert "candidate_text" not in raw
    assert "existing_text" not in raw
    # Domain identifiers (not content) are allowed: resolve needs them for domain-locked batches.
    assert "group_chat:qq:12345" in raw


@pytest.mark.asyncio
async def test_legacy_plaintext_queue_scrubbed_by_resolve_even_on_llm_failure(tmp_path):
    """Upgrade path: a queue file written by the old schema carries
    plaintext copies. The FIRST resolve tick must scrub them from disk
    — including when the LLM call itself fails (the scrub cannot wait
    for a successful batch, or a poison pair would keep member text on
    disk until dead-letter)."""
    import os
    from utils.file_utils import atomic_write_json

    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "成员甲的敏感发言原文", embedding=[1.0, 0.0])
    existing = _fact("e1", "成员甲的另一句原文", embedding=[0.99, 0.05])
    await _seed_facts(fs, "小天", [cand, existing])
    # Handwrite a legacy-schema queue file, bypassing the new enqueue whitelist.
    legacy_queue = [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "成员甲的敏感发言原文",
        "existing_text": "成员甲的另一句原文",
        "entity": "master", "cosine": 0.99,
        "queued_at": "2026-04-25T10:00:00",
    }]
    qpath = os.path.join(str(tmp_path), "小天", "facts_pending_dedup.json")
    atomic_write_json(qpath, legacy_queue, indent=2, ensure_ascii=False)

    class _BoomLLM:
        async def ainvoke(self, *_a, **_k):
            raise RuntimeError("simulated failure")

        async def aclose(self):
            return None

    with patch("utils.llm_client.create_chat_llm", return_value=_BoomLLM()):
        resolved = await resolver.aresolve("小天")
    assert resolved == 0
    # Pair remains queued (LLM failures use attempt limits), but plaintext is gone from disk.
    pending = await resolver.aload_pending("小天")
    assert len(pending) == 1
    raw = _read_queue_file_raw(tmp_path)
    assert "成员甲" not in raw
    assert "candidate_text" not in raw
    assert "existing_text" not in raw


@pytest.mark.asyncio
async def test_enqueue_persists_scrub_even_when_all_pairs_are_duplicates(tmp_path):
    """coderabbit round-3 Major: when every incoming pair dedups away
    (appended == 0), the scrub of legacy plaintext fields must STILL be
    written back — otherwise member text lingers on disk until the next
    genuine write."""
    import os
    from utils.file_utils import atomic_write_json

    fs, resolver = _install_resolver(str(tmp_path))
    legacy_queue = [{
        "candidate_id": "c1", "existing_id": "e1",
        "candidate_text": "成员乙的明文残留",
        "existing_text": "成员乙的另一句",
        "entity": "master", "cosine": 0.9,
        "queued_at": "2026-04-25T10:00:00",
    }]
    qpath = os.path.join(str(tmp_path), "小天", "facts_pending_dedup.json")
    atomic_write_json(qpath, legacy_queue, indent=2, ensure_ascii=False)

    # The only enqueued pair duplicates an existing entry -> appended == 0.
    appended = await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.9,
    }])
    assert appended == 0
    raw = _read_queue_file_raw(tmp_path)
    assert "成员乙" not in raw
    assert "candidate_text" not in raw


@pytest.mark.asyncio
async def test_resolve_prompt_uses_current_authoritative_text(tmp_path):
    """Texts in the LLM prompt come from facts.json AT RESOLVE TIME,
    not from an enqueue-time copy — a fact edited between enqueue and
    resolve must be arbitrated on its current wording."""
    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "入队时的旧文本", embedding=[1.0, 0.0])
    existing = _fact("e1", "另一条", embedding=[0.99, 0.05])
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    # Rewrite the fact after enqueue and before resolve.
    facts = await fs.aload_facts("小天")
    next(f for f in facts if f["id"] == "c1")["text"] = "EDITED-当前权威文本"
    await fs.asave_facts("小天")

    prompts: list[str] = []
    resp = MagicMock()
    resp.content = json.dumps([{"index": 0, "action": "keep_both"}])

    class _RecordingLLM:
        async def ainvoke(self, prompt, *_a, **_k):
            prompts.append(prompt)
            return resp

        async def aclose(self):
            return None

    with patch("utils.llm_client.create_chat_llm", return_value=_RecordingLLM()):
        resolved = await resolver.aresolve("小天")
    assert resolved == 1
    assert len(prompts) == 1
    assert "EDITED-当前权威文本" in prompts[0]
    assert "入队时的旧文本" not in prompts[0]


@pytest.mark.asyncio
async def test_resolve_detects_locale_from_hydrated_fact_text(tmp_path):
    from utils.language_utils import (
        detect_prompt_language as real_detect_prompt_language,
        language_context,
    )

    fs, resolver = _install_resolver(str(tmp_path))
    cand = _fact("c1", "I love coffee", embedding=[1.0, 0.0])
    existing = _fact("e1", "I enjoy coffee", embedding=[0.99, 0.05])
    await _seed_facts(fs, "小天", [cand, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])

    observed = []
    resp = MagicMock()
    resp.content = json.dumps([{"index": 0, "action": "keep_both"}])

    class _RecordingLLM:
        async def ainvoke(self, _prompt, *_a, **_k):
            return resp

        async def aclose(self):
            return None

    def detect(text, *, default="zh", ui_language):
        selected = real_detect_prompt_language(
            text,
            default=default,
            ui_language=ui_language,
        )
        observed.append((text, ui_language, selected))
        return selected

    with patch(
        "utils.language_utils.detect_prompt_language",
        side_effect=detect,
    ), patch(
        "utils.llm_client.create_chat_llm",
        return_value=_RecordingLLM(),
    ), language_context("zh-TW"):
        resolved = await resolver.aresolve("小天")

    assert resolved == 1
    assert observed == [(
        "I love coffee\nI enjoy coffee",
        "zh-TW",
        "en",
    )]
    raw_queue = _read_queue_file_raw(tmp_path)
    assert "I love coffee" not in raw_queue
    assert "I enjoy coffee" not in raw_queue


@pytest.mark.asyncio
async def test_resolve_dequeues_pair_with_both_rows_missing_without_llm(tmp_path):
    """Both rows gone (merged away / archived) ⇒ the pair is consumed
    via the stale path BEFORE any prompt is assembled — there is no
    text to arbitrate and the entry must not block the queue."""
    fs, resolver = _install_resolver(str(tmp_path))
    await _seed_facts(fs, "小天", [_fact("other", "x", embedding=[1.0, 0.0])])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "gone1", "existing_id": "gone2",
        "entity": "master", "cosine": 0.99,
    }])
    create_llm = MagicMock()
    with patch("utils.llm_client.create_chat_llm", create_llm):
        resolved = await resolver.aresolve("小天")
    assert resolved == 0
    assert create_llm.call_count == 0
    assert await resolver.aload_pending("小天") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("falsey_id", [0, False])
async def test_resolve_finds_falsey_scalar_ids(falsey_id, tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("candidate", "fresh", embedding=[1.0, 0.0, 0.0])
    candidate["id"] = falsey_id
    existing = _fact("existing", "old", embedding=[1.0, 0.0, 0.0])
    await _seed_facts(fs, "小天", [candidate, existing])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": falsey_id,
        "existing_id": "existing",
        "entity": "master",
        "cosine": 1.0,
    }])
    model = _make_llm_mock([{"index": 0, "action": "keep_both"}])

    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("小天") == 1

    assert await resolver.aload_pending("小天") == []


def test_rebind_fact_store_preserves_alocks(tmp_path):
    """/reload swaps FactStore but rebind_fact_store must keep the
    per-character ``_alocks`` dict — otherwise an in-flight aresolve
    on the OLD instance and a fresh aenqueue on the NEW instance would
    take *different* asyncio.Locks while writing the same on-disk
    facts_pending_dedup.json (CodeRabbit PR-956 Major)."""
    fs1, resolver = _install_resolver(str(tmp_path))
    # Materialise a per-character lock the way live code would (lazy +
    # DCL on first acquire).
    lock_before = resolver._get_alock("小天")
    assert "小天" in resolver._alocks

    # Build a second FactStore as if /reload rebuilt the world.
    cm2 = _mock_cm(str(tmp_path))
    with patch("memory.facts.get_config_manager", return_value=cm2):
        from memory.facts import FactStore
        fs2 = FactStore()
        fs2._config_manager = cm2
    resolver.rebind_fact_store(fs2)

    # Same instance, same lock dict, same lock object — that's the
    # whole point: serialisation across reload is preserved.
    assert resolver._fact_store is fs2
    assert resolver._fact_store is not fs1
    assert resolver._get_alock("小天") is lock_before


@pytest.mark.asyncio
async def test_unscored_existing_fact_cannot_invent_a_trust_override(tmp_path):
    fs, resolver = _install_resolver(str(tmp_path))
    candidate = _fact("c1", "candidate", embedding=[1.0, 0.0])
    candidate.update(speaker_id="qq:1001", speaker_trust=0.3)
    existing = _fact("e1", "unscored", embedding=[0.99, 0.05])
    existing.update(speaker_id="qq:2002")
    await _seed_facts(fs, "Neko", [candidate, existing])
    await resolver.aenqueue_candidates("Neko", [{
        "candidate_id": "c1", "existing_id": "e1",
        "entity": "master", "cosine": 0.99,
    }])
    model = _make_llm_mock([{"index": 0, "action": "replace"}])
    with patch("utils.llm_client.create_chat_llm", return_value=model):
        assert await resolver.aresolve("Neko") == 1
    assert [fact["id"] for fact in await fs.aload_facts("Neko")] == ["c1"]


# ── the arbitration prompt lets a stated correction replace the old claim ──

_NEWER_RECORD = {
    "zh": "candidate 是较新的记录",
    "zh-TW": "candidate 是較新的紀錄",
    "en": "The candidate is the newer record",
    "ja": "candidate は新しい方の記録",
    "ko": "candidate는 더 새로운 기록",
    "ru": "candidate — более новая запись",
    "es": "candidate es el registro más reciente",
    "pt": "candidate é o registro mais recente",
}


# Opposite statements with no correction note stay two things.
_OPPOSITES_WITHOUT_A_NOTE = {
    "zh": "没有上面那种说明时按两件不同的事处理",
    "zh-TW": "沒有上面那種說明時按兩件不同的事處理",
    "en": "with no such note are treated as distinct",
    "ja": "上のような注記がなければ別の事柄として扱う",
    "ko": "위와 같은 설명이 없으면 서로 다른 것으로 처리",
    "ru": "без такой пометки считаются разными",
    "es": "sin una nota así se tratan como cosas distintas",
    "pt": "sem uma nota assim são tratados como coisas distintas",
}


@pytest.mark.parametrize("lang", sorted(_NEWER_RECORD))
def test_dedup_prompt_lets_a_stated_correction_replace_the_old_claim(lang):
    """Measured on a real model (PR #3686): without this rule a correction such as
    "no longer drinks coffee (used to)" was mostly judged keep_both against the
    old "likes coffee", so both stayed in memory."""
    from config.prompts.prompts_memory import FACT_DEDUP_PROMPT

    prompt = FACT_DEDUP_PROMPT[lang]
    notes = prompt.split("======以上为候选事实对======", 1)[1]
    rule = next(line for line in notes.splitlines() if _NEWER_RECORD[lang] in line)
    # The rule names the action, and it comes before the advice to keep both when unsure.
    assert "replace" in rule and "existing" in rule
    assert notes.index(rule) < notes.rindex("keep_both")
    assert prompt.count("{PAIRS}") == 1 and prompt.count("{COUNT}") == 1
    # Opposite statements without such a note are still two things: said in so many
    # words, after the rule above, on a line of its own.
    opposites = next(line for line in notes.splitlines() if _OPPOSITES_WITHOUT_A_NOTE[lang] in line)
    assert opposites != rule and notes.index(rule) < notes.index(opposites)
    # And the advice to keep both when unsure is still there, after both.
    assert notes.index(opposites) < notes.index("keep_both", notes.index(opposites))


# ── the record shown as "candidate" is the newer one ─────────────────


def _recording_llm(payload, prompts: list):
    llm = _make_llm_mock(payload)
    answer = llm.ainvoke

    async def _ainvoke(prompt, *args, **kwargs):
        prompts.append(prompt)
        return await answer(prompt, *args, **kwargs)

    llm.ainvoke = _ainvoke
    return llm


async def _queue_late_arrival(tmp_path, *, candidate_created_at):
    """An old claim reaches the queue as the candidate, against a correction written after it."""
    fs, resolver = _install_resolver(str(tmp_path))
    stale = _fact("c1", "主人喜欢喝咖啡", embedding=[1.0, 0.0], importance=4)
    stale["created_at"] = candidate_created_at
    stale["speaker_id"] = "qq:1001"
    correction = _fact("e1", "主人现在不喝咖啡了（以前喜欢喝）", embedding=[0.99, 0.05], importance=6)
    correction["created_at"] = "2026-04-25T10:00:00"
    await _seed_facts(fs, "小天", [stale, correction])
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1", "entity": "master", "cosine": 0.99,
    }])
    return fs, resolver


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, survivor, reason", [
    # Keeping what the model saw as the candidate keeps the newer row, which was queued as existing.
    ("replace", "e1", "fact_dedup_replace"),
    ("merge", "c1", "fact_dedup_merge"),
    ("keep_both", None, None),
])
async def test_aresolve_shows_the_newer_record_as_the_candidate(tmp_path, answer, survivor, reason):
    fs, resolver = await _queue_late_arrival(tmp_path, candidate_created_at="2026-04-01T10:00:00")
    prompts: list[str] = []
    llm = _recording_llm([{"index": 0, "action": answer}], prompts)
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await resolver.aresolve("小天") == 1
    assert "[0] candidate: 主人现在不喝咖啡了（以前喜欢喝） | existing: 主人喜欢喝咖啡 |" in prompts[0]
    active = {fact["id"] for fact in await fs.aload_facts("小天")}
    assert await resolver.aload_pending("小天") == []
    if survivor is None:
        assert active == {"c1", "e1"}
        return
    assert active == {survivor}
    loser = ({"c1", "e1"} - {survivor}).pop()
    archived = _cold_rows(tmp_path / "小天")
    row = next(fact for fact in archived if fact["id"] == loser)
    assert row["superseded_by"] == survivor and row["arbitration_reason"] == reason
    kept = next(fact for fact in await fs.aload_facts("小天") if fact["id"] == survivor)
    assert loser in kept["merged_from_ids"]
    if answer == "replace":
        # A correction replaces: the rejected claim does not corroborate it. Its speaker
        # is not folded into the survivor, and the importance is the larger one, not +1.
        assert kept["importance"] == 6 and "speaker_provenance_mixed" not in kept and "speaker_id" not in kept
    else:
        # A duplicate merges into the older row, as a merge always did.
        assert kept["importance"] == 5 and kept["speaker_provenance_mixed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("created_at", [None, "not a time", "2026-04-25T10:00:00", "2026-05-01T10:00:00"])
async def test_aresolve_keeps_the_queued_roles_unless_the_candidate_is_known_to_be_older(tmp_path, created_at):
    fs, resolver = await _queue_late_arrival(tmp_path, candidate_created_at=created_at)
    prompts: list[str] = []
    llm = _recording_llm([{"index": 0, "action": "replace"}], prompts)
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await resolver.aresolve("小天") == 1
    assert "[0] candidate: 主人喜欢喝咖啡 | existing: 主人现在不喝咖啡了（以前喜欢喝） |" in prompts[0]
    assert {fact["id"] for fact in await fs.aload_facts("小天")} == {"c1"}


@pytest.mark.parametrize(
    "bad_bytes",
    [
        b'{"not": "a list"}',
        b'"just a string"',
        b"null",
        b"true",
        b"42",
        b"{not json",
        b"\xff\xfe\xfd",
    ],
)
def test_fact_store_fails_closed_on_corrupt_or_non_list_facts_file(tmp_path, bad_bytes):
    """load_facts, _load_facts_locked, and save_facts must fail closed without caching [] or overwriting."""
    import os

    fs, _ = _install_resolver(str(tmp_path))
    facts_path = fs._facts_path("小天")
    os.makedirs(os.path.dirname(facts_path), exist_ok=True)
    with open(facts_path, "wb") as handle:
        handle.write(bad_bytes)

    with pytest.raises(RuntimeError):
        fs.load_facts("小天")
    assert "小天" not in fs._facts

    with fs._get_lock("小天"):
        with pytest.raises(RuntimeError):
            fs._load_facts_locked("小天")
    assert "小天" not in fs._facts

    fs._facts["小天"] = [_fact("f1", "new fact")]
    with pytest.raises(RuntimeError):
        fs.save_facts("小天")
    assert "小天" not in fs._facts
    with open(facts_path, "rb") as handle:
        assert handle.read() == bad_bytes


def test_fact_store_fails_closed_on_os_error(tmp_path, monkeypatch):
    """Non-FileNotFoundError OSError must raise RuntimeError in loaders and refuse overwrite in save_facts."""
    import os

    fs, _ = _install_resolver(str(tmp_path))
    facts_path = fs._facts_path("小天")
    os.makedirs(os.path.dirname(facts_path), exist_ok=True)
    original_bytes = b'[{"id": "keep", "text": "important fact"}]'
    with open(facts_path, "wb") as handle:
        handle.write(original_bytes)

    real_open = open

    def _deny_open(file, *args, **kwargs):
        if os.fspath(file) == facts_path:
            raise PermissionError("locked by sync client")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _deny_open)
    with pytest.raises(RuntimeError):
        fs.load_facts("小天")
    assert "小天" not in fs._facts

    fs._facts["小天"] = [_fact("f1", "new fact")]
    with pytest.raises(RuntimeError):
        fs.save_facts("小天")
    assert "小天" not in fs._facts
    monkeypatch.undo()
    with open(facts_path, "rb") as handle:
        assert handle.read() == original_bytes


def test_load_facts_caches_migrated_v1_facts_when_writeback_os_error(tmp_path, monkeypatch):
    """Best-effort v1->v2 migration writeback OSError must not fail readable facts or re-trigger on repeat reads."""
    import os
    from memory import facts as facts_mod

    fs, _ = _install_resolver(str(tmp_path))
    facts_path = fs._facts_path("小天")
    os.makedirs(os.path.dirname(facts_path), exist_ok=True)
    with open(facts_path, "w", encoding="utf-8") as handle:
        json.dump([{"id": "v1-1", "entity": "user", "text": "likes tea"}], handle)

    write_attempts = 0

    def _fail_write(*_args, **_kwargs):
        nonlocal write_attempts
        write_attempts += 1
        raise PermissionError("read-only directory")

    monkeypatch.setattr(facts_mod, "atomic_write_json", _fail_write)

    loaded_first = fs.load_facts("小天")
    assert len(loaded_first) == 1
    assert loaded_first[0]["entity"] == "master"
    assert write_attempts == 1
    assert "小天" in fs._facts

    loaded_second = fs.load_facts("小天")
    assert loaded_second == loaded_first
    assert write_attempts == 1


@pytest.mark.asyncio
async def test_aforget_subject_handles_unhashable_and_falsey_ids(tmp_path):
    """Unhashable list/dict IDs must not crash aforget_subject while 0/False/typed IDs still match."""
    import json
    from pathlib import Path
    from memory import cold_store
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    target_subject = MemorySubject(kind="group_chat", subject_id="100", scope="group_chat:100")
    other_subject = MemorySubject(kind="group_chat", subject_id="200", scope="group_chat:200")

    def _scoped(fid, text, subj):
        row = _fact("placeholder", text)
        row["id"] = fid
        row["hash"] = f"hash-{text}"
        row["subject_kind"] = subj.kind
        row["subject_id"] = subj.subject_id
        row["scope"] = subj.scope
        return row

    # Seed active facts with unhashable list/dict IDs, falsey 0/False, and 1 vs "1".
    await _seed_facts(
        fs,
        "小天",
        [
            _scoped(["bad-list"], "unhashable list fact", target_subject),
            _scoped(0, "zero target fact", target_subject),
            _scoped("1", "string one other fact", other_subject),
        ],
    )
    # Seed archive facts with dict ID and False ID.
    archive_path = fs._facts_archive_path("小天")
    Path(archive_path).write_text(
        json.dumps(
            [
                _scoped({"bad": "dict"}, "unhashable dict archive", target_subject),
                _scoped(False, "false target archive", target_subject),
            ]
        ),
        encoding="utf-8",
    )
    # Seed cold store with integer 1 on target subject (must not collide with "1" on other_subject).
    cold_row = _scoped(1, "int one target cold", target_subject)
    await cold_store.aappend(fs._character_dir("小天"), [cold_row])

    pending_rows = [
        {"candidate_id": 0, "existing_id": "keep-other"},
        {"candidate_id": False, "existing_id": "keep-other"},
        {"candidate_id": 1, "existing_id": "keep-other"},
        {"candidate_id": ["bad-list"], "existing_id": {"bad": "dict"}},
        {"candidate_id": "1", "existing_id": "other-unrelated"},
    ]
    await resolver._asave_pending("小天", pending_rows)

    result = await resolver.aforget_subject("小天", target_subject)
    assert result == {"pending_dedup": 3}

    remaining = await resolver.aload_pending("小天")
    assert len(remaining) == 2
    assert remaining[0]["candidate_id"] == ["bad-list"]
    assert remaining[1]["candidate_id"] == "1"


@pytest.mark.asyncio
async def test_aforget_subject_distinguishes_int_zero_from_bool_false_across_subjects(tmp_path):
    """Deleting int ID 0 on target_subject must preserve bool ID False on another subject."""
    from memory.scopes import MemorySubject

    fs, resolver = _install_resolver(str(tmp_path))
    target_subject = MemorySubject(kind="group_chat", subject_id="100", scope="group_chat:100")
    other_subject = MemorySubject(kind="group_chat", subject_id="200", scope="group_chat:200")

    def _scoped(fid, text, subj):
        row = _fact("placeholder", text)
        row["id"] = fid
        row["hash"] = f"hash-{text}"
        row["subject_kind"] = subj.kind
        row["subject_id"] = subj.subject_id
        row["scope"] = subj.scope
        return row

    await _seed_facts(
        fs,
        "小天",
        [
            _scoped(0, "zero target fact", target_subject),
            _scoped(False, "false other fact", other_subject),
        ],
    )
    pending_rows = [
        {"candidate_id": 0, "existing_id": "keep-other"},
        {"candidate_id": False, "existing_id": "keep-other"},
    ]
    await resolver._asave_pending("小天", pending_rows)

    result = await resolver.aforget_subject("小天", target_subject)
    assert result == {"pending_dedup": 1}

    remaining = await resolver.aload_pending("小天")
    assert len(remaining) == 1
    assert remaining[0]["candidate_id"] is False
