# -*- coding: utf-8 -*-
"""Regression tests for Memory P0 hardening slice 3:

- ``memory.temporal``: bool / overflow offset rejection, defense-in-depth in
  ``_offset_to_iso``, localized future-date labels across all 8 locales, and
  locale normalization preserving ``zh-TW``.
- ``memory.facts.write_pipeline``: breaking the ``aretry_pending_near_dups``
  ``None == None`` deadlock on corrupt-subject rows and clearing stuck
  ``_near_dup_pending`` markers when ``_aenqueue_near_dup_pairs`` skips all
  incoming pairs.
- ``memory.evidence_handlers``: ``ShardCorruptError`` pauses reconciler replay
  without advancing the sentinel or executing downstream events until repaired.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── memory.temporal: offset validation & overflow protection ────────────────


@pytest.mark.parametrize("bad_spec", [
    {"offset": True, "unit": "day"},
    {"offset": False, "unit": "day"},
    {"offset": True, "unit": "year"},
    {"offset": False, "unit": "minute"},
    {"offset": -2026, "unit": "year"},
    {"offset": 2026, "unit": "year"},
    {"offset": 201, "unit": "year"},
    {"offset": -201, "unit": "year"},
    {"offset": 10**12, "unit": "day"},
    {"offset": -10**12, "unit": "minute"},
    {"offset": float("inf"), "unit": "day"},
    {"offset": float("-inf"), "unit": "day"},
    {"offset": float("nan"), "unit": "day"},
    {"offset": 1, "unit": ["day"]},
    {"offset": 1, "unit": {"day": 1}},
])
def test_validate_offset_spec_rejects_bool_and_overflow_magnitudes(bad_spec):
    from memory.temporal import _validate_offset_spec

    assert _validate_offset_spec(bad_spec) is None


@pytest.mark.parametrize("good_spec,expected", [
    ({"offset": 0, "unit": "day"}, {"offset": 0, "unit": "day"}),
    ({"offset": -1, "unit": "day"}, {"offset": -1, "unit": "day"}),
    ({"offset": 14, "unit": "day"}, {"offset": 14, "unit": "day"}),
    ({"offset": -200, "unit": "year"}, {"offset": -200, "unit": "year"}),
    ({"offset": 200, "unit": "year"}, {"offset": 200, "unit": "year"}),
])
def test_validate_offset_spec_accepts_sane_bounds(good_spec, expected):
    from memory.temporal import _validate_offset_spec

    assert _validate_offset_spec(good_spec) == expected


@pytest.mark.parametrize("anchor_iso,spec", [
    ("2026-12-01T12:00:00", {"offset": -10000, "unit": "year"}),
    ("2026-12-01T12:00:00", {"offset": 10000, "unit": "year"}),
    ("2026-12-01T12:00:00", {"offset": 10**15, "unit": "day"}),
    ("0001-01-01T00:00:00", {"offset": -1, "unit": "year"}),
    ("9999-12-31T23:59:59", {"offset": 1, "unit": "year"}),
    ("2026-12-01T12:00:00", {"offset": True, "unit": "day"}),
    ("2026-12-01T12:00:00", {"offset": False, "unit": "hour"}),
    ("2026-12-01T12:00:00", {"offset": "3", "unit": "day"}),
])
def test_offset_to_iso_handles_overflow_and_invalid_specs_without_crashing(
    anchor_iso, spec,
):
    from memory.temporal import _offset_to_iso

    assert _offset_to_iso(anchor_iso, spec) is None


def test_compute_event_timestamps_degrades_cleanly_on_absurd_llm_offsets():
    from memory.temporal import compute_event_timestamps

    anchor = "2026-12-01T10:00:00"
    raw = {
        "start": {"offset": -2026, "unit": "year"},
        "end": {"offset": True, "unit": "day"},
    }
    start, end = compute_event_timestamps(
        raw, anchor, fallback_start=True, fallback_end=True,
    )
    assert start == anchor
    assert end == anchor


# ── memory.temporal: future labels & locale normalization ───────────────────


@pytest.mark.parametrize("lang,day_lbl,week_lbl,month_lbl", [
    ("zh", "3 天后", "2 周后", "2 月后"),
    ("zh-TW", "3 天後", "2 週後", "2 個月後"),
    ("en", "in 3d", "in 2w", "in 2mo"),
    ("ja", "3 日後", "2 週間後", "2 ヶ月後"),
    ("ko", "3일 후", "2주 후", "2개월 후"),
    ("ru", "через 3 дн", "через 2 нед", "через 2 мес"),
    ("es", "en 3d", "en 2sem", "en 2mes"),
    ("pt", "em 3d", "em 2sem", "em 2mês"),
])
def test_time_since_label_future_dates_all_locales(
    lang, day_lbl, week_lbl, month_lbl,
):
    from memory.temporal import _TIME_LABELS, time_since_label

    now = datetime(2026, 12, 1, 14, 0, 0)
    d3 = "2026-12-04T09:00:00"
    d14 = "2026-12-15T09:00:00"
    d60 = "2027-01-30T09:00:00"

    assert time_since_label(d3, now=now, lang=lang) == day_lbl
    assert time_since_label(d14, now=now, lang=lang) == week_lbl
    assert time_since_label(d60, now=now, lang=lang) == month_lbl
    assert time_since_label(d14, now=now, lang=lang) != _TIME_LABELS[lang]["now"]


def test_time_since_label_future_calendar_boundaries_and_same_day():
    from memory.temporal import days_since, time_since_label

    now = datetime(2026, 12, 1, 23, 0, 0)
    # Tomorrow morning is < 24h away, but on the next calendar date -> "1 day ahead".
    tomorrow = "2026-12-02T09:00:00"
    assert time_since_label(tomorrow, now=now, lang="zh") == "1 天后"
    assert time_since_label(tomorrow, now=now, lang="en") == "in 1d"
    # Existing days_since() contract keeps clamping future timestamps at 0.
    assert days_since(tomorrow, now=now) == 0

    # Later on the same calendar day renders "now".
    morning = datetime(2026, 12, 1, 9, 0, 0)
    evening = "2026-12-01T20:00:00"
    assert time_since_label(evening, now=morning, lang="zh") == "当下"
    assert time_since_label(evening, now=morning, lang="en") == "now"

    # Bucket boundaries: 6d -> day, 7d -> 1w, 29d -> 4w, 30d -> 1mo.
    base = datetime(2026, 12, 1, 12, 0, 0)
    assert time_since_label("2026-12-07T00:00:00", now=base, lang="en") == "in 6d"
    assert time_since_label("2026-12-08T00:00:00", now=base, lang="en") == "in 1w"
    assert time_since_label("2026-12-30T00:00:00", now=base, lang="en") == "in 4w"
    assert time_since_label("2026-12-31T00:00:00", now=base, lang="en") == "in 1mo"


def test_time_since_label_future_tz_aware_anchor():
    from memory.temporal import time_since_label

    now = datetime(2026, 12, 1, 12, 0, 0)
    future_aware = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc).isoformat()
    label = time_since_label(future_aware, now=now, lang="en")
    assert label.startswith("in "), f"expected future label, got {label!r}"


def test_time_since_traditional_future_labels_have_no_simplified_chars():
    from memory.temporal import _TIME_LABELS

    blob = "".join(_TIME_LABELS["zh-TW"].values())
    leaked = sorted({ch for ch in "周当个后时钟" if ch in blob})
    assert not leaked, f"unexpected simplified chars in zh-TW labels: {leaked}"


@pytest.mark.parametrize("raw_lang,expected_past,expected_future", [
    ("zh-TW", "1 週前", "2 週後"),
    ("zh-tw", "1 週前", "2 週後"),
    ("zh_TW", "1 週前", "2 週後"),
    ("zh-Hant", "1 週前", "2 週後"),
    ("zh-Hant-TW", "1 週前", "2 週後"),
    ("zh-HK", "1 週前", "2 週後"),
    ("zh", "1 周前", "2 周后"),
    ("zh-CN", "1 周前", "2 周后"),
    ("zh_CN", "1 周前", "2 周后"),
    ("zh-Hans", "1 周前", "2 周后"),
    ("en-US", "1w ago", "in 2w"),
    ("en_GB", "1w ago", "in 2w"),
    ("EN-us", "1w ago", "in 2w"),
    ("ja-JP", "1 週間前", "2 週間後"),
    ("ko-KR", "1주 전", "2주 후"),
    ("ru-RU", "1 нед назад", "через 2 нед"),
    ("es-MX", "hace 1sem", "en 2sem"),
    ("pt-BR", "há 1sem", "em 2sem"),
    ("pt_PT", "há 1sem", "em 2sem"),
    ("xx", "1 周前", "2 周后"),
    ("esperanto", "1 周前", "2 周后"),
    ("", "1 周前", "2 周后"),
    (None, "1 周前", "2 周后"),
])
def test_time_since_label_normalizes_locale_tags(
    raw_lang, expected_past, expected_future,
):
    from memory.temporal import time_since_label

    now = datetime(2026, 12, 1, 12, 0, 0)
    past_iso = (now - timedelta(days=10)).isoformat()
    future_iso = (now + timedelta(days=14)).isoformat()

    assert time_since_label(past_iso, now=now, lang=raw_lang) == expected_past
    assert time_since_label(future_iso, now=now, lang=raw_lang) == expected_future


def test_recall_render_formats_future_event_with_future_label():
    from memory.recall_render import render_recall_block

    future_date = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")
    rendered = render_recall_block(
        [{
            "text": "upcoming exam",
            "tier": "fact",
            "entity": "master",
            "event_start_at": f"{future_date}T09:00:00",
        }],
        "en-US",
    ).text
    assert f"({future_date}, in 2w)" in rendered
    assert "now)" not in rendered


# ── memory.facts.write_pipeline: near-dup pending deadlock fixes ────────────


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    cm.aget_character_data = AsyncMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_character_data = MagicMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    return cm


def _corrupt_subject_fact(fid: str, text: str, **extra) -> dict:
    # Partial/corrupt subject fields: subject_from_entry() -> None and
    # is_legacy_private_entry() -> False, so _fact_dedup_domain() returns None.
    row = {
        "id": fid,
        "text": text,
        "entity": "master",
        "importance": 5,
        "hash": f"h-{fid}",
        "created_at": "2026-12-01T10:00:00",
        "absorbed": False,
        "subject_kind": "group_chat",
        "subject_id": "",
        "scope": "corrupt_scope_without_prefix",
    }
    row.update(extra)
    return row


@pytest.mark.asyncio
async def test_aretry_pending_near_dups_does_not_deadlock_on_corrupt_none_domain(
    tmp_path, monkeypatch,
):
    from memory.fact_dedup import FactDedupResolver, _fact_dedup_domain
    from memory.facts import FactStore

    cm = _mock_cm(str(tmp_path))
    with patch("memory.facts.get_config_manager", return_value=cm):
        store = FactStore()
        store._config_manager = cm
    resolver = FactDedupResolver(store)
    store.attach_dedup_resolver(resolver)

    corrupt_target = _corrupt_subject_fact("f_bad_target", "corrupt target fact")
    corrupt_candidate = _corrupt_subject_fact(
        "f_bad_cand",
        "corrupt candidate fact",
        _near_dup_pending={"existing_id": "f_bad_target", "text_overlap": 0.9},
    )
    assert _fact_dedup_domain(corrupt_target) is None
    assert _fact_dedup_domain(corrupt_candidate) is None

    # Seed a valid legacy private fact pair alongside the corrupt pair.
    valid_target = {
        "id": "f_ok_target",
        "text": "user likes green tea",
        "entity": "master",
        "importance": 6,
        "hash": "h-ok-target",
        "created_at": "2026-12-01T09:00:00",
        "absorbed": False,
    }
    valid_candidate = {
        "id": "f_ok_cand",
        "text": "user enjoys green tea",
        "entity": "master",
        "importance": 6,
        "hash": "h-ok-cand",
        "created_at": "2026-12-01T09:05:00",
        "absorbed": False,
        "_near_dup_pending": {"existing_id": "f_ok_target", "text_overlap": 0.85},
    }
    store._facts["Neko"] = [
        corrupt_target, corrupt_candidate, valid_target, valid_candidate,
    ]
    await store.asave_facts("Neko")

    resolved_batches: list[list[dict]] = []

    async def _fake_resolve(name, **_kwargs):
        pending = await resolver.aload_pending(name)
        resolved_batches.append(list(pending))
        await resolver._asave_pending(name, [])
        return len(pending)

    monkeypatch.setattr(resolver, "_aresolve_locked", _fake_resolve)

    # Previously, corrupt_candidate matched corrupt_target via None == None,
    # _aenqueue_near_dup_pairs skipped it without clearing _near_dup_pending,
    # and resolver.aresolve() returned 0 forever.
    resolved_count = await resolver.aresolve("Neko")
    assert resolved_count == 1
    assert len(resolved_batches) == 1
    assert [(p["candidate_id"], p["existing_id"]) for p in resolved_batches[0]] == [
        ("f_ok_cand", "f_ok_target"),
    ]

    # All _near_dup_pending markers (including the corrupt row) are cleared on disk.
    reloaded = await store.aload_facts("Neko")
    assert all("_near_dup_pending" not in r for r in reloaded)
    with open(store._facts_path("Neko"), encoding="utf-8") as fh:
        on_disk = json.load(fh)
    assert all("_near_dup_pending" not in r for r in on_disk)


@pytest.mark.asyncio
async def test_aenqueue_near_dup_pairs_acks_pending_when_all_pairs_have_none_domain(
    tmp_path, monkeypatch,
):
    from memory.fact_dedup import FactDedupResolver, _fact_dedup_domain
    from memory.facts import FactStore

    cm = _mock_cm(str(tmp_path))
    with patch("memory.facts.get_config_manager", return_value=cm):
        store = FactStore()
        store._config_manager = cm
    resolver = FactDedupResolver(store)
    store.attach_dedup_resolver(resolver)

    corrupt_existing = _corrupt_subject_fact("f_bad_ex", "corrupt existing")
    valid_candidate = {
        "id": "f_valid_cand",
        "text": "valid candidate with marker",
        "entity": "master",
        "importance": 5,
        "hash": "h-valid-cand",
        "created_at": "2026-12-01T10:00:00",
        "absorbed": False,
        "_near_dup_pending": {"existing_id": "f_bad_ex", "text_overlap": 0.9},
    }
    assert _fact_dedup_domain(corrupt_existing) is None
    store._facts["Neko"] = [corrupt_existing, valid_candidate]
    await store.asave_facts("Neko")

    # Failure to persist acknowledgement must report False so callers retry.
    async def _fail_save(_name):
        raise OSError("simulated ack save failure")

    real_save = store.asave_facts
    monkeypatch.setattr(store, "asave_facts", _fail_save)
    assert await store._aenqueue_near_dup_pairs(
        "Neko", [(valid_candidate, corrupt_existing, 0.9)], durable=True,
    ) is False
    # Marker preserved in memory after failed save rollback.
    assert "_near_dup_pending" in valid_candidate

    # Once disk writes recover, skipping all corrupt pairs still clears the marker.
    monkeypatch.setattr(store, "asave_facts", real_save)
    assert await store._aenqueue_near_dup_pairs(
        "Neko", [(valid_candidate, corrupt_existing, 0.9)], durable=True,
    ) is True
    assert not await resolver.aload_pending("Neko")
    reloaded = await store.aload_facts("Neko")
    assert all("_near_dup_pending" not in r for r in reloaded)


# ── memory.evidence_handlers: Reconciler pause-and-resume ordering ──────────


@pytest.mark.asyncio
async def test_reconciler_blocks_downstream_events_on_corrupt_shard_until_repaired(
    tmp_path,
):
    from memory.event_log import (
        EVT_PERSONA_FACT_ADDED,
        EVT_REFLECTION_EVIDENCE_UPDATED,
        EVT_REFLECTION_STATE_CHANGED,
        EventLog,
        Reconciler,
    )
    from memory.evidence_handlers import register_evidence_handlers
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(str(tmp_path))
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        ev = EventLog()
        ev._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        pm = PersonaManager(event_log=ev)
        pm._config_manager = cm
        re_eng = ReflectionEngine(fs, pm, event_log=ev)
        re_eng._config_manager = cm
        rec = Reconciler(ev)
        register_evidence_handlers(rec, pm, re_eng)

    r_archive = {
        "id": "r_arch", "text": "to be archived", "entity": "master",
        "status": "confirmed", "source_fact_ids": [],
        "created_at": "2026-04-22T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-22T10:00:00",
    }
    r_trailing = {
        "id": "r_tail", "text": "trailing update", "entity": "master",
        "status": "confirmed", "source_fact_ids": [],
        "created_at": "2026-04-22T10:05:00",
        "reinforcement": 1.0, "disputation": 0.0,
        "feedback": None, "next_eligible_at": "2026-04-22T10:05:00",
    }
    await re_eng.asave_reflections("小天", [r_archive, r_trailing])

    prior_id = ev.append("小天", EVT_PERSONA_FACT_ADDED, {"entry_id": "baseline"})
    ev.advance_sentinel("小天", prior_id)

    shard_name = "2026-04-22_11223344.json"
    ev.append("小天", EVT_REFLECTION_STATE_CHANGED, {
        "reflection_id": "r_arch",
        "from": "confirmed",
        "to": "archived",
        "archive_shard_path": shard_name,
        "entry_snapshot": {
            **r_archive,
            "status": "archived",
            "archived_at": "2026-04-22T12:00:00",
            "archive_shard_path": shard_name,
        },
    })
    tail_id = ev.append("小天", EVT_REFLECTION_EVIDENCE_UPDATED, {
        "reflection_id": "r_tail",
        "reinforcement": 3.5,
        "disputation": 0.0,
        "rein_last_signal_at": "2026-04-22T12:01:00",
        "disp_last_signal_at": None,
        "sub_zero_days": 0,
        "sub_zero_last_increment_date": None,
        "source": "user_confirm",
    })

    archive_dir = re_eng._reflections_archive_dir("小天")
    os.makedirs(archive_dir, exist_ok=True)
    shard_path = os.path.join(archive_dir, shard_name)
    with open(shard_path, "w", encoding="utf-8") as fh:
        fh.write("not valid json")

    # Corrupt shard pauses replay at prior_id; downstream tail_id must NOT run yet.
    assert await rec.areconcile("小天") == 0
    assert ev.read_sentinel("小天") == prior_id
    mid_rows = await re_eng.aload_reflections("小天", include_archived=True)
    by_id = {r["id"]: r for r in mid_rows}
    assert "r_arch" in by_id
    assert by_id["r_tail"]["reinforcement"] == 1.0

    # Repair shard -> both events replay in order and sentinel reaches tail_id.
    with open(shard_path, "w", encoding="utf-8") as fh:
        json.dump([], fh)

    assert await rec.areconcile("小天") == 2
    assert ev.read_sentinel("小天") == tail_id
    final_rows = await re_eng.aload_reflections("小天", include_archived=True)
    assert [r["id"] for r in final_rows] == ["r_tail"]
    assert final_rows[0]["reinforcement"] == 3.5
    with open(shard_path, encoding="utf-8") as fh:
        assert any(e.get("id") == "r_arch" for e in json.load(fh))
