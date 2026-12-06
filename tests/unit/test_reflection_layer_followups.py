# -*- coding: utf-8 -*-
"""Reflection-layer fixes found in the nekobox long runs.

1. Feedback rows only for the reflections a delivered line actually said
   (``record_surfaced`` with ``spoken_text``).
2. Synthesis absorbs only the facts a landed line rests on; the rest get one
   more batch without adding a synthesis call.
3. A merge's archive countdown follows its liveliest source.
4. Refine skips a lone entry clustered only with its own source facts, and
   reads a one-entry merge as that entry's modify.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

NAME = "小天"


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    data = (
        "User", NAME, {}, {NAME: {}},
        {"human": "User", "system": "SYS"}, {}, {}, {}, {},
    )
    cm.aget_character_data = AsyncMock(return_value=data)
    cm.get_character_data = MagicMock(return_value=data)
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "fake", "base_url": "http://fake", "api_key": "sk-fake",
    })
    return cm


def _install(tmpdir: str):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        event_log._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        pm = PersonaManager(event_log=event_log)
        pm._config_manager = cm
        engine = ReflectionEngine(fs, pm, event_log=event_log)
        engine._config_manager = cm
    return SimpleNamespace(fs=fs, pm=pm, engine=engine, cm=cm)


# ── 1. feedback rows only for what she said ──────────────────────────

_PILATES = "小满原本有意向报名成人游泳班，后因嫌冷未报名游泳课程，改为报名普拉提课程"
_CAT = "小满养了一只名为汤圆的宠物猫，汤圆满一岁"


async def _seed_pending(engine):
    now_iso = datetime.now().isoformat()
    await engine.asave_reflections(NAME, [
        {"id": "r_pilates", "text": _PILATES, "status": "pending", "created_at": now_iso},
        {"id": "r_cat", "text": _CAT, "status": "pending", "created_at": now_iso},
    ])


@pytest.mark.asyncio
async def test_offered_reflection_she_never_said_gets_no_feedback_row(tmp_path):
    """The recorded case: the pilates line sat in her prompt, her line was
    about the cold subway, and the user's "hardly cold" denied it."""
    env = _install(str(tmp_path))
    await _seed_pending(env.engine)

    await env.engine.arecord_surfaced(
        NAME, ["r_pilates", "r_cat"],
        spoken_text="你今天挤9号线的话，多穿点，早高峰车厢里没太阳晒着冷。",
    )

    assert await env.engine.aload_surfaced(NAME) == []
    # Both were offered: both start the cooldown, so neither is offered again at once.
    by_id = {r["id"]: r for r in await env.engine.aload_reflections(NAME)}
    assert by_id["r_pilates"].get("next_eligible_at")
    assert by_id["r_cat"].get("next_eligible_at")

    # No pending row: the user's next line triggers no feedback call.
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock()) as create_llm:
        assert await env.engine.check_feedback(NAME, ["挤成那样哪还冷啊哈哈"]) == []
    create_llm.assert_not_awaited()


@pytest.mark.asyncio
async def test_reflection_her_line_brings_up_waits_for_feedback(tmp_path):
    env = _install(str(tmp_path))
    await _seed_pending(env.engine)

    await env.engine.arecord_surfaced(
        NAME, ["r_pilates", "r_cat"],
        spoken_text="汤圆满一岁了吧？宠物猫这个年纪最调皮了。",
    )

    rows = await env.engine.aload_surfaced(NAME)
    assert [row["reflection_id"] for row in rows] == ["r_cat"]
    assert rows[0]["feedback"] is None


@pytest.mark.asyncio
async def test_without_spoken_text_every_offered_reflection_waits(tmp_path):
    """A caller that sends no line keeps the old behaviour."""
    env = _install(str(tmp_path))
    await _seed_pending(env.engine)

    await env.engine.arecord_surfaced(NAME, ["r_pilates", "r_cat"])

    rows = await env.engine.aload_surfaced(NAME)
    assert sorted(row["reflection_id"] for row in rows) == ["r_cat", "r_pilates"]


def test_record_surfaced_route_passes_the_delivered_line(monkeypatch):
    import asyncio

    from app.memory_server import routes, runtime

    reflections = SimpleNamespace(arecord_surfaced=AsyncMock())
    monkeypatch.setattr(runtime, "reflection_engine", reflections)
    request = SimpleNamespace(json=AsyncMock(return_value={
        "reflection_ids": ["r_cat"], "spoken_text": "汤圆满一岁了吧",
    }))

    asyncio.run(routes.api_record_surfaced(request, NAME))

    reflections.arecord_surfaced.assert_awaited_once_with(
        NAME, ["r_cat"], spoken_text="汤圆满一岁了吧",
    )


def test_proactive_delivery_sends_the_line_with_the_offered_reflections(monkeypatch):
    import asyncio

    from main_logic.proactive_chat import delivery as proactive_delivery
    from main_logic.proactive_chat.delivery import (
        CommittedDelivery,
        _record_committed_delivery,
    )

    post = AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: {"ok": True}))
    monkeypatch.setattr(
        proactive_delivery, "_get_internal_http_client", lambda: SimpleNamespace(post=post),
    )
    for name in (
        "_record_proactive_chat",
        "_record_proactive_material",
        "_mini_game_invite_count_post_response_chat",
        "_record_reminiscence_usage",
    ):
        monkeypatch.setattr(proactive_delivery, name, lambda *a, **k: None)
    monkeypatch.setattr(proactive_delivery, "_increment_proactive_chat_total", AsyncMock())

    line = "你今天挤9号线的话，多穿点。"
    asyncio.run(_record_committed_delivery(
        mgr=SimpleNamespace(current_speech_id="t"),
        delivery=CommittedDelivery(
            turn_id="t", primary_channel="chat", source_links=[],
            delivered_tag="CHAT", delivered_music_link=None, is_music_used=False,
            action_note="", vision_screenshot_b64=None,
        ),
        lanlan_name=NAME,
        response_text=line,
        source_tag="CHAT",
        active_channels=[],
        has_unfinished_thread=False,
        surfaced_reflection_ids=["r_pilates"],
        selected_web_link=None, selected_web_topic_key=None, web_parsed=None,
        selected_music_link=None, selected_music_topic_key=None,
        selected_meme_link=None, selected_meme_topic_key=None, meme_content=None,
    ))

    [call] = post.await_args_list
    assert call.kwargs["json"] == {
        "reflection_ids": ["r_pilates"],
        "commitment_ids": [],
        "spoken_text": line,
    }


# ── 2. synthesis absorbs only what a line rests on ───────────────────


def _write_facts(tmpdir: str, facts: list[dict]) -> None:
    char_dir = os.path.join(tmpdir, NAME)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, "facts.json"), "w", encoding="utf-8") as f:
        json.dump(facts, f, ensure_ascii=False)


def _fact(fid: str, text: str, **kw) -> dict:
    row = {
        "id": fid, "text": text, "entity": "master", "importance": 8,
        "absorbed": False, "created_at": datetime.now().isoformat(),
    }
    row.update(kw)
    return row


def _number_of(prompt: str, text: str) -> int:
    match = re.search(r"^- \[(\d+)\] " + re.escape(text), prompt, re.M)
    assert match, text
    return int(match.group(1))


def _facts_by_id(env) -> dict[str, dict]:
    env.fs._facts.pop(NAME, None)
    with open(os.path.join(env.cm.memory_dir, NAME, "facts.json"), encoding="utf-8") as f:
        return {row["id"]: row for row in json.load(f)}


@pytest.mark.asyncio
async def test_facts_no_line_rests_on_get_one_more_batch(tmp_path):
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY

    env = _install(str(tmp_path))
    _write_facts(str(tmp_path), [
        _fact("f_tea", "小满喜欢喝乌龙茶"),
        _fact("f_tea2", "小满每天下午泡一壶乌龙茶"),
        _fact("f_trip", "小满的杭州出差改到了本周五，当天来回"),
        _fact("f_run", "小满周末去江边跑步"),
        _fact("f_book", "小满在读一本推理小说"),
        _fact("f_plant", "小满在阳台种了薄荷"),
        _fact("f_game", "小满最近在玩星露谷物语"),
    ])
    carried = ("f_trip", "f_run", "f_book", "f_plant", "f_game")
    prompts: list[str] = []

    async def _thinking(_api, prompt, **_kw):
        prompts.append(prompt)
        if len(prompts) == 1:
            based_on = [_number_of(prompt, "小满喜欢喝乌龙茶"),
                        _number_of(prompt, "小满每天下午泡一壶乌龙茶")]
            content = [{"reflection": "小满爱喝乌龙茶", "entity": "master",
                        "based_on": based_on}]
        else:
            content = [{"reflection": "小满的杭州出差改成了周五当天来回",
                        "entity": "master",
                        "based_on": [_number_of(prompt, "小满的杭州出差改到了本周五，当天来回")]}]
        return SimpleNamespace(content=json.dumps(content, ensure_ascii=False)), 0

    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=_thinking)):
        created = await env.engine.synthesize_reflections(NAME)
        assert [r["text"] for r in created] == ["小满爱喝乌龙茶"]
        facts = _facts_by_id(env)
        assert facts["f_tea"]["absorbed"] and facts["f_tea2"]["absorbed"]
        for fid in carried:
            assert not facts[fid]["absorbed"]
            assert facts[fid][SYNTHESIS_CARRIED_KEY].startswith("ref_")

        # Five carried facts alone do not start a batch: no extra synthesis call.
        assert await env.engine.synthesize_reflections(NAME) == []
        assert len(prompts) == 1

        # Five new facts start the next batch, which shows the carried ones again.
        rows = list(_facts_by_id(env).values()) + [
            _fact(f"f_new{i}", f"小满提到的新事情{i}") for i in range(5)
        ]
        _write_facts(str(tmp_path), rows)
        env.fs._facts.pop(NAME, None)
        created = await env.engine.synthesize_reflections(NAME)

    assert len(prompts) == 2
    assert "小满的杭州出差改到了本周五，当天来回" in prompts[1]
    assert [r["text"] for r in created] == ["小满的杭州出差改成了周五当天来回"]
    facts = _facts_by_id(env)
    # Used now, or passed over a second time: absorbed.
    for fid in carried:
        assert facts[fid]["absorbed"] is True
    # New facts no line rested on get their one extra batch.
    for i in range(5):
        assert facts[f"f_new{i}"]["absorbed"] is False
        assert facts[f"f_new{i}"][SYNTHESIS_CARRIED_KEY].startswith("ref_")


def test_the_same_batch_marking_a_leftover_twice_counts_once(tmp_path):
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY

    env = _install(str(tmp_path))
    _write_facts(str(tmp_path), [_fact("f_trip", "出差改到了本周五")])

    env.fs.mark_synthesis_leftover(NAME, ["f_trip"], "ref_batch_a")
    env.fs.mark_synthesis_leftover(NAME, ["f_trip"], "ref_batch_a")
    row = _facts_by_id(env)["f_trip"]
    assert row["absorbed"] is False
    assert row[SYNTHESIS_CARRIED_KEY] == "ref_batch_a"

    env.fs.mark_synthesis_leftover(NAME, ["f_trip"], "ref_batch_b")
    assert _facts_by_id(env)["f_trip"]["absorbed"] is True


@pytest.mark.asyncio
async def test_run_that_loses_the_append_race_accounts_for_nothing(tmp_path):
    """Another run persisted this batch while the model answered: its lines
    decide what the batch absorbs, not ours that were discarded."""
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY
    from memory.reflection import _reflection_id_from_facts

    env = _install(str(tmp_path))
    ids = [f"f{i}" for i in range(5)]
    _write_facts(str(tmp_path), [_fact(fid, f"小满的第{fid}件事") for fid in ids])
    batch_id = _reflection_id_from_facts(sorted(ids))

    async def _thinking(_api, prompt, **_kw):
        # The concurrent run saves its line for the same batch first.
        await env.engine.asave_reflections(NAME, [{
            "id": batch_id, "text": "另一次合成写下的", "status": "pending",
            "entity": "master", "synthesis_batch_id": batch_id,
            "created_at": datetime.now().isoformat(),
        }])
        content = [{"reflection": "小满最近很忙", "entity": "master",
                    "based_on": [_number_of(prompt, "小满的第f0件事")]}]
        return SimpleNamespace(content=json.dumps(content, ensure_ascii=False)), 0

    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=_thinking)):
        assert await env.engine.synthesize_reflections(NAME) == []

    for row in _facts_by_id(env).values():
        assert row["absorbed"] is False
        assert SYNTHESIS_CARRIED_KEY not in row


@pytest.mark.asyncio
async def test_rerun_after_a_crash_replays_the_batch_accounting(tmp_path):
    """Saved, then crashed before the facts were marked: the rerun takes the
    accounting from the saved line instead of absorbing the whole batch."""
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY

    env = _install(str(tmp_path))
    rows = [_fact(f"f{i}", f"小满的第{i}件事") for i in range(5)]
    _write_facts(str(tmp_path), rows)
    calls = []

    async def _thinking(_api, prompt, **_kw):
        calls.append(prompt)
        content = [{"reflection": "小满最近很忙", "entity": "master",
                    "based_on": [_number_of(prompt, "小满的第0件事")]}]
        return SimpleNamespace(content=json.dumps(content, ensure_ascii=False)), 0

    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=_thinking)):
        assert len(await env.engine.synthesize_reflections(NAME)) == 1
        _write_facts(str(tmp_path), rows)  # the marks never reached disk
        env.fs._facts.pop(NAME, None)
        assert await env.engine.synthesize_reflections(NAME) == []

    assert len(calls) == 1
    facts = _facts_by_id(env)
    assert facts["f0"]["absorbed"] is True
    for i in range(1, 5):
        assert facts[f"f{i}"]["absorbed"] is False
        assert facts[f"f{i}"][SYNTHESIS_CARRIED_KEY].startswith("ref_")


@pytest.mark.asyncio
async def test_capped_batch_keeps_the_new_facts_that_started_it(tmp_path):
    from config import REFLECTION_SYNTHESIS_FACTS_MAX
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY

    env = _install(str(tmp_path))
    carried = [
        _fact(f"c{i}", f"小满早先提过的第{i}件事", importance=9,
              **{SYNTHESIS_CARRIED_KEY: "ref_earlier"})
        for i in range(REFLECTION_SYNTHESIS_FACTS_MAX)
    ]
    fresh = [_fact(f"n{i}", f"小满刚说的第{i}件事", importance=5) for i in range(5)]
    _write_facts(str(tmp_path), carried + fresh)
    prompts = []

    async def _thinking(_api, prompt, **_kw):
        prompts.append(prompt)
        return SimpleNamespace(content="[]"), 0

    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=_thinking)):
        await env.engine.synthesize_reflections(NAME)

    assert len(prompts) == 1
    for i in range(5):
        assert f"小满刚说的第{i}件事" in prompts[0]


@pytest.mark.asyncio
async def test_line_without_based_on_still_absorbs_the_whole_batch(tmp_path):
    env = _install(str(tmp_path))
    _write_facts(str(tmp_path), [_fact(f"f{i}", f"小满的第{i}件事") for i in range(5)])

    async def _thinking(_api, _prompt, **_kw):
        content = [{"reflection": "小满最近很忙", "entity": "master"}]
        return SimpleNamespace(content=json.dumps(content, ensure_ascii=False)), 0

    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=_thinking)):
        assert len(await env.engine.synthesize_reflections(NAME)) == 1

    assert all(row["absorbed"] for row in _facts_by_id(env).values())


# ── 3. merged archive countdown ──────────────────────────────────────


def test_merge_archive_countdown_follows_the_liveliest_source():
    """The recorded case: a source 13 days below zero archived the merge
    the next day although the other sources were fresh."""
    from config import EVIDENCE_ARCHIVE_DAYS
    from memory.evidence import maybe_mark_sub_zero, merged_evidence_state

    state = merged_evidence_state([
        {"reinforcement": -0.2, "sub_zero_days": EVIDENCE_ARCHIVE_DAYS - 1,
         "sub_zero_last_increment_date": "2027-03-14"},
        {"reinforcement": -0.2, "sub_zero_days": 0},
    ])
    assert state["sub_zero_days"] == 0
    merged = {"text": "merged", **state}
    assert maybe_mark_sub_zero(merged, datetime(2027, 3, 16, 9, 0, 0)) is True
    assert merged["sub_zero_days"] == 1 < EVIDENCE_ARCHIVE_DAYS


def test_merged_countdown_date_comes_from_the_source_it_counts():
    from memory.evidence import merged_evidence_state

    state = merged_evidence_state([
        {"sub_zero_days": 13, "sub_zero_last_increment_date": "2027-03-16"},
        {"sub_zero_days": 12, "sub_zero_last_increment_date": "2027-03-15"},
    ])
    assert (state["sub_zero_days"], state["sub_zero_last_increment_date"]) == (12, "2027-03-15")
    tied = merged_evidence_state([
        {"sub_zero_days": 4, "sub_zero_last_increment_date": "2027-03-15"},
        {"sub_zero_days": 4, "sub_zero_last_increment_date": "2027-03-16"},
        {"sub_zero_days": 9, "sub_zero_last_increment_date": "2027-03-17"},
    ])
    assert tied["sub_zero_last_increment_date"] == "2027-03-16"


def test_merge_keeps_the_countdown_when_every_source_is_stale():
    from memory.evidence import merged_evidence_state

    state = merged_evidence_state([{"sub_zero_days": 9}, {"sub_zero_days": 6}])
    assert state["sub_zero_days"] == 6


# ── 4. refine candidates and one-entry merges ────────────────────────


def _member(rid: str, kind: str, **kw) -> dict:
    from memory.refine import REFINE_ENTITY_KEY, REFINE_TYPE_KEY

    row = {"id": rid, "text": f"text {rid}", REFINE_TYPE_KEY: kind,
           REFINE_ENTITY_KEY: "master"}
    row.update(kw)
    return row


def test_lone_reflection_beside_only_its_own_facts_is_not_a_cluster():
    from memory.refine import MemoryRefineEngine

    cluster = [
        _member("r1", "reflection", source_fact_ids=["f1", "f2"]),
        _member("f1", "fact"),
        _member("f2", "fact"),
    ]
    assert MemoryRefineEngine._drop_own_source_facts(cluster) is None


def test_a_fact_the_reflection_does_not_rest_on_keeps_the_cluster():
    from memory.refine import MemoryRefineEngine

    cluster = [
        _member("r1", "reflection", source_fact_ids=["f1"]),
        _member("f1", "fact"),
        _member("f_new", "fact"),
    ]
    kept = MemoryRefineEngine._drop_own_source_facts(cluster)
    assert [e["id"] for e in kept] == ["r1", "f_new"]


def test_a_batch_fact_the_line_never_counted_stays_in_the_cluster():
    """Older lines hold the whole batch in source_fact_ids but count only the
    facts they rest on; the uncounted one can still be taken in."""
    from memory.refine import MemoryRefineEngine

    cluster = [
        _member("r1", "reflection", source_fact_ids=["f_ai", "f_user"],
                counted_fact_ids=["f_ai"]),
        _member("f_ai", "fact"),
        _member("f_user", "fact"),
    ]
    kept = MemoryRefineEngine._drop_own_source_facts(cluster)
    assert [e["id"] for e in kept] == ["r1", "f_user"]


def test_two_reflections_stay_clustered_without_their_own_facts():
    from memory.refine import MemoryRefineEngine

    cluster = [
        _member("r1", "reflection", source_fact_ids=["f1"]),
        _member("r2", "reflection", source_fact_ids=["f2"]),
        _member("f1", "fact"),
        _member("f2", "fact"),
    ]
    kept = MemoryRefineEngine._drop_own_source_facts(cluster)
    assert [e["id"] for e in kept] == ["r1", "r2"]


def test_persona_cluster_passes_unchanged():
    from memory.refine import MemoryRefineEngine

    cluster = [_member("p1", "persona"), _member("p2", "persona")]
    assert MemoryRefineEngine._drop_own_source_facts(cluster) is cluster


@pytest.mark.asyncio
async def test_refine_pass_sends_no_call_for_a_reflection_and_its_own_fact():
    from memory.refine import MemoryRefineEngine

    engine = MemoryRefineEngine(MagicMock())
    engine._service.is_disabled = MagicMock(return_value=False)
    cluster = [
        _member("r1", "reflection", source_fact_ids=["f1"]),
        _member("f1", "fact"),
    ]
    with patch.object(engine, "_compute_clusters", return_value=[cluster]), \
         patch.object(engine, "_resolve_cluster", AsyncMock(return_value=True)) as resolve:
        result = await engine.refine_pass(
            {"master": cluster}, apply_fn=AsyncMock(), scope_label="t",
        )
    resolve.assert_not_awaited()
    assert result["clusters_resolved"] == result["clusters_failed"] == 0


def test_one_entry_merge_reads_as_modify_with_its_facts_absorbed():
    from memory.refine import normalize_refine_merge

    action = {
        "action": "merge", "source_ids": ["r1", "f1"],
        "absorbed_from_fact_ids": ["f2"],
        "produce": {"text": "new text", "relation_type": "habit"},
    }
    assert normalize_refine_merge(action, {"f1", "f2"}) == {
        "action": "modify", "source_id": "r1",
        "absorbed_from_fact_ids": ["f2", "f1"],
        "produce": {"text": "new text", "relation_type": "habit"},
        "reason": "refine_merge_into_one",
    }


def test_malformed_absorbed_ids_are_dropped_not_raised():
    from memory.refine import normalize_refine_merge

    action = {"action": "merge", "source_ids": ["r1"],
              "absorbed_from_fact_ids": [{"id": "f1"}, ["f2"], None, "f3", "f3"],
              "produce": {"text": "t"}}
    normalized = normalize_refine_merge(action, {"f1", "f2", "f3"})
    assert normalized["action"] == "modify"
    assert normalized["absorbed_from_fact_ids"] == ["f3"]


@pytest.mark.parametrize("produce", [None, {}, {"text": "  "}, {"text": 3}])
def test_one_entry_merge_without_text_stays_a_merge(produce):
    from memory.refine import normalize_refine_merge

    action = {"action": "merge", "source_ids": ["r1"], "produce": produce}
    assert normalize_refine_merge(action, set()) is action


@pytest.mark.asyncio
async def test_rejected_one_entry_merge_leaves_its_reflection_unstamped(tmp_path):
    from memory.refine import annotate_entry

    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat()
    rows = [
        env.engine._normalize_reflection({
            "id": rid, "text": f"text {rid}", "entity": "master",
            "status": "pending", "created_at": now_iso,
        })
        for rid in ("r1", "r2")
    ]
    await env.engine.asave_reflections(NAME, rows)
    cluster = [annotate_entry(r, type_="reflection", entity="master") for r in rows]
    actions = [
        {"action": "merge", "source_ids": ["r1"], "produce": {}},
        {"action": "modify", "source_id": "r2", "produce": {"text": "new r2"},
         "reason": "x"},
    ]

    assert await env.engine.apply_refine_actions(NAME, "master", cluster, actions, "h") == 1
    stored = {r["id"]: r for r in await env.engine.aload_reflections(NAME)}
    assert stored["r2"].get("last_refine_cluster_hash") == "h"
    assert not stored["r1"].get("last_refine_cluster_hash")


def test_two_entry_merge_moves_listed_facts_to_absorbed():
    from memory.refine import normalize_refine_merge

    action = {"action": "merge", "source_ids": ["r1", "f1", "r2"],
              "produce": {"text": "m"}}
    assert normalize_refine_merge(action, {"f1"}) == {
        "action": "merge", "source_ids": ["r1", "r2"],
        "absorbed_from_fact_ids": ["f1"], "produce": {"text": "m"},
    }
    plain = {"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "m"}}
    assert normalize_refine_merge(plain, {"f1"}) is plain


@pytest.mark.asyncio
async def test_recorded_one_entry_merge_now_applies_as_modify(tmp_path):
    """The recorded failure: one reflection "merged" with a fact it did not
    rest on yet, rejected as an invalid merge every time."""
    from memory.refine import annotate_entry

    env = _install(str(tmp_path))
    refl = env.engine._normalize_reflection({
        "id": "r1", "text": "小满下周三去杭州出差", "entity": "master",
        "status": "pending", "source_fact_ids": ["f_old"],
        "created_at": datetime.now().isoformat(),
    })
    await env.engine.asave_reflections(NAME, [refl])
    cluster = [
        annotate_entry(refl, type_="reflection", entity="master"),
        annotate_entry({"id": "f_new", "text": "出差改到了本周五", "importance": 7},
                       type_="fact", entity="master"),
    ]
    actions = [{
        "action": "merge", "source_ids": ["r1"],
        "absorbed_from_fact_ids": ["f_new"],
        "produce": {"text": "小满的杭州出差改到了本周五", "relation_type": "habit",
                    "temporal_scope": "state"},
    }]

    applied = await env.engine.apply_refine_actions(NAME, "master", cluster, actions, "h1")

    assert applied == 1
    stored = {r["id"]: r for r in await env.engine.aload_reflections(NAME)}
    assert stored["r1"]["text"] == "小满的杭州出差改到了本周五"
    assert stored["r1"]["source_fact_ids"] == ["f_new", "f_old"]
    assert stored["r1"]["modification_history"][-1]["old_text"] == "小满下周三去杭州出差"


def test_refine_prompt_states_the_merge_rule_in_every_language():
    from config.prompts.prompts_memory import MEMORY_REFINE_PROMPT

    assert len(MEMORY_REFINE_PROMPT) == 8
    for lang, prompt in MEMORY_REFINE_PROMPT.items():
        rule = next(
            (line for line in prompt.splitlines()
             if "source_ids" in line and "modify" in line and "[]" in line),
            None,
        )
        assert rule is not None, lang
