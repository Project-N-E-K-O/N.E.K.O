# -*- coding: utf-8 -*-
"""Group 7 / R-11 — Full-refine 5 safety guards unit tests.

Covers:
1. ``source_ids`` deduplication preserving order (persona & reflection merge).
2. All-or-nothing merge rejection when any requested source is invalid.
3. 110s lock-free text-drift guard (mutation rejection + survivor non-stamping).
4. Collision-free output IDs under frozen clock / identical split texts + collision guard.
5. ``build_merge_reflection`` event time-window union across all sources and
   ontology validation via ``validate_reflection_ontology`` in split & merge.
"""
from __future__ import annotations

import re
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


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
    return cm


def _install_persona(tmpdir: str):
    from memory.event_log import EventLog
    from memory.persona import PersonaManager

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        event_log._config_manager = cm
        pm = PersonaManager(event_log=event_log)
        pm._config_manager = cm
    return pm


def _install_reflection(tmpdir: str):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        fact_store = FactStore()
        pm = PersonaManager(event_log=event_log)
        engine = ReflectionEngine(fact_store=fact_store, persona_manager=pm)
        event_log._config_manager = cm
        fact_store._config_manager = cm
        pm._config_manager = cm
        engine._config_manager = cm
    return engine


async def _seed_persona(pm, name: str, text: str, entity: str = "master", **overrides):
    persona = await pm.aensure_persona(name)
    entry = pm._normalize_entry(text)
    entry.update(overrides)
    pm._get_section_facts(persona, entity).append(entry)
    await pm.asave_persona(name, persona)
    persona = await pm.aensure_persona(name)
    return next(
        e for e in pm._get_section_facts(persona, entity)
        if isinstance(e, dict) and e.get("id") == entry.get("id")
    )


async def _seed_refl(engine, name: str, **kw):
    refls = await engine.aload_reflections(name)
    refl = engine._normalize_reflection({
        "id": kw.get("id", "r_test"),
        "text": kw.get("text", "text"),
        "entity": kw.get("entity", "master"),
        "status": kw.get("status", "pending"),
        "source_fact_ids": kw.get("source_fact_ids", []),
        "created_at": kw.get("created_at", datetime.now().isoformat()),
        "relation_type": kw.get("relation_type"),
        "temporal_scope": kw.get("temporal_scope"),
    })
    for k, v in kw.items():
        if k not in refl or k in {
            "protected", "permanently_suppressed", "fact_source_counts",
            "counted_fact_ids", "subject", "event_start_at", "event_end_at",
            "event_when_raw", "confirmed_at", "auto_confirmed",
        }:
            refl[k] = v
    refls.append(refl)
    await engine.asave_reflections(name, refls)
    return refl


def _annot_persona(entry: dict, entity: str = "master") -> dict:
    from memory.refine import annotate_entry
    return annotate_entry(entry, type_="persona", entity=entity)


def _annot_refl(entry: dict, entity: str = "master") -> dict:
    from memory.refine import annotate_entry
    return annotate_entry(entry, type_="reflection", entity=entity)


def _retired_marker() -> dict:
    from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression
    return {
        PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
            "retired_in_test", datetime.now().isoformat(),
        ),
    }


# ── 1. source_ids deduplication preserving order ─────────────────────


@pytest.mark.asyncio
async def test_persona_merge_normalizes_duplicate_self_to_modify_and_dedupes_preserving_order(tmp_path):
    # Duplicate single ID [p1, p1] with writable text dedupes to one source and
    # normalizes to an in-place modify rather than a 2-source merge.
    pm_self = _install_persona(str(tmp_path / "self_merge"))
    p1 = await _seed_persona(pm_self, "小天", "喜欢咖啡", id="p1")
    p2 = await _seed_persona(pm_self, "小天", "每天早上喝美式", id="p2")
    self_cluster = [_annot_persona(p1), _annot_persona(p2)]

    dup_actions = [{
        "action": "merge",
        "source_ids": ["p1", "p1"],
        "produce": {"text": "重复合并"},
    }]
    assert await pm_self.apply_refine_actions("小天", "master", self_cluster, dup_actions, "h_dup") == 1
    section = pm_self._get_section_facts(await pm_self.aensure_persona("小天"), "master")
    by_id = {e["id"]: e for e in section}
    assert set(by_id) == {"p1", "p2"}
    assert by_id["p1"]["text"] == "重复合并"
    assert [h["text"] for h in by_id["p1"]["version_history"]] == ["喜欢咖啡"]
    assert by_id["p1"]["version_history"][0]["reason"] == "refine_merge_into_one"
    assert by_id["p1"]["last_refine_cluster_hash"] == "h_dup"
    assert by_id["p1"]["last_refine_at"]
    assert by_id["p2"]["last_refine_cluster_hash"] == "h_dup"

    # Without writable text, duplicate single ID [p1, p1] stays a merge and is rejected.
    pm_empty = _install_persona(str(tmp_path / "empty_self_merge"))
    ep1 = await _seed_persona(pm_empty, "小天", "喜欢咖啡", id="p1")
    ep2 = await _seed_persona(pm_empty, "小天", "每天早上喝美式", id="p2")
    empty_cluster = [_annot_persona(ep1), _annot_persona(ep2)]
    empty_dup_actions = [{
        "action": "merge",
        "source_ids": ["p1", "p1"],
        "produce": {"text": "   "},
    }]
    assert await pm_empty.apply_refine_actions("小天", "master", empty_cluster, empty_dup_actions, "h_empty") == 0
    empty_by_id = {
        e["id"]: e
        for e in pm_empty._get_section_facts(await pm_empty.aensure_persona("小天"), "master")
    }
    assert set(empty_by_id) == {"p1", "p2"}
    assert empty_by_id["p1"]["text"] == "喜欢咖啡"
    assert empty_by_id["p1"].get("last_refine_cluster_hash") is None

    # Repeated ID alongside a second ID dedupes preserving order (2 history items, not 3).
    pm_dedup = _install_persona(str(tmp_path / "dedup"))
    dp1 = await _seed_persona(pm_dedup, "小天", "喜欢咖啡", id="p1")
    dp2 = await _seed_persona(pm_dedup, "小天", "每天早上喝美式", id="p2")
    dedup_cluster = [_annot_persona(dp1), _annot_persona(dp2)]
    repeated_actions = [{
        "action": "merge",
        "source_ids": ["p2", "p1", "p2"],
        "produce": {"text": "每天早上喝美式咖啡"},
    }]
    assert await pm_dedup.apply_refine_actions("小天", "master", dedup_cluster, repeated_actions, "h_dedup") == 1
    section = pm_dedup._get_section_facts(await pm_dedup.aensure_persona("小天"), "master")
    merged = next(e for e in section if e["text"] == "每天早上喝美式咖啡")
    assert [h["text"] for h in merged["version_history"]] == ["每天早上喝美式", "喜欢咖啡"]


@pytest.mark.asyncio
async def test_reflection_merge_normalizes_duplicate_self_to_modify_and_avoids_double_counting(tmp_path):
    # Duplicate single ID [r1, r1] with writable text dedupes to one source and
    # normalizes to an in-place modify without double-counting r1's facts.
    engine_self = _install_reflection(str(tmp_path / "self_merge"))
    r1 = await _seed_refl(
        engine_self, "小天", id="r1", text="爱喝拿铁",
        source_fact_ids=["f1"],
        fact_source_counts={"user": 1, "ai": 0},
        counted_fact_ids=["f1"],
        subject="coffee_1",
    )
    r2 = await _seed_refl(
        engine_self, "小天", id="r2", text="每天喝拿铁",
        source_fact_ids=["f2"],
        fact_source_counts={"user": 1, "ai": 0},
        counted_fact_ids=["f2"],
        subject="coffee_2",
    )
    self_cluster = [_annot_refl(r1), _annot_refl(r2)]

    dup_actions = [{
        "action": "merge",
        "source_ids": ["r1", "r1"],
        "produce": {"text": "重复合并"},
    }]
    assert await engine_self.apply_refine_actions("小天", "master", self_cluster, dup_actions, "h_rdup") == 1
    by_id = {r["id"]: r for r in await engine_self.aload_reflections("小天")}
    assert set(by_id) == {"r1", "r2"}
    assert by_id["r1"]["text"] == "重复合并"
    assert by_id["r1"]["fact_source_counts"] == {"user": 1, "ai": 0}
    assert by_id["r1"]["source_fact_ids"] == ["f1"]
    assert [h["old_text"] for h in by_id["r1"]["modification_history"]] == ["爱喝拿铁"]
    assert by_id["r1"]["modification_history"][0]["reason"] == "refine_merge_into_one"
    assert by_id["r1"]["last_refine_cluster_hash"] == "h_rdup"
    assert by_id["r1"]["last_refine_at"]
    assert by_id["r2"]["last_refine_cluster_hash"] == "h_rdup"

    # Without writable text, duplicate single ID [r1, r1] stays a merge and is rejected.
    engine_empty = _install_reflection(str(tmp_path / "empty_self_merge"))
    er1 = await _seed_refl(
        engine_empty, "小天", id="r1", text="爱喝拿铁",
        source_fact_ids=["f1"],
        fact_source_counts={"user": 1, "ai": 0},
        counted_fact_ids=["f1"],
        subject="coffee_1",
    )
    er2 = await _seed_refl(
        engine_empty, "小天", id="r2", text="每天喝拿铁",
        source_fact_ids=["f2"],
        fact_source_counts={"user": 1, "ai": 0},
        counted_fact_ids=["f2"],
        subject="coffee_2",
    )
    empty_cluster = [_annot_refl(er1), _annot_refl(er2)]
    empty_dup_actions = [{
        "action": "merge",
        "source_ids": ["r1", "r1"],
        "produce": {"text": "   "},
    }]
    assert await engine_empty.apply_refine_actions("小天", "master", empty_cluster, empty_dup_actions, "h_rempty") == 0
    empty_by_id = {r["id"]: r for r in await engine_empty.aload_reflections("小天")}
    assert set(empty_by_id) == {"r1", "r2"}
    assert empty_by_id["r1"]["text"] == "爱喝拿铁"
    assert empty_by_id["r1"].get("last_refine_cluster_hash") is None

    # Repeated ID [r2, r1, r2] dedupes preserving order and does not double-count r2's facts.
    engine_dedup = _install_reflection(str(tmp_path / "dedup"))
    dr1 = await _seed_refl(
        engine_dedup, "小天", id="r1", text="爱喝拿铁",
        source_fact_ids=["f1"],
        fact_source_counts={"user": 1, "ai": 0},
        counted_fact_ids=["f1"],
        subject="coffee_1",
    )
    dr2 = await _seed_refl(
        engine_dedup, "小天", id="r2", text="每天喝拿铁",
        source_fact_ids=["f2"],
        fact_source_counts={"user": 1, "ai": 0},
        counted_fact_ids=["f2"],
        subject="coffee_2",
    )
    dedup_cluster = [_annot_refl(dr1), _annot_refl(dr2)]
    repeated_actions = [{
        "action": "merge",
        "source_ids": ["r2", "r1", "r2"],
        "produce": {"text": "习惯每天喝拿铁"},
    }]
    assert await engine_dedup.apply_refine_actions("小天", "master", dedup_cluster, repeated_actions, "h_rdedup") == 1
    refls = await engine_dedup.aload_reflections("小天")
    merged = next(r for r in refls if r["text"] == "习惯每天喝拿铁")
    assert merged["fact_source_counts"] == {"user": 2, "ai": 0}
    assert merged["subject"] == "coffee_2"


@pytest.mark.asyncio
async def test_merge_and_single_actions_reject_unhashable_ids(tmp_path):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "a", id="p1")
    p2 = await _seed_persona(pm, "小天", "b", id="p2")
    p_cluster = [_annot_persona(p1), _annot_persona(p2)]
    bad_actions = [
        {"action": "merge", "source_ids": [{"id": "p1"}, "p2"], "produce": {"text": "bad"}},
        {"action": "discard", "source_id": ["p1"]},
        {"action": "modify", "source_id": {"id": "p1"}, "produce": {"text": "bad"}},
        {"action": "split", "source_id": ["p1"], "produce": [{"text": "x"}, {"text": "y"}]},
    ]
    assert await pm.apply_refine_actions("小天", "master", p_cluster, bad_actions, "h_bad_p") == 0

    engine = _install_reflection(str(tmp_path / "refl"))
    r1 = await _seed_refl(engine, "小天", id="r1", text="a")
    r2 = await _seed_refl(engine, "小天", id="r2", text="b")
    r_cluster = [_annot_refl(r1), _annot_refl(r2)]
    assert await engine.apply_refine_actions("小天", "master", r_cluster, bad_actions, "h_bad_r") == 0


# ── 2. All-or-nothing merge ──────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["missing_live", "out_of_cluster", "protected", "suppressed"])
async def test_persona_merge_all_or_nothing_aborts_when_any_source_invalid(tmp_path, reason):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "喜欢抹茶", id="p1")
    p2 = await _seed_persona(pm, "小天", "喜欢焙茶", id="p2")
    p3 = await _seed_persona(
        pm, "小天", "喜欢乌龙茶", id="p3",
        protected=(reason == "protected"),
    )
    cluster = [_annot_persona(p1), _annot_persona(p2), _annot_persona(p3)]

    if reason == "missing_live":
        persona = await pm.aensure_persona("小天")
        section = pm._get_section_facts(persona, "master")
        section[:] = [e for e in section if e.get("id") != "p3"]
        await pm.asave_persona("小天", persona)
        source_ids = ["p1", "p2", "p3"]
    elif reason == "out_of_cluster":
        source_ids = ["p1", "p2", "p_foreign"]
    elif reason == "suppressed":
        persona = await pm.aensure_persona("小天")
        for e in pm._get_section_facts(persona, "master"):
            if e.get("id") == "p3":
                e.update(_retired_marker())
        await pm.asave_persona("小天", persona)
        source_ids = ["p1", "p2", "p3"]
    else:
        source_ids = ["p1", "p2", "p3"]

    actions = [{
        "action": "merge",
        "source_ids": source_ids,
        "produce": {"text": "喜欢各种日本茶和乌龙茶"},
    }]
    assert await pm.apply_refine_actions("小天", "master", cluster, actions, "h_aon_p") == 0

    section = pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    by_id = {e["id"]: e for e in section}
    assert "p1" in by_id and "p2" in by_id
    assert all(e["text"] != "喜欢各种日本茶和乌龙茶" for e in section)
    assert by_id["p1"].get("last_refine_cluster_hash") is None
    assert by_id["p2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
async def test_persona_merge_aborts_if_one_source_consumed_earlier_and_skips_stamping_partners(tmp_path):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "条目一", id="p1")
    p2 = await _seed_persona(pm, "小天", "条目二", id="p2")
    p3 = await _seed_persona(pm, "小天", "条目三", id="p3")
    cluster = [_annot_persona(p1), _annot_persona(p2), _annot_persona(p3)]

    actions = [
        {"action": "discard", "source_id": "p3", "reason": "drop"},
        {"action": "merge", "source_ids": ["p1", "p2", "p3"], "produce": {"text": "合三为一"}},
    ]
    assert await pm.apply_refine_actions("小天", "master", cluster, actions, "h_consumed") == 1
    section = pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    by_id = {e["id"]: e for e in section}
    assert set(by_id) == {"p1", "p2"}
    # Partners of an aborted merge stay unstamped so the next pass re-judges them.
    assert by_id["p1"].get("last_refine_cluster_hash") is None
    assert by_id["p2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["missing_live", "out_of_cluster", "protected", "suppressed"])
async def test_reflection_merge_all_or_nothing_aborts_when_any_source_invalid(tmp_path, reason):
    engine = _install_reflection(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id="r1", text="喜欢抹茶")
    r2 = await _seed_refl(engine, "小天", id="r2", text="喜欢焙茶")
    r3 = await _seed_refl(
        engine, "小天", id="r3", text="喜欢乌龙茶",
        protected=(reason == "protected"),
    )
    cluster = [_annot_refl(r1), _annot_refl(r2), _annot_refl(r3)]

    if reason == "missing_live":
        refls = [r for r in await engine.aload_reflections("小天") if r["id"] != "r3"]
        await engine.asave_reflections("小天", refls)
        source_ids = ["r1", "r2", "r3"]
    elif reason == "out_of_cluster":
        source_ids = ["r1", "r2", "r_foreign"]
    elif reason == "suppressed":
        refls = await engine.aload_reflections("小天")
        for r in refls:
            if r["id"] == "r3":
                r.update(_retired_marker())
        await engine.asave_reflections("小天", refls)
        source_ids = ["r1", "r2", "r3"]
    else:
        source_ids = ["r1", "r2", "r3"]

    actions = [{
        "action": "merge",
        "source_ids": source_ids,
        "produce": {"text": "喜欢各种茶"},
    }]
    assert await engine.apply_refine_actions("小天", "master", cluster, actions, "h_aon_r") == 0

    refls = await engine.aload_reflections("小天")
    by_id = {r["id"]: r for r in refls}
    assert "r1" in by_id and "r2" in by_id
    assert all(r["text"] != "喜欢各种茶" for r in refls)
    assert by_id["r1"].get("last_refine_cluster_hash") is None
    assert by_id["r2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
async def test_reflection_merge_aborts_if_one_source_consumed_earlier_and_skips_stamping_partners(tmp_path):
    engine = _install_reflection(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id="r1", text="反思一")
    r2 = await _seed_refl(engine, "小天", id="r2", text="反思二")
    r3 = await _seed_refl(engine, "小天", id="r3", text="反思三")
    cluster = [_annot_refl(r1), _annot_refl(r2), _annot_refl(r3)]

    actions = [
        {"action": "discard", "source_id": "r3", "reason": "drop"},
        {"action": "merge", "source_ids": ["r1", "r2", "r3"], "produce": {"text": "合三为一"}},
    ]
    assert await engine.apply_refine_actions("小天", "master", cluster, actions, "h_rconsumed") == 1
    by_id = {r["id"]: r for r in await engine.aload_reflections("小天")}
    assert set(by_id) == {"r1", "r2"}
    assert by_id["r1"].get("last_refine_cluster_hash") is None
    assert by_id["r2"].get("last_refine_cluster_hash") is None


# ── 3. 110s lock-free text-drift guard ───────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actions",
    [
        [{"action": "split", "source_id": "p1", "produce": [{"text": "A"}, {"text": "B"}]}],
        [{"action": "merge", "source_ids": ["p1", "p2"], "produce": {"text": "merged"}}],
        [{"action": "modify", "source_id": "p1", "produce": {"text": "rewritten"}, "reason": "r"}],
        [{"action": "discard", "source_id": "p1", "reason": "drop"}],
    ],
)
async def test_persona_text_drift_blocks_all_mutations_and_stamping(tmp_path, actions):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "旧文本一", id="p1")
    p2 = await _seed_persona(pm, "小天", "稳定文本二", id="p2")
    cluster = [_annot_persona(p1), _annot_persona(p2)]

    # Simulate concurrent edit during the 110s unlocked LLM window.
    persona = await pm.aensure_persona("小天")
    for e in pm._get_section_facts(persona, "master"):
        if e.get("id") == "p1":
            e["text"] = "并发改写后的新文本一"
    await pm.asave_persona("小天", persona)

    assert await pm.apply_refine_actions("小天", "master", cluster, actions, "h_drift_p") == 0
    section = pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    by_id = {e["id"]: e for e in section}
    assert set(by_id) == {"p1", "p2"}
    assert by_id["p1"]["text"] == "并发改写后的新文本一"
    assert by_id["p1"].get("last_refine_cluster_hash") is None
    assert by_id["p2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
async def test_persona_text_drift_noop_skips_drifted_stamp_and_explicit_snapshots_work(tmp_path):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "旧文本一", id="p1")
    p2 = await _seed_persona(pm, "小天", "稳定文本二", id="p2")
    cluster = [_annot_persona(p1), _annot_persona(p2)]

    # Mutate p1 on disk during LLM call; LLM returns explicit no-op [].
    persona = await pm.aensure_persona("小天")
    for e in pm._get_section_facts(persona, "master"):
        if e.get("id") == "p1":
            e["text"] = "新文本一"
    await pm.asave_persona("小天", persona)

    assert await pm.apply_refine_actions("小天", "master", cluster, [], "h_noop_drift") == 0
    by_id = {
        e["id"]: e
        for e in pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    }
    assert by_id["p1"].get("last_refine_cluster_hash") is None
    assert by_id["p2"]["last_refine_cluster_hash"] == "h_noop_drift"

    # Explicit text_snapshots overrides cluster entry text even if cluster holds latest text.
    fresh_cluster = [_annot_persona(by_id["p1"]), _annot_persona(by_id["p2"])]
    assert await pm.apply_refine_actions(
        "小天", "master", fresh_cluster,
        [{"action": "modify", "source_id": "p2", "produce": {"text": "should_skip"}}],
        "h_explicit_snap",
        text_snapshots={"p2": "已过期的快照"},
    ) == 0
    by_id = {
        e["id"]: e
        for e in pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    }
    assert by_id["p2"]["text"] == "稳定文本二"


@pytest.mark.asyncio
async def test_persona_own_modify_still_stamps_and_blocks_second_action_on_same_id(tmp_path):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "原文", id="p1")
    cluster = [_annot_persona(p1)]

    actions = [
        {"action": "modify", "source_id": "p1", "produce": {"text": "改写一次"}, "reason": "r1"},
        {"action": "discard", "source_id": "p1", "reason": "should_be_skipped"},
    ]
    assert await pm.apply_refine_actions("小天", "master", cluster, actions, "h_mod_stamp") == 1
    by_id = {
        e["id"]: e
        for e in pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    }
    assert by_id["p1"]["text"] == "改写一次"
    assert by_id["p1"]["last_refine_cluster_hash"] == "h_mod_stamp"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actions",
    [
        [{"action": "split", "source_id": "r1", "produce": [{"text": "A"}, {"text": "B"}]}],
        [{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "merged"}}],
        [{"action": "modify", "source_id": "r1", "produce": {"text": "rewritten"}, "reason": "r"}],
        [{"action": "discard", "source_id": "r1", "reason": "drop"}],
    ],
)
async def test_reflection_text_drift_blocks_all_mutations_and_stamping(tmp_path, actions):
    engine = _install_reflection(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id="r1", text="旧反思一")
    r2 = await _seed_refl(engine, "小天", id="r2", text="稳定反思二")
    cluster = [_annot_refl(r1), _annot_refl(r2)]

    # Simulate concurrent edit during the 110s unlocked LLM window.
    refls = await engine.aload_reflections("小天")
    for r in refls:
        if r["id"] == "r1":
            r["text"] = "并发改写后的新反思一"
    await engine.asave_reflections("小天", refls)

    assert await engine.apply_refine_actions("小天", "master", cluster, actions, "h_drift_r") == 0
    by_id = {r["id"]: r for r in await engine.aload_reflections("小天")}
    assert set(by_id) == {"r1", "r2"}
    assert by_id["r1"]["text"] == "并发改写后的新反思一"
    assert by_id["r1"].get("last_refine_cluster_hash") is None
    assert by_id["r2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
async def test_reflection_text_drift_noop_mixed_batch_and_explicit_snapshots(tmp_path):
    engine = _install_reflection(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id="r1", text="旧反思一")
    r2 = await _seed_refl(engine, "小天", id="r2", text="稳定反思二")
    r3 = await _seed_refl(engine, "小天", id="r3", text="待清理反思三")
    cluster = [_annot_refl(r1), _annot_refl(r2), _annot_refl(r3)]

    refls = await engine.aload_reflections("小天")
    for r in refls:
        if r["id"] == "r1":
            r["text"] = "并发更新后的反思一"
    await engine.asave_reflections("小天", refls)

    # Mixed batch: merge([r1, r2]) aborts on r1 drift; discard(r3) succeeds;
    # neither r1 nor r2 gets stamped.
    actions = [
        {"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "merged"}},
        {"action": "discard", "source_id": "r3", "reason": "cleanup"},
    ]
    assert await engine.apply_refine_actions("小天", "master", cluster, actions, "h_mix_drift") == 1
    by_id = {r["id"]: r for r in await engine.aload_reflections("小天")}
    assert set(by_id) == {"r1", "r2"}
    assert by_id["r1"].get("last_refine_cluster_hash") is None
    assert by_id["r2"].get("last_refine_cluster_hash") is None

    # No-op [] stamps non-drifted r2 while leaving drifted r1 unstamped.
    cluster_two = [_annot_refl(r1), _annot_refl(r2)]
    assert await engine.apply_refine_actions("小天", "master", cluster_two, [], "h_rnoop") == 0
    by_id = {r["id"]: r for r in await engine.aload_reflections("小天")}
    assert by_id["r1"].get("last_refine_cluster_hash") is None
    assert by_id["r2"]["last_refine_cluster_hash"] == "h_rnoop"

    # Explicit text_snapshots catches drift even if cluster holds latest text.
    fresh_cluster = [_annot_refl(by_id["r1"]), _annot_refl(by_id["r2"])]
    assert await engine.apply_refine_actions(
        "小天", "master", fresh_cluster,
        [{"action": "modify", "source_id": "r2", "produce": {"text": "should_skip"}}],
        "h_rexplicit",
        text_snapshots={"r2": "过期的反思快照"},
    ) == 0
    by_id = {r["id"]: r for r in await engine.aload_reflections("小天")}
    assert by_id["r2"]["text"] == "稳定反思二"


# ── 4. Collision-free output IDs ─────────────────────────────────────


def test_refine_persona_and_reflection_ids_are_collision_free_under_frozen_clock():
    from memory._reflection.schema import refine_reflection_id
    from memory.persona.refinement import RefinementMixin

    fixed_now = datetime(2026, 6, 15, 12, 0, 0)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    with patch("memory.persona.refinement.datetime", _FrozenDatetime):
        persona_ids = [RefinementMixin._refine_persona_id("相同文本") for _ in range(50)]
    assert len(set(persona_ids)) == 50
    assert all(re.fullmatch(r"per_[0-9a-f]{16}", pid) for pid in persona_ids)

    refl_ids = [refine_reflection_id("相同文本", now=fixed_now) for _ in range(50)]
    assert len(set(refl_ids)) == 50
    assert all(re.fullmatch(r"ref_[0-9a-f]{16}", rid) for rid in refl_ids)


@pytest.mark.asyncio
async def test_split_identical_texts_and_collision_guard(tmp_path):
    pm = _install_persona(str(tmp_path))
    p1 = await _seed_persona(pm, "小天", "复合条目", id="p1")
    cluster = [_annot_persona(p1)]
    split_action = [{
        "action": "split",
        "source_id": "p1",
        "produce": [{"text": "相同片段"}, {"text": "相同片段"}],
    }]
    assert await pm.apply_refine_actions("小天", "master", cluster, split_action, "h_id_ok") == 1
    section = pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    produced = [e for e in section if e.get("text") == "相同片段"]
    assert len(produced) == 2
    assert produced[0]["id"] != produced[1]["id"]

    # Belt-and-suspenders collision guard: if IDs collide under a mocked factory, skip safely.
    p2 = await _seed_persona(pm, "小天", "待拆条目", id="p2")
    with patch.object(pm, "_refine_persona_id", return_value="per_constant"):
        applied = await pm.apply_refine_actions(
            "小天", "master", [_annot_persona(p2)],
            [{"action": "split", "source_id": "p2", "produce": [{"text": "a"}, {"text": "b"}]}],
            "h_collide",
        )
    assert applied == 0
    by_id = {e["id"]: e for e in pm._get_section_facts(await pm.aensure_persona("小天"), "master")}
    assert "p2" in by_id and "per_constant" not in by_id


# ── 5. Event window union & ontology validation ──────────────────────


def test_build_merge_reflection_unions_event_windows_across_all_sources():
    from memory._reflection.refine import build_merge_reflection

    now = datetime(2026, 7, 1, 12, 0, 0)
    kwargs = {"id_factory": lambda t: f"ref_{t}", "normalizer": lambda e: e}

    # Bounded union: srcs[0] is newer, srcs[1] is older -> earliest start, latest end.
    newer = {
        "id": "r_new", "text": "六月在东京出差", "status": "confirmed",
        "confirmed_at": "2026-06-15T10:00:00", "auto_confirmed": True,
        "created_at": "2026-06-20T00:00:00",
        "event_start_at": "2026-06-01T00:00:00",
        "event_end_at": "2026-06-15T23:59:59",
        "event_when_raw": {"start": {"offset": -19, "unit": "day"}, "end": {"offset": -5, "unit": "day"}},
    }
    older = {
        "id": "r_old", "text": "三月去过东京", "status": "confirmed",
        "confirmed_at": "2026-03-10T08:00:00", "auto_confirmed": True,
        "created_at": "2026-03-11T00:00:00",
        "event_start_at": "2026-03-01T00:00:00",
        "event_end_at": "2026-03-10T23:59:59",
    }
    merged = build_merge_reflection([newer, older], [], {"text": "多次去东京"}, "master", now, **kwargs)
    assert merged["event_start_at"] == "2026-03-01T00:00:00"
    assert merged["event_end_at"] == "2026-06-15T23:59:59"
    # Existing confirmed_at & auto_confirmed behavior stays intact.
    assert merged["confirmed_at"] == "2026-03-10T08:00:00"
    assert merged["auto_confirmed"] is True

    # Open-ended union: any explicitly windowed source with end=None keeps end=None.
    open_ended = {
        "id": "r_open", "text": "四月起开始学日语", "status": "pending",
        "created_at": "2026-04-05T00:00:00",
        "event_start_at": "2026-04-01T00:00:00",
        "event_end_at": None,
    }
    merged_open = build_merge_reflection([older, open_ended], [], {"text": "持续学日语"}, "master", now, **kwargs)
    assert merged_open["event_start_at"] == "2026-03-01T00:00:00"
    assert merged_open["event_end_at"] is None

    # Undated srcs[0] + explicitly windowed srcs[1] preserves srcs[1]'s window.
    undated = {"id": "r_none", "text": "无日期", "status": "pending"}
    merged_from_second = build_merge_reflection([undated, older], [], {"text": "合并"}, "master", now, **kwargs)
    assert merged_from_second["event_start_at"] == "2026-03-01T00:00:00"
    assert merged_from_second["event_end_at"] == "2026-03-10T23:59:59"

    # Aware timestamps with different offsets compare by instant, preserving original ISO.
    tz_early = {
        "id": "r_tz1", "text": "tz1", "status": "pending",
        "event_start_at": "2026-01-01T00:30:00+02:00",  # 2025-12-31T22:30:00Z
        "event_end_at": "2026-01-01T00:30:00+02:00",
    }
    tz_late = {
        "id": "r_tz2", "text": "tz2", "status": "pending",
        "event_start_at": "2025-12-31T23:00:00+00:00",  # 2025-12-31T23:00:00Z
        "event_end_at": "2025-12-31T23:00:00+00:00",
    }
    merged_tz = build_merge_reflection([tz_late, tz_early], [], {"text": "tz"}, "master", now, **kwargs)
    assert merged_tz["event_start_at"] == "2026-01-01T00:30:00+02:00"
    assert merged_tz["event_end_at"] == "2025-12-31T23:00:00+00:00"

    # Synthesis-time created_at fallback bounds are not promoted into explicit windows.
    fallback_a = {
        "id": "r_fb1", "text": "fb1", "status": "pending",
        "created_at": "2026-01-01T00:00:00",
        "event_start_at": "2026-01-01T00:00:00",
        "event_end_at": "2026-01-01T00:00:00",
    }
    fallback_b = {
        "id": "r_fb2", "text": "fb2", "status": "pending",
        "created_at": "2026-05-01T00:00:00",
        "event_start_at": "2026-05-01T00:00:00",
        "event_end_at": "2026-05-01T00:00:00",
    }
    merged_fb = build_merge_reflection([fallback_a, fallback_b], [], {"text": "fb"}, "master", now, **kwargs)
    assert merged_fb["event_start_at"] is None
    assert merged_fb["event_end_at"] is None


def test_build_split_and_merge_validate_ontology_and_fallback_safely():
    from memory._reflection.refine import build_merge_reflection, build_split_reflection

    now = datetime(2026, 7, 1, 12, 0, 0)
    kwargs = {"id_factory": lambda t: f"ref_{t}", "normalizer": lambda e: e}

    valid_src = {
        "id": "r1", "text": "src1", "status": "pending",
        "relation_type": "habit", "temporal_scope": "pattern",
    }
    corrupt_src = {
        "id": "r_bad", "text": "src_bad", "status": "pending",
        "relation_type": "dynamic",  # invalid for entity='master'
        "temporal_scope": "yesterday",  # unknown temporal_scope
    }

    # Split: cross-entity relation_type rejected, valid temporal_scope kept.
    split_cross = build_split_reflection(
        valid_src,
        {"text": "piece1", "relation_type": "dynamic", "temporal_scope": "state"},
        "master", now, split_count=2, **kwargs,
    )
    assert split_cross["relation_type"] == "habit"
    assert split_cross["temporal_scope"] == "state"

    # Split: unknown temporal_scope rejected, valid relation_type kept.
    split_bad_ts = build_split_reflection(
        valid_src,
        {"text": "piece2", "relation_type": "preference", "temporal_scope": "forever"},
        "master", now, split_count=2, **kwargs,
    )
    assert split_bad_ts["relation_type"] == "preference"
    assert split_bad_ts["temporal_scope"] == "pattern"

    # Split: non-string/unhashable produce values never crash and fall back cleanly.
    split_unhashable = build_split_reflection(
        valid_src,
        {"text": "piece3", "relation_type": ["bad"], "temporal_scope": {"k": 1}},
        "master", now, split_count=2, **kwargs,
    )
    assert split_unhashable["relation_type"] == "habit"
    assert split_unhashable["temporal_scope"] == "pattern"

    # Split: corrupt source also rejected -> None (never stores bogus strings).
    split_corrupt = build_split_reflection(
        corrupt_src,
        {"text": "piece4", "relation_type": "nonsense", "temporal_scope": "bogus"},
        "master", now, split_count=2, **kwargs,
    )
    assert split_corrupt["relation_type"] is None
    assert split_corrupt["temporal_scope"] is None

    # Merge: invalid produce falls back to first valid source across srcs.
    merged_fallback = build_merge_reflection(
        [corrupt_src, valid_src], [],
        {"text": "m1", "relation_type": "milestone", "temporal_scope": "invalid_scope"},
        "master", now, **kwargs,
    )
    assert merged_fallback["relation_type"] == "habit"
    assert merged_fallback["temporal_scope"] == "pattern"

    # Merge: entity-appropriate ontology passes validation.
    merged_rel = build_merge_reflection(
        [corrupt_src, valid_src], [],
        {"text": "m2", "relation_type": "dynamic", "temporal_scope": "episode"},
        "relationship", now, **kwargs,
    )
    assert merged_rel["relation_type"] == "dynamic"
    assert merged_rel["temporal_scope"] == "episode"

    # Merge: when all sources and produce are invalid, both fields become None.
    merged_none = build_merge_reflection(
        [corrupt_src], [],
        {"text": "m3", "relation_type": "bogus", "temporal_scope": 123},
        "master", now, **kwargs,
    )
    assert merged_none["relation_type"] is None
    assert merged_none["temporal_scope"] is None


@pytest.mark.asyncio
async def test_reflection_apply_refine_validates_ontology_end_to_end(tmp_path):
    engine = _install_reflection(str(tmp_path))
    r1 = await _seed_refl(
        engine, "小天", id="r1", text="爱喝美式且早起",
        relation_type="habit", temporal_scope="pattern",
    )
    cluster = [_annot_refl(r1)]
    actions = [{
        "action": "split",
        "source_id": "r1",
        "produce": [
            {"text": "爱喝美式", "relation_type": "bogus_rel", "temporal_scope": "bogus_ts"},
            {"text": "每天早起", "relation_type": "preference", "temporal_scope": "state"},
        ],
    }]
    assert await engine.apply_refine_actions("小天", "master", cluster, actions, "h_ont") == 1
    by_text = {r["text"]: r for r in await engine.aload_reflections("小天")}
    assert by_text["爱喝美式"]["relation_type"] == "habit"
    assert by_text["爱喝美式"]["temporal_scope"] == "pattern"
    assert by_text["每天早起"]["relation_type"] == "preference"
    assert by_text["每天早起"]["temporal_scope"] == "state"


def test_dst_fallback_aware_timestamps_order_by_utc_in_window_and_latest_source():
    from datetime import timezone
    from memory._reflection.refine import (
        _latest_temporal_source,
        _merged_event_window,
        _temporal_sort_key,
        build_merge_reflection,
    )

    earlier_iso = "2026-11-01T01:50:00-04:00"  # 05:50 UTC (before DST fall-back)
    later_iso = "2026-11-01T01:10:00-05:00"    # 06:10 UTC (after DST fall-back)
    assert _temporal_sort_key(earlier_iso) == datetime(2026, 11, 1, 5, 50, tzinfo=timezone.utc)
    assert _temporal_sort_key(later_iso) == datetime(2026, 11, 1, 6, 10, tzinfo=timezone.utc)

    earlier_src = {
        "id": "r_dst_early", "text": "early", "status": "pending",
        "event_start_at": earlier_iso, "event_end_at": earlier_iso,
        "event_when_raw": {"start": {"offset": -2, "unit": "hour"}, "end": None},
    }
    later_src = {
        "id": "r_dst_late", "text": "late", "status": "pending",
        "event_start_at": later_iso, "event_end_at": later_iso,
        "event_when_raw": {"start": {"offset": -1, "unit": "hour"}, "end": None},
    }

    assert _merged_event_window([later_src, earlier_src]) == (earlier_iso, later_iso)
    assert _latest_temporal_source([earlier_src, later_src]) is later_src
    assert _latest_temporal_source([later_src, earlier_src]) is later_src

    merged = build_merge_reflection(
        [earlier_src, later_src], [], {"text": "dst_merged"}, "master",
        datetime(2026, 11, 2, 0, 0, 0),
        id_factory=lambda t: f"ref_{t}",
        normalizer=lambda e: e,
    )
    assert merged["event_start_at"] == earlier_iso
    assert merged["event_end_at"] == later_iso
    assert merged["event_when_raw"] == later_src["event_when_raw"]


def test_merged_event_window_preserves_end_only_explicit_window():
    from memory._reflection.refine import _merged_event_window, build_merge_reflection

    end_only = {
        "id": "r_end_only", "text": "二月前完成", "status": "pending",
        "event_start_at": None,
        "event_end_at": "2026-02-01T00:00:00",
    }
    later = {
        "id": "r_later", "text": "六月复盘", "status": "pending",
        "event_start_at": "2026-06-01T00:00:00",
        "event_end_at": "2026-06-15T00:00:00",
    }

    assert _merged_event_window([later, end_only]) == (
        "2026-02-01T00:00:00",
        "2026-06-15T00:00:00",
    )
    merged = build_merge_reflection(
        [later, end_only], [], {"text": "含截止窗口的合并"}, "master",
        datetime(2026, 7, 1, 0, 0, 0),
        id_factory=lambda t: f"ref_{t}",
        normalizer=lambda e: e,
    )
    assert merged["event_start_at"] == "2026-02-01T00:00:00"
    assert merged["event_end_at"] == "2026-06-15T00:00:00"


@pytest.mark.asyncio
async def test_mixed_batch_self_merge_applies_as_modify_and_empty_leaves_target_unstamped(tmp_path):
    # With writable text, [A, A] normalizes to an in-place modify so both actions
    # apply and both A and surviving B get stamped.
    pm = _install_persona(str(tmp_path / "persona"))
    pa = await _seed_persona(pm, "小天", "条A", id="A")
    pb = await _seed_persona(pm, "小天", "条B", id="B")
    pc = await _seed_persona(pm, "小天", "条C", id="C")
    p_cluster = [_annot_persona(pa), _annot_persona(pb), _annot_persona(pc)]
    actions = [
        {"action": "merge", "source_ids": ["A", "A"], "produce": {"text": "自合并"}},
        {"action": "discard", "source_id": "C", "reason": "drop"},
    ]
    assert await pm.apply_refine_actions("小天", "master", p_cluster, actions, "h_deg_p") == 2
    p_by_id = {
        e["id"]: e
        for e in pm._get_section_facts(await pm.aensure_persona("小天"), "master")
    }
    assert set(p_by_id) == {"A", "B"}
    assert p_by_id["A"]["text"] == "自合并"
    assert [h["text"] for h in p_by_id["A"]["version_history"]] == ["条A"]
    assert p_by_id["A"]["version_history"][0]["reason"] == "refine_merge_into_one"
    assert p_by_id["A"]["last_refine_cluster_hash"] == "h_deg_p"
    assert p_by_id["A"]["last_refine_at"]
    assert p_by_id["B"]["last_refine_cluster_hash"] == "h_deg_p"

    engine = _install_reflection(str(tmp_path / "refl"))
    ra = await _seed_refl(engine, "小天", id="A", text="反A")
    rb = await _seed_refl(engine, "小天", id="B", text="反B")
    rc = await _seed_refl(engine, "小天", id="C", text="反C")
    r_cluster = [_annot_refl(ra), _annot_refl(rb), _annot_refl(rc)]
    assert await engine.apply_refine_actions("小天", "master", r_cluster, actions, "h_deg_r") == 2
    r_by_id = {r["id"]: r for r in await engine.aload_reflections("小天")}
    assert set(r_by_id) == {"A", "B"}
    assert r_by_id["A"]["text"] == "自合并"
    assert [h["old_text"] for h in r_by_id["A"]["modification_history"]] == ["反A"]
    assert r_by_id["A"]["modification_history"][0]["reason"] == "refine_merge_into_one"
    assert r_by_id["A"]["last_refine_cluster_hash"] == "h_deg_r"
    assert r_by_id["A"]["last_refine_at"]
    assert r_by_id["B"]["last_refine_cluster_hash"] == "h_deg_r"

    # Without writable text, [A, A] stays a degenerate merge and is rejected,
    # leaving A unstamped for retry while unaffected survivor B is stamped.
    empty_actions = [
        {"action": "merge", "source_ids": ["A", "A"], "produce": {}},
        {"action": "discard", "source_id": "C", "reason": "drop"},
    ]
    pm_empty = _install_persona(str(tmp_path / "persona_empty"))
    epa = await _seed_persona(pm_empty, "小天", "条A", id="A")
    epb = await _seed_persona(pm_empty, "小天", "条B", id="B")
    epc = await _seed_persona(pm_empty, "小天", "条C", id="C")
    ep_cluster = [_annot_persona(epa), _annot_persona(epb), _annot_persona(epc)]
    assert await pm_empty.apply_refine_actions("小天", "master", ep_cluster, empty_actions, "h_deg_p_empty") == 1
    ep_by_id = {
        e["id"]: e
        for e in pm_empty._get_section_facts(await pm_empty.aensure_persona("小天"), "master")
    }
    assert set(ep_by_id) == {"A", "B"}
    assert ep_by_id["A"]["text"] == "条A"
    assert ep_by_id["A"].get("last_refine_cluster_hash") is None
    assert ep_by_id["A"].get("last_refine_at") is None
    assert ep_by_id["B"]["last_refine_cluster_hash"] == "h_deg_p_empty"

    engine_empty = _install_reflection(str(tmp_path / "refl_empty"))
    era = await _seed_refl(engine_empty, "小天", id="A", text="反A")
    erb = await _seed_refl(engine_empty, "小天", id="B", text="反B")
    erc = await _seed_refl(engine_empty, "小天", id="C", text="反C")
    er_cluster = [_annot_refl(era), _annot_refl(erb), _annot_refl(erc)]
    assert await engine_empty.apply_refine_actions("小天", "master", er_cluster, empty_actions, "h_deg_r_empty") == 1
    er_by_id = {r["id"]: r for r in await engine_empty.aload_reflections("小天")}
    assert set(er_by_id) == {"A", "B"}
    assert er_by_id["A"]["text"] == "反A"
    assert er_by_id["A"].get("last_refine_cluster_hash") is None
    assert er_by_id["A"].get("last_refine_at") is None
    assert er_by_id["B"]["last_refine_cluster_hash"] == "h_deg_r_empty"
