# -*- coding: utf-8 -*-
"""Regression and contract tests for facts pipeline quality hardening.

Covers:
  - F-09: Guarded asymmetric containment in FTS5 near-dup similarity, Top-2 FTS
    nomination, independent shared_source nomination, and multi-entry
    ``_near_dup_pending`` handoff/ack/retry lifecycle.
  - F-07: Private-chat ``user_observation`` vs ``ai_disclosure`` trust
    protection and monotonic upgrade in ``FactDedupResolver``.
  - F-04: Weak clues (``importance < 5``) skipping Stage-2 thinking, graduation
    back into Stage-2 when bumped to >= 5, and 30-day archival.
  - F-01: Per-message and total conversation token budgets (preserving 1-based
    ``[SOURCE n]`` alignment) plus Path-B ``{KNOWN_POOL}`` token cap.
  - F-08: Lossless rollback of exact-hash upgrades (``_SIGNAL_RESET_PENDING``,
    ``external_import``, ``tags``, ``event_start_at``).
  - F-16: Single lazy archive/cold read per persistence batch.
  - F-12 / F-13: Stage-2 sourceless/duplicate/contradictory signal guards and
    negative-keyword target deduplication.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory.fact_dedup import FactDedupResolver
from memory.facts import (
    FactStore,
    iter_near_dup_pending,
)
from memory.timeindex import (
    FACT_NEAR_DUP_ARBITRATE_OVERLAP,
    TimeIndexedMemory,
    fts_tokens,
    near_dup_similarity,
    token_overlap,
)


class _FakeMsg:
    def __init__(
        self,
        content: str,
        msg_type: str = "human",
        *,
        source_id: str | None = None,
        source_created_at: str = "2026-12-01T10:00:00",
    ):
        self.content = content
        self.type = msg_type
        self.additional_kwargs = {}
        if source_id is not None:
            self.additional_kwargs["memory_source_id"] = source_id
            self.additional_kwargs["memory_source_created_at"] = source_created_at


def _make_cm(tmp_path: Path):
    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    cm.app_docs_dir = tmp_path
    cm.local_state_dir = tmp_path / "local_state"
    cm.local_state_dir.mkdir(parents=True, exist_ok=True)
    character_data = (
        "小明", "小天", {}, {}, {"human": "小明", "system": "SYS"}, {}, {}, {}, {},
    )
    cm.get_character_data = MagicMock(return_value=character_data)
    cm.aget_character_data = AsyncMock(return_value=character_data)
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "test-model",
        "base_url": "http://localhost:1234/v1",
        "api_key": "test-key",
    })
    return cm


def _make_fs(tmp_path: Path, *, time_indexed=None):
    cm = _make_cm(tmp_path)
    with patch("memory.facts.get_config_manager", return_value=cm):
        fs = FactStore()
    fs._config_manager = cm
    fs._time_indexed = time_indexed
    return fs, cm


def _fact_row(
    fid: str,
    text: str,
    *,
    importance: int = 7,
    entity: str = "master",
    source: str = "user_observation",
    signal_processed: bool = False,
    absorbed: bool = False,
    created_at: str | None = None,
    embedding: list[float] | None = None,
    source_message_ids: list[str] | None = None,
) -> dict:
    row = {
        "id": fid,
        "text": text,
        "importance": importance,
        "entity": entity,
        "source": source,
        "tags": [],
        "hash": hashlib.sha256(text.encode()).hexdigest()[:16],
        "created_at": created_at or "2026-12-01T10:00:00",
        "absorbed": absorbed,
        "signal_processed": signal_processed,
    }
    if embedding is not None:
        row["embedding"] = embedding
        row["embedding_model_id"] = "test-emb"
    if source_message_ids is not None:
        row["source_message_ids"] = list(source_message_ids)
        row["source_created_at"] = "2026-12-01T10:00:00"
    return row


def _make_llm_mock(decisions: list[dict]):
    llm = MagicMock()
    resp = MagicMock()
    resp.content = json.dumps(decisions, ensure_ascii=False)
    llm.ainvoke = AsyncMock(return_value=resp)
    llm.aclose = AsyncMock(return_value=None)
    return llm


# ── F-09: guarded containment, Top-2 FTS, independent shared_source ──


def test_near_dup_similarity_catches_short_inside_long_correction():
    old_scarf = fts_tokens("围巾是薄荷色")
    new_scarf = fts_tokens("围巾其实是珊瑚色（更正了之前说的薄荷色说法）")
    assert token_overlap(old_scarf, new_scarf) < FACT_NEAR_DUP_ARBITRATE_OVERLAP
    assert near_dup_similarity(old_scarf, new_scarf) == FACT_NEAR_DUP_ARBITRATE_OVERLAP

    old_city = fts_tokens("住在上海")
    new_city = fts_tokens("最近因为新工作已经搬到杭州长期定居了（以前住在上海，现在彻底离开了）")
    assert token_overlap(old_city, new_city) < FACT_NEAR_DUP_ARBITRATE_OVERLAP
    assert near_dup_similarity(old_city, new_city) == FACT_NEAR_DUP_ARBITRATE_OVERLAP


def test_near_dup_short_phrase_never_inflates_to_1_or_outranks_genuine_paraphrase(tmp_path):
    """Short 3-char phrases must keep true Dice ranking and never tie at 1.0 against unrelated long rows."""
    short = fts_tokens("喜欢猫")
    paraphrase = fts_tokens("很喜欢猫咪")
    unrelated_a = fts_tokens("不喜欢猫粮的味道")
    unrelated_b = fts_tokens("邻居家喜欢猫的小孩")
    very_long_unrelated = fts_tokens("昨天在街角书店遇到一个邻居家喜欢猫的小孩正在认真画水彩画并且聊了很久")

    s_para = near_dup_similarity(short, paraphrase)
    s_a = near_dup_similarity(short, unrelated_a)
    s_b = near_dup_similarity(short, unrelated_b)
    assert s_para == pytest.approx(token_overlap(short, paraphrase))
    assert s_a == pytest.approx(token_overlap(short, unrelated_a))
    assert s_b == pytest.approx(token_overlap(short, unrelated_b))
    assert s_para > s_a > s_b
    assert s_a < 1.0 and s_b < 1.0
    # 3-char stub has only 3 tokens (< MIN_SHORTER=4), so containment admission does not fire.
    assert near_dup_similarity(short, very_long_unrelated) < FACT_NEAR_DUP_ARBITRATE_OVERLAP

    cm = _make_cm(tmp_path)
    with patch("memory.timeindex.get_config_manager", return_value=cm):
        index = TimeIndexedMemory(recent_history_manager=MagicMock())
        index.index_fact("小天", "f_unrel_a", "不喜欢猫粮的味道")
        index.index_fact("小天", "f_unrel_b", "邻居家喜欢猫的小孩")
        index.index_fact("小天", "f_para", "很喜欢猫咪")

        ranked = index.search_similar_facts("小天", "喜欢猫")
        assert ranked[0][0] == "f_para"
        assert ranked[0][1] > ranked[1][1]


def test_near_dup_similarity_guards_block_trivial_or_low_containment_noise():
    # Shorter side has fewer than 3 tokens -> containment disabled, stays Dice.
    short_two = ["alpha", "beta"]
    long_unrelated = ["alpha", "beta"] + [f"w{i}" for i in range(20)]
    assert near_dup_similarity(short_two, long_unrelated) == token_overlap(short_two, long_unrelated)
    assert near_dup_similarity(short_two, long_unrelated) < FACT_NEAR_DUP_ARBITRATE_OVERLAP

    # Intersection < 2 -> containment disabled.
    one_shared = ["alpha", "t1", "t2", "t3"]
    long_one = ["alpha"] + [f"z{i}" for i in range(20)]
    assert near_dup_similarity(one_shared, long_one) == token_overlap(one_shared, long_one)

    # Containment 2/8 = 0.25 < 0.40 -> containment disabled, stays low Dice.
    eight_tokens = ["common1", "common2", "a1", "a2", "a3", "a4", "a5", "a6"]
    forty_tokens = ["common1", "common2"] + [f"b{i}" for i in range(38)]
    assert near_dup_similarity(eight_tokens, forty_tokens) == token_overlap(eight_tokens, forty_tokens)
    assert near_dup_similarity(eight_tokens, forty_tokens) < FACT_NEAR_DUP_ARBITRATE_OVERLAP


def test_real_sqlite_fts5_correction_retrieves_short_legacy_fact(tmp_path):
    """End-to-end real SQLite FTS5 test verifying guarded containment works on persisted rows."""
    cm = _make_cm(tmp_path)
    with patch("memory.timeindex.get_config_manager", return_value=cm):
        index = TimeIndexedMemory(recent_history_manager=MagicMock())
        index.index_fact("小天", "f_coffee", "喜欢喝咖啡")
        index.index_fact("小天", "f_city", "住在上海")
        index.index_fact("小天", "f_other", "平时喜欢看悬疑电影")

        hits = dict(
            index.search_similar_facts(
                "小天",
                "现在不喝咖啡了（更正之前喜欢喝咖啡的说法，最近彻底戒了）",
            )
        )
        assert "f_coffee" in hits
        assert hits["f_coffee"] >= FACT_NEAR_DUP_ARBITRATE_OVERLAP
        assert hits.get("f_other", 0.0) < FACT_NEAR_DUP_ARBITRATE_OVERLAP


@pytest.mark.asyncio
async def test_write_pipeline_nominates_top2_fts_plus_independent_shared_source_and_acks(tmp_path):
    time_idx = MagicMock()
    time_idx.fts_index_needs_backfill = MagicMock(return_value=False)
    time_idx.asearch_similar_facts = AsyncMock(
        return_value=[("f_top1", 0.65), ("f_top2", 0.45), ("f_top3", 0.30)]
    )
    time_idx.aindex_fact = AsyncMock(return_value=None)

    fs, cm = _make_fs(tmp_path, time_indexed=time_idx)
    resolver = FactDedupResolver(fs)
    fs.attach_dedup_resolver(resolver)

    existing = [
        _fact_row("f_top1", "喜欢喝拿铁咖啡"),
        _fact_row("f_top2", "每天早上喝咖啡"),
        _fact_row("f_top3", "家里有咖啡机"),
        _fact_row("f_shared", "完全不同措辞的同源事实", source_message_ids=["msg_same"]),
    ]
    fs._facts["小天"] = list(existing)
    await fs.asave_facts("小天")

    src_msg = _FakeMsg("其实我现在戒咖啡了", "human", source_id="msg_same")
    created = await fs._apersist_new_facts(
        "小天",
        [{"text": "现在不喝咖啡了", "importance": 8, "entity": "master", "source_indices": [1]}],
        source_messages=[src_msg],
    )
    assert len(created) == 1
    cand_id = created[0]["id"]

    # All 3 pairs (Top-2 FTS + independent shared_source, excluding 3rd FTS) landed in queue
    # and the durable _near_dup_pending handoff was cleanly acknowledged and removed.
    pending = await resolver.aload_pending("小天")
    queued_existing_ids = {item["existing_id"] for item in pending if item["candidate_id"] == cand_id}
    assert queued_existing_ids == {"f_top1", "f_top2", "f_shared"}
    detectors = {
        item["existing_id"]: item.get("detector")
        for item in pending
        if item["candidate_id"] == cand_id
    }
    assert detectors["f_top1"] == "fts_near_dup"
    assert detectors["f_top2"] == "fts_near_dup"
    assert detectors["f_shared"] == "shared_source"

    stored_cand = next(r for r in await fs.aload_facts("小天") if r["id"] == cand_id)
    assert "_near_dup_pending" not in stored_cand


@pytest.mark.asyncio
async def test_multi_entry_near_dup_pending_partial_ack_and_retry(tmp_path):
    fs, cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)
    fs.attach_dedup_resolver(resolver)

    row_c = _fact_row("c1", "新事实")
    row_c["_near_dup_pending"] = [
        {"existing_id": "e1", "text_overlap": 0.6},
        {"existing_id": "e2", "text_overlap": 0.4},
    ]
    row_e1 = _fact_row("e1", "旧事实一")
    row_e2 = _fact_row("e2", "旧事实二")
    fs._facts["小天"] = [row_c, row_e1, row_e2]
    await fs.asave_facts("小天")

    assert len(iter_near_dup_pending(row_c)) == 2
    # Partial ack leaves 1 entry collapsed to legacy single-dict shape.
    await fs._aack_near_dup_pairs("小天", {("c1", "e1", (None, None))})
    reloaded = next(r for r in await fs.aload_facts("小天") if r["id"] == "c1")
    assert reloaded["_near_dup_pending"] == {"existing_id": "e2", "text_overlap": 0.4}

    # Retry recovers the remaining entry cleanly and clears _near_dup_pending.
    ok = await fs.aretry_pending_near_dups("小天")
    assert ok is True
    reloaded_after = next(r for r in await fs.aload_facts("小天") if r["id"] == "c1")
    assert "_near_dup_pending" not in reloaded_after
    pending = await resolver.aload_pending("小天")
    assert {(p["candidate_id"], p["existing_id"]) for p in pending} == {("c1", "e2")}


@pytest.mark.asyncio
async def test_aretry_pending_near_dups_clears_malformed_marker(tmp_path):
    """Malformed _near_dup_pending values without any valid existing_id must be cleaned up, not stuck forever."""
    fs, _cm = _make_fs(tmp_path)
    row_dict = _fact_row("bad_dict", "坏标记一")
    row_dict["_near_dup_pending"] = {"text_overlap": 0.5}
    row_list = _fact_row("bad_list", "坏标记二")
    row_list["_near_dup_pending"] = [{"no_id": True}]
    fs._facts["小天"] = [row_dict, row_list]
    await fs.asave_facts("小天")

    assert await fs.aretry_pending_near_dups("小天") is True
    fs._facts.pop("小天", None)
    reloaded = await fs.aload_facts("小天")
    assert all("_near_dup_pending" not in r for r in reloaded)


@pytest.mark.asyncio
async def test_malformed_near_dup_cleanup_save_error_does_not_fail_persist(tmp_path):
    """A transient save error while cleaning a malformed marker must restore the marker and not break _apersist_new_facts."""
    fs, _cm = _make_fs(tmp_path)
    row = _fact_row("bad_dict", "坏标记事实")
    original_marker = {"text_overlap": 0.5}
    row["_near_dup_pending"] = dict(original_marker)
    fs._facts["小天"] = [row]
    await fs.asave_facts("小天")

    with patch.object(fs, "asave_facts", new=AsyncMock(side_effect=OSError("disk busy"))):
        assert await fs.aretry_pending_near_dups("小天") is False
        assert row["_near_dup_pending"] == original_marker
        created = await fs._apersist_new_facts("小天", [])
    assert created == []
    assert row["_near_dup_pending"] == original_marker


# ── F-07: private-chat source trust guard and monotonic upgrade ──────


@pytest.mark.asyncio
async def test_fact_dedup_protects_user_observation_from_ai_disclosure_replace(tmp_path):
    fs, cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)

    existing = _fact_row("e1", "喜欢吃抹茶冰淇淋", importance=6, source="user_observation", embedding=[1.0, 0.0])
    cand = _fact_row(
        "c1", "大概喜欢吃香草冰淇淋", importance=8, source="ai_disclosure",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs._facts["小天"] = [existing, cand]
    await fs.asave_facts("小天")

    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1", "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "replace"}])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=fake_llm)):
        resolved = await resolver.aresolve("小天")

    assert resolved == 1
    live = await fs.aload_facts("小天")
    assert [r["id"] for r in live] == ["e1"]
    # Protected survivor must keep user_observation and not be bumped by rejected AI disclosure.
    assert live[0]["source"] == "user_observation"
    assert live[0]["importance"] == 6
    assert "c1" in (live[0].get("merged_from_ids") or [])


@pytest.mark.asyncio
async def test_fact_dedup_merge_upgrades_ai_disclosure_to_user_observation_and_reopens_stage2(tmp_path):
    fs, cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)

    existing = _fact_row(
        "e1", "似乎喜欢吃三文鱼", importance=6, source="ai_disclosure",
        signal_processed=True, embedding=[1.0, 0.0], source_message_ids=["ai_msg_1"],
    )
    cand = _fact_row(
        "c1", "很喜欢吃三文鱼", importance=7, source="user_observation",
        signal_processed=False, embedding=[0.99, 0.05], source_message_ids=["user_msg_2"],
    )
    fs._facts["小天"] = [existing, cand]
    await fs.asave_facts("小天")

    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1", "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=fake_llm)):
        resolved = await resolver.aresolve("小天")

    assert resolved == 1
    # Reload fresh from disk to confirm persistence.
    fs._facts.pop("小天", None)
    live = await fs.aload_facts("小天")
    assert [r["id"] for r in live] == ["e1"]
    survivor = live[0]
    assert survivor["source"] == "user_observation"
    assert survivor["signal_processed"] is False
    assert survivor["importance"] == 7
    assert survivor["source_message_ids"] == ["user_msg_2"]


@pytest.mark.asyncio
async def test_fact_dedup_merge_clears_ai_proof_when_user_candidate_lacks_source_ids(tmp_path):
    fs, _cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)

    existing = _fact_row(
        "e1", "似乎对猫毛过敏", importance=6, source="ai_disclosure",
        signal_processed=True, embedding=[1.0, 0.0], source_message_ids=["ai_only_1"],
    )
    cand = _fact_row(
        "c1", "对猫毛过敏", importance=7, source="user_observation",
        signal_processed=False, embedding=[0.99, 0.05],
    )
    fs._facts["小天"] = [existing, cand]
    await fs.asave_facts("小天")

    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1", "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=fake_llm)):
        resolved = await resolver.aresolve("小天")

    assert resolved == 1
    fs._facts.pop("小天", None)
    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["source"] == "user_observation"
    assert survivor["signal_processed"] is False
    assert "source_message_ids" not in survivor
    assert "source_created_at" not in survivor


@pytest.mark.asyncio
async def test_fact_dedup_merge_graduating_weak_clue_to_5_reopens_stage2(tmp_path):
    fs, cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)

    existing = _fact_row(
        "e1", "偶尔听古典音乐", importance=4, source="user_observation",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    cand = _fact_row(
        "c1", "有时会听古典音乐", importance=4, source="user_observation",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs._facts["小天"] = [existing, cand]
    await fs.asave_facts("小天")

    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1", "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=fake_llm)):
        resolved = await resolver.aresolve("小天")

    assert resolved == 1
    fs._facts.pop("小天", None)
    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["importance"] == 5
    assert survivor["signal_processed"] is False


@pytest.mark.asyncio
async def test_fact_dedup_ai_disclosure_merge_does_not_bump_or_reopen_weak_user_fact(tmp_path):
    """An AI paraphrase merging into a weak user_observation must neither bump importance nor reopen Stage-2."""
    fs, _cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)

    existing = _fact_row(
        "e1", "偶尔听古典音乐", importance=4, source="user_observation",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    cand = _fact_row(
        "c1", "似乎喜欢古典音乐", importance=6, source="ai_disclosure",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs._facts["小天"] = [existing, cand]
    await fs.asave_facts("小天")

    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c1", "existing_id": "e1", "entity": "master", "cosine": 0.99,
    }])
    fake_llm = _make_llm_mock([{"index": 0, "action": "merge"}])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=fake_llm)):
        resolved = await resolver.aresolve("小天")

    assert resolved == 1
    fs._facts.pop("小天", None)
    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["id"] == "e1"
    assert survivor["source"] == "user_observation"
    assert survivor["importance"] == 4
    assert survivor["signal_processed"] is True


@pytest.mark.asyncio
async def test_fact_dedup_external_import_stays_signal_processed_true_on_merge_and_replace(tmp_path):
    """External-import facts must keep signal_processed=True when dedup bumps importance to >= 5."""
    ext_meta = {"format": "journal", "event_date": "2026-11-01"}

    # Case 1: merge where existing is external_import (importance 4 -> 5).
    fs_merge, _ = _make_fs(tmp_path / "merge")
    resolver_merge = FactDedupResolver(fs_merge)
    e_imp = _fact_row(
        "e_imp", "偶尔去爬山", importance=4, source="user_observation",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    e_imp["external_import"] = dict(ext_meta)
    c_live = _fact_row(
        "c_live", "有时去爬山", importance=4, source="user_observation",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs_merge._facts["小天"] = [e_imp, c_live]
    await fs_merge.asave_facts("小天")
    await resolver_merge.aenqueue_candidates("小天", [{
        "candidate_id": "c_live", "existing_id": "e_imp", "entity": "master", "cosine": 0.99,
    }])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=_make_llm_mock([{"index": 0, "action": "merge"}]))):
        assert await resolver_merge.aresolve("小天") == 1
    fs_merge._facts.pop("小天", None)
    merged_survivor = (await fs_merge.aload_facts("小天"))[0]
    assert merged_survivor["importance"] == 5
    assert merged_survivor["signal_processed"] is True

    # Case 2: replace where candidate is external_import (importance 4 -> 7 via max).
    fs_rep, _ = _make_fs(tmp_path / "replace")
    resolver_rep = FactDedupResolver(fs_rep)
    e_old = _fact_row(
        "e_old", "经常去游泳", importance=7, source="user_observation",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    c_imp = _fact_row(
        "c_imp", "改为每周去游泳两次", importance=4, source="user_observation",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    c_imp["external_import"] = dict(ext_meta)
    fs_rep._facts["小天"] = [e_old, c_imp]
    await fs_rep.asave_facts("小天")
    await resolver_rep.aenqueue_candidates("小天", [{
        "candidate_id": "c_imp", "existing_id": "e_old", "entity": "master", "cosine": 0.99,
    }])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=_make_llm_mock([{"index": 0, "action": "replace"}]))):
        assert await resolver_rep.aresolve("小天") == 1
    fs_rep._facts.pop("小天", None)
    rep_survivor = (await fs_rep.aload_facts("小天"))[0]
    assert rep_survivor["id"] == "c_imp"
    assert rep_survivor["importance"] == 7
    assert rep_survivor["signal_processed"] is True


@pytest.mark.asyncio
async def test_fact_dedup_merge_does_not_reopen_stage2_when_user_candidate_already_judged(tmp_path):
    """If Path A already judged a user candidate before idle dedup merges it, Stage-2 must not re-run."""
    # Case A: ai_disclosure + already-judged user_observation (importance >= 5, signal_processed=True).
    fs_a, _ = _make_fs(tmp_path / "case_a")
    resolver_a = FactDedupResolver(fs_a)
    e_ai = _fact_row(
        "e_ai", "似乎喜欢吃三文鱼", importance=6, source="ai_disclosure",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    c_judged = _fact_row(
        "c_judged", "很喜欢吃三文鱼", importance=7, source="user_observation",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs_a._facts["小天"] = [e_ai, c_judged]
    await fs_a.asave_facts("小天")
    await resolver_a.aenqueue_candidates("小天", [{
        "candidate_id": "c_judged", "existing_id": "e_ai", "entity": "master", "cosine": 0.99,
    }])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=_make_llm_mock([{"index": 0, "action": "merge"}]))):
        assert await resolver_a.aresolve("小天") == 1
    fs_a._facts.pop("小天", None)
    surv_a = (await fs_a.aload_facts("小天"))[0]
    assert surv_a["source"] == "user_observation"
    assert surv_a["signal_processed"] is True

    # Case B: weak user_observation (imp=4) + already-judged user_observation (imp=7, signal_processed=True).
    fs_b, _ = _make_fs(tmp_path / "case_b")
    resolver_b = FactDedupResolver(fs_b)
    e_weak = _fact_row(
        "e_weak", "偶尔去海边", importance=4, source="user_observation",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    c_strong = _fact_row(
        "c_strong", "经常去海边散步", importance=7, source="user_observation",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs_b._facts["小天"] = [e_weak, c_strong]
    await fs_b.asave_facts("小天")
    await resolver_b.aenqueue_candidates("小天", [{
        "candidate_id": "c_strong", "existing_id": "e_weak", "entity": "master", "cosine": 0.99,
    }])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=_make_llm_mock([{"index": 0, "action": "merge"}]))):
        assert await resolver_b.aresolve("小天") == 1
    fs_b._facts.pop("小天", None)
    surv_b = (await fs_b.aload_facts("小天"))[0]
    assert surv_b["importance"] == 5
    assert surv_b["signal_processed"] is True

    # Case C: ai_disclosure (imp=6) + weak unjudged user_observation (imp=4, signal_processed=True).
    # Neither side was ever judged by Stage-2, so upgrading to user_observation (imp=7) MUST reopen Stage-2.
    fs_c, _ = _make_fs(tmp_path / "case_c")
    resolver_c = FactDedupResolver(fs_c)
    e_ai_c = _fact_row(
        "e_ai_c", "似乎喜欢爵士乐", importance=6, source="ai_disclosure",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    c_weak_c = _fact_row(
        "c_weak_c", "偶尔听爵士乐", importance=4, source="user_observation",
        signal_processed=True, embedding=[0.99, 0.05],
    )
    fs_c._facts["小天"] = [e_ai_c, c_weak_c]
    await fs_c.asave_facts("小天")
    await resolver_c.aenqueue_candidates("小天", [{
        "candidate_id": "c_weak_c", "existing_id": "e_ai_c", "entity": "master", "cosine": 0.99,
    }])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=_make_llm_mock([{"index": 0, "action": "merge"}]))):
        assert await resolver_c.aresolve("小天") == 1
    fs_c._facts.pop("小天", None)
    surv_c = (await fs_c.aload_facts("小天"))[0]
    assert surv_c["source"] == "user_observation"
    assert surv_c["importance"] == 7
    assert surv_c["signal_processed"] is False


@pytest.mark.asyncio
async def test_fact_dedup_merge_high_importance_user_into_weak_clue_preserves_importance_and_reopens_stage2(tmp_path):
    """Merging a high-importance user paraphrase into a weak clue must preserve importance >= 5 and reopen Stage-2."""
    fs, _cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)

    existing = _fact_row(
        "e_weak3", "喜欢吃日料", importance=3, source="user_observation",
        signal_processed=True, embedding=[1.0, 0.0],
    )
    cand = _fact_row(
        "c_imp8", "特别喜欢吃寿司和拉面等日料", importance=8, source="user_observation",
        signal_processed=False, embedding=[0.99, 0.05],
    )
    fs._facts["小天"] = [existing, cand]
    await fs.asave_facts("小天")

    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "c_imp8", "existing_id": "e_weak3", "entity": "master", "cosine": 0.99,
    }])
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=_make_llm_mock([{"index": 0, "action": "merge"}]))):
        assert await resolver.aresolve("小天") == 1
    fs._facts.pop("小天", None)
    survivor = (await fs.aload_facts("小天"))[0]
    assert survivor["id"] == "e_weak3"
    assert survivor["importance"] == 8
    assert survivor["signal_processed"] is False


# ── F-04: weak clues skip Stage-2 thinking + archive after 30 days ───


@pytest.mark.asyncio
async def test_weak_clues_persist_signal_processed_true_and_legacy_rows_dequeue_without_llm(tmp_path):
    fs, cm = _make_fs(tmp_path)

    created = await fs._apersist_new_facts(
        "小天",
        [
            {"text": "今天路过一家新面包店", "importance": 3, "entity": "master"},
            {"text": "对坚果严重过敏", "importance": 9, "entity": "master"},
        ],
    )
    by_imp = {r["importance"]: r for r in created}
    assert by_imp[3]["signal_processed"] is True
    assert by_imp[9]["signal_processed"] is False

    # Seed a legacy pre-upgrade weak row that still had signal_processed=False.
    legacy_weak = _fact_row("legacy_w", "随口提过下雨", importance=2, signal_processed=False)
    fs._facts["小天"] = [legacy_weak]
    await fs.asave_facts("小天")

    with patch.object(fs, "_allm_detect_signals", new=AsyncMock()) as detect_mock:
        signals, batch_ids = await fs.adetect_pending_signals("小天")
    assert signals == []
    assert batch_ids == []
    detect_mock.assert_not_awaited()
    reloaded = (await fs.aload_facts("小天"))[0]
    assert reloaded["signal_processed"] is True


@pytest.mark.asyncio
async def test_aarchive_stale_weak_facts_archives_aged_weak_clues_after_30_days(tmp_path):
    fs, _cm = _make_fs(tmp_path)

    now = datetime.now()
    aged_weak = _fact_row(
        "w_old", "三十五天前的弱线索", importance=3, absorbed=False,
        signal_processed=True,
        created_at=(now - timedelta(days=35)).isoformat(),
    )
    fresh_weak = _fact_row(
        "w_new", "十天前的弱线索", importance=3, absorbed=False,
        signal_processed=True,
        created_at=(now - timedelta(days=10)).isoformat(),
    )
    aged_strong = _fact_row(
        "s_old", "三十五天前的正常未吸收事实", importance=6, absorbed=False,
        signal_processed=True,
        created_at=(now - timedelta(days=35)).isoformat(),
    )
    fs._facts["小天"] = [aged_weak, fresh_weak, aged_strong]
    await fs.asave_facts("小天")
    # save_facts must NOT synchronously archive unabsorbed weak clues.
    assert {r["id"] for r in await fs.aload_facts("小天")} == {"w_old", "w_new", "s_old"}

    moved = await fs.aarchive_stale_weak_facts("小天")
    assert moved == 1
    active_ids = {r["id"] for r in await fs.aload_facts("小天")}
    assert active_ids == {"w_new", "s_old"}
    from memory.archive_shards import read_fact_archive_sync

    archived = read_fact_archive_sync(fs._character_dir("小天"), strict=True)
    assert [r["id"] for r in archived] == ["w_old"]
    assert archived[0].get("weak_archived_at")


@pytest.mark.asyncio
async def test_weak_fact_archive_does_not_starve_save_facts_absorbed_archival(tmp_path):
    """Weak-clue archival flushing facts_archive.json must also flush aged absorbed facts (never starving _archive_absorbed)."""
    fs, _cm = _make_fs(tmp_path)
    now = datetime.now()
    aged_weak_1 = _fact_row(
        "w_old_1", "三十五天前的弱线索一", importance=3, absorbed=False,
        signal_processed=True, created_at=(now - timedelta(days=35)).isoformat(),
    )
    aged_weak_2 = _fact_row(
        "w_old_2", "三十五天前的弱线索二", importance=3, absorbed=False,
        signal_processed=True, created_at=(now - timedelta(days=35)).isoformat(),
    )
    aged_absorbed = _fact_row(
        "abs_old", "十天前已吸收事实", importance=7, absorbed=True,
        signal_processed=True, created_at=(now - timedelta(days=10)).isoformat(),
    )
    live_strong = _fact_row("live_s", "活跃事实", importance=7)

    # First sweep archives aged_weak_1 and creates facts_archive.json with fresh mtime.
    fs._facts["小天"] = [aged_weak_1, live_strong]
    await fs.asave_facts("小天")
    assert await fs.aarchive_stale_weak_facts("小天") == 1

    # Even while facts_archive.json mtime is < 24h (so save_facts skips _archive_absorbed),
    # a subsequent weak-clue sweep that refreshes facts_archive.json also flushes aged absorbed facts.
    fs._facts["小天"].extend([aged_weak_2, aged_absorbed])
    await fs.asave_facts("小天")
    assert await fs.aarchive_stale_weak_facts("小天") == 1

    active_ids = {r["id"] for r in await fs.aload_facts("小天")}
    assert active_ids == {"live_s"}
    from memory.archive_shards import read_fact_archive_sync

    archived_ids = {
        r["id"] for r in read_fact_archive_sync(fs._character_dir("小天"), strict=True)
    }
    assert archived_ids == {"w_old_1", "w_old_2", "abs_old"}


@pytest.mark.asyncio
async def test_aarchive_stale_weak_facts_tolerates_absorbed_flush_errors(tmp_path):
    """Errors during the follow-up absorbed flush must not raise NameError or skip FTS cleanup."""
    from utils.cloudsave_runtime import MaintenanceModeError

    for idx, exc in enumerate((MaintenanceModeError("maint"), OSError("disk full"))):
        time_idx = MagicMock()
        time_idx.adelete_fact_from_index = AsyncMock(return_value=None)
        fs, _ = _make_fs(tmp_path / f"case_{idx}", time_indexed=time_idx)
        old_ts = (datetime.now() - timedelta(days=35)).isoformat()
        fs._facts["小天"] = [
            _fact_row("w_old", "超龄弱线索", importance=3, signal_processed=True, created_at=old_ts),
        ]
        await fs.asave_facts("小天")

        with patch.object(fs, "_archive_absorbed", side_effect=exc):
            moved = await fs.aarchive_stale_weak_facts("小天")

        assert moved == 1
        time_idx.adelete_fact_from_index.assert_awaited_once_with("小天", "w_old")


@pytest.mark.asyncio
async def test_verbatim_repeat_refreshes_weak_clue_freshness_via_source_created_at(tmp_path):
    """A weak clue repeated verbatim recently updates source_created_at and must not be archived at 30 days."""
    fs, _cm = _make_fs(tmp_path)
    now = datetime.now()
    aged_weak = _fact_row(
        "w_tea", "喜欢茉莉花茶", importance=3, absorbed=False,
        signal_processed=True,
        created_at=(now - timedelta(days=35)).isoformat(),
        source_message_ids=["msg_day0"],
    )
    aged_weak["source_created_at"] = (now - timedelta(days=35)).isoformat()
    fs._facts["小天"] = [aged_weak]
    await fs.asave_facts("小天")

    recent_msg = _FakeMsg(
        "我真的很喜欢茉莉花茶",
        "human",
        source_id="msg_day33",
        source_created_at=int((now - timedelta(days=2)).timestamp() * 1000),
    )
    await fs._apersist_new_facts(
        "小天",
        [{"text": "喜欢茉莉花茶", "importance": 3, "entity": "master", "source_indices": [1]}],
        source_messages=[recent_msg],
    )
    assert await fs.aarchive_stale_weak_facts("小天") == 0
    assert [r["id"] for r in await fs.aload_facts("小天")] == ["w_tea"]


@pytest.mark.asyncio
async def test_restating_archived_weak_fact_persists_as_fresh_active_fact(tmp_path):
    """Restating a previously archived weak clue must create a new active fact, even if FTS still has the old id."""
    cm = _make_cm(tmp_path)
    with patch("memory.timeindex.get_config_manager", return_value=cm):
        time_idx = TimeIndexedMemory(recent_history_manager=MagicMock())
        fs, _ = _make_fs(tmp_path, time_indexed=time_idx)

        now = datetime.now()
        aged_weak = _fact_row(
            "w_jazz", "喜欢爵士乐", importance=3, absorbed=False,
            signal_processed=True, created_at=(now - timedelta(days=35)).isoformat(),
        )
        fs._facts["小天"] = [aged_weak]
        await fs.asave_facts("小天")
        time_idx.index_fact("小天", "w_jazz", "喜欢爵士乐")
        # Mark backfill complete so _ensure_fts_backfilled stays a no-op during persist.
        with patch.object(time_idx, "fts_index_needs_backfill", return_value=False):
            assert await fs.aarchive_stale_weak_facts("小天") == 1
            # FTS row should have been cleaned up on archival.
            assert time_idx.search_similar_facts("小天", "喜欢爵士乐") == []

            # Re-insert the archived ID into FTS to also verify defense-in-depth via weak_archived_at
            # (e.g. after a cold backfill or cloud-sync import).
            time_idx.index_fact("小天", "w_jazz", "喜欢爵士乐")
            created = await fs._apersist_new_facts(
                "小天",
                [{"text": "喜欢爵士乐", "importance": 5, "entity": "master"}],
            )
    assert len(created) == 1
    assert created[0]["text"] == "喜欢爵士乐"
    assert created[0]["id"] != "w_jazz"


@pytest.mark.asyncio
async def test_aarchive_stale_weak_facts_skips_scoped_and_in_flight_referenced_weak_clues(tmp_path):
    """Weak-clue sweep must only archive unreferenced legacy-private rows (never scoped or in-flight dedup targets)."""
    fs, _cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)
    fs.attach_dedup_resolver(resolver)

    old_ts = (datetime.now() - timedelta(days=35)).isoformat()
    w_scoped = _fact_row("w_scoped", "群聊弱线索", importance=3, signal_processed=True, created_at=old_ts)
    w_scoped.update({"subject_kind": "participant", "subject_id": "qq:1001", "scope": "group:g1"})

    w_ref = _fact_row("w_ref", "被pending指向的弱线索", importance=3, signal_processed=True, created_at=old_ts)
    holder = _fact_row("holder", "刚写的新印证", importance=6)
    holder["_near_dup_pending"] = {"existing_id": "w_ref", "text_overlap": 0.5}

    w_queued = _fact_row("w_queued", "在仲裁队列里的弱线索", importance=3, signal_processed=True, created_at=old_ts)
    w_eligible = _fact_row("w_ok", "可归档的私聊旧弱线索", importance=3, signal_processed=True, created_at=old_ts)

    fs._facts["小天"] = [w_scoped, w_ref, holder, w_queued, w_eligible]
    await fs.asave_facts("小天")
    await resolver.aenqueue_candidates("小天", [{
        "candidate_id": "holder", "existing_id": "w_queued", "entity": "master", "cosine": 0.9,
    }])

    moved = await fs.aarchive_stale_weak_facts("小天")
    assert moved == 1
    active_ids = {r["id"] for r in await fs.aload_facts("小天")}
    assert active_ids == {"w_scoped", "w_ref", "holder", "w_queued"}


@pytest.mark.asyncio
async def test_weak_archived_fact_survives_portable_sync_roundtrip_and_allows_restatement(tmp_path):
    """Portable sync must preserve weak_archived_at via v3 archiveReason='age' so synced devices allow restatements."""
    from memory.long_term_sync import export_document, import_document
    from utils.long_term_memory_protocol import document

    weak_archived = _fact_row(
        "w_sync", "喜欢爵士乐", importance=3, absorbed=False,
        signal_processed=True, created_at="2026-10-01T10:00:00",
    )
    weak_archived["weak_archived_at"] = "2026-11-15T12:00:00"
    source_views = {
        "persona": {"master": {"facts": []}, "neko": {"facts": []}, "relationship": {"facts": []}},
        "facts": [],
        "archive": [weak_archived],
        "reflections": [],
        "sync": {},
    }
    exported = export_document(source_views, 1_795_000_000_000)
    document(exported)  # Must pass strict v3 portable protocol validation.

    entry = next(e for e in exported["entries"] if e["id"] == "w_sync")
    assert entry["metadata"]["archived"] is True
    assert entry["metadata"]["archiveReason"] == "age"
    assert entry["metadata"]["archivedAt"] > 0

    empty_existing = {
        "persona": {"master": {"facts": []}, "neko": {"facts": []}, "relationship": {"facts": []}},
        "facts": [],
        "archive": [],
        "reflections": [],
        "sync": {},
    }
    imported = import_document(exported, empty_existing)
    assert len(imported["archive"]) == 1
    synced_row = imported["archive"][0]
    assert synced_row["id"] == "w_sync"
    assert synced_row.get("weak_archived_at")

    # Receiving device indexes the synced archive via FTS backfill, then user restates the same text.
    cm = _make_cm(tmp_path)
    with patch("memory.timeindex.get_config_manager", return_value=cm):
        time_idx = TimeIndexedMemory(recent_history_manager=MagicMock())
        fs, _ = _make_fs(tmp_path, time_indexed=time_idx)
        archive_path = Path(fs._facts_archive_path("小天"))
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        archive_path.write_text(json.dumps(imported["archive"], ensure_ascii=False), encoding="utf-8")
        time_idx.index_fact("小天", synced_row["id"], synced_row["text"])

        with patch.object(time_idx, "fts_index_needs_backfill", return_value=False):
            created = await fs._apersist_new_facts(
                "小天",
                [{"text": "喜欢爵士乐", "importance": 5, "entity": "master"}],
            )
    assert len(created) == 1
    assert created[0]["text"] == "喜欢爵士乐"
    assert created[0]["id"] != "w_sync"


# ── F-01: conversation & known-pool input token budgets ──────────────


def test_retirement_source_prompt_caps_budget_and_preserves_original_source_indices(tmp_path):
    """Fair-share capping bounds total tokens without dropping any message or shifting 1-based [SOURCE n]."""
    from memory.long_term_sync import fact_source_evidence, retirement_source_prompt
    from utils.tokenize import count_tokens

    msgs = [
        _FakeMsg(f"第{i}条消息：" + ("很长的重复背景描述 " * 40), "human", source_id=f"src_{i}")
        for i in range(1, 13)
    ]
    with (
        patch("memory.facts.FACT_EXTRACTION_PER_MESSAGE_MAX_TOKENS", 60),
        patch("memory.facts.FACT_EXTRACTION_CONVERSATION_MAX_TOKENS", 450),
    ):
        rendered, _instr = retirement_source_prompt(
            str(tmp_path), msgs, "", {"human": "小明", "ai": "小天"},
        )

    assert count_tokens(rendered) <= 465  # small tolerance for BPE boundary merges
    lines = rendered.splitlines()
    # Every single message stays visible on its own line with original [SOURCE i] (zero messages dropped).
    assert len(lines) == 12
    for idx in range(1, 13):
        assert lines[idx - 1].startswith(f"[SOURCE {idx}] ")

    for idx in (1, 12):
        proof = fact_source_evidence(
            [],
            {"text": f"事实{idx}", "source_indices": [idx]},
            "master",
            msgs,
            source="user_observation",
        )
        assert proof is not None
        assert proof["source_message_ids"] == [f"src_{idx}"]


def test_budgeted_conversation_short_messages_keep_full_text_under_fair_share():
    """Water-filling leaves short messages verbatim and concentrates compression on oversized turns."""
    from utils.tokenize import count_tokens

    msgs = [
        _FakeMsg("我住在北京", "human"),
        _FakeMsg("超长段落开头：" + ("非常冗长的背景铺垫内容 " * 80) + "超长段落结尾", "human"),
        _FakeMsg("我对花生过敏", "human"),
        _FakeMsg("明天要早起赶飞机", "human"),
    ]
    rendered = FactStore._format_budgeted_conversation(
        msgs,
        {"human": "小明", "ai": "小天"},
        numbered=False,
        per_message_max_tokens=300,
        total_max_tokens=160,
    )
    assert count_tokens(rendered) <= 170
    assert len(rendered.splitlines()) == 4
    assert "我住在北京" in rendered
    assert "我对花生过敏" in rendered
    assert "明天要早起赶飞机" in rendered
    assert "超长段落开头" in rendered


def test_budgeted_conversation_second_pass_does_not_emit_duplicate_ellipsis_markers():
    """Second-pass fair-share capping must truncate raw text rather than re-truncating a capped body."""
    msgs = [
        _FakeMsg("第一段开头 " + ("非常冗长的重复描述内容 " * 90) + " 第一段结尾", "human"),
        _FakeMsg("第二段开头 " + ("非常冗长的重复描述内容 " * 90) + " 第二段结尾", "human"),
    ]
    rendered = FactStore._format_budgeted_conversation(
        msgs,
        {"human": "小明", "ai": "小天"},
        numbered=True,
        per_message_max_tokens=120,
        total_max_tokens=100,
    )
    for line in rendered.splitlines():
        assert line.count("…[省略中段]…") <= 1


@pytest.mark.asyncio
async def test_external_daily_import_bypasses_per_message_and_window_truncation(tmp_path):
    """aimport_external_daily manages its own lossless chunking and must not be head-tail truncated to 500 tokens."""
    fs, _cm = _make_fs(tmp_path)
    captured_prompts: list[str] = []

    async def _fake_llm(prompt, *_a, **_kw):
        captured_prompts.append(prompt)
        return [{"text": "当天完成了长篇日记整理", "importance": 6, "entity": "master"}]

    middle_marker = "UNIQUE_MID_JOURNAL_MARKER_94827"
    long_journal = (
        ("上午记录的日常观察和读书笔记段落 " * 60)
        + f"\n{middle_marker}\n"
        + ("下午复盘的工作细节和个人感想段落 " * 60)
    )
    candidates = [{
        "text": long_journal,
        "source_file": "memories/2026-11-01.md",
        "source_section": "",
        "event_date": "2026-11-01",
    }]
    with (
        patch("memory.facts.EXTERNAL_IMPORT_DAILY_CALL_INTERVAL", 0),
        patch("memory.facts.FACT_EXTRACTION_PER_MESSAGE_MAX_TOKENS", 120),
        patch("memory.facts.FACT_EXTRACTION_CONVERSATION_MAX_TOKENS", 200),
        patch.object(fs, "_allm_call_with_retries", new=AsyncMock(side_effect=_fake_llm)),
    ):
        result = await fs.aimport_external_daily(
            "小天", candidates, "hermes", "2026-12-01T00:00:00",
        )

    assert result["added"] == 1
    assert result["failed_days"] == 0
    assert len(captured_prompts) == 1
    # Middle marker would have been sliced away if 120/200-token lossy capping had fired.
    assert middle_marker in captured_prompts[0]


@pytest.mark.asyncio
async def test_path_b_known_pool_respects_token_budget(tmp_path):
    from utils.tokenize import count_tokens

    fs, cm = _make_fs(tmp_path)
    captured_prompts: list[str] = []

    async def _fake_llm(prompt, *_a, **_kw):
        captured_prompts.append(prompt)
        return []

    known_pool = [
        {"text": f"重要已知事实{i}：" + ("详细补充描述 " * 25), "importance": 10 - (i % 5)}
        for i in range(20)
    ]
    with (
        patch("memory.facts.FACT_EXTRACTION_KNOWN_POOL_MAX_TOKENS", 120),
        patch.object(fs, "_allm_call_with_retries", new=AsyncMock(side_effect=_fake_llm)),
    ):
        result = await fs._allm_extract_facts_with_known_pool(
            "小天", [_FakeMsg("你好"), _FakeMsg("你好呀", "ai")], known_pool,
        )

    assert result == []
    assert len(captured_prompts) == 1
    prompt = captured_prompts[0]
    # Extract known pool section between its delimiters.
    assert "重要已知事实0" in prompt
    assert "重要已知事实19" not in prompt
    start = prompt.find("重要已知事实0")
    end = prompt.find("======以上为已知事实池======", start)
    assert start != -1 and end != -1
    assert count_tokens(prompt[start:end]) <= 130


@pytest.mark.asyncio
async def test_path_b_known_pool_preserves_importance_suffix_when_first_entry_truncated(tmp_path):
    """When the very first known_pool item exceeds the budget, truncate only text and keep (importance: N)."""
    fs, _cm = _make_fs(tmp_path)
    captured: list[str] = []

    async def _fake_llm(prompt, *_a, **_kw):
        captured.append(prompt)
        return []

    oversized = [{"text": "超长已知事实：" + ("详细内容描述 " * 80), "importance": 9}]
    with (
        patch("memory.facts.FACT_EXTRACTION_KNOWN_POOL_MAX_TOKENS", 40),
        patch.object(fs, "_allm_call_with_retries", new=AsyncMock(side_effect=_fake_llm)),
    ):
        await fs._allm_extract_facts_with_known_pool(
            "小天", [_FakeMsg("你好"), _FakeMsg("你好呀", "ai")], oversized,
        )

    assert len(captured) == 1
    assert "(importance: 9)" in captured[0]


# ── F-08: complete rollback of exact-hash upgrade mutations ──────────


@pytest.mark.asyncio
async def test_rollback_restores_signal_reset_pending_and_external_import_fields(tmp_path):
    fs, cm = _make_fs(tmp_path)

    text = "喜欢在雨天看书"
    existing = _fact_row(
        "e_ai", text, importance=7, source="ai_disclosure", signal_processed=True,
    )
    fs._facts["小天"] = [existing]

    with patch.object(fs, "asave_facts", new=AsyncMock(side_effect=RuntimeError("disk full"))):
        with pytest.raises(RuntimeError, match="disk full"):
            await fs._apersist_new_facts(
                "小天",
                [{
                    "text": text,
                    "importance": 7,
                    "entity": "master",
                    "source": "user_observation",
                    "_external_import": {"format": "journal", "event_date": "2026-11-01"},
                }],
            )

    assert existing["source"] == "ai_disclosure"
    assert existing["signal_processed"] is True
    assert fs._SIGNAL_RESET_PENDING not in existing
    assert "external_import" not in existing
    assert existing["tags"] == []
    assert "event_start_at" not in existing


# ── F-16: batch reads archive/cold at most once ──────────────────────


@pytest.mark.asyncio
async def test_persist_batch_reads_archive_at_most_once_across_multiple_facts(tmp_path):
    time_idx = MagicMock()
    time_idx.fts_index_needs_backfill = MagicMock(return_value=False)
    time_idx.asearch_similar_facts = AsyncMock(return_value=[("archived_fid", 0.5)])
    time_idx.aindex_fact = AsyncMock(return_value=None)

    fs, _cm = _make_fs(tmp_path, time_indexed=time_idx)
    archive_path = Path(fs._facts_archive_path("小天"))
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.write_text(
        json.dumps([_fact_row("archived_fid", "归档旧事实", absorbed=True)], ensure_ascii=False),
        encoding="utf-8",
    )
    # Isolate the persist-loop archive read from save_facts' independent 24h archive cooldown.
    Path(str(archive_path) + ".last_attempt").write_text(
        datetime.now().isoformat(), encoding="utf-8",
    )

    with patch.object(fs, "_cold_identities", wraps=fs._cold_identities) as cold_spy:
        created = await fs._apersist_new_facts(
            "小天",
            [
                {"text": "批次新事实一", "importance": 7, "entity": "master"},
                {"text": "批次新事实二", "importance": 7, "entity": "master"},
                {"text": "批次新事实三", "importance": 7, "entity": "master"},
            ],
        )

    assert len(created) == 3
    assert cold_spy.call_count == 1


# ── F-12 & F-13: Stage-2 signal guards and negative-keyword dedup ────


@pytest.mark.asyncio
async def test_stage2_rejects_sourceless_in_multifact_batch_and_dedups_or_drops_contradictions(tmp_path):
    fs, cm = _make_fs(tmp_path)

    new_facts = [
        _fact_row("f1", "喜欢抹茶"),
        _fact_row("f2", "讨厌香菜"),
    ]
    observations = [
        {"id": "reflection.r1", "raw_id": "r1", "target_type": "reflection",
         "text": "喜欢茶味甜品", "entity": "master", "score": 1.0},
        {"id": "reflection.r2", "raw_id": "r2", "target_type": "reflection",
         "text": "对香料敏感", "entity": "master", "score": 1.0},
    ]

    async def _multi_llm(*_a, **_kw):
        return {
            "signals": [
                # Missing source_fact_id in a 2-fact batch -> dropped.
                {"target_type": "reflection", "target_id": "r1", "signal": "reinforces"},
                # Duplicate identical signal emitted 3 times -> deduplicated to 1.
                {"source_fact_id": "f1", "target_type": "reflection", "target_id": "r1", "signal": "reinforces"},
                {"source_fact_id": "f1", "target_type": "reflection", "target_id": "reflection.r1", "signal": "reinforces"},
                {"source_fact_id": "f1", "target_type": "reflection", "target_id": "r1", "signal": "reinforces"},
                # Contradictory reinforces + negates for same (f2, r2) -> both dropped.
                {"source_fact_id": "f2", "target_type": "reflection", "target_id": "r2", "signal": "reinforces"},
                {"source_fact_id": "f2", "target_type": "reflection", "target_id": "r2", "signal": "negates"},
            ],
        }

    with patch.object(fs, "_allm_call_with_retries", new=AsyncMock(side_effect=_multi_llm)):
        signals = await fs._allm_detect_signals("小天", new_facts, observations)

    assert signals is not None
    assert len(signals) == 1
    assert signals[0]["source_fact_id"] == "f1"
    assert signals[0]["target_id"] == "r1"
    assert signals[0]["signal"] == "reinforces"

    # Single-fact batch tolerates missing source_fact_id by attributing to the sole fact.
    async def _single_llm(*_a, **_kw):
        return {"signals": [{"target_type": "reflection", "target_id": "r1", "signal": "reinforces"}]}

    with patch.object(fs, "_allm_call_with_retries", new=AsyncMock(side_effect=_single_llm)):
        sole_signals = await fs._allm_detect_signals("小天", [new_facts[0]], observations)

    assert sole_signals is not None
    assert len(sole_signals) == 1
    assert sole_signals[0]["source_fact_id"] == "f1"

    # Mixed batch (1 fact with id + 1 legacy fact without id) must NOT attribute
    # sourceless signals to the sole id-bearing fact, while explicit valid ids pass.
    idless_legacy = {
        "text": "无 ID 遗留事实",
        "importance": 7,
        "entity": "master",
        "source": "user_observation",
        "created_at": "2026-12-01T10:00:00",
        "absorbed": False,
        "signal_processed": False,
    }

    async def _mixed_idless_llm(*_a, **_kw):
        return {
            "signals": [
                {"target_type": "reflection", "target_id": "r2", "signal": "reinforces"},
                {"source_fact_id": "f1", "target_type": "reflection", "target_id": "r1", "signal": "reinforces"},
            ],
        }

    with patch.object(fs, "_allm_call_with_retries", new=AsyncMock(side_effect=_mixed_idless_llm)):
        mixed_signals = await fs._allm_detect_signals("小天", [new_facts[0], idless_legacy], observations)

    assert mixed_signals is not None
    assert len(mixed_signals) == 1
    assert mixed_signals[0]["source_fact_id"] == "f1"
    assert mixed_signals[0]["target_id"] == "r1"


@pytest.mark.asyncio
async def test_weak_clue_dequeue_skips_fact_promoted_concurrently_by_dedup(tmp_path):
    """If dedup promotes a weak clue to importance >= 5 before weak-dequeue writes, keep signal_processed=False."""
    fs, _cm = _make_fs(tmp_path)
    promoted_row = _fact_row("f_promoted", "对花生过敏", importance=3, signal_processed=False)
    still_weak_row = _fact_row("f_still_weak", "路过一家咖啡馆", importance=2, signal_processed=False)
    fs._facts["小天"] = [promoted_row, still_weak_row]
    await fs.asave_facts("小天")

    orig_mark_weak = fs._amark_weak_clues_signal_processed

    async def _promote_before_dequeue(name: str, fact_ids: list[str]) -> None:
        # Simulate concurrent dedup commit promoting f_promoted to importance=7
        # and keeping signal_processed=False before weak dequeue acquires persist lock.
        async with fs._get_persist_alock(name):
            for row in fs._facts[name]:
                if row.get("id") == "f_promoted":
                    row["importance"] = 7
                    row["signal_processed"] = False
            fs.save_facts(name)
        await orig_mark_weak(name, fact_ids)

    with patch.object(fs, "_amark_weak_clues_signal_processed", side_effect=_promote_before_dequeue):
        sigs, batch_ids = await fs.adetect_pending_signals("小天")

    assert sigs == []
    assert batch_ids == []
    fs._facts.pop("小天", None)
    reloaded = {r["id"]: r for r in await fs.aload_facts("小天")}
    assert reloaded["f_promoted"]["importance"] == 7
    assert reloaded["f_promoted"]["signal_processed"] is False
    assert reloaded["f_still_weak"]["signal_processed"] is True


@pytest.mark.asyncio
async def test_exact_hash_ai_disclosure_upgrade_adopts_user_importance_and_reopens_stage2(tmp_path):
    """Exact-hash user confirmation of a weak ai_disclosure must promote importance, reopen Stage-2, and roll back cleanly."""
    fs, _cm = _make_fs(tmp_path)
    weak_ai = _fact_row(
        "f_ai_weak",
        "用户对花生严重过敏",
        importance=3,
        source="ai_disclosure",
        signal_processed=True,
    )
    fs._facts["小天"] = [weak_ai]
    await fs.asave_facts("小天")

    src_msg = _FakeMsg("我对花生严重过敏", "human", source_id="m_confirm")
    # 1) Save failure must roll back importance, source, and signal_processed cleanly.
    with patch.object(fs, "asave_facts", new=AsyncMock(side_effect=OSError("disk full"))):
        with pytest.raises(OSError, match="disk full"):
            await fs._apersist_new_facts(
                "小天",
                [{"text": "用户对花生严重过敏", "importance": 7, "entity": "master", "source_indices": [1]}],
                source_messages=[src_msg],
            )
    assert weak_ai["source"] == "ai_disclosure"
    assert weak_ai["importance"] == 3
    assert weak_ai["signal_processed"] is True

    # 2) Successful persist promotes importance 3 -> 7 and reopens Stage-2 (signal_processed=False).
    created = await fs._apersist_new_facts(
        "小天",
        [{"text": "用户对花生严重过敏", "importance": 7, "entity": "master", "source_indices": [1]}],
        source_messages=[src_msg],
    )
    assert created == []
    fs._facts.pop("小天", None)
    reloaded = next(r for r in await fs.aload_facts("小天") if r["id"] == "f_ai_weak")
    assert reloaded["source"] == "user_observation"
    assert reloaded["importance"] == 7
    assert reloaded["signal_processed"] is False


@pytest.mark.asyncio
async def test_fact_dedup_defers_chained_merge_without_dropping_pair_from_queue(tmp_path):
    """A chained merge whose candidate was mutated as a survivor earlier in the batch stays queued for the next round."""
    fs, _cm = _make_fs(tmp_path)
    resolver = FactDedupResolver(fs)
    row_a = _fact_row("fa", "喜欢喝燕麦拿铁", importance=6)
    row_b = _fact_row("fb", "早上习惯喝燕麦拿铁", importance=6)
    row_c = _fact_row("fc", "咖啡只喝燕麦拿铁", importance=6)
    fs._facts["小天"] = [row_a, row_b, row_c]
    await fs.asave_facts("小天")

    batch = [
        {"candidate_id": "fc", "existing_id": "fb", "candidate_text": row_c["text"], "existing_text": row_b["text"]},
        {"candidate_id": "fb", "existing_id": "fa", "candidate_text": row_b["text"], "existing_text": row_a["text"]},
    ]
    applied, processed_keys = await resolver._aapply_decisions(
        "小天",
        batch,
        [{"index": 0, "action": "merge"}, {"index": 1, "action": "merge"}],
    )
    assert applied == 1
    assert len(processed_keys) == 1
    # Pair 2 (fb -> fa) must NOT be marked processed so the next tick can still arbitrate it.
    assert ("fb", "fa", (None, None)) not in processed_keys
    fs._facts.pop("小天", None)
    live_ids = {r["id"] for r in await fs.aload_facts("小天")}
    assert live_ids == {"fa", "fb"}


@pytest.mark.asyncio
async def test_negative_keyword_hook_deduplicates_repeated_targets():
    from app.memory_server import signal_extraction

    observations = [
        {"id": "reflection.r1", "raw_id": "r1", "target_type": "reflection",
         "text": "喜欢熬夜", "entity": "master", "score": 1.0},
    ]
    fake_store = MagicMock()
    fake_store._aload_signal_targets = AsyncMock(return_value=observations)
    fake_store._allm_call_with_retries = AsyncMock(return_value={
        "targets": [
            {"target_id": "r1"},
            {"target_id": "reflection.r1"},
            {"target_id": "r1"},
        ],
    })
    dispatch_mock = AsyncMock(return_value=True)

    with (
        patch.object(signal_extraction.runtime, "fact_store", fake_store),
        patch.object(signal_extraction.runtime, "reflection_engine", MagicMock()),
        patch.object(signal_extraction.runtime, "persona_manager", MagicMock()),
        patch.object(signal_extraction, "scan_negative_keywords", return_value=True),
        patch.object(signal_extraction, "_adecide_negative_targets", new=AsyncMock(return_value=None)),
        patch.object(signal_extraction, "_adispatch_evidence_signals", dispatch_mock),
    ):
        await signal_extraction._amaybe_trigger_negative_keyword_hook(
            "小天", ["我不喜欢熬夜了，你别乱说"], "zh",
        )

    dispatch_mock.assert_awaited_once()
    dispatched_signals = dispatch_mock.await_args.args[1]
    assert len(dispatched_signals) == 1
    assert dispatched_signals[0]["target_id"] == "r1"
