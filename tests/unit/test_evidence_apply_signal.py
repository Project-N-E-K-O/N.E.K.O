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
@pytest.mark.parametrize('upgraded', [False, True])
async def test_offline_fact_votes_reconcile_once_with_the_surviving_combo(tmp_path, peer_reinforces, upgraded):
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
    if upgraded:
        next(r for r in start['entries'] if r['id'] == 'overlap')['metadata'].update(
            source='ai_disclosure', signalJudged=True)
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
    next(row for row in peer['entries'] if row['id'] == 'overlap')['metadata'].update(
        signalJudged=True, source='user_observation')
    if peer_reinforces:
        evidence(peer).update(reinforcement=1, userFactReinforceCount=2)
    else:
        evidence(peer)['disputation'] = 1
    views = read_views(directory)
    if upgraded:
        # The old disclosure has no user vote to acknowledge.
        acknowledge_fact_votes(views, start)
        assert {v['id'] for v in views['reflections'][0]['_local_fact_votes'].values()} == {'overlap', 'independent'}
    ours = reconcile_fact_votes(local, views, base, peer)
    merged = merge_documents(base, ours, peer, 101)
    assert evidence(merged)['reinforcement'] == (2 if peer_reinforces else 1)
    assert evidence(merged)['userFactReinforceCount'] == (3 if peer_reinforces else 2)
    acknowledge_fact_votes(views, peer)
    assert {v['id'] for v in views['reflections'][0]['_local_fact_votes'].values()} == {'independent'}

@pytest.mark.asyncio
@pytest.mark.parametrize('prior_count, prior_score, manual, expected', [(1, 0.5, False, 2), (3, 2.5, False, 3), (0, 1, True, 3)])
async def test_independent_fact_votes_match_sequential_supports(tmp_path, prior_count, prior_score, manual, expected):
    from copy import deepcopy
    from pathlib import Path
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import acknowledge_fact_votes, export_document, read_views, reconcile_fact_votes

    _, _, _, engine, _ = _install(str(tmp_path))
    await engine.asave_reflections('Neko', [{
        'id': 'r', 'text': 'Enjoys cycling', 'entity': 'master', 'status': 'confirmed', 'source_fact_ids': [],
        'created_at': '2026-04-22T10:00:00', 'reinforcement': prior_score, 'user_fact_reinforce_count': prior_count,
    }])
    directory = Path(engine._reflections_path('Neko')).parent
    start = export_document(read_views(directory), 100)
    base = {'document': start, 'nativeEntries': start['entries']}
    assert await engine.aapply_signal('Neko', 'r', {'reinforcement': 0.5, 'source_fact_id': 'a',
                                                   'source_fact_subject': 'master'}, source='user_fact')
    views = read_views(directory)
    local = export_document(views, 101)
    peer = deepcopy(local)
    if manual:
        assert await engine.amanual_review_reflection('Neko', 'r', 'confirm')
        views = read_views(directory)
        local = export_document(views, 101)
    for packet, fid in ((local, 'a'), (peer, 'b')):
        packet['entries'].append({'kind': 'fact', 'subject': 'master', 'id': fid, 'text': fid,
                                  'metadata': {'signalJudged': True}})
    repriced = {}
    merged = merge_documents(base, reconcile_fact_votes(local, views, base, peer, repriced=repriced), peer, 102)
    acknowledge_fact_votes(views, peer, repriced)
    surviving = list(views['reflections'][0]['_local_fact_votes'].values())
    assert [vote['amount'] for vote in surviving] == [0 if manual else expected - (prior_score + 0.5)]
    meta = next(row['metadata'] for row in merged['entries'] if row['id'] == 'r')
    assert (meta['userFactReinforceCount'], meta['reinforcement']) == (prior_count + 2, expected)


@pytest.mark.asyncio
async def test_manual_edit_advances_wire_version_even_if_clock_moves_back(tmp_path):
    from memory.long_term_sync import timestamp

    _, _, _, engine, _ = _install(str(tmp_path))
    original = "2098-11-01T12:34:56.765432"
    await engine.asave_reflections("Neko", [{"id": "tea", "entity": "master", "status": "confirmed",
                                            "text": "Green tea", "created_at": original}])
    versions = [timestamp(original)]
    for words in ("Black tea", "Herbal tea", "Herbal tea"):
        await engine.amanual_review_reflection("Neko", "tea", "edit", edited_text=words)
        row = _find_by_id(await engine.aload_reflections("Neko"), "tea")
        assert row["text"] == words
        versions.append(timestamp(row["updated_at"]))
    assert versions[0] < versions[1] < versions[2] == versions[3]


@pytest.mark.asyncio
@pytest.mark.parametrize('local_sources, peer_support, duplicate', [
    (['recent:' + '1' * 32], True, True), (['recent:' + '1' * 32, 'another-chat'], True, False),
    (['m1'], True, True), (['m1'], False, True), (['m1', 'm2'], True, False), (['m2'], True, False),
])
async def test_peer_judgment_consumes_only_its_targets_message_sources(tmp_path, local_sources, peer_support, duplicate):
    peer_chat = 'sync:' + '1' * 32 if local_sources[0].startswith('recent:') else 'm1'
    from copy import deepcopy
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import acknowledge_fact_votes, export_document, import_document, read_views, reconcile_fact_votes, view_files

    _, _, _, engine, _ = _install(str(tmp_path))
    directory = tmp_path / 'Neko'
    await engine.asave_reflections('Neko', [
        {'id': rid, 'entity': 'master', 'text': rid, 'status': 'confirmed', 'source_fact_ids': [],
         'created_at': '2026-04-22T10:00:00', 'reinforcement': 1} for rid in ('first', 'other')])
    start = export_document(read_views(directory), 100)
    base = {'document': start, 'nativeEntries': start['entries']}
    (directory / 'facts.json').write_text(json.dumps([
        {'id': 'local', 'entity': 'master', 'text': 'Local fact', 'source': 'user_observation',
         'source_message_ids': local_sources, 'signal_processed': True}]))
    for target in ('first', 'other'):
        assert await engine.aapply_signal('Neko', target, {'reinforcement': 0.5, 'source_fact_id': 'local',
                                                         'source_fact_subject': 'master'}, source='user_fact')
    views = read_views(directory)
    local = export_document(views, 101)
    peer = deepcopy(start)
    peer['entries'].append({'kind': 'fact', 'id': 'peer', 'text': 'Peer fact', 'subject': 'master',
                            'metadata': {'source': 'user_observation', 'signalJudged': True, 'sourceMessageIds': [peer_chat]}})
    first = next(row['metadata'] for row in peer['entries'] if row['id'] == 'first')
    first.update(signalFactIds=['peer'])
    if peer_support:
        first.update(reinforcement=1.5, userFactReinforceCount=1, sourceFactIds=['peer'], sourceMessageIds=[peer_chat])
    else:
        first.update(disputation=1)
    for _ in range(2):
        changes = {}
        merged = merge_documents(base, reconcile_fact_votes(local, views, base, peer, repriced=changes), peer, 102)
        views = import_document(merged, views, merged=True)
        acknowledge_fact_votes(views, peer, changes)
        for filename, value in view_files(views).items():
            (directory / filename).write_text(json.dumps(value))
        views = read_views(directory)
        first, other = (_find_by_id(views['reflections'], rid) for rid in ('first', 'other'))
        assert first['reinforcement'] == 1 + 0.5 * (int(peer_support) + int(not duplicate))
        assert first.get('user_fact_reinforce_count', 0) == int(peer_support) + int(not duplicate)
        assert bool(first.get('_local_fact_votes')) == (not duplicate)
        assert other['reinforcement'] == 1.5 and len(other['_local_fact_votes']) == 1
        base = {'document': peer, 'nativeEntries': export_document(import_document(peer, views, merged=True), 102)['entries']}
        local = export_document(views, 103)


@pytest.mark.asyncio
async def test_export_records_which_target_processed_a_native_fact_vote(tmp_path):
    from memory.long_term_sync import acknowledge_fact_votes, export_document, import_document, read_views

    _, _, _, engine, _ = _install(str(tmp_path))
    await engine.asave_reflections('Neko', [
        {'id': rid, 'entity': 'master', 'text': rid, 'status': 'confirmed', 'source_fact_ids': [],
         'created_at': '2026-04-22T10:00:00'} for rid in ('target', 'other')])
    directory = tmp_path / 'Neko'
    (directory / 'facts.json').write_text(json.dumps([
        {'id': 'f', 'entity': 'master', 'text': 'Fact', 'source': 'user_observation',
         'source_message_ids': ['m1'], 'signal_processed': True}]))
    await engine.aapply_signal('Neko', 'target', {'disputation': 1, 'source_fact_id': 'f', 'source_fact_subject': 'master'}, source='user_fact')
    views = read_views(directory)
    target = _find_by_id(views['reflections'], 'target')
    # Scoped targets can share the same ID with an unrelated private row.
    views['reflections'].append({**target, 'id': 'other', 'scope': 'group:one'})
    old_ids = [str(i) for i in range(1000)]
    target['_sync_metadata'] = {'signalFactIds': old_ids}
    # A corroborating message after the decision must not become a second device's vote proof.
    views['facts'][0]['source_message_ids'].append('later')
    views['facts'][0]['signal_processed'] = False
    partial_doc = export_document(views, 99)
    partial = partial_doc['entries']
    assert not _find_by_id(partial, 'f')['metadata']['signalJudged']
    assert _find_by_id(partial, 'target')['metadata']['signalVotes'][0]['sourceMessageIds'] == ['m1']
    from copy import deepcopy
    saved = deepcopy(views)
    acknowledge_fact_votes(saved, partial_doc)
    assert '_local_fact_votes' not in _find_by_id(saved['reflections'], 'target')
    views['facts'][0]['signal_processed'] = True
    from memory.long_term_sync import reconcile_fact_votes
    complete = export_document(views, 100)
    replay = reconcile_fact_votes(complete, views, {'document': partial_doc, 'nativeEntries': partial}, complete)
    assert _find_by_id(replay['entries'], 'target')['metadata']['disputation'] == 1
    packet = export_document(views, 100)
    entries = packet['entries']
    assert _find_by_id(entries, 'target')['metadata'].get('signalFactIds') == [*old_ids[1:], 'f']
    assert not _find_by_id(entries, 'other')['metadata'].get('signalFactIds')
    received = import_document(packet, views, merged=True)
    assert _find_by_id(packet['entries'], 'target')['metadata']['signalVotes'] == [
        {'factId': 'f', 'subject': 'master', 'sourceMessageIds': ['m1']}]
    acknowledge_fact_votes(received, packet)
    assert '_local_fact_votes' not in _find_by_id(received['reflections'], 'target')
    exported = export_document(received, 101)
    assert _find_by_id(exported['entries'], 'target')['metadata']['signalFactIds'] == [*old_ids[1:], 'f']


@pytest.mark.parametrize('same_time', [False, True])
@pytest.mark.parametrize('rollback', [False, True])
def test_reprice_surviving_native_vote_after_replaying_partial_sources_in_order(same_time, rollback):
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import acknowledge_fact_votes, reconcile_fact_votes

    def snapshot(count, sources):
        rows = [{'kind': 'fact', 'subject': 'master', 'id': fid, 'text': fid,
                 'metadata': {'sourceMessageIds': messages, 'signalJudged': True}} for fid, messages in sources]
        rows.append({'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': 'Music',
                     'metadata': {'reinforcement': {1: 0.5, 2: 1, 3: 2}[count], 'userFactReinforceCount': count,
                                  'signalFactIds': [fid for fid, _ in sources]}})
        return {'schemaVersion': 3, 'completedAt': 100, 'entries': rows, 'progress': {'a': [], 'b': []},
                'evidence': {'retirements': [], 'confirmations': []}}
    start = snapshot(1, [])
    base = {'document': start, 'nativeEntries': start['entries']}
    peer = snapshot(2, [('peer', ['x'])])
    sources = [('a-later', ['x', 'y']), ('z-first', ['y'])]
    local = snapshot(3, sources)
    votes = {fid: {'id': fid, 'subject': 'master', 'at': at, 'field': 'reinforcement', 'amount': amount}
             for fid, at, amount in [('z-first', 10, 0.5), ('a-later', 10 if same_time else 20, 1)]}
    if rollback:
        votes['z-first'].update(order=1, at=50)
        votes['a-later'].update(order=2, at=10)
    views = {'reflections': [{'id': 'r', 'entity': 'master', '_local_fact_votes': votes}], 'persona': {},
             'facts': [{'id': fid, 'entity': 'master', 'source_message_ids': messages} for fid, messages in sources]}
    repriced = {}
    merged = merge_documents(base, reconcile_fact_votes(local, views, base, peer, repriced=repriced), peer, 102)
    meta = _find_by_id(merged['entries'], 'r')['metadata']
    assert (meta['reinforcement'], meta['userFactReinforceCount']) == (2, 3)
    acknowledge_fact_votes(views, peer, repriced)
    assert {fid: vote['amount'] for fid, vote in views['reflections'][0]['_local_fact_votes'].items()} == {'z-first': 1}


def test_judged_fact_without_the_target_preserves_its_local_votes():
    from memory.long_term_sync import acknowledge_fact_votes, reconcile_fact_votes

    target = {'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': 'Music'}
    before = dict(target, metadata={'reinforcement': 2.75, 'userFactReinforceCount': 3})
    local = dict(target, metadata={'reinforcement': 3, 'userFactReinforceCount': 5})
    removed = {'kind': 'fact', 'subject': 'master', 'id': 'a', 'text': 'A', 'metadata': {'signalJudged': True}}
    base = {'document': {'entries': []}, 'nativeEntries': [before]}
    votes = {fid: {'id': fid, 'subject': 'master', 'at': i, 'field': 'reinforcement', 'amount': amount}
             for i, (fid, amount) in enumerate([('a', 0.25), ('b', 0)])}
    views = {'persona': {}, 'reflections': [{'id': 'r', 'entity': 'master', '_local_fact_votes': votes}]}
    repriced = {}
    result = reconcile_fact_votes({'entries': [local]}, views, base, {'entries': [removed]}, repriced=repriced)
    assert result['entries'][0]['metadata'] == local['metadata']
    assert not repriced
    acknowledge_fact_votes(views, {'entries': [removed]}, repriced)
    assert set(views['reflections'][0]['_local_fact_votes']) == {'a', 'b'}


def test_acknowledgement_requires_the_target_and_source_subject_even_for_a_completed_fact():
    from memory.long_term_sync import acknowledge_fact_votes

    vote = {'id': 'f', 'subject': 'master', 'at': 10, 'field': 'reinforcement', 'amount': 1}
    views = {'persona': {}, 'reflections': [{'id': key, 'entity': 'master', '_local_fact_votes': {'f': vote}}
                                            for key in ('accepted', 'other-source', 'unseen', 'explicit-empty')]}
    def target(key, subject):
        return {'id': key, 'kind': 'reflection', 'subject': 'master', 'metadata': {
            'signalVotes': [{'subject': subject, 'factId': 'f', 'sourceMessageIds': ['original']}]}}
    remote = {'entries': [target('accepted', 'master'), target('other-source', 'neko'),
                          {'id': 'explicit-empty', 'kind': 'reflection', 'subject': 'master',
                           'metadata': {'signalFactIds': ['f'], 'signalVotes': []}},
                          {'id': 'f', 'kind': 'fact', 'subject': 'master', 'metadata': {'signalJudged': True}}]}
    acknowledge_fact_votes(views, remote)
    accepted, other_source, unseen, explicit_empty = views['reflections']
    assert '_local_fact_votes' not in accepted
    assert accepted['_sync_metadata']['signalVotes'] == remote['entries'][0]['metadata']['signalVotes']
    assert all(row['_local_fact_votes'] == {'f': vote} for row in (other_source, unseen, explicit_empty))


def test_expanding_a_previously_judged_fact_does_not_consume_an_independent_vote():
    from copy import deepcopy
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import reconcile_fact_votes

    target = {'kind': 'persona', 'subject': 'master', 'id': 'p', 'text': 'Music',
              'metadata': {'reinforcement': 1.5, 'userFactReinforceCount': 1, 'signalFactIds': ['peer']}}
    source = {'kind': 'fact', 'subject': 'master', 'id': 'peer', 'text': 'Before',
              'metadata': {'signalJudged': True, 'sourceMessageIds': ['old']}}
    start = {'schemaVersion': 3, 'completedAt': 10, 'entries': [source, target], 'progress': {'a': [], 'b': []},
             'evidence': {'retirements': [], 'confirmations': []}}
    base = {'document': start, 'nativeEntries': start['entries']}
    peer = deepcopy(start)
    peer['entries'][0]['metadata']['sourceMessageIds'].append('new')
    local = deepcopy(start)
    local['entries'][1]['metadata'].update(reinforcement=2, userFactReinforceCount=2, signalFactIds=['peer', 'local'])
    vote = {'id': 'local', 'subject': 'master', 'at': 20, 'field': 'reinforcement', 'amount': 0.5}
    views = {'reflections': [], 'persona': {'master': {'facts': [{'id': 'p', '_local_fact_votes': {'local': vote}}]}},
             'facts': [{'id': 'local', 'entity': 'master', 'source_message_ids': ['new']}]}
    for _ in range(2):
        local = merge_documents(base, reconcile_fact_votes(local, views, base, peer), peer, 12)
        assert _find_by_id(local['entries'], 'p')['metadata']['reinforcement'] == 2
        base = {'document': peer, 'nativeEntries': peer['entries']}


@pytest.mark.asyncio
async def test_desktop_organizer_counts_each_original_chat_once_per_target(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from app.memory_server import signal_extraction

    _, facts, persona, reflections, _ = _install(str(tmp_path))
    role = 'Neko'
    await reflections.asave_reflections(role, [dict(id='target', entity='master', text='Enjoys hiking',
        status='confirmed', created_at='2026-04-22T10:00:00', reinforcement=1, source_fact_ids=[])])

    async def respond(_name, rows, targets):
        return [dict(signal='reinforces', source_fact_id=row['id'], target_type='reflection', target_id='target') for row in rows]

    runtime = SimpleNamespace(fact_store=facts, persona_manager=persona, reflection_engine=reflections,
                              _get_settle_lock=lambda _name: asyncio.Lock())
    judge = AsyncMock(side_effect=respond)
    with patch.object(facts, '_allm_detect_signals', judge), patch.object(signal_extraction, 'runtime', runtime), \
            patch('app.memory_server.long_term_sync._published_organizer', return_value='desktop'), \
            patch.object(signal_extraction, '_organizes', return_value=True):
        for fid, chat, votes in [('a', 'same-chat', 1), ('b', 'same-chat', 1), ('c', 'other-chat', 2)]:
            rows = await facts.aload_facts(role)
            rows.append(dict(id=fid, entity='master', text='Hiking fact ' + fid, source='user_observation', importance=6,
                             source_message_ids=[chat], signal_processed=False, created_at='2026-10-10T00:00:00'))
            facts._facts[role] = rows
            await facts.asave_facts(role)
            signals, batch = await facts.adetect_pending_signals(role, reflection_engine=reflections, persona_manager=persona)
            assert await signal_extraction._commit_fact_judgments(role, signals, batch)
            target, = await reflections.aload_reflections(role)
            assert judge.await_count == votes
            assert target['user_fact_reinforce_count'] == votes
            assert target['reinforcement'] == 1 + 0.5 * votes


@pytest.mark.asyncio
async def test_persona_commit_rechecks_imported_and_concurrent_chat_votes_per_target(tmp_path):
    from pathlib import Path

    _, _, manager, _, _ = _install(str(tmp_path))
    path = Path(manager._persona_path('Neko'))
    path.parent.mkdir(parents=True, exist_ok=True)
    remote = {'subject': 'master', 'factId': 'remote', 'sourceMessageIds': ['shared-chat']}
    path.write_text(json.dumps({'master': {'facts': [
        {'id': 'first', 'text': 'First claim.', 'reinforcement': 1.5, 'user_fact_reinforce_count': 1,
         '_sync_metadata': {'signalVotes': [remote]}},
        {'id': 'other', 'text': 'Other claim.', 'reinforcement': 1},
    ]}}))
    async def apply(target, fact, messages):
        return await manager.aapply_signal('Neko', 'master', target, {'reinforcement': 0.5, 'source_fact_subject': 'master',
            'source_fact_id': fact, 'source_message_ids': messages}, source='user_fact')

    assert await apply('first', 'local', ['shared-chat'])
    assert await apply('other', 'local', ['shared-chat'])
    assert await apply('first', 'independent', ['shared-chat', 'fresh-chat'])
    assert await apply('first', 'repeated', ['fresh-chat'])
    entries = (await manager.aensure_persona('Neko'))['master']['facts']
    assert _find_by_id(entries, 'first')['reinforcement'] == 2
    assert _find_by_id(entries, 'first')['user_fact_reinforce_count'] == 2
    assert _find_by_id(entries, 'other')['reinforcement'] == 1.5


def test_legacy_vote_freezes_only_a_single_unambiguous_judged_chat():
    from copy import deepcopy
    from memory.long_term_sync import _freeze_legacy_votes

    def fact(fid, messages, subject='master', **extra):
        return dict(kind='fact', subject=subject, id=fid, metadata=dict(sourceMessageIds=messages, **extra))

    rows = [fact('single', ['a']), fact('expanded', ['b', 'c']), fact('pending', ['d'], signalJudged=False),
            fact('shared', ['e']), fact('shared', ['e'], 'neko'), fact('cold', ['f'])]
    target = dict(kind='reflection', subject='master', id='target', metadata={'signalFactIds': [r['id'] for r in rows]})
    doc = dict(entries=[target, *rows], cold=[dict(kind='fact', id='cold', subject='neko')])
    saved = deepcopy(doc)
    saved = _freeze_legacy_votes(saved, doc, {}, {})
    expected = [dict(subject='master', factId='single', sourceMessageIds=['a'])]
    assert saved['entries'][0]['metadata']['signalVotes'] == expected
    rows[0]['metadata']['sourceMessageIds'].append('later')
    replay = deepcopy(doc)
    replay = _freeze_legacy_votes(replay, doc, {}, {('master', 'target'): {'_sync_metadata': saved['entries'][0]['metadata']}})
    assert replay['entries'][0]['metadata']['signalVotes'] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('withdrawn', [False, True])
async def test_upgraded_desktop_checks_stored_vote_before_its_first_sync(tmp_path, withdrawn):
    _, store, persona, engine, _ = _install(str(tmp_path))
    role = 'Neko'
    await engine.asave_reflections(role, [{
        'id': 'target', 'entity': 'master', 'text': 'Likes hiking.', 'status': 'confirmed',
        'created_at': '2026-04-22T10:00:00', 'reinforcement': 1.5, 'source_fact_ids': ['old'],
        '_sync_metadata': {'signalFactIds': ['old'], **({'signalVotes': []} if withdrawn else {})},
    }])
    old = dict(id='old', entity='master', source='user_observation', text='Earlier fact', signal_processed=True,
               source_message_ids=['first', 'later'], _sync_metadata={'signalJudged': True, 'sourceMessageIds': ['first']})
    store._facts[role] = [old]
    await store.asave_facts(role)
    candidates = [dict(id=mid, entity='master', text='Hiking', source_message_ids=[mid]) for mid in ('first', 'later')]
    targets = await store._aload_signal_targets(role, reflection_engine=engine, persona_manager=persona, new_facts=candidates)
    assert next(t for t in targets if t['raw_id'] == 'target')['covered_fact_ids'] == ([] if withdrawn else ['first'])


@pytest.mark.asyncio
@pytest.mark.parametrize(('next_id', 'votes'), [('hike-1', 1), ('hike-2', 2)], ids=['restored-alias', 'independent-chat'])
async def test_restored_mobile_chat_only_votes_once(tmp_path, next_id, votes):
    import asyncio
    from pathlib import Path
    from types import SimpleNamespace
    from app.memory_server import signal_extraction
    from memory.long_term_sync import import_document

    packet = json.loads((Path(__file__).parents[1] / 'fixtures' / 'mobile_restored_chat_votes.json').read_text())
    imported = import_document(packet, {'persona': {}, 'facts': [], 'reflections': [], 'archive': []})
    received = {row['id']: row for row in imported['facts']}
    _, facts, persona, reflections, _ = _install(str(tmp_path))
    role = 'Neko'
    await reflections.asave_reflections(role, [dict(id='target', entity='master', text='Enjoys hiking',
        status='confirmed', created_at='2026-04-22T10:00:00', reinforcement=1, source_fact_ids=[])])

    async def respond(_name, rows, _targets):
        return [dict(signal='reinforces', source_fact_id=row['id'], target_type='reflection', target_id='target') for row in rows]

    runtime = SimpleNamespace(fact_store=facts, persona_manager=persona, reflection_engine=reflections,
                              _get_settle_lock=lambda _name: asyncio.Lock())
    judge = AsyncMock(side_effect=respond)
    with patch.object(facts, '_allm_detect_signals', judge), patch.object(signal_extraction, 'runtime', runtime), \
            patch('app.memory_server.long_term_sync._published_organizer', return_value='desktop'), \
            patch.object(signal_extraction, '_organizes', return_value=True):
        for fact_id in ('hike-0', next_id):
            rows = await facts.aload_facts(role)
            facts._facts[role] = [*rows, received[fact_id]]
            await facts.asave_facts(role)
            signals, batch = await facts.adetect_pending_signals(role, reflection_engine=reflections, persona_manager=persona)
            assert await signal_extraction._commit_fact_judgments(role, signals, batch)
            if fact_id == 'hike-0':
                first, = await reflections.aload_reflections(role)
                assert (judge.await_count, first['user_fact_reinforce_count'], first['reinforcement']) == (1, 1, 1.5)
        final, = await reflections.aload_reflections(role)
        actual = (judge.await_count, final['user_fact_reinforce_count'], final['reinforcement'])
        assert actual == (votes, votes, 1 + votes * 0.5)

@pytest.mark.asyncio
async def test_edit_at_last_supported_millisecond_preserves_new_wording(tmp_path):
    _, _, _, engine, _ = _install(str(tmp_path))
    last = '9999-12-31T23:59:59.999000'
    await engine.asave_reflections('Neko', [{'id': 'tea', 'entity': 'master', 'status': 'confirmed',
                                            'text': 'Green tea', 'created_at': last}])
    await engine.amanual_review_reflection('Neko', 'tea', 'edit', edited_text='Black tea')
    row = _find_by_id(await engine.aload_reflections('Neko'), 'tea')
    assert row['text'] == 'Black tea' and row['updated_at'] == last


@pytest.mark.asyncio
@pytest.mark.parametrize('other_chats', [198, 199, 200])
async def test_native_vote_source_cap_survives_handoff_and_rejudgment(tmp_path, other_chats):
    from memory.long_term_sync import export_document, import_document, read_views, view_files
    from utils.file_utils import atomic_write_json

    _, _, _, engine, _ = _install(str(tmp_path))
    await engine.asave_reflections('Local', [{'id': 'r', 'entity': 'master', 'text': 'Tea', 'status': 'pending'}])
    chats = [f'chat-{index}' for index in range(other_chats)]
    original = 'a' * 32
    recent = 'recent:' + original
    restored = 'chat-sync-' + 'b' * 32 + '-' + 'c' * 32 + '-' + original
    frozen = [*chats, recent, restored]
    local, peer = tmp_path / 'Local', tmp_path / 'Peer'
    peer.mkdir()
    atomic_write_json(local / 'facts.json', [{'id': 'f', 'entity': 'master', 'text': 'Original fact',
                                             'source_message_ids': frozen}])
    delta = {'source_fact_subject': 'master', 'reinforcement': 0.5}
    assert await engine.aapply_signal('Local', 'r', {**delta, 'source_fact_id': 'f'}, source='user_fact')
    written = read_views(local)
    assert written['reflections'][0]['_local_fact_votes']['master:f']['sourceMessageIds'] == frozen
    packet = export_document(written, 100)
    imported = import_document(packet, read_views(peer))
    for filename, views in view_files(imported).items():
        atomic_write_json(peer / filename, views)
    resent = export_document(read_views(peer), 200)
    expected = frozen if len(frozen) <= 200 else [*chats, restored][-200:]
    for message in (expected[0], 'sync:' + original):
        assert await engine.aapply_signal('Peer', 'r', {**delta, 'source_fact_id': 'another',
                                          'source_message_ids': [message]}, source='user_fact')
        target = read_views(peer)['reflections'][0]
        assert (target['user_fact_reinforce_count'], target['reinforcement']) == (1, 0.5)
    for doc in (packet, resent):
        assert _find_by_id(doc['entries'], 'r')['metadata']['signalVotes'][0]['sourceMessageIds'] == expected
    fresh = chats[0] if other_chats == 200 else 'independent'
    assert await engine.aapply_signal('Peer', 'r', {**delta, 'source_fact_id': 'new',
                                      'source_message_ids': [fresh]}, source='user_fact')
    target = read_views(peer)['reflections'][0]
    assert (target['user_fact_reinforce_count'], target['reinforcement']) == (2, 1)


def test_export_freezes_legacy_vote_before_native_evidence_grows_again():
    from memory.long_term_sync import export_document
    views = {'facts': [{'id': 'old', 'text': 'Tea', 'entity': 'master',
                        'source_message_ids': ['first', 'later'], '_sync_metadata': {'sourceMessageIds': ['first']}}],
             'archive': [], 'reflections': [], 'persona': {'master': {'facts': [
                 {'id': 'target', 'text': 'Likes tea', '_sync_metadata': {'signalFactIds': ['old']}}]}}}
    meta = _find_by_id(export_document(views, 100)['entries'], 'target')['metadata']
    assert meta['signalVotes'] == [{'subject': 'master', 'factId': 'old', 'sourceMessageIds': ['first']}]


@pytest.mark.asyncio
async def test_confirmation_before_first_shared_vote_preserves_the_offline_fact_vote(tmp_path):
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import acknowledge_fact_votes, export_document, read_views, reconcile_fact_votes

    _, _, _, engine, _ = _install(str(tmp_path))
    target = {'id': 'r', 'entity': 'master', 'status': 'pending', 'text': 'Likes cycling',
              'source_fact_ids': [], 'reinforcement': 0.5, 'created_at': '2026-04-22T10:00:00'}
    observation = {'id': 'f', 'entity': 'master', 'source': 'user_observation', 'text': 'Goes cycling',
                   'source_message_ids': ['original'], 'signal_processed': False}
    for device in ('Local', 'Peer'):
        await engine.asave_reflections(device, [dict(target)])
        (tmp_path / device / 'facts.json').write_text(json.dumps([observation]))
    start = export_document(read_views(tmp_path / 'Local'), 100)
    base = {'document': start, 'nativeEntries': start['entries']}
    for device in ('Local', 'Peer'):
        (tmp_path / device / 'facts.json').write_text(json.dumps([{**observation, 'signal_processed': True}]))
    assert await engine.aapply_signal('Local', 'r', {'reinforcement': 0.5, 'source_fact_id': 'f',
                                     'source_fact_subject': 'master'}, source='user_fact')
    assert await engine.amanual_review_reflection('Peer', 'r', 'confirm')
    local = read_views(tmp_path / 'Local')
    peer = export_document(read_views(tmp_path / 'Peer'), 101)
    manual = _find_by_id(peer['entries'], 'r')['metadata']
    assert manual['userConfirmCount'] == 1 and 'signalVotes' not in manual and 'signalFactIds' not in manual

    repriced = {}
    adjusted = reconcile_fact_votes(export_document(local, 101), local, base, peer, repriced=repriced)
    merged = _find_by_id(merge_documents(base, adjusted, peer, 102)['entries'], 'r')['metadata']
    acknowledge_fact_votes(local, peer, repriced, base_document=start)
    assert merged['userFactReinforceCount'] == 1 and merged['userConfirmCount'] == 1
    assert merged['signalVotes'] == [{'subject': 'master', 'factId': 'f', 'sourceMessageIds': ['original']}]
    assert {v['id'] for v in local['reflections'][0]['_local_fact_votes'].values()} == {'f'}


def test_source_less_native_vote_is_acknowledged_without_borrowing_later_chat():
    from copy import deepcopy
    from memory.long_term_sync import acknowledge_fact_votes, export_document, import_document, reconcile_fact_votes

    known = {'subject': 'master', 'factId': 'known', 'sourceMessageIds': ['earlier-chat']}
    native = {'persona': {}, 'archive': [], 'facts': [
        {'id': 'f', 'entity': 'master', 'text': 'Cycling', 'source': 'user_observation',
         'source_message_ids': ['later-chat'], 'signal_processed': True}],
        'reflections': [{'id': 'r', 'entity': 'master', 'status': 'confirmed', 'text': 'Likes cycling',
                         'source_fact_ids': [], '_sync_metadata': {'signalVotes': [known]},
                         '_local_fact_votes': {'master:f': {'id': 'f', 'subject': 'master', 'at': 1,
                                                            'field': 'reinforcement', 'amount': 0.5}}}]}
    sent = export_document(native, 100)
    expected = [known, {'subject': 'master', 'factId': 'f', 'sourceMessageIds': []}]
    assert _find_by_id(sent['entries'], 'r')['metadata']['signalVotes'] == expected
    # The same later chat may independently vote for a different fact on the other device.
    base = deepcopy(sent)
    target = _find_by_id(base['entries'], 'r')['metadata']
    target.update(signalFactIds=['known'], signalVotes=[known])
    peer = deepcopy(base)
    _find_by_id(peer['entries'], 'r')['metadata']['signalVotes'].append({
        'subject': 'master', 'factId': 'other-fact', 'sourceMessageIds': ['later-chat']})
    adjusted = reconcile_fact_votes(sent, native, {'document': base, 'nativeEntries': base['entries']}, peer)
    assert _find_by_id(adjusted['entries'], 'r')['metadata']['signalVotes'] == expected

    saved = import_document(sent, native, merged=True, published=sent)
    acknowledge_fact_votes(saved, sent)
    assert '_local_fact_votes' not in saved['reflections'][0]
    frozen = _find_by_id(export_document(saved, 101)['entries'], 'r')['metadata']['signalVotes']
    assert sorted(frozen, key=lambda vote: vote['factId']) == sorted(expected, key=lambda vote: vote['factId'])

@pytest.mark.asyncio
@pytest.mark.parametrize('prior_score,peer_action', [
    (8, 'confirm'), (8, 'separate'), (8, 'duplicate'), (8, 'negates'), (8, 'legacy'), (8, 'all_legacy'),
    (8, 'ignored'), (8, 'ignored_half'), (3, 'ignored'), (3, 'ignored_half'),
])
async def test_vote_prices_on_capped_and_uncapped_reflections(tmp_path, prior_score, peer_action):
    from config import IGNORED_REINFORCEMENT_DELTA
    from memory.event_log import EVIDENCE_SOURCE_USER_IGNORE
    from copy import deepcopy
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import acknowledge_fact_votes, export_document, import_document, read_views, reconcile_fact_votes

    _, _, _, engine, _ = _install(str(tmp_path))
    def fact(device):
        return {'id': device, 'entity': 'master', 'text': device, 'source': 'user_observation',
                'source_message_ids': ['first' if device == 'Local' or peer_action == 'duplicate' else 'second'],
                'signal_processed': True}

    target = {'id': 'r', 'entity': 'master', 'status': 'pending', 'text': 'Tea', 'source_fact_ids': [],
              'reinforcement': prior_score, 'user_fact_reinforce_count': 2, 'created_at': '2026-04-22T10:00:00'}
    for device in ('Local', 'Peer'):
        await engine.asave_reflections(device, [dict(target)])
    start = export_document(read_views(tmp_path / 'Local'), 100)
    base = {'document': start, 'nativeEntries': start['entries']}
    for device in ('Local', 'Peer'):
        if device == 'Peer' and peer_action.startswith('ignored'):
            delta = IGNORED_REINFORCEMENT_DELTA if peer_action == 'ignored' else -0.5
            assert await engine.aapply_signal(device, 'r', {'reinforcement': delta}, source=EVIDENCE_SOURCE_USER_IGNORE)
            continue
        if device == 'Peer' and peer_action == 'confirm':
            assert await engine.amanual_review_reflection(device, 'r', 'confirm')
            continue
        (tmp_path / device / 'facts.json').write_text(json.dumps([fact(device)]))
        delta = {'disputation': 1} if device == 'Peer' and peer_action == 'negates' else {'reinforcement': 0.5}
        assert await engine.aapply_signal(device, 'r', {**delta, 'source_fact_id': device,
                                                       'source_fact_subject': 'master'}, source='user_fact')
    def score(packet):
        return _find_by_id(packet['entries'], 'r')['metadata']
    for mine, theirs in [('Local', 'Peer'), ('Peer', 'Local')]:
        remote = export_document(read_views(tmp_path / theirs), 101)
        native = read_views(tmp_path / mine)
        local = export_document(native, 101)
        local_votes = native['reflections'][0].get('_local_fact_votes', {})
        if peer_action in ('legacy', 'all_legacy'):
            if mine == 'Peer' or peer_action == 'all_legacy':
                score(local)['reinforcement'] = 9
                local_votes['master:' + mine]['amount'] = 1
            if theirs == 'Peer' or peer_action == 'all_legacy':
                score(remote)['reinforcement'] = 9
        # Older native clients priced an otherwise identical support by subtracting the original eight.
        for old_receipt in (False, True):
            saved = deepcopy(native)
            votes = saved['reflections'][0].get('_local_fact_votes', {})
            if old_receipt and prior_score == 8 and mine == 'Local' and peer_action != 'all_legacy':
                votes['master:Local']['amount'] = -5
            repriced = {}
            merged = merge_documents(base, reconcile_fact_votes(local, saved, base, remote, repriced=repriced), remote, 102)
            meta = score(merged)
            expected = {'legacy': 9, 'all_legacy': 10, 'ignored': 3 + IGNORED_REINFORCEMENT_DELTA, 'ignored_half': 2.5}.get(peer_action, 3)
            assert meta['reinforcement'] == expected, (mine, theirs, repriced)
            assert meta['userFactReinforceCount'] == (4 if peer_action in ('separate', 'legacy', 'all_legacy') else 3)
            assert meta.get('userConfirmCount', 0) == int(peer_action == 'confirm')
            assert meta.get('disputation', 0) == int(peer_action == 'negates')
            saved = import_document(merged, saved, merged=True, published=remote, base_document=start)
            acknowledge_fact_votes(saved, remote, repriced, base_document=start)
            remaining = saved['reflections'][0].get('_local_fact_votes', {})
            if peer_action == 'all_legacy':
                assert remaining['master:' + mine]['amount'] == 1
            elif mine == 'Local' and peer_action != 'duplicate':
                assert remaining['master:Local']['amount'] == 0
            elif peer_action == 'duplicate':
                assert not remaining
            sent = export_document(saved, 103)
            assert score(sent)['reinforcement'] == expected
            baseline_rows = export_document(import_document(remote, native, merged=True, base_document=start), 101)['entries']
            resume = {'document': remote, 'nativeEntries': baseline_rows}
            replay = merge_documents(resume, reconcile_fact_votes(sent, saved, resume, remote), remote, 104)
            assert score(replay)['reinforcement'] == expected
            assert score(replay)['userFactReinforceCount'] == meta['userFactReinforceCount']
    assert read_views(tmp_path / 'Local')['reflections'][0]['_local_fact_votes']['master:Local']['amount'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('prior_score,prior_count,local_actions,peer_actions,expected', [
    (3, 2, ('support', 'ignore'), ('support',), 2.8),
    (8, 2, ('support', 'ignore'), ('support',), 2.8),
    (2.8, 2, ('support',), ('legacy_support',), 3),
    (2.8, 2, ('overlap',), ('legacy_overlap',), 3),
    (2.8, 2, ('overlap', 'ignore'), ('legacy_overlap',), 2.8),
    (2.8, 2, ('support', 'ignore'), ('legacy_support',), 2.8),
    (2.8, 2, ('support',), ('legacy_support', 'legacy_ignore'), 2.8),
    (2.8, 2, ('support', 'ignore'), ('legacy_support', 'legacy_ignore'), 2.6),
    (2.8, 2, ('ignore', 'support'), ('legacy_support',), 3),
    (2.8, 2, ('ignore',), ('legacy_support',), 2.8),
    (2.8, 2, (), ('legacy_support',), 3.8),
    (3, 2, ('support',), ('legacy_support',), 3),
    (8, 2, ('ignore', 'support'), ('legacy_support',), 9),
    (8, 2, ('support', 'ignore'), ('legacy_support',), 8.8),
    (2.5, 2, ('support',), ('ignore',), 2.8),
    (3, 2, ('ignore', 'support'), ('support',), 3),
    (2.5, 2, ('ignore', 'support'), ('ignore',), 2.8),
    (1, 1, ('support',), ('support',), 2.5),
    (1.8, 1, ('support', 'ignore', 'ignore', 'ignore'), ('support',), 2.7),
    (2, 1, ('overlap', 'support', 'ignore'), ('overlap',), 2.8),
])
async def test_capped_vote_keeps_earned_points_without_using_later_debits(
    tmp_path, prior_score, prior_count, local_actions, peer_actions, expected,
):
    from config import IGNORED_REINFORCEMENT_DELTA
    from memory.event_log import EVIDENCE_SOURCE_USER_IGNORE
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import acknowledge_fact_votes, export_document, import_document, merge_reconciled_fact_votes, read_views, reconcile_fact_votes, view_files
    from utils.file_utils import atomic_write_json

    _, _, _, engine, _ = _install(str(tmp_path))
    target = {'id': 'r', 'entity': 'master', 'status': 'pending', 'text': 'Tea', 'source_fact_ids': [],
              'reinforcement': prior_score, 'user_fact_reinforce_count': prior_count, 'created_at': '2026-04-22T10:00:00'}
    for device in ('Local', 'Peer'):
        await engine.asave_reflections(device, [dict(target)])
    start = export_document(read_views(tmp_path / 'Local'), 100)
    base = {'document': start, 'nativeEntries': start['entries']}
    for device, actions in [('Local', local_actions), ('Peer', peer_actions)]:
        facts = [{'id': device + action, 'entity': 'master', 'text': action, 'source': 'user_observation',
                  'source_message_ids': ['shared-turn' if action in ('overlap', 'legacy_overlap') else device + '-turn'], 'signal_processed': True}
                 for action in actions if action not in ('ignore', 'legacy_ignore')]
        (tmp_path / device / 'facts.json').write_text(json.dumps(facts))
        for action in actions:
            if action == 'legacy_ignore':
                # The old writer debited the stored 3.8 directly, without switching to the capped scale.
                [row] = await engine.aload_reflections(device)
                row['reinforcement'] += IGNORED_REINFORCEMENT_DELTA
                await engine.asave_reflections(device, [row])
                continue
            if action == 'ignore':
                delta, source = {'reinforcement': IGNORED_REINFORCEMENT_DELTA}, EVIDENCE_SOURCE_USER_IGNORE
            else:
                delta, source = {'reinforcement': 0.5, 'source_fact_id': device + action,
                                 'source_fact_subject': 'master'}, 'user_fact'
            assert await engine.aapply_signal(device, 'r', delta, source=source)
            if action in ('legacy_support', 'legacy_overlap'):
                # An uncapped writer stores its third vote at full price on the original scale.
                [row] = await engine.aload_reflections(device)
                row['reinforcement'] = prior_score + 1
                row['_local_fact_votes']['master:' + device + action]['amount'] = 1
                await engine.asave_reflections(device, [row])

    expected_count = prior_count + sum(action in ('support', 'legacy_support') for action in (*local_actions, *peer_actions))
    expected_count += int('overlap' in local_actions)
    for mine, theirs in [('Local', 'Peer'), ('Peer', 'Local')]:
        remote = export_document(read_views(tmp_path / theirs), 101)
        native = read_views(tmp_path / mine)
        local = export_document(native, 101)
        repriced = {}
        merged = merge_reconciled_fact_votes(local, native, base, remote, 102, repriced=repriced)
        if prior_score <= 3 and 'legacy_support' in peer_actions and local_actions:
            wire = merge_documents(base, local, remote, 102)
            assert _find_by_id(wire['entries'], 'r')['metadata']['reinforcement'] == pytest.approx(expected)
            # A debit on the peer does not reopen headroom for a vote which had already crossed the cap.
            expected_price = 3 - prior_score if mine == 'Peer' and local_actions == ('ignore',) else 0
            assert all(amount == pytest.approx(expected_price) for amount in repriced.values())
        saved = import_document(merged, native, merged=True, published=remote, base_document=start)
        acknowledge_fact_votes(saved, remote, repriced, base_document=start)
        directory = tmp_path / (mine + '-received')
        directory.mkdir()
        for filename, value in view_files(saved).items():
            atomic_write_json(directory / filename, value)
        saved = read_views(directory)
        sent = export_document(saved, 103)
        baseline_rows = export_document(import_document(remote, native, merged=True, base_document=start), 101)['entries']
        resume = {'document': remote, 'nativeEntries': baseline_rows}
        replay = merge_documents(resume, reconcile_fact_votes(sent, saved, resume, remote), remote, 104)
        for packet in (merged, sent, replay):
            meta = _find_by_id(packet['entries'], 'r')['metadata']
            assert meta['reinforcement'] == pytest.approx(expected), (mine, theirs, repriced)
            assert meta['userFactReinforceCount'] == expected_count


def test_new_chat_on_an_existing_published_vote_deduplicates_a_parallel_fact():
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import reconcile_fact_votes

    def packet(ids, proofs, count):
        return {'schemaVersion': 3, 'completedAt': 100, 'progress': {'a': [], 'b': []},
                'evidence': {'retirements': [], 'confirmations': []}, 'entries': [
                    {'kind': 'fact', 'subject': 'master', 'id': 'f', 'text': 'Tea',
                     'metadata': {'signalJudged': True, 'sourceMessageIds': ['first', 'second', 'not-voted']}},
                    {'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': 'Tea drinker',
                     'metadata': {'reinforcement': count * 0.5, 'userFactReinforceCount': count,
                                  'signalFactIds': ids, 'signalVotes': [
                                      {'factId': fid, 'subject': 'master', 'sourceMessageIds': chats} for fid, chats in proofs]}},
                ]}
    start = packet(['f'], [('f', ['first'])], 1)
    base = {'document': start, 'nativeEntries': start['entries']}
    peer = packet(['f'], [('f', ['first', 'second'])], 2)
    for message, expected in [('second', 2), ('not-voted', 3)]:
        local = packet(['f', 'g'], [('f', ['first']), ('g', [message])], 2)
        vote = {'id': 'g', 'subject': 'master', 'sourceMessageIds': [message], 'at': 2, 'order': 1,
                'field': 'reinforcement', 'amount': 0.5}
        views = {'reflections': [{'id': 'r', 'entity': 'master', '_local_fact_votes': {'master:g': vote}}], 'persona': {}}
        merged = merge_documents(base, reconcile_fact_votes(local, views, base, peer), peer, 101)
        meta = _find_by_id(merged['entries'], 'r')['metadata']
        assert meta['userFactReinforceCount'] == expected
        assert meta['reinforcement'] == (1 if expected == 2 else 2)


def test_absent_vote_target_cannot_settle_a_crossing_from_an_assumed_zero_base():
    from memory.long_term_sync import merge_reconciled_fact_votes

    def snapshot(fid, points):
        return {'schemaVersion': 3, 'completedAt': 100, 'evidence': {'retirements': [], 'confirmations': []},
                'progress': {'a': [], 'b': []}, 'entries': [
                    {'kind': 'fact', 'subject': 'master', 'id': fid, 'text': fid,
                     'metadata': {'signalJudged': True, 'sourceMessageIds': ['same-turn']}},
                    {'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': 'Tea',
                     'metadata': {'reinforcement': points, 'userFactReinforceCount': 1, 'signalFactIds': [fid],
                                  'signalVotes': [{'subject': 'master', 'factId': fid, 'sourceMessageIds': ['same-turn']}]}}]}

    mine, peer = snapshot('local', 2), snapshot('peer', 4)
    empty = {**mine, 'entries': []}
    base = {'document': empty, 'nativeEntries': []}
    vote = {'id': 'local', 'field': 'reinforcement', 'amount': .5, 'at': 2, 'order': 1, 'sourceMessageIds': ['same-turn']}
    views = {'persona': {}, 'reflections': [{'id': 'r', 'entity': 'master', '_local_fact_votes': {'master:local': vote}}]}
    merged = merge_reconciled_fact_votes(mine, views, base, peer, 101)
    target = _find_by_id(merged['entries'], 'r')['metadata']
    assert target['reinforcement'] == 4
    assert target['userFactReinforceCount'] == 1
