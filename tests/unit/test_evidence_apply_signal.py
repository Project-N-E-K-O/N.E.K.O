# -*- coding: utf-8 -*-
"""
Unit tests for ReflectionEngine.aapply_signal / PersonaManager.aapply_signal
(memory-evidence-rfc §3.4 / §3.8.4 / S4).

Verifies:
- full-snapshot EVT_*_EVIDENCE_UPDATED event written
- view (reflections.json / persona.json) updated with new evidence fields
- independent clocks: only the touched side's last_signal_at changes
- unknown target_id → returns False, no event written
"""
from __future__ import annotations

import json
import os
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
        re = ReflectionEngine(fs, pm, event_log=event_log)
        re._config_manager = cm
    return event_log, fs, pm, re, cm


def _find_by_id(rows: list[dict], rid: str) -> dict:
    """Locate a row by id or raise a descriptive assertion.
    Preferred over `[x for x in rows if x["id"] == rid][0]` so failures
    report the missing id rather than an opaque IndexError."""
    item = next((x for x in rows if x.get("id") == rid), None)
    assert item is not None, f"missing row with id {rid!r}"
    return item


# ── Reflection.aapply_signal ────────────────────────────────────────


@pytest.mark.asyncio
async def test_reflection_apply_reinforcement_updates_fields(tmp_path):
    _ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    now_iso = "2026-04-22T10:00:00"
    rid = "ref_abc"
    seed = [{
        "id": rid, "text": "主人喜欢猫娘", "entity": "master",
        "status": "pending", "source_fact_ids": ["f1"],
        "created_at": now_iso, "feedback": None,
        "next_eligible_at": now_iso,
    }]
    await re.asave_reflections("小天", seed)

    ok = await re.aapply_signal("小天", rid, {"reinforcement": 1.0}, source="user_confirm")
    assert ok is True

    reloaded = await re.aload_reflections("小天")
    r = _find_by_id(reloaded, rid)
    assert r["reinforcement"] == pytest.approx(1.0)
    assert r["disputation"] == 0.0
    assert r["rein_last_signal_at"] is not None
    assert r["disp_last_signal_at"] is None


@pytest.mark.asyncio
async def test_reflection_apply_independent_clocks(tmp_path):
    """rein signal then disp signal — rein_last_signal_at must stay at the
    original rein tick, not get overwritten by the disp tick."""
    ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    rid = "ref_clock"
    seed = [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": ["f1"], "created_at": "2026-04-22T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-22T10:00:00",
    }]
    await re.asave_reflections("小天", seed)

    # First: reinforcement signal
    await re.aapply_signal("小天", rid, {"reinforcement": 1.0}, source="user_confirm")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    rein_ts_before = r["rein_last_signal_at"]
    assert rein_ts_before is not None
    assert r["disp_last_signal_at"] is None

    # Second: disputation signal — must NOT overwrite rein timestamp
    await re.aapply_signal("小天", rid, {"disputation": 1.0}, source="user_rebut")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    assert r["rein_last_signal_at"] == rein_ts_before  # preserved
    assert r["disp_last_signal_at"] is not None  # now set


@pytest.mark.asyncio
async def test_reflection_apply_both_sides_updates_both_clocks(tmp_path):
    """RFC §3.4.1: \"If a future scenario affects both sides simultaneously, reset both timestamps.\"
    Locks the both-sides delta path so a future caller passing e.g.
    {'reinforcement': 1.0, 'disputation': 0.5} gets both clocks set
    and both counters updated (CodeRabbit PR #929 forward-compat nit)."""
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED
    ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    rid = "ref_both"
    now_iso = "2026-04-22T10:00:00"
    await re.asave_reflections("小天", [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": [], "created_at": now_iso,
        "feedback": None, "next_eligible_at": now_iso,
    }])

    ok = await re.aapply_signal(
        "小天", rid,
        {"reinforcement": 1.0, "disputation": 0.5},
        source="user_fact",
    )
    assert ok is True

    r = _find_by_id(await re.aload_reflections("小天"), rid)
    assert r["reinforcement"] == pytest.approx(1.0)
    assert r["disputation"] == pytest.approx(0.5)
    assert r["rein_last_signal_at"] is not None
    assert r["disp_last_signal_at"] is not None

    # Event payload also carries both clocks.
    events = ev.read_since("小天", None)
    pe = [e for e in events if e["type"] == EVT_REFLECTION_EVIDENCE_UPDATED]
    assert len(pe) == 1
    payload = pe[0]["payload"]
    assert payload["rein_last_signal_at"] is not None
    assert payload["disp_last_signal_at"] is not None
    assert payload["source"] == "user_fact"


@pytest.mark.asyncio
async def test_reflection_apply_unknown_id_returns_false(tmp_path):
    ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    await re.asave_reflections("小天", [])
    ok = await re.aapply_signal("小天", "does_not_exist",
                                 {"reinforcement": 1.0}, source="user_confirm")
    assert ok is False
    # Unknown target_id must not produce an event — emitting then rolling
    # back would violate the "append before mutate" discipline (CodeRabbit
    # PR #929 nit).
    assert ev.read_since("小天", None) == []


@pytest.mark.asyncio
async def test_reflection_apply_emits_evidence_event(tmp_path):
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED
    ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    rid = "ref_evt"
    await re.asave_reflections("小天", [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": [], "created_at": "2026-04-22T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-22T10:00:00",
    }])

    await re.aapply_signal("小天", rid, {"reinforcement": 1.0}, source="user_confirm")

    # Read event log — assert the full-snapshot payload contract so a
    # future regression that drops clock fields or sub_zero_days is
    # caught early (CodeRabbit PR #929 nit).
    events = ev.read_since("小天", None)
    rein_events = [e for e in events if e["type"] == EVT_REFLECTION_EVIDENCE_UPDATED]
    assert len(rein_events) == 1
    payload = rein_events[0]["payload"]
    assert payload["reflection_id"] == rid
    assert payload["reinforcement"] == pytest.approx(1.0)
    assert payload["disputation"] == 0.0
    assert payload["rein_last_signal_at"] is not None  # rein side touched
    assert payload["disp_last_signal_at"] is None      # disp side untouched
    assert payload["sub_zero_days"] == 0
    # user_confirm is not user_fact → combo counter stays 0 (RFC §3.1.8)
    assert payload["user_fact_reinforce_count"] == 0
    assert payload["source"] == "user_confirm"


# ── user_fact combo (RFC §3.1.8) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_user_fact_reinforce_combo_kicks_in_after_threshold(tmp_path):
    """Base rein delta 0.5; first 2 entries each add +0.5; from entry 3 add +0.5 + 0.5 bonus = +1.0.
    This continues after count permanently crosses the threshold (without resetting)."""
    ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    rid = "ref_combo"
    seed = [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": ["f1"], "created_at": "2026-04-23T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-23T10:00:00",
    }]
    await re.asave_reflections("小天", seed)

    from config import (
        USER_FACT_REINFORCE_DELTA,
        USER_FACT_REINFORCE_COMBO_BONUS,
    )

    # 1st user_fact reinforce → rein=+0.5, count=1
    await re.aapply_signal("小天", rid, {"reinforcement": USER_FACT_REINFORCE_DELTA},
                           source="user_fact")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    assert r["reinforcement"] == pytest.approx(0.5)
    assert r["user_fact_reinforce_count"] == 1

    # 2nd → rein=+0.5 more, count=2, still no bonus (2 not > 2)
    await re.aapply_signal("小天", rid, {"reinforcement": USER_FACT_REINFORCE_DELTA},
                           source="user_fact")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    assert r["reinforcement"] == pytest.approx(1.0)
    assert r["user_fact_reinforce_count"] == 2

    # 3rd → 0.5 base + 0.5 bonus = +1.0, count=3 (crosses threshold)
    await re.aapply_signal("小天", rid, {"reinforcement": USER_FACT_REINFORCE_DELTA},
                           source="user_fact")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    expected = 1.0 + USER_FACT_REINFORCE_DELTA + USER_FACT_REINFORCE_COMBO_BONUS
    assert r["reinforcement"] == pytest.approx(expected)
    assert r["user_fact_reinforce_count"] == 3

    # 4th → combo sustained: +0.5 base + 0.5 bonus = +1.0
    await re.aapply_signal("小天", rid, {"reinforcement": USER_FACT_REINFORCE_DELTA},
                           source="user_fact")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    expected += USER_FACT_REINFORCE_DELTA + USER_FACT_REINFORCE_COMBO_BONUS
    assert r["reinforcement"] == pytest.approx(expected)
    assert r["user_fact_reinforce_count"] == 4


@pytest.mark.asyncio
async def test_combo_counter_not_triggered_by_user_confirm(tmp_path):
    """user_confirm is a direct signal and does not use user_fact combo counting; count stays 0."""
    _, _, _, re, _ = _install(str(tmp_path))
    rid = "ref_direct"
    seed = [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": [], "created_at": "2026-04-23T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-23T10:00:00",
    }]
    await re.asave_reflections("小天", seed)

    # 0.5 per signal keeps the total (2.5) under EVIDENCE_REINFORCEMENT_CAP,
    # so a combo bonus would still show (it would reach the cap, 3.0).
    for _ in range(5):
        await re.aapply_signal("小天", rid, {"reinforcement": 0.5},
                               source="user_confirm")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    assert r["reinforcement"] == pytest.approx(2.5)
    assert r["user_fact_reinforce_count"] == 0  # never touched by user_confirm
    assert r["user_confirm_count"] == 5


@pytest.mark.asyncio
async def test_combo_counter_not_triggered_by_user_fact_negates(tmp_path):
    """user_fact negates uses the disp side without touching the user_fact reinforce counter."""
    _, _, _, re, _ = _install(str(tmp_path))
    rid = "ref_neg"
    seed = [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": [], "created_at": "2026-04-23T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-23T10:00:00",
    }]
    await re.asave_reflections("小天", seed)

    for _ in range(5):
        await re.aapply_signal("小天", rid, {"disputation": 1.0}, source="user_fact")
    r = _find_by_id(await re.aload_reflections("小天"), rid)
    assert r["disputation"] == pytest.approx(5.0)
    assert r["user_fact_reinforce_count"] == 0  # only reinforces tick the combo


# ── Persona.aapply_signal ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_persona_apply_signal_updates_and_emits_event(tmp_path):
    from memory.event_log import EVT_PERSONA_EVIDENCE_UPDATED
    ev, _fs, pm, _re, _cm = _install(str(tmp_path))

    # Seed a persona entry directly on disk
    persona_path = pm._persona_path("小天")
    os.makedirs(os.path.dirname(persona_path), exist_ok=True)
    persona = {
        "master": {"facts": [{
            "id": "p_001", "text": "主人喜欢咖啡", "source": "manual",
            "reinforcement": 0.0, "disputation": 0.0,
            "rein_last_signal_at": None, "disp_last_signal_at": None,
            "protected": False,
        }]}
    }
    with open(persona_path, "w", encoding="utf-8") as f:
        json.dump(persona, f)

    ok = await pm.aapply_signal(
        "小天", "master", "p_001",
        {"reinforcement": 1.0}, source="user_fact",
    )
    assert ok is True

    # Reload persona, verify fields
    persona = await pm.aensure_persona("小天")
    entry = persona["master"]["facts"][0]
    assert entry["reinforcement"] == pytest.approx(1.0)
    assert entry["rein_last_signal_at"] is not None

    # Full-snapshot payload contract, same discipline as the reflection
    # event test (CodeRabbit PR #929 nit): lock clock fields + source
    # so a future regression that drops any of them fails here.
    events = ev.read_since("小天", None)
    pe = [e for e in events if e["type"] == EVT_PERSONA_EVIDENCE_UPDATED]
    assert len(pe) == 1
    payload = pe[0]["payload"]
    assert payload["entity_key"] == "master"
    assert payload["entry_id"] == "p_001"
    assert payload["reinforcement"] == pytest.approx(1.0)
    assert payload["disputation"] == 0.0
    assert payload["rein_last_signal_at"] is not None  # rein side touched
    assert payload["disp_last_signal_at"] is None      # disp side untouched
    assert payload["sub_zero_days"] == 0
    # user_fact reinforces with delta > 0 → count incremented to 1 (RFC §3.1.8)
    assert payload["user_fact_reinforce_count"] == 1
    assert payload["source"] == "user_fact"


@pytest.mark.asyncio
async def test_persona_apply_signal_unknown_entry_returns_false(tmp_path):
    ev, _fs, pm, _re, _cm = _install(str(tmp_path))
    # Empty persona — aensure_persona will create it
    await pm.aensure_persona("小天")
    ok = await pm.aapply_signal(
        "小天", "master", "p_nope",
        {"reinforcement": 1.0}, source="user_fact",
    )
    assert ok is False
    # Unknown entry must not produce an event (CodeRabbit PR #929 nit).
    assert ev.read_since("小天", None) == []


# ── S4: reconciler handler idempotency ──────────────────────────────


@pytest.mark.asyncio
async def test_reflection_evidence_handler_is_idempotent_on_replay(tmp_path):
    """S4: replay the production reflection.evidence_updated handler 10
    times → view fields stay identical (full-snapshot payload is trivially
    idempotent). Uses the real handler from `memory.evidence_handlers` so
    if production drifts, this test catches it (CodeRabbit PR #929 nit)."""
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED
    from memory.evidence_handlers import make_reflection_evidence_handler

    ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    rid = "ref_idem"
    await re.asave_reflections("小天", [{
        "id": rid, "text": "x", "entity": "master", "status": "pending",
        "source_fact_ids": [], "created_at": "2026-04-22T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-22T10:00:00",
    }])

    # Apply once normally — captures the event
    await re.aapply_signal("小天", rid, {"reinforcement": 1.0}, source="user_confirm")
    events = ev.read_since("小天", None)
    [evt] = [e for e in events if e["type"] == EVT_REFLECTION_EVIDENCE_UPDATED]
    payload = evt["payload"]

    # Grab the actual production handler closure
    apply_fn = make_reflection_evidence_handler(re)

    # First replay should no-op (view already at snapshot value) — we
    # still call it to exercise the read/compare path.
    changed_first = apply_fn("小天", payload)
    assert changed_first is False

    # 9 more replays — each must also report no-op to harden the
    # idempotence guarantee (CodeRabbit PR #929 nit).
    for _ in range(9):
        assert apply_fn("小天", payload) is False

    reloaded = await re.aload_reflections("小天")
    r = _find_by_id(reloaded, rid)
    assert r["reinforcement"] == pytest.approx(1.0)
    assert r["disputation"] == 0.0
    assert r["rein_last_signal_at"] is not None


@pytest.mark.asyncio
async def test_prepare_save_preserves_merged_and_promote_blocked(tmp_path):
    """`merged` / `promote_blocked` are non-archivable terminals and must
    stay in the main reflections file across save cycles (RFC §3.11.3 +
    CodeRabbit PR #929). Regression for silent drop when `aauto_promote_stale`
    filters its active set through REFLECTION_TERMINAL_STATUSES."""
    _ev, _fs, _pm, re, _cm = _install(str(tmp_path))
    now_iso = "2026-04-22T10:00:00"

    # Seed disk with three on-disk entries: one active-pending,
    # one merged (non-archivable), one promote_blocked (dead-letter).
    disk = [
        {"id": "ref_active", "text": "a", "entity": "master", "status": "pending",
         "source_fact_ids": [], "created_at": now_iso, "feedback": None,
         "next_eligible_at": now_iso},
        {"id": "ref_merged", "text": "m", "entity": "master", "status": "merged",
         "source_fact_ids": [], "created_at": now_iso, "feedback": None,
         "next_eligible_at": now_iso, "absorbed_into": "p_target"},
        {"id": "ref_blocked", "text": "b", "entity": "master", "status": "promote_blocked",
         "source_fact_ids": [], "created_at": now_iso, "feedback": None,
         "next_eligible_at": now_iso, "promote_blocked_reason": "llm_unavailable"},
    ]
    # Write directly bypassing the merge-save logic to simulate prior state
    path = re._reflections_path("小天")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(disk, f)

    # Now save only the active entry (as `_aauto_promote_stale_locked` would
    # do after filtering via REFLECTION_TERMINAL_STATUSES).
    await re.asave_reflections("小天", [disk[0]])

    # Re-read ALL entries (include_archived=True sidesteps the active filter).
    reloaded = await re.aload_reflections("小天", include_archived=True)
    ids = {r["id"] for r in reloaded}
    assert "ref_active" in ids
    assert "ref_merged" in ids, "merged must survive save cycles"
    assert "ref_blocked" in ids, "promote_blocked must survive save cycles"


@pytest.mark.asyncio
async def test_persona_entry_handler_sha_mismatch_skips_old_event(tmp_path):
    """S5: an older persona.entry_updated event (hash only, no text) whose
    hash no longer matches the view is skipped, not raised, so replay goes on."""
    from memory.evidence_handlers import make_persona_entry_handler

    _ev, _fs, pm, _re, _cm = _install(str(tmp_path))
    # Seed a persona entry with known text
    persona_path = pm._persona_path("小天")
    os.makedirs(os.path.dirname(persona_path), exist_ok=True)
    persona = {"master": {"facts": [{"id": "p_x", "text": "current text",
                                     "source": "manual", "protected": False}]}}
    with open(persona_path, "w", encoding="utf-8") as f:
        json.dump(persona, f)

    apply_fn = make_persona_entry_handler(pm)
    bad_payload = {
        "entity_key": "master",
        "entry_id": "p_x",
        "rewrite_text_sha256": "0" * 64,  # definitely not the sha of "current text"
        "reinforcement": 5.0,
    }
    assert apply_fn("小天", bad_payload) is False
    with open(persona_path, encoding="utf-8") as f:
        on_disk = json.load(f)
    assert on_disk["master"]["facts"][0]["text"] == "current text"
    assert "reinforcement" not in on_disk["master"]["facts"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize('peer_reinforces', [False, True])
async def test_offline_fact_votes_reconcile_once_with_the_surviving_combo(tmp_path, peer_reinforces):
    from copy import deepcopy
    from pathlib import Path
    from memory.long_term_sync import export_document, read_views, reconcile_fact_votes, acknowledge_fact_votes
    from memory.long_term_merge import merge_documents
    from memory.evidence_handlers import make_reflection_evidence_handler
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED

    events, _, _, engine, _ = _install(str(tmp_path))
    name, target = 'Neko', 'r'
    await engine.asave_reflections(name, [{
        'id': target, 'text': 'Enjoys cycling', 'entity': 'master', 'status': 'pending', 'source_fact_ids': [],
        'created_at': '2026-04-22T10:00:00', 'reinforcement': 0.5, 'user_fact_reinforce_count': 1,
    }])
    directory = Path(engine._reflections_path(name)).parent
    def document(judged):
        doc = export_document(read_views(directory), 100)
        doc['entries'].extend({'kind': 'fact', 'subject': 'master', 'id': fid, 'text': fid,
                               'metadata': {'signalJudged': fid in judged}} for fid in ('overlap', 'independent'))
        return doc
    def evidence(doc):
        return next(r['metadata'] for r in doc['entries'] if r['kind'] == 'reflection')

    start = document(set())
    base = {'document': start, 'nativeEntries': start['entries']}
    for fid in ('overlap', 'independent', 'independent'):
        assert await engine.aapply_signal(name, target, {'reinforcement': 0.5, 'source_fact_id': fid,
                                                         'source_fact_subject': 'master'}, source='user_fact')
    local = document({'overlap', 'independent'})
    assert evidence(local)['reinforcement'] == 2
    log = [e for e in events.read_since(name, None) if e['type'] == EVT_REFLECTION_EVIDENCE_UPDATED]
    assert len(log) == 2
    assert make_reflection_evidence_handler(engine)(name, log[-1]['payload']) is False
    peer = deepcopy(start)
    next(row for row in peer['entries'] if row['id'] == 'overlap')['metadata']['signalJudged'] = True
    if peer_reinforces:
        evidence(peer).update(reinforcement=1, userFactReinforceCount=2)
    else:
        evidence(peer)['disputation'] = 1
    views = read_views(directory)
    ours = reconcile_fact_votes(local, views, base, peer)
    merged = merge_documents(base, ours, peer, 101)
    assert evidence(merged)['reinforcement'] == (2 if peer_reinforces else 1)
    assert evidence(merged)['userFactReinforceCount'] == (3 if peer_reinforces else 2)
    acknowledge_fact_votes(views, peer)
    assert {v['id'] for v in views['reflections'][0]['_local_fact_votes'].values()} == {'independent'}
