# -*- coding: utf-8 -*-
"""A recalled entry that replaced an earlier wording brings that wording along.

Owner decision 2026-12-06: after the user changes their mind the model sees
the new wording only. ``recall_memory`` and the passive turn context now show,
under an entry that replaced something, what it replaced and on which day -
read off rows the recall already holds, with no model call and no file read.

Stores are stubs; pool building, the scope filter, the hard filter, BM25 and
the render path are production code.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import memory.embeddings as emb
import memory.hybrid_recall as hr
import memory.turn_context as mtc
from config import (
    RECALL_PRIOR_MAX_LINES,
    RECALL_PRIOR_TEXT_MAX_TOKENS,
    RECALL_PRIOR_TEXT_MIN_TOKENS,
    RECALL_RENDER_ENTRY_MAX_TOKENS,
    RECALL_RENDER_LINE_OVERHEAD_TOKENS,
    RECALL_RENDER_TOTAL_MAX_TOKENS,
)
from config.prompts.prompts_memory import (
    RECALL_PRIOR_LINE_PREFIX,
    render_recall_entry_tag,
    render_recall_prior_prefix,
)
from config.turn_context_settings import TURN_CONTEXT_PRIOR_MAX_LINES
from main_logic.core.tool_calling import ToolCallingMixin
from memory.recall_render import _time_suffix, render_recall_block
from memory.scopes import MemorySubject
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit

ALL_LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
ENTRY_CAP = RECALL_RENDER_ENTRY_MAX_TOKENS + RECALL_RENDER_LINE_OVERHEAD_TOKENS

OLD_TEXT = "小满这周五要去杭州出差"
NEW_TEXT = "小满的杭州出差改到了周六"
REPLACED_AT = "2026-03-10T21:15:00"
REPLACED_DAY = "2026-03-10"

GROUP_A = MemorySubject.group_chat("qq", "1001")
GROUP_B = MemorySubject.group_chat("qq", "2002")


@pytest.fixture(autouse=True)
def _fresh_caches():
    hr._invalidate_pool_cache()
    mtc._probes.vectors.clear()
    mtc._backgrounds.clear()
    yield
    hr._invalidate_pool_cache()
    mtc._probes.vectors.clear()
    mtc._backgrounds.clear()


def _retired(rid, text, by, *, at=REPLACED_AT, **extra):
    """A reflection as ``_retire_superseded_locked`` leaves it on disk."""
    row = {
        "id": rid, "text": text, "status": "confirmed", "entity": "master",
        "created_at": "2026-03-01T09:00:00",
        "permanent_suppression": {
            "at": at, "reason": "superseded by a newer reflection",
            "issue": "contradiction", "superseded_by": by,
        },
    }
    row.update(extra)
    return row


def _current(rid, text, supersedes, **extra):
    row = {
        "id": rid, "text": text, "status": "confirmed", "entity": "master",
        "created_at": REPLACED_AT, "supersedes": list(supersedes),
    }
    row.update(extra)
    return row


def _persona(history, **extra):
    row = {
        "id": "p1", "text": "用户现在住在大阪", "entity": "master", "score": 1.0,
        "version_history": list(history),
    }
    row.update(extra)
    return row


def _snapshot(text, replaced_at, reason, **extra):
    row = {"text": text, "replaced_at": replaced_at, "reason": reason, "source_fact_id": None}
    row.update(extra)
    return row


def _stores(tmp_path, *, facts=(), reflections=(), left_out=(), resident=()):
    archive = tmp_path / "facts_archive.json"
    archive.write_text("[]", encoding="utf-8")
    fact_store = MagicMock()
    fact_store.aload_facts = AsyncMock(return_value=list(facts))
    fact_store._facts_archive_path = MagicMock(return_value=str(archive))
    reflection_engine = MagicMock()
    reflection_engine.aload_reflections = AsyncMock(return_value=list(reflections))
    persona_manager = MagicMock()
    persona_manager.arecall_residency = AsyncMock(return_value=(list(left_out), set(resident)))
    return fact_store, reflection_engine, persona_manager


async def _hybrid(tmp_path, query, *, with_prior=True, subjects=None, time_window=None,
                  list_window=False, **pools):
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, **pools)
    # No vector model in unit tests; a zero BM25 bar keeps small fixtures rankable.
    with patch("memory.hybrid_recall._cosine_rank", new=AsyncMock(return_value=[])), \
         patch("memory.hybrid_recall.HYBRID_RECALL_BM25_THRESHOLD", 0.0):
        return await hr.hybrid_recall(
            character_name="testcat", query=query, fact_store=fact_store,
            reflection_engine=reflection_engine, config_manager=MagicMock(),
            persona_manager=persona_manager, subjects=subjects,
            time_window=time_window, list_window=list_window, with_prior=with_prior,
        )


async def _by_time(tmp_path, time_spec, *, with_prior=True, list_window=False, **pools):
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, **pools)
    return await hr.recall_by_time(
        character_name="testcat", time_spec=time_spec, fact_store=fact_store,
        reflection_engine=reflection_engine, persona_manager=persona_manager,
        list_window=list_window, with_prior=with_prior,
    )


async def _passive(tmp_path, text, **pools):
    fact_store, reflection_engine, persona_manager = _stores(tmp_path, **pools)
    service = MagicMock()
    service.is_available = MagicMock(return_value=False)
    service.model_id = MagicMock(return_value=None)
    with patch.object(emb, "get_embedding_service", MagicMock(return_value=service)), \
         patch("memory.stop_names.collect_stop_names", return_value=[]):
        return await mtc.amemory_turn_context(
            character_name="testcat", text=text, fact_store=fact_store,
            reflection_engine=reflection_engine, persona_manager=persona_manager,
            config_manager=MagicMock(), budget_ms=1000, language="zh",
        )


def _row(results, rid):
    return next(row for row in results if row["id"] == rid)


def _prior_line(text, lang="zh", day=REPLACED_DAY):
    return render_recall_prior_prefix(day, lang) + text


def _tokens_of(phrase: str, at_least: int) -> str:
    """``phrase`` repeated until it is at least ``at_least`` tokens long."""
    text = phrase
    while count_tokens(text) < at_least:
        text += phrase
    return text


# ── a reflection that overturned an older one ────────────────────────


async def test_recall_memory_shows_what_the_entry_replaced_and_when(tmp_path):
    reflections = [_retired("old", OLD_TEXT, "new"), _current("new", NEW_TEXT, ["old"])]
    res = await _hybrid(tmp_path, "杭州出差", reflections=reflections)

    # The retired line matches the query as well, and is no hit of its own.
    assert [row["id"] for row in res["results"]] == ["new"]
    assert res["results"][0]["prior"] == [{"text": OLD_TEXT, "replaced_at": REPLACED_AT}]

    lines = render_recall_block(res["results"], "zh").text.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("1. ") and NEW_TEXT in lines[0] and OLD_TEXT not in lines[0]
    assert lines[1] == _prior_line(OLD_TEXT)
    # The label reads as history: void, replaced by the line above, on that day.
    assert "已作废" in lines[1] and "被上方带编号的那条取代" in lines[1] and REPLACED_DAY in lines[1]
    # The stores' own rows are not written to.
    assert all("_prior" not in row and "prior" not in row for row in reflections)


async def test_time_only_recall_shows_it_too(tmp_path):
    reflections = [_retired("old", OLD_TEXT, "new"), _current("new", NEW_TEXT, ["old"])]
    res = await _by_time(tmp_path, REPLACED_DAY, reflections=reflections)
    assert [row["id"] for row in res["results"]] == ["new"]
    assert res["results"][0]["prior"] == [{"text": OLD_TEXT, "replaced_at": REPLACED_AT}]


async def test_a_listed_window_carries_it_and_still_fits_every_locale(tmp_path):
    from datetime import datetime, timedelta

    day = datetime(2026, 3, 10)
    reflections = [
        _retired("old", OLD_TEXT, "new"),
        _current("new", NEW_TEXT, ["old"], event_start_at=REPLACED_AT),
    ]
    res = await _hybrid(
        tmp_path, "那天说了啥", reflections=reflections,
        time_window=(day, day + timedelta(days=1)), list_window=True,
    )
    assert res["window_listing"] is True
    assert res["results"][0]["prior"] == [{"text": OLD_TEXT, "replaced_at": REPLACED_AT}]
    for lang in ALL_LANGS:
        assert _prior_line(OLD_TEXT, lang) in render_recall_block(res["results"], lang).text


async def test_only_a_caller_that_asks_gets_it(tmp_path):
    reflections = [_retired("old", OLD_TEXT, "new"), _current("new", NEW_TEXT, ["old"])]
    res = await _hybrid(tmp_path, "杭州出差", reflections=reflections, with_prior=False)
    assert [row["id"] for row in res["results"]] == ["new"]
    assert "prior" not in res["results"][0]
    by_time = await _by_time(tmp_path, REPLACED_DAY, reflections=reflections, with_prior=False)
    assert "prior" not in by_time["results"][0]


# ── nothing replaced: nothing changes ────────────────────────────────


async def test_an_entry_that_replaced_nothing_comes_back_exactly_as_before(tmp_path):
    pools = dict(
        facts=[{"id": "f1", "text": "小满最爱吃海底捞", "entity": "master",
                "created_at": "2026-03-02T12:00:00"}],
        reflections=[{"id": "r1", "text": "小满周末常去吃海底捞", "status": "confirmed",
                      "entity": "master", "created_at": "2026-03-03T12:00:00"}],
        left_out=[{"id": "p1", "text": "小满吃海底捞必点虾滑", "entity": "master", "score": 1.0}],
    )
    asked = await _hybrid(tmp_path, "海底捞", **pools)
    plain = await _hybrid(tmp_path, "海底捞", with_prior=False, **pools)

    assert len(asked["results"]) == 3
    assert asked["results"] == plain["results"]
    assert all("prior" not in row for row in asked["results"])
    # Rendered, each entry is the one line it always was.
    expected = [
        f"{index}. {render_recall_entry_tag(row['tier'], row['entity'], 'zh')} "
        f"{row['text']}{_time_suffix(row, 'zh')}"
        for index, row in enumerate(asked["results"], start=1)
    ]
    assert render_recall_block(asked["results"], "zh").text.splitlines() == expected


@pytest.mark.parametrize("prior", [
    None, [], "不是列表", 7, [None, 3, "x"],
    [{"text": 5, "replaced_at": REPLACED_AT}],
    [{"text": "   ", "replaced_at": REPLACED_AT}],
    [{"text": "没有日期的旧说法"}],
    [{"text": "日期坏了的旧说法", "replaced_at": "not a date"}],
])
def test_a_malformed_prior_renders_as_no_prior(prior):
    entry = {"text": NEW_TEXT, "tier": "reflection", "entity": "master", "created_at": REPLACED_AT}
    plain = render_recall_block([entry], "zh")
    assert render_recall_block([{**entry, "prior": prior}], "zh") == plain
    assert len(plain.text.splitlines()) == 1


# ── forgotten, or retired for another reason ─────────────────────────


def _lifted(row):
    row = dict(row)
    row.pop("permanent_suppression")
    return row


def _marker(row, **marker):
    return {**row, "permanent_suppression": marker}


@pytest.mark.parametrize("old", [
    # The row is gone: forgetting a subject deletes its reflections, retired ones included.
    None,
    # No longer retired (the marker was lifted): it is a current line again.
    _lifted(_retired("old", OLD_TEXT, "new")),
    # Retired, but not because this entry replaced it.
    _marker(_retired("old", OLD_TEXT, "new"), at=REPLACED_AT, reason="hollow", issue="hollow"),
    _marker(_retired("old", OLD_TEXT, "new"), at=REPLACED_AT, reason="merge", merged_into="new"),
    _retired("old", OLD_TEXT, "someone_else"),
    # Denied or archived since.
    _retired("old", OLD_TEXT, "new", status="denied"),
    _retired("old", OLD_TEXT, "new", status="archived"),
    # Nothing to say when: the day it was replaced is unusable.
    _retired("old", OLD_TEXT, "new", at=""),
    # The same wording is no history.
    _retired("old", NEW_TEXT, "new"),
], ids=[
    "row_deleted", "marker_lifted", "retired_as_hollow", "merged_into", "replaced_by_another",
    "denied", "archived", "no_replaced_day", "same_wording",
])
async def test_what_is_gone_or_was_retired_for_another_reason_is_not_brought_back(tmp_path, old):
    reflections = [_current("new", NEW_TEXT, ["old"])] + ([old] if old else [])
    res = await _hybrid(tmp_path, "杭州出差", reflections=reflections)
    row = _row(res["results"], "new")
    assert "prior" not in row
    rendered = render_recall_block([row], "zh").text
    assert len(rendered.splitlines()) == 1 and "已作废" not in rendered


# ── scope ────────────────────────────────────────────────────────────


async def test_a_private_recall_never_shows_a_group_line_as_prior(tmp_path):
    reflections = [
        _retired("old", OLD_TEXT, "new", **GROUP_A.as_entry_fields()),
        # A partial subject descriptor is not private either: it belongs to no scope.
        _retired("broken", "残缺范围的周三去杭州", "new", subject_kind="group_chat"),
        _current("new", NEW_TEXT, ["old", "broken"]),
    ]
    res = await _hybrid(tmp_path, "杭州出差", reflections=reflections)
    assert [row["id"] for row in res["results"]] == ["new"]
    assert "prior" not in res["results"][0]
    passive = await _passive(tmp_path, "杭州出差改到周六的票买了吗", reflections=reflections)
    assert OLD_TEXT not in passive["context"]


async def test_a_group_recall_shows_only_that_groups_own_prior(tmp_path):
    reflections = [
        _current("new", "群里定了周六去杭州", ["private", "group_b", "broken", "group_a"],
                 **GROUP_A.as_entry_fields()),
        _retired("private", "私聊里说过周五去杭州", "new", at="2026-03-10T23:00:00"),
        _retired("group_b", "另一个群说周四去杭州", "new", at="2026-03-10T22:00:00",
                 **GROUP_B.as_entry_fields()),
        # A partial subject descriptor belongs to no scope at all.
        _retired("broken", "残缺范围的周三去杭州", "new", at="2026-03-10T21:30:00",
                 subject_kind="group_chat"),
        _retired("group_a", "群里原先说周五去杭州", "new", at="2026-03-10T21:00:00",
                 **GROUP_A.as_entry_fields()),
        _retired("group_a", "另一个群在同编号下留下的旧措辞", "new", at="2026-03-10T23:00:00",
                 **GROUP_B.as_entry_fields()),
    ]
    # Both groups are readable by this call: the other group's line passes the
    # scope filter and still is not this entry's history.
    res = await _hybrid(tmp_path, "杭州", reflections=reflections, subjects=[GROUP_A, GROUP_B])
    assert [row["id"] for row in res["results"]] == ["new"]
    assert [item["text"] for item in res["results"][0]["prior"]] == ["群里原先说周五去杭州"]


# ── how many, and how far back ───────────────────────────────────────


async def test_only_the_two_most_recently_replaced_are_shown_newest_first(tmp_path):
    reflections = [
        _current("new", NEW_TEXT, ["first", "third", "second"]),
        _retired("first", "杭州出差原定周三", "new", at="2026-03-08T10:00:00"),
        _retired("second", "杭州出差改到周四", "new", at="2026-03-09T10:00:00"),
        _retired("third", "杭州出差又改到周五", "new", at="2026-03-10T10:00:00"),
    ]
    res = await _hybrid(tmp_path, "杭州出差", reflections=reflections)
    prior = _row(res["results"], "new")["prior"]
    assert RECALL_PRIOR_MAX_LINES == 2
    assert [item["text"] for item in prior] == ["杭州出差又改到周五", "杭州出差改到周四"]
    lines = render_recall_block(res["results"], "zh").text.splitlines()
    assert lines[1:] == [
        _prior_line("杭州出差又改到周五", day="2026-03-10"),
        _prior_line("杭州出差改到周四", day="2026-03-09"),
    ]
    # Both name the numbered entry, not "the line above": the line above the
    # second prior line is the first, which replaced nothing.
    assert all("带编号" in line and "上面这条" not in line for line in lines[1:])


async def test_a_chain_is_not_followed_past_what_the_entry_itself_replaced(tmp_path):
    reflections = [
        _current("new", NEW_TEXT, ["old"]),
        _retired("old", OLD_TEXT, "new", supersedes=["older"]),
        _retired("older", "小满这周四要去杭州出差", "old", at="2026-03-05T10:00:00"),
    ]
    res = await _hybrid(tmp_path, "杭州出差", reflections=reflections)
    assert [row["id"] for row in res["results"]] == ["new"]
    assert res["results"][0]["prior"] == [{"text": OLD_TEXT, "replaced_at": REPLACED_AT}]


def test_the_renderer_caps_the_lines_whatever_it_is_handed():
    entry = {
        "text": NEW_TEXT, "tier": "reflection", "entity": "master", "created_at": REPLACED_AT,
        "prior": [
            {"text": f"旧说法{index}", "replaced_at": REPLACED_AT} for index in range(5)
        ],
    }
    lines = render_recall_block([entry], "zh").text.splitlines()
    assert lines[1:] == [_prior_line("旧说法0"), _prior_line("旧说法1")]


# ── persona entries ──────────────────────────────────────────────────


@pytest.mark.parametrize("reason", [
    "correction", "manual_correction_keep_new", "manual_correction_merge",
])
async def test_a_persona_entry_shows_the_wording_a_correction_replaced(tmp_path, reason):
    # A manual resolution states whose wording it replaced, nobody included.
    said_by = {} if reason == "correction" else {"speaker_id": None}
    left_out = [_persona([_snapshot("用户住在东京", "2026-02-01T10:00:00", reason, **said_by)])]
    res = await _hybrid(tmp_path, "大阪", left_out=left_out)
    assert res["results"][0]["prior"] == [
        {"text": "用户住在东京", "replaced_at": "2026-02-01T10:00:00"},
    ]
    rendered = render_recall_block(res["results"], "zh").text
    assert rendered.splitlines()[1] == _prior_line("用户住在东京", day="2026-02-01")
    # The stored reason only selects; the model never reads it.
    assert reason not in rendered


@pytest.mark.parametrize("reason", [
    "refine_modify", "refine_merge", "refine_split", "scoped_refine_merge",
    "introspection: 表述空洞", "措辞更自然", "manual_edit", "manual_merge", "manual_restore",
    "trust_superseded", "trust_rejected_observation", "correction_merge_source", None,
])
async def test_a_persona_rewording_for_any_other_reason_is_not_history(tmp_path, reason):
    left_out = [_persona([_snapshot("用户住在东京", "2026-02-01T10:00:00", reason)])]
    res = await _hybrid(tmp_path, "大阪", left_out=left_out)
    assert res["results"][0]["id"] == "p1"
    assert "prior" not in res["results"][0]


@pytest.mark.parametrize("history,expected", [
    # Three corrections: the two most recent.
    ([_snapshot("用户住在札幌", "2026-01-01T10:00:00", "correction"),
      _snapshot("用户住在东京", "2026-02-01T10:00:00", "correction"),
      _snapshot("用户住在京都", "2026-03-01T10:00:00", "correction")],
     ["用户住在京都", "用户住在东京"]),
    # A later rewording does not hide the correction before it.
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction"),
      _snapshot("用户目前居住于大阪", "2026-03-01T10:00:00", "refine_modify")],
     ["用户住在东京"]),
    # Once the user rewrote the entry by hand, nothing older is offered.
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction"),
      _snapshot("用户住在京都", "2026-03-01T10:00:00", "manual_edit")],
     []),
    ([_snapshot("用户住在札幌", "2026-01-01T10:00:00", "manual_edit"),
      _snapshot("用户住在东京", "2026-02-01T10:00:00", "correction")],
     ["用户住在东京"]),
    # Restored to an earlier wording: that wording is the current one.
    ([_snapshot("用户现在住在大阪", "2026-02-01T10:00:00", "correction")], []),
    # What another speaker said is not this entry's earlier version.
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction", speaker_id="guest")], []),
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction",
                speaker_provenance_mixed=True)], []),
    # No usable day.
    ([_snapshot("用户住在东京", "", "correction")], []),
    # A manual resolution that does not say whose wording it replaced (written
    # before snapshots recorded it) may hold anybody's.
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "manual_correction_keep_new")], []),
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "manual_correction_merge")], []),
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "manual_correction_keep_new",
                speaker_id="guest")], []),
    # Read back from a long-term sync snapshot, a manual edit is spelled
    # refine_modify + detail, and still stops the walk.
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction"),
      {"text": "用户住在京都", "replaced_at": "2026-03-01T10:00:00",
       "reason": "refine_modify", "detail": "manual_edit"}],
     []),
    # ... while a rewording that only carries some other detail does not.
    ([_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction"),
      {"text": "用户目前居住于大阪", "replaced_at": "2026-03-01T10:00:00",
       "reason": "refine_modify", "detail": "introspection: 表述空洞"}],
     ["用户住在东京"]),
    # A synced manual resolution lost who said the old wording: not shown.
    ([{"text": "用户住在东京", "replaced_at": "2026-02-01T10:00:00",
       "reason": "refine_modify", "detail": "manual_correction_keep_new"}],
     []),
], ids=[
    "three_corrections", "reworded_since", "hand_edited_since", "hand_edit_before",
    "same_wording", "other_speaker", "mixed_speakers", "no_replaced_day",
    "manual_keep_new_unstated", "manual_merge_unstated", "manual_other_speaker",
    "synced_hand_edit_since", "synced_rewording_since", "synced_manual_resolution",
])
async def test_which_persona_history_rows_count(tmp_path, history, expected):
    res = await _hybrid(tmp_path, "大阪", left_out=[_persona(history)])
    assert [item["text"] for item in res["results"][0].get("prior", [])] == expected


async def test_a_persona_wording_by_the_same_speaker_counts(tmp_path):
    left_out = [_persona(
        [_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction", speaker_id="owner")],
        speaker_id="owner",
    )]
    res = await _hybrid(tmp_path, "大阪", left_out=left_out)
    assert [item["text"] for item in res["results"][0]["prior"]] == ["用户住在东京"]


@pytest.mark.parametrize("snapshot_speaker,entry_extra", [
    # The entry now belongs to a known speaker; the snapshot names nobody.
    ({}, {"speaker_id": "owner"}),
    ({"speaker_id": None}, {"speaker_id": "owner"}),
    # The entry's current wording comes from several speakers.
    ({"speaker_id": "owner"}, {"speaker_id": "owner", "speaker_provenance_mixed": True}),
    ({}, {"speaker_provenance_mixed": True}),
], ids=["unnamed_vs_known", "nobody_vs_known", "entry_mixed", "entry_mixed_unnamed"])
async def test_a_persona_wording_of_unclear_speaker_is_not_history(tmp_path, snapshot_speaker, entry_extra):
    for reason in ("correction", "manual_correction_keep_new"):
        left_out = [_persona(
            [_snapshot("用户住在东京", "2026-02-01T10:00:00", reason, **snapshot_speaker)],
            **entry_extra,
        )]
        res = await _hybrid(tmp_path, "大阪", left_out=left_out)
        assert res["results"][0]["id"] == "p1"
        assert "prior" not in res["results"][0], reason


async def test_a_manual_resolution_records_whose_wording_it_replaced(tmp_path):
    """``aresolve_correction_manual`` hands the entry to the new speaker; the
    snapshot it leaves must still say who said the old wording, so recall
    shows the same speaker's earlier wording and nobody else's."""
    import json
    import os
    from datetime import datetime

    from memory.recall_prior import attach_priors
    from tests.unit.test_memory_p0_suppression_guards import NAME, _install

    env = _install(str(tmp_path))
    await env.pm.asave_persona(NAME, {"master": {"facts": [
        {**env.pm._normalize_entry("用户住在东京"), "id": "p_same"},
        {**env.pm._normalize_entry("用户养了一只猫"), "id": "p_guest", "speaker_id": "guest"},
        {**env.pm._normalize_entry("用户在银行上班"), "id": "p_gap", "speaker_id": "guest"},
        {**env.pm._normalize_entry("用户爱喝拿铁"), "id": "p_mixed", "speaker_provenance_mixed": True},
    ]}})
    now = datetime.now().isoformat()
    queue = [
        # Nobody known before or after: the single-user case.
        {"correction_id": "c_same", "entity": "master", "created_at": now,
         "old_text": "用户住在东京", "new_text": "用户住在大阪"},
        # A guest's wording replaced by the owner's.
        {"correction_id": "c_guest", "entity": "master", "created_at": now,
         "old_text": "用户养了一只猫", "new_text": "用户养了一只狗", "new_speaker_id": "owner"},
        # A guest's wording replaced by one with no speaker recorded.
        {"correction_id": "c_gap", "entity": "master", "created_at": now,
         "old_text": "用户在银行上班", "new_text": "用户在医院上班"},
        # A wording several speakers contributed to, replaced the same way.
        {"correction_id": "c_mixed", "entity": "master", "created_at": now,
         "old_text": "用户爱喝拿铁", "new_text": "用户爱喝美式"},
    ]
    path = env.pm._corrections_path(NAME)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(queue, fh, ensure_ascii=False)
    for cid in ("c_same", "c_guest", "c_gap", "c_mixed"):
        await env.pm.aresolve_correction_manual(NAME, 0, "keep_new", correction_id=cid)

    facts = (await env.pm.aensure_persona(NAME))["master"]["facts"]
    by_text = {entry["text"]: entry for entry in facts if isinstance(entry, dict)}
    same, guest, gap = by_text["用户住在大阪"], by_text["用户养了一只狗"], by_text["用户在医院上班"]
    assert "speaker_id" in same["version_history"][-1]
    assert same["version_history"][-1]["speaker_id"] is None
    assert guest["version_history"][-1]["speaker_id"] == "guest" and guest["speaker_id"] == "owner"
    assert gap["version_history"][-1]["speaker_id"] == "guest" and not gap.get("speaker_id")
    mixed = by_text["用户爱喝美式"]
    assert mixed["version_history"][-1].get("speaker_provenance_mixed") is True
    assert not mixed.get("speaker_id") and not mixed.get("speaker_provenance_mixed")

    hits = [{**entry, "_tier": "persona"} for entry in (same, guest, gap, mixed)]
    attach_priors(hits, [], max_lines=RECALL_PRIOR_MAX_LINES)
    assert [item["text"] for item in hits[0]["_prior"]] == ["用户住在东京"]
    assert all("_prior" not in hit for hit in hits[1:])


@pytest.mark.parametrize("said_by", [
    {"speaker_id": "guest"},
    {"speaker_provenance_mixed": True},
    {},
], ids=["other_speaker", "mixed_speakers", "nobody_recorded"])
def test_history_that_went_through_a_sync_snapshot_is_not_shown(said_by):
    """The long-term sync snapshot has no field for who said a history row.
    Read back on the receiving device, another speaker's wording looks exactly
    like one nobody is recorded for, so none of them is offered."""
    from memory.long_term_sync import export_document, import_document
    from memory.recall_prior import attach_priors

    entry = {
        "id": "p1", "text": "用户现在住在大阪", "speaker_id": "owner",
        "version_history": [_snapshot("用户住在东京", "2026-02-01T10:00:00", "correction", **said_by)],
    }
    empty = {"persona": {}, "facts": [], "archive": [], "reflections": []}
    snapshot = export_document({**empty, "persona": {"master": {"facts": [entry]}}}, 2000)
    received = import_document(snapshot, empty)["persona"]["master"]["facts"][0]

    # What arrives: the wording and its reason, and nobody's name on either.
    assert [row["text"] for row in received["version_history"]] == ["用户住在东京"]
    assert received["version_history"][0]["reason"] == "correction"
    assert "speaker_id" not in received["version_history"][0] and not received.get("speaker_id")

    hit = {**received, "_tier": "persona"}
    attach_priors([hit], [], max_lines=RECALL_PRIOR_MAX_LINES)
    assert "_prior" not in hit
    # Control: the same row on an entry that never left this device, with
    # nobody recorded on either side, is shown.
    local = {"id": "p1", "text": "用户现在住在大阪", "_tier": "persona", "version_history": [
        _snapshot("用户住在东京", "2026-02-01T10:00:00", "correction"),
    ]}
    attach_priors([local], [], max_lines=RECALL_PRIOR_MAX_LINES)
    assert [item["text"] for item in local["_prior"]] == ["用户住在东京"]


# ── the entry's own allowance ────────────────────────────────────────


def _entry(text, **extra):
    return {"text": text, "tier": "reflection", "entity": "master",
            "created_at": REPLACED_AT, **extra}


def test_over_the_cap_the_prior_line_is_cut_and_the_entry_is_not():
    text = _tokens_of("小满说起过这件很长的事情，", RECALL_RENDER_ENTRY_MAX_TOKENS - 50)
    assert count_tokens(text) <= RECALL_RENDER_ENTRY_MAX_TOKENS
    old = _tokens_of("原先的说法是另一回事，", 120)
    plain = render_recall_block([_entry(text)], "zh").text
    rendered = render_recall_block(
        [_entry(text, prior=[{"text": old, "replaced_at": REPLACED_AT}])], "zh",
    ).text

    lines = rendered.splitlines()
    assert lines[0] == plain and text in lines[0]
    assert len(lines) == 2
    prefix = render_recall_prior_prefix(REPLACED_DAY, "zh")
    shown = lines[1].removeprefix(prefix)
    assert lines[1].startswith(prefix) and shown.endswith("…")
    assert old.startswith(shown.removesuffix("…"))
    assert count_tokens(shown) >= RECALL_PRIOR_TEXT_MIN_TOKENS
    assert count_tokens(rendered) <= ENTRY_CAP


def test_an_entry_already_at_its_cap_gets_no_prior_line():
    text = _tokens_of("小满说起过这件很长的事情，", RECALL_RENDER_ENTRY_MAX_TOKENS + 80)
    plain = render_recall_block([_entry(text)], "zh")
    rendered = render_recall_block(
        [_entry(text, prior=[{"text": OLD_TEXT, "replaced_at": REPLACED_AT}])], "zh",
    )
    assert rendered == plain
    assert count_tokens(rendered.text) <= ENTRY_CAP


def test_a_few_tokens_of_room_are_not_spent_on_a_prior_line():
    reserve = count_tokens("\n") + count_tokens(render_recall_prior_prefix(REPLACED_DAY, "zh"))
    text = _tokens_of("小满说起过这件很长的事情，", RECALL_RENDER_ENTRY_MAX_TOKENS - 60)
    # Grow the entry until what is left for the wording is some, but under the minimum.
    for _ in range(400):
        plain = render_recall_block([_entry(text)], "zh").text
        room = ENTRY_CAP - count_tokens(plain) - reserve
        if 0 < room < RECALL_PRIOR_TEXT_MIN_TOKENS:
            break
        text += "事"
    else:
        pytest.fail("no entry length leaves a sliver of room")
    assert count_tokens(text) <= RECALL_RENDER_ENTRY_MAX_TOKENS
    old = _tokens_of("原先的说法是另一回事，", 120)
    rendered = render_recall_block(
        [_entry(text, prior=[{"text": old, "replaced_at": REPLACED_AT}])], "zh",
    ).text
    assert rendered == plain


def test_the_whole_entry_is_measured_not_the_sum_of_its_parts():
    """Token counts do not add up across a join; a counter that charges the
    joined text more than its parts must not push the entry over its cap."""
    from memory.recall_render import _with_prior_lines

    def count(text):
        return len(text) + (7 if "\n" in text and len(text) > 1 else 0)

    def cut(text, max_tokens):
        return text[:max(max_tokens, 0)]

    line = "1. [印象/关于用户] 现在的说法"
    cap = count(line) + 60
    unit = _with_prior_lines(
        line, [(REPLACED_DAY, "旧" * 200)], "zh", cap, truncate_fn=cut, count_fn=count,
    )
    assert unit.startswith(line)
    assert count(unit) <= cap


def test_an_old_wording_with_line_breaks_stays_on_its_one_line():
    old = "第一行\n第二行\t  第三行\r\n"
    rendered = render_recall_block(
        [_entry(NEW_TEXT, prior=[{"text": old, "replaced_at": REPLACED_AT}])], "zh",
    ).text
    assert rendered.splitlines()[1:] == [_prior_line("第一行 第二行 第三行")]


def test_one_long_old_wording_is_cut_to_its_own_cap():
    old = _tokens_of("原先的说法是另一回事，", RECALL_PRIOR_TEXT_MAX_TOKENS * 3)
    rendered = render_recall_block(
        [_entry(NEW_TEXT, prior=[{"text": old, "replaced_at": REPLACED_AT}])], "zh",
    ).text
    line = rendered.splitlines()[1]
    shown = line.removeprefix(render_recall_prior_prefix(REPLACED_DAY, "zh"))
    assert shown.endswith("…")
    assert RECALL_PRIOR_TEXT_MAX_TOKENS // 2 < count_tokens(shown) <= RECALL_PRIOR_TEXT_MAX_TOKENS


def test_a_second_prior_line_goes_when_the_first_used_the_room():
    text = _tokens_of("小满说起过这件很长的事情，", RECALL_RENDER_ENTRY_MAX_TOKENS - 150)
    old = _tokens_of("原先的说法是另一回事，", 110)
    rendered = render_recall_block([_entry(text, prior=[
        {"text": old, "replaced_at": REPLACED_AT},
        {"text": old, "replaced_at": "2026-03-09T21:15:00"},
    ])], "zh").text
    lines = rendered.splitlines()
    assert text in lines[0]
    assert lines[1] == _prior_line(old)
    assert count_tokens(rendered) <= ENTRY_CAP
    # Whatever is left of the second one, the whole stays inside the entry's cap.
    assert len(lines) <= 3


def test_an_entry_and_its_prior_lines_leave_the_block_together():
    old = _tokens_of("原先的说法是另一回事，", 60)
    entries = [
        _entry(
            _tokens_of(f"第{index}件很长的事情小满说过，", RECALL_RENDER_ENTRY_MAX_TOKENS - 120),
            prior=[{"text": f"{index}号旧说法：{old}", "replaced_at": REPLACED_AT}],
        )
        for index in range(1, 9)
    ]
    block = render_recall_block(entries, "zh")
    lines = block.text.splitlines()
    assert 0 < block.kept < len(entries) and block.kept + block.dropped == len(entries)
    assert count_tokens(block.text) <= RECALL_RENDER_TOTAL_MAX_TOKENS
    # Every kept entry has its one prior line right under it, and nothing of a dropped one remains.
    assert len(lines) == 2 * block.kept
    for index in range(1, block.kept + 1):
        assert lines[2 * index - 2].startswith(f"{index}. ")
        assert f"{index}号旧说法" in lines[2 * index - 1]
    assert f"{block.kept + 1}号旧说法" not in block.text


# ── every locale ─────────────────────────────────────────────────────


def test_the_prior_label_covers_every_locale():
    assert set(RECALL_PRIOR_LINE_PREFIX) == set(ALL_LANGS)
    assert len(set(RECALL_PRIOR_LINE_PREFIX.values())) == len(ALL_LANGS)
    for lang in ALL_LANGS:
        template = RECALL_PRIOR_LINE_PREFIX[lang]
        assert template.count("{date}") == 1 and template.startswith("   ↳ ")
        # Points at the numbered entry: "the line above" would be wrong on a second prior line.
        assert not any(phrase in template for phrase in (
            "line above", "上面这条", "上面這條", "上の行", "строкой выше",
            "línea de arriba", "linha acima",
        ))
        # Short enough that the label never eats the room it labels.
        assert count_tokens(template.format(date=REPLACED_DAY)) <= RECALL_RENDER_LINE_OVERHEAD_TOKENS


@pytest.mark.parametrize("lang", ALL_LANGS)
def test_every_locale_puts_the_dated_prior_line_under_its_entry(lang):
    block = render_recall_block(
        [_entry(NEW_TEXT, prior=[{"text": OLD_TEXT, "replaced_at": REPLACED_AT}])], lang,
    )
    lines = block.text.splitlines()
    assert block.kept == 1 and len(lines) == 2
    assert NEW_TEXT in lines[0]
    assert lines[1] == RECALL_PRIOR_LINE_PREFIX[lang].format(date=REPLACED_DAY) + OLD_TEXT


# ── the passive turn context ─────────────────────────────────────────


async def test_passive_recall_brings_one_prior_line_at_most(tmp_path):
    reflections = [
        _current("new", "用户改学尤克里里了", ["a", "b"]),
        _retired("a", "用户在学着弹古典吉他", "new", at="2026-03-09T10:00:00"),
        _retired("b", "用户想学的是电吉他", "new", at="2026-03-10T10:00:00"),
    ]
    result = await _passive(tmp_path, "尤克里里好难弹", reflections=reflections)
    assert result["result"] == "matched"
    assert result["memory_ids"] == ["new"]
    lines = result["context"].splitlines()
    assert TURN_CONTEXT_PRIOR_MAX_LINES == 1
    assert len(lines) == 2 and "用户改学尤克里里了" in lines[0]
    assert lines[1].strip() == _prior_line("用户想学的是电吉他").strip()
    assert result["tokens"] == count_tokens(result["context"])


async def test_passive_recall_without_a_predecessor_is_one_line(tmp_path):
    result = await _passive(tmp_path, "尤克里里好难弹", reflections=[
        {"id": "r2", "text": "用户在学着弹尤克里里", "status": "pending"},
    ])
    assert result["memory_ids"] == ["r2"]
    assert len(result["context"].splitlines()) == 1


# ── a replaced line is never a hit of its own ────────────────────────


async def test_a_replaced_reflection_is_never_recalled_on_its_own(tmp_path):
    retired = _retired("old", "用户在学着弹古典吉他", "new", event_start_at="2026-03-01T09:00:00")
    live = _lifted(retired)
    new = _current("new", "用户改学尤克里里了", ["old"])

    # Control: the very same row, not retired, is found by each path.
    assert [r["id"] for r in (await _hybrid(tmp_path, "古典吉他", reflections=[live]))["results"]] == ["old"]
    assert [r["id"] for r in (await _by_time(tmp_path, "2026-03-01", reflections=[live]))["results"]] == ["old"]
    assert (await _passive(tmp_path, "古典吉他好难弹", reflections=[live]))["memory_ids"] == ["old"]

    assert (await _hybrid(tmp_path, "古典吉他", reflections=[retired]))["results"] == []
    assert (await _hybrid(tmp_path, "古典吉他", reflections=[retired], with_prior=False))["results"] == []
    assert (await _by_time(tmp_path, "2026-03-01", reflections=[retired]))["results"] == []
    assert (await _passive(tmp_path, "古典吉他好难弹", reflections=[retired]))["result"] == "miss"
    # Next to the entry that replaced it, it shows only as that entry's prior line.
    both = await _hybrid(tmp_path, "古典吉他 尤克里里", reflections=[retired, new])
    assert [row["id"] for row in both["results"]] == ["new"]


# ── who asks for it ──────────────────────────────────────────────────


class _Harness(ToolCallingMixin):
    def __init__(self):
        self.user_language = "zh"
        self.lanlan_name = "小天"
        self.input_mode = "text"
        self.session = None
        self.memory_server_port = 12345


async def test_recall_memory_always_asks_and_renders_what_comes_back():
    posted = []
    payload = {"results": [{
        "id": "new", "text": NEW_TEXT, "tier": "reflection", "entity": "master",
        "created_at": REPLACED_AT, "prior": [{"text": OLD_TEXT, "replaced_at": REPLACED_AT}],
    }], "elapsed_ms": 1.0}

    async def fake_post(url, json=None, timeout=None):
        posted.append(json)
        return SimpleNamespace(is_success=True, status_code=200, text="", json=lambda: payload)

    harness = _Harness()
    client = SimpleNamespace(post=fake_post)
    with patch("utils.internal_http_client.get_internal_http_client", return_value=client):
        rendered = await harness._handle_recall_memory_call({"query": "杭州出差"})
        await harness._handle_recall_memory_call({"query": "杭州出差", "time": REPLACED_DAY})

    assert [body["with_prior"] for body in posted] == [True, True]
    lines = rendered.splitlines()
    assert len(lines) == 3 and NEW_TEXT in lines[1]
    assert lines[2] == _prior_line(OLD_TEXT)


async def test_query_memory_route_passes_the_flag_and_defaults_it_off():
    from app.memory_server import routes as memory_routes
    from app.memory_server.routes import QueryMemoryRequest

    seen = []

    async def fake_hybrid(**kwargs):
        seen.append(("hybrid", kwargs["with_prior"]))
        return {"results": []}

    async def fake_by_time(**kwargs):
        seen.append(("by_time", kwargs["with_prior"]))
        return {"results": []}

    with patch.object(memory_routes.runtime, "fact_store", MagicMock()), \
         patch.object(memory_routes.runtime, "reflection_engine", MagicMock()), \
         patch("memory.hybrid_recall.hybrid_recall", fake_hybrid), \
         patch("memory.hybrid_recall.recall_by_time", fake_by_time):
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="q", with_prior=True))
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="", time=REPLACED_DAY, with_prior=True))
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="q"))
        await memory_routes.query_memory("Neko", QueryMemoryRequest(query="", time=REPLACED_DAY))

    assert seen == [("hybrid", True), ("by_time", True), ("hybrid", False), ("by_time", False)]
