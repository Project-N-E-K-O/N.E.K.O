# -*- coding: utf-8 -*-
"""Focused unit tests for Memory P0 permanent-suppression and three-state scope guards.

Covers:
1. ``app/memory_server/evidence_loops._periodic_archive_sweep_loop``:
   skips permanently suppressed tombstones, terminal reflections, and
   non-legacy-private (scoped / malformed) reflection and persona entries.
2. ``memory/persona/corrections``:
   - ``_apply_correction_results_locked`` ``keep_new`` retirement guard
   - ``_entry_in_scope`` three-state legacy-private check (rejecting malformed
     descriptors while keeping legacy bare strings)
   - ``aresolve_correction_manual`` three-state scope guard and skipping
     permanently suppressed entries across ``keep_new``, ``merge``, and ``keep_both``.
3. ``memory/persona/fusion.ExternalFusionMixin.afuse_external_facts``:
   excludes permanently suppressed and protected external entries from fusion
   input and preserves them on bucket rewrite.
4. ``memory/persona/rendering.RenderingMixin``:
   - ``retired_persona_hides`` ignores malformed descriptors and unstamped rows
     inside ``@subject/`` sections
   - ``_persona_view_for_subjects`` filters non-legacy-private dicts out of
     legacy sections.
5. ``memory/reflection/promotion.PromotionMixin``:
   - ``_aauto_promote_score_driven``, ``_aauto_promote_stale_locked``,
     ``auto_promote_stale``, ``aauto_promote_time_driven`` Pass 1, and
     ``areset_confirmed_at_to_now`` skip permanently suppressed reflections
   - ``arecheck_one_legacy_reflection`` skips suppressed and malformed
     reflections, loads archived source facts via ``aload_facts_full`` with
     scope isolation, and rechecks suppression under the write lock.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config import (
    EVIDENCE_ARCHIVE_DAYS,
    EVIDENCE_CONFIRMED_THRESHOLD,
    EVIDENCE_PROMOTED_THRESHOLD,
    WEAK_MEMORY_AUTO_CONFIRM_DAYS,
)
from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression
from memory.persona.fusion import ExternalMemoryFusionError
from memory.persona.rendering import RenderingMixin
from memory.scopes import MemorySubject
from tests.unit.test_persona_external_import import _FusionHarness, _candidates

NAME = "NekoTest"


def _character_data(card: dict | None = None):
    return (
        "User", NAME, {}, {NAME: card or {}},
        {"human": "User", "system": "SYS"}, {}, {}, {}, {},
    )


def _mock_cm(tmpdir: str, card: dict | None = None):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    data = _character_data(card)
    cm.aget_character_data = AsyncMock(return_value=data)
    cm.get_character_data = MagicMock(return_value=data)
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "fake", "base_url": "http://fake", "api_key": "sk-fake",
    })
    return cm


def _install(tmpdir: str, card: dict | None = None):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir, card)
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
    return SimpleNamespace(event_log=event_log, fs=fs, pm=pm, engine=engine, cm=cm)


def _retired(issue: str = "hollow") -> dict:
    return {
        PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
            "retired by introspection",
            datetime.now().isoformat(timespec="seconds"),
            issue=issue,
        ),
    }


# ── 1. evidence_loops._periodic_archive_sweep_loop ──────────────────────


@pytest.mark.asyncio
async def test_archive_sweep_skips_suppressed_terminal_and_non_legacy_entries():
    """Archive sweep must never increment or archive tombstones, terminal
    reflections, scoped entries, or malformed descriptors."""
    from app.memory_server import evidence_loops

    now_iso = datetime.now().isoformat(timespec="seconds")
    group = MemorySubject.group_chat("qq", "100")

    def _sub_zero_refl(rid: str, **extra) -> dict:
        return {
            "id": rid,
            "text": f"refl {rid}",
            "entity": "master",
            "status": "confirmed",
            "reinforcement": 0.0,
            "disputation": 5.0,
            "rein_last_signal_at": None,
            "disp_last_signal_at": now_iso,
            "sub_zero_days": EVIDENCE_ARCHIVE_DAYS,
            "sub_zero_last_increment_date": None,
            **extra,
        }

    def _sub_zero_persona(eid: str, **extra) -> dict:
        return {
            "id": eid,
            "text": f"persona {eid}",
            "reinforcement": 0.0,
            "disputation": 5.0,
            "rein_last_signal_at": None,
            "disp_last_signal_at": now_iso,
            "sub_zero_days": EVIDENCE_ARCHIVE_DAYS,
            "sub_zero_last_increment_date": None,
            **extra,
        }

    refls = [
        _sub_zero_refl("r_suppressed", **_retired()),
        _sub_zero_refl("r_denied", status="denied"),
        _sub_zero_refl("r_merged", status="merged"),
        _sub_zero_refl("r_promoted", status="promoted"),
        _sub_zero_refl("r_blocked", status="promote_blocked"),
        _sub_zero_refl("r_archived", status="archived"),
        _sub_zero_refl("r_scoped", **group.as_entry_fields()),
        _sub_zero_refl("r_malformed", subject_kind="group_chat"),
        _sub_zero_refl("r_eligible"),
    ]

    persona = {
        "master": {
            "facts": [
                _sub_zero_persona("p_suppressed", **_retired()),
                _sub_zero_persona("p_protected", protected=True),
                _sub_zero_persona("p_pinned", user_pinned=True),
                _sub_zero_persona("p_scoped_in_legacy", **group.as_entry_fields()),
                _sub_zero_persona("p_malformed", subject_kind="group_chat"),
                _sub_zero_persona("p_eligible"),
            ],
        },
        group.persona_section_key: {
            **group.as_entry_fields(),
            "facts": [
                _sub_zero_persona("p_in_scoped", **group.as_entry_fields()),
                _sub_zero_persona("p_unstamped_in_scoped"),
            ],
        },
    }

    fake_cm = SimpleNamespace(
        aload_characters=AsyncMock(return_value={"猫娘": {NAME: {}}}),
    )
    fake_refl = SimpleNamespace(
        _aload_reflections_full=AsyncMock(return_value=refls),
        aincrement_sub_zero=AsyncMock(return_value=EVIDENCE_ARCHIVE_DAYS + 1),
        aarchive_reflection=AsyncMock(return_value=True),
    )
    fake_pm = SimpleNamespace(
        aensure_persona=AsyncMock(return_value=persona),
        aincrement_sub_zero=AsyncMock(return_value=EVIDENCE_ARCHIVE_DAYS + 1),
        aarchive_persona_entry=AsyncMock(return_value=True),
    )

    class _StopLoop(BaseException):
        pass

    sleep_calls = 0

    async def _fake_sleep(_seconds):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 2:
            raise _StopLoop()

    with patch.object(evidence_loops.runtime, "_config_manager", fake_cm), \
         patch.object(evidence_loops.runtime, "reflection_engine", fake_refl), \
         patch.object(evidence_loops.runtime, "persona_manager", fake_pm), \
         patch.object(evidence_loops.review, "is_character_periodic_write_admitted", return_value=True), \
         patch.object(evidence_loops, "_amaybe_sweep_subject_archive", AsyncMock()), \
         patch.object(evidence_loops, "_amaybe_refresh_star_map_labels", AsyncMock()), \
         patch.object(evidence_loops.asyncio, "sleep", side_effect=_fake_sleep):
        with pytest.raises(_StopLoop):
            await evidence_loops._periodic_archive_sweep_loop()

    refl_inc_ids = [call.args[1] for call in fake_refl.aincrement_sub_zero.await_args_list]
    refl_arch_ids = [call.args[1] for call in fake_refl.aarchive_reflection.await_args_list]
    assert refl_inc_ids == ["r_eligible"]
    assert refl_arch_ids == ["r_eligible"]

    pm_inc_ids = [(call.args[1], call.args[2]) for call in fake_pm.aincrement_sub_zero.await_args_list]
    pm_arch_ids = [(call.args[1], call.args[2]) for call in fake_pm.aarchive_persona_entry.await_args_list]
    assert pm_inc_ids == [("master", "p_eligible")]
    assert pm_arch_ids == [("master", "p_eligible")]


@pytest.mark.asyncio
async def test_archive_write_methods_refuse_permanently_suppressed_under_lock(tmp_path):
    """Both aarchive_persona_entry and aarchive_reflection must refuse
    permanently suppressed entries under lock (closing the TOCTOU window)."""
    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat(timespec="seconds")

    # Persona side
    persona = await env.pm.aensure_persona(NAME)
    sup_persona = {
        **env.pm._normalize_entry("Suppressed persona tombstone"),
        "id": "p_sup_toctou",
        **_retired(),
    }
    persona.setdefault("master", {}).setdefault("facts", []).append(sup_persona)
    await env.pm.asave_persona(NAME, persona)

    archived_persona = await env.pm.aarchive_persona_entry(
        NAME, "master", "p_sup_toctou", skip_pinned=True,
    )
    assert archived_persona is False
    reloaded_persona = await env.pm.aensure_persona(NAME)
    assert any(
        e.get("id") == "p_sup_toctou" and PERMANENT_SUPPRESSION_KEY in e
        for e in reloaded_persona.get("master", {}).get("facts", [])
    )

    # Reflection side
    sup_refl = {
        "id": "r_sup_toctou",
        "text": "Suppressed reflection tombstone",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": now_iso,
        "reinforcement": 0.0,
        "disputation": 5.0,
        "disp_last_signal_at": now_iso,
        **_retired(),
    }
    await env.engine.asave_reflections(NAME, [sup_refl])

    archived_refl = await env.engine.aarchive_reflection(NAME, "r_sup_toctou")
    assert archived_refl is False
    reloaded_refls = await env.engine._aload_reflections_full(NAME)
    assert any(
        r.get("id") == "r_sup_toctou" and PERMANENT_SUPPRESSION_KEY in r
        for r in reloaded_refls
    )


# ── 2. memory/persona/corrections.py ────────────────────────────────────


@pytest.mark.asyncio
async def test_correction_keep_new_blocks_resurrection_of_retired_text(tmp_path):
    """keep_new must not append new_text when an in-scope tombstone blocks
    restatement, while still allowing fresh restatement of stale retirements."""
    env = _install(str(tmp_path))
    tombstone_hollow = {
        **env.pm._normalize_entry("User always feels deeply bonded"),
        "id": "p_hollow",
        **_retired(issue="hollow"),
    }
    tombstone_stale = {
        **env.pm._normalize_entry("User currently works in Kyoto"),
        "id": "p_stale",
        **_retired(issue="stale"),
    }
    live_old_1 = {
        **env.pm._normalize_entry("User rarely chats at night"),
        "id": "p_old_1",
    }
    live_old_2 = {
        **env.pm._normalize_entry("User works in Tokyo"),
        "id": "p_old_2",
    }
    persona = {
        "master": {
            "facts": [live_old_1, tombstone_hollow, live_old_2, tombstone_stale],
        },
    }
    await env.pm.asave_persona(NAME, persona)

    corrections = [
        {
            "correction_id": "cid_blocked",
            "entity": "master",
            "old_text": "User rarely chats at night",
            "new_text": "User always feels deeply bonded",
            "created_at": datetime.now().isoformat(),
        },
        {
            "correction_id": "cid_stale_ok",
            "entity": "master",
            "old_text": "User works in Tokyo",
            "new_text": "User currently works in Kyoto",
            "created_at": datetime.now().isoformat(),
        },
    ]
    results = [
        {"index": 0, "action": "keep_new"},
        {"index": 1, "action": "keep_new"},
    ]

    resolved = await env.pm._apply_correction_results_locked(
        NAME, persona, corrections, {0, 1}, results,
    )
    assert resolved == 2

    facts = persona["master"]["facts"]
    # Blocked hollow wording: old entry is retained (not dropped), tombstone
    # stays preserved, NO live resurrection is added, and cid_blocked is stamped.
    hollow_matches = [e for e in facts if e.get("text") == "User always feels deeply bonded"]
    assert len(hollow_matches) == 1
    assert hollow_matches[0]["id"] == "p_hollow"
    assert PERMANENT_SUPPRESSION_KEY in hollow_matches[0]
    retained_old = [e for e in facts if e.get("text") == "User rarely chats at night"]
    assert len(retained_old) == 1
    assert "cid_blocked" in (retained_old[0].get("applied_correction_ids") or [])

    # Stale retirement does not block restatement: old entry replaced by fresh live entry.
    assert not any(e.get("text") == "User works in Tokyo" for e in facts)
    kyoto_live = [
        e for e in facts
        if e.get("text") == "User currently works in Kyoto"
        and PERMANENT_SUPPRESSION_KEY not in e
    ]
    assert len(kyoto_live) == 1


@pytest.mark.asyncio
async def test_correction_keep_new_blocked_retains_old_entry_and_cids(tmp_path):
    """When keep_new is blocked by a wording-retired tombstone, old entries
    must be preserved in place (including normalizing bare legacy strings)
    and stamped with both inherited and new correction IDs."""
    env = _install(str(tmp_path))
    live_tea = {
        **env.pm._normalize_entry("喜欢喝茶"),
        "id": "p_tea",
        "applied_correction_ids": ["cid_prev"],
        "applied_correction_id": "cid_prev",
    }
    tombstone_coffee = {
        **env.pm._normalize_entry("喜欢喝咖啡"),
        "id": "p_coffee_ret",
        **_retired(issue="hollow"),
    }
    tombstone_juice = {
        **env.pm._normalize_entry("喜欢喝果汁"),
        "id": "p_juice_ret",
        **_retired(issue="redundant"),
    }
    persona = {
        "master": {
            "facts": [
                live_tea,
                tombstone_coffee,
                "喜欢喝牛奶",  # bare legacy string
                tombstone_juice,
            ],
        },
    }
    await env.pm.asave_persona(NAME, persona)

    corrections = [
        {
            "correction_id": "cid_keep_new",
            "entity": "master",
            "old_text": "喜欢喝茶",
            "new_text": "喜欢喝咖啡",
            "created_at": datetime.now().isoformat(),
        },
        {
            "correction_id": "cid_keep_new_str",
            "entity": "master",
            "old_text": "喜欢喝牛奶",
            "new_text": "喜欢喝果汁",
            "created_at": datetime.now().isoformat(),
        },
    ]
    resolved = await env.pm._apply_correction_results_locked(
        NAME,
        persona,
        corrections,
        {0, 1},
        [
            {"index": 0, "action": "keep_new"},
            {"index": 1, "action": "keep_new"},
        ],
    )
    assert resolved == 2

    facts = persona["master"]["facts"]

    # Dict old entry retained with both inherited and new correction IDs; retired wording not resurrected.
    tea_entries = [e for e in facts if isinstance(e, dict) and e.get("text") == "喜欢喝茶"]
    assert len(tea_entries) == 1
    assert tea_entries[0]["id"] == "p_tea"
    assert "cid_prev" in (tea_entries[0].get("applied_correction_ids") or [])
    assert "cid_keep_new" in (tea_entries[0].get("applied_correction_ids") or [])
    coffee_live = [
        e for e in facts
        if isinstance(e, dict)
        and e.get("text") == "喜欢喝咖啡"
        and PERMANENT_SUPPRESSION_KEY not in e
    ]
    assert coffee_live == []

    # Bare-string old entry retained, normalized to dict in place, and stamped with cid_keep_new_str.
    milk_entries = [e for e in facts if isinstance(e, dict) and e.get("text") == "喜欢喝牛奶"]
    assert len(milk_entries) == 1
    assert milk_entries[0].get("id")
    assert "cid_keep_new_str" in (milk_entries[0].get("applied_correction_ids") or [])
    juice_live = [
        e for e in facts
        if isinstance(e, dict)
        and e.get("text") == "喜欢喝果汁"
        and PERMANENT_SUPPRESSION_KEY not in e
    ]
    assert juice_live == []


@pytest.mark.asyncio
async def test_correction_entry_in_scope_rejects_malformed_and_keeps_legacy_str(tmp_path):
    """_entry_in_scope for legacy corrections must skip malformed dict
    descriptors while still matching legitimate legacy dicts and bare strings."""
    env = _install(str(tmp_path))
    malformed = {
        "id": "p_malformed",
        "text": "User likes tea",
        "subject_kind": "group_chat",  # partial/corrupt descriptor
    }
    persona = {
        "master": {
            "facts": [
                malformed,
                "User likes tea",  # legacy bare str
            ],
        },
    }
    await env.pm.asave_persona(NAME, persona)

    corrections = [
        {
            "correction_id": "cid_scope",
            "entity": "master",
            "old_text": "User likes tea",
            "new_text": "User prefers oolong tea",
            "created_at": datetime.now().isoformat(),
        },
    ]
    resolved = await env.pm._apply_correction_results_locked(
        NAME, persona, corrections, {0}, [{"index": 0, "action": "keep_new"}],
    )
    assert resolved == 1

    facts = persona["master"]["facts"]
    # Malformed dict must stay untouched; legacy bare string was replaced.
    assert any(isinstance(e, dict) and e.get("id") == "p_malformed" and e.get("text") == "User likes tea" for e in facts)
    assert not any(isinstance(e, str) and e == "User likes tea" for e in facts)
    assert any(isinstance(e, dict) and e.get("text") == "User prefers oolong tea" for e in facts)


@pytest.mark.asyncio
async def test_manual_correction_skips_suppressed_and_malformed_entries(tmp_path):
    """aresolve_correction_manual must ignore malformed descriptors and never
    overwrite permanently suppressed entries in place or let tombstones block
    appending resolved entries."""
    env = _install(str(tmp_path))

    suppressed_old = {
        **env.pm._normalize_entry("Old preference"),
        "id": "p_sup_old",
        **_retired(),
    }
    malformed_old = {
        "id": "p_mal_old",
        "text": "Old preference",
        "subject_kind": "group_chat",
    }
    suppressed_new = {
        **env.pm._normalize_entry("New preference"),
        "id": "p_sup_new",
        **_retired(),
    }
    suppressed_both = {
        **env.pm._normalize_entry("Keep both target"),
        "id": "p_sup_both",
        **_retired(),
    }
    persona = {
        "master": {
            "facts": [suppressed_old, malformed_old, suppressed_new, suppressed_both],
        },
    }
    await env.pm.asave_persona(NAME, persona)

    queue = [
        {
            "correction_id": "m_keep_new",
            "entity": "master",
            "old_text": "Old preference",
            "new_text": "New preference",
            "created_at": datetime.now().isoformat(),
        },
        {
            "correction_id": "m_merge",
            "entity": "master",
            "old_text": "Old preference",
            "new_text": "Merged candidate",
            "created_at": datetime.now().isoformat(),
        },
        {
            "correction_id": "m_keep_both",
            "entity": "master",
            "old_text": "Something else",
            "new_text": "Keep both target",
            "created_at": datetime.now().isoformat(),
        },
    ]
    corr_path = env.pm._corrections_path(NAME)
    os.makedirs(os.path.dirname(corr_path), exist_ok=True)
    with open(corr_path, "w", encoding="utf-8") as fh:
        json.dump(queue, fh, ensure_ascii=False)

    await env.pm.aresolve_correction_manual(NAME, 0, "keep_new", correction_id="m_keep_new")
    await env.pm.aresolve_correction_manual(
        NAME, 0, "merge", merged_text="Merged live wording", correction_id="m_merge",
    )
    await env.pm.aresolve_correction_manual(NAME, 0, "keep_both", correction_id="m_keep_both")

    reloaded = await env.pm.aensure_persona(NAME)
    facts = reloaded["master"]["facts"]

    # Suppressed tombstones and malformed entry remain completely untouched.
    by_id = {e["id"]: e for e in facts if isinstance(e, dict) and e.get("id")}
    assert by_id["p_sup_old"]["text"] == "Old preference"
    assert PERMANENT_SUPPRESSION_KEY in by_id["p_sup_old"]
    assert by_id["p_mal_old"]["text"] == "Old preference"
    assert by_id["p_mal_old"].get("subject_kind") == "group_chat"
    assert by_id["p_sup_new"]["text"] == "New preference"
    assert PERMANENT_SUPPRESSION_KEY in by_id["p_sup_new"]
    assert by_id["p_sup_both"]["text"] == "Keep both target"
    assert PERMANENT_SUPPRESSION_KEY in by_id["p_sup_both"]

    # Every manual resolution created a live, non-suppressed entry.
    live_texts = {
        e.get("text")
        for e in facts
        if isinstance(e, dict) and PERMANENT_SUPPRESSION_KEY not in e and e.get("id") != "p_mal_old"
    }
    assert "New preference" in live_texts
    assert "Merged live wording" in live_texts
    assert "Keep both target" in live_texts


# ── 3. memory/persona/fusion.py ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_external_fusion_excludes_and_preserves_suppressed_and_protected_entries():
    """afuse_external_facts must neither send suppressed/protected external
    entries to the fusion LLM nor erase them when rewriting the external bucket."""
    suppressed_ext = {
        "id": "ext_sup",
        "text": "Suppressed external wording",
        "source": "external_import",
        "external_import": {"folded_fingerprints": ["fp_sup"]},
        **_retired(),
    }
    protected_ext = {
        "id": "ext_prot",
        "text": "Protected external wording",
        "source": "external_import",
        "protected": True,
        "external_import": {"folded_fingerprints": ["fp_prot"]},
    }
    live_ext = {
        "id": "ext_live",
        "text": "Live external wording",
        "source": "external_import",
        "external_import": {"folded_fingerprints": ["fp_live"]},
    }
    conv_entry = {
        "id": "conv_1",
        "text": "Conversational impression",
        "source": "reflection",
    }

    harness = _FusionHarness(
        {"master": {"facts": [suppressed_ext, protected_ext, live_ext, conv_entry]}},
        stub_fused=[{"text": "Fused updated external impression.", "importance": 8}],
    )
    res = await harness.afuse_external_facts(
        "Neko", "master", _candidates("Fresh workspace note"), "hermes",
    )
    assert res == {"added": 1, "skipped": 0, "fused": True}

    # Fusion LLM input contains live_ext + new candidate, never suppressed/protected entries.
    sent_texts = [c["text"] for c in harness.fusion_inputs[0]]
    assert "Live external wording" in sent_texts
    assert "Fresh workspace note" in sent_texts
    assert "Suppressed external wording" not in sent_texts
    assert "Protected external wording" not in sent_texts

    # Bucket rewrite preserved suppressed tombstone, protected entry, and conversational entry.
    final_facts = harness.persona["master"]["facts"]
    final_ids = {e.get("id") for e in final_facts}
    assert "ext_sup" in final_ids
    assert "ext_prot" in final_ids
    assert "conv_1" in final_ids
    assert "ext_live" not in final_ids
    assert any(e.get("text") == "Fused updated external impression." for e in final_facts)


@pytest.mark.asyncio
async def test_external_fusion_reimport_is_noop_when_all_entries_suppressed():
    """When every entry from import A is permanently suppressed, re-importing
    unchanged A must stay a strict no-op (0 LLM calls, no resurrected entry)."""
    cands_a = _candidates("Workspace A note 1", "Workspace A note 2")
    harness = _FusionHarness(
        {"master": {"facts": []}},
        stub_fused=[{"text": "Fused impression from A.", "importance": 8}],
    )
    first = await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    assert first == {"added": 1, "skipped": 0, "fused": True}
    assert harness.llm_call_count == 1

    # Permanently suppress all entries produced by import A.
    for entry in harness.persona["master"]["facts"]:
        entry.update(_retired())

    reimport = await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    assert reimport == {"added": 0, "skipped": len(cands_a), "fused": False}
    assert harness.llm_call_count == 1
    assert harness.save_count == 1
    assert len(harness.persona["master"]["facts"]) == 1
    assert PERMANENT_SUPPRESSION_KEY in harness.persona["master"]["facts"][0]


@pytest.mark.asyncio
async def test_external_fusion_reimport_is_noop_when_all_entries_protected():
    """When every entry from import A is marked protected, re-importing
    unchanged A must stay a strict no-op (0 LLM calls)."""
    cands_a = _candidates("Protected workspace note")
    harness = _FusionHarness(
        {"master": {"facts": []}},
        stub_fused=[{"text": "Fused protected impression.", "importance": 9}],
    )
    first = await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    assert first == {"added": 1, "skipped": 0, "fused": True}
    assert harness.llm_call_count == 1

    for entry in harness.persona["master"]["facts"]:
        entry["protected"] = True

    reimport = await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    assert reimport == {"added": 0, "skipped": len(cands_a), "fused": False}
    assert harness.llm_call_count == 1
    assert harness.save_count == 1
    assert len(harness.persona["master"]["facts"]) == 1
    assert harness.persona["master"]["facts"][0]["protected"] is True


@pytest.mark.asyncio
async def test_external_fusion_preserves_suppressed_fingerprint_across_subsequent_import():
    """After import A is permanently suppressed and import B folds in, A's
    tombstone stays untouched and excluded from B's LLM input, B's digest
    carries A's fingerprint, and re-importing A remains a no-op."""
    cands_a = _candidates("Retired source A line")
    cands_b = _candidates("Fresh source B line")
    fp_a = _FusionHarness._fusion_fingerprint(cands_a)
    fp_b = _FusionHarness._fusion_fingerprint(cands_b)

    harness = _FusionHarness(
        {"master": {"facts": []}},
        stub_fused=[{"text": "Digest A.", "importance": 7}],
    )
    await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    tombstone_a = harness.persona["master"]["facts"][0]
    tombstone_a.update(_retired())
    tombstone_a_id = tombstone_a["id"]

    harness._stub_fused = [{"text": "Digest B.", "importance": 8}]
    res_b = await harness.afuse_external_facts("Neko", "master", cands_b, "hermes")
    assert res_b == {"added": 1, "skipped": 0, "fused": True}
    assert harness.llm_call_count == 2

    # B's LLM input excluded the suppressed tombstone from A.
    b_sent_texts = [c["text"] for c in harness.fusion_inputs[1]]
    assert b_sent_texts == ["Fresh source B line"]

    # Tombstone A stays intact and Digest B carries both fingerprints.
    facts = harness.persona["master"]["facts"]
    assert any(
        e.get("id") == tombstone_a_id and PERMANENT_SUPPRESSION_KEY in e
        for e in facts
    )
    digest_b = next(e for e in facts if e.get("text") == "Digest B.")
    assert set(digest_b["external_import"]["folded_fingerprints"]) == {fp_a, fp_b}

    # Re-importing unchanged A after B still stays a strict no-op.
    reimport_a = await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    assert reimport_a == {"added": 0, "skipped": len(cands_a), "fused": False}
    assert harness.llm_call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["suppress", "protect"])
async def test_external_fusion_cas_rejects_concurrent_suppression_or_protection(mutation):
    """If a live external entry is suppressed or protected while Phase 2 runs
    unlocked, Phase 3 CAS must raise ExternalMemoryFusionError instead of
    resurrecting or overwriting it."""
    cands_a = _candidates("Source A line")
    cands_b = _candidates("Source B line")
    harness = _FusionHarness(
        {"master": {"facts": []}},
        stub_fused=[{"text": "Digest A.", "importance": 7}],
    )
    await harness.afuse_external_facts("Neko", "master", cands_a, "openclaw")
    live_a = harness.persona["master"]["facts"][0]

    def _mutate_during_phase2():
        if mutation == "suppress":
            live_a.update(_retired())
        else:
            live_a["protected"] = True

    harness._stub_fused = [{"text": "Stale digest folding A + B.", "importance": 8}]
    harness.fusion_side_effect = _mutate_during_phase2

    with pytest.raises(ExternalMemoryFusionError):
        await harness.afuse_external_facts("Neko", "master", cands_b, "hermes")

    # Original mutated entry survives intact; stale digest was never saved.
    facts = harness.persona["master"]["facts"]
    assert len(facts) == 1
    assert facts[0] is live_a
    assert harness.save_count == 1
    assert not any(e.get("text") == "Stale digest folding A + B." for e in facts)


@pytest.mark.asyncio
async def test_external_fusion_blocks_wording_retired_restatement_but_allows_stale_and_new():
    """Source B fusion output repeating a wording-retired (hollow/redundant/merged)
    same-scope tombstone must be rejected, while a stale-retired tombstone text
    and distinct texts remain allowed."""
    now_iso = datetime.now().isoformat(timespec="seconds")
    group = MemorySubject.group_chat("qq", "100")
    tombstone_hollow = {
        "id": "t_hollow",
        "text": "Deeply bonded soul.",
        "source": "external_import",
        "external_import": {"folded_fingerprints": ["fp_a"]},
        **_retired(issue="hollow"),
    }
    tombstone_merged = {
        "id": "t_merged",
        "text": "Merged away wording.",
        "source": "reflection",
        PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
            "merged", now_iso, merged_into="p_target",
        ),
    }
    tombstone_stale = {
        "id": "t_stale",
        "text": "Currently lives in Kyoto.",
        "source": "external_import",
        "external_import": {"folded_fingerprints": ["fp_a"]},
        **_retired(issue="stale"),
    }
    # A malformed/scoped tombstone in master must not block legacy-private fusion.
    tombstone_scoped = {
        "id": "t_scoped",
        "text": "Scoped hollow wording.",
        "source": "reflection",
        **group.as_entry_fields(),
        **_retired(issue="hollow"),
    }

    # Case 1: all fused items restate wording-blocked tombstones -> 0 added, bucket untouched.
    harness_all_blocked = _FusionHarness(
        {"master": {"facts": [dict(tombstone_hollow), dict(tombstone_merged)]}},
        stub_fused=[
            {"text": "Deeply bonded soul.", "importance": 8},
            {"text": "Merged away wording.", "importance": 7},
        ],
    )
    res_blocked = await harness_all_blocked.afuse_external_facts(
        "Neko", "master", _candidates("Source B blocked only"), "hermes",
    )
    assert res_blocked == {"added": 0, "skipped": 1, "fused": False}
    assert harness_all_blocked.save_count == 0
    assert len(harness_all_blocked.persona["master"]["facts"]) == 2
    assert all(
        PERMANENT_SUPPRESSION_KEY in e
        for e in harness_all_blocked.persona["master"]["facts"]
    )

    # Case 2: mixed output -> wording-blocked dropped, stale-retired + scoped-tombstone + new allowed.
    harness_mixed = _FusionHarness(
        {
            "master": {
                "facts": [
                    dict(tombstone_hollow),
                    dict(tombstone_merged),
                    dict(tombstone_stale),
                    dict(tombstone_scoped),
                ],
            },
        },
        stub_fused=[
            {"text": "Deeply bonded soul.", "importance": 9},
            {"text": "Merged away wording.", "importance": 8},
            {"text": "Currently lives in Kyoto.", "importance": 7},
            {"text": "Scoped hollow wording.", "importance": 6},
            {"text": "Brand new concrete preference.", "importance": 5},
        ],
    )
    res_mixed = await harness_mixed.afuse_external_facts(
        "Neko", "master", _candidates("Source B mixed"), "hermes",
    )
    assert res_mixed == {"added": 3, "skipped": 0, "fused": True}
    live_texts = {
        e["text"]
        for e in harness_mixed.persona["master"]["facts"]
        if PERMANENT_SUPPRESSION_KEY not in e
    }
    assert live_texts == {
        "Currently lives in Kyoto.",
        "Scoped hollow wording.",
        "Brand new concrete preference.",
    }
    # Tombstones themselves remain intact.
    tombstone_ids = {
        e["id"]
        for e in harness_mixed.persona["master"]["facts"]
        if PERMANENT_SUPPRESSION_KEY in e
    }
    assert tombstone_ids == {"t_hollow", "t_merged", "t_stale", "t_scoped"}


# ── 4. memory/persona/rendering.py ──────────────────────────────────────


def test_retired_persona_hides_ignores_malformed_and_unstamped_scoped_entries(tmp_path):
    """Malformed retired descriptors and unstamped entries inside @subject/
    sections must never land in the private retirement bucket."""
    env = _install(str(tmp_path))
    group = MemorySubject.group_chat("qq", "100")

    persona = {
        "master": {
            "facts": [
                {"id": "p_priv", "text": "Legitimate private retired", **_retired()},
                {
                    "id": "p_mal",
                    "text": "Malformed retired text",
                    "subject_kind": "group_chat",
                    **_retired(),
                },
            ],
        },
        group.persona_section_key: {
            **group.as_entry_fields(),
            "facts": [
                {"id": "p_grp", "text": "Scoped retired text", **group.as_entry_fields(), **_retired()},
                {"id": "p_unstamped", "text": "Unstamped in scoped section", **_retired()},
            ],
        },
    }

    hides = env.pm.retired_persona_hides(persona)
    assert hides({"text": "Legitimate private retired"}) is True
    assert hides({"text": "Malformed retired text"}) is False
    assert hides({"text": "Unstamped in scoped section"}) is False
    assert hides({"text": "Scoped retired text"}) is False
    assert hides({"text": "Scoped retired text", **group.as_entry_fields()}) is True
    # A malformed reflection never matches the legacy-private bucket either.
    assert hides({"text": "Legitimate private retired", "subject_kind": "group_chat"}) is False


def test_persona_view_for_subjects_filters_non_legacy_entries_in_legacy_sections():
    """Legacy sections must drop malformed and stray scoped dicts while keeping
    legitimate legacy dicts and bare strings without mutating the source persona."""
    group = MemorySubject.group_chat("qq", "100")
    persona = {
        "master": {
            "facts": [
                {"id": "p_ok", "text": "Private dict"},
                "Private bare string",
                {"id": "p_mal", "text": "Malformed entry", "subject_kind": "group_chat"},
                {"id": "p_stray", "text": "Stray scoped entry", **group.as_entry_fields()},
            ],
        },
    }

    view = RenderingMixin._persona_view_for_subjects(persona)
    assert view["master"]["facts"] == [
        {"id": "p_ok", "text": "Private dict"},
        "Private bare string",
    ]
    # Source persona list remains untouched.
    assert len(persona["master"]["facts"]) == 4


@pytest.mark.asyncio
async def test_render_hides_scoped_reflection_using_raw_persona_while_excluding_stray_body(tmp_path):
    """_prepare_render must pass raw persona to retired_persona_hides so a
    retired Group-A-stamped entry stripped from master.facts still hides a
    same-worded Group-A reflection, while never rendering in master and while
    corrupt/unstamped rows hide nothing."""
    env = _install(str(tmp_path))
    group_a = MemorySubject.group_chat("qq", "100")
    now_iso = datetime.now().isoformat(timespec="seconds")

    persona = {
        "master": {
            "facts": [
                {**env.pm._normalize_entry("Private live habit"), "id": "p_priv_live"},
                {
                    **env.pm._normalize_entry("Group A retired rule"),
                    "id": "p_stray_group_retired",
                    **group_a.as_entry_fields(),
                    **_retired(),
                },
                {
                    **env.pm._normalize_entry("Corrupt retired line"),
                    "id": "p_corrupt_retired",
                    "subject_kind": "group_chat",
                    **_retired(),
                },
            ],
        },
        group_a.persona_section_key: {
            **group_a.as_entry_fields(),
            "facts": [
                {
                    **env.pm._normalize_entry("Group A live note"),
                    "id": "p_group_live",
                    **group_a.as_entry_fields(),
                },
            ],
        },
    }
    await env.pm.asave_persona(NAME, persona)

    confirmed = [
        {
            "id": "r_group_hidden",
            "text": "Group A retired rule",
            "entity": "relationship",
            "status": "confirmed",
            "created_at": now_iso,
            "reinforcement": 2.0,
            "disputation": 0.0,
            "rein_last_signal_at": now_iso,
            **group_a.as_entry_fields(),
        },
        {
            "id": "r_group_visible",
            "text": "Group A active impression",
            "entity": "relationship",
            "status": "confirmed",
            "created_at": now_iso,
            "reinforcement": 2.0,
            "disputation": 0.0,
            "rein_last_signal_at": now_iso,
            **group_a.as_entry_fields(),
        },
        {
            "id": "r_priv_visible_despite_corrupt",
            "text": "Corrupt retired line",
            "entity": "relationship",
            "status": "confirmed",
            "created_at": now_iso,
            "reinforcement": 2.0,
            "disputation": 0.0,
            "rein_last_signal_at": now_iso,
        },
    ]

    rendered = await env.pm.arender_persona_markdown(
        NAME,
        pending_reflections=[],
        confirmed_reflections=confirmed,
        subjects=[group_a],
        include_legacy_private=True,
    )
    assert "Group A retired rule" not in rendered
    assert "Private live habit" in rendered
    assert "Group A live note" in rendered
    assert "Group A active impression" in rendered
    assert "Corrupt retired line" in rendered


def test_retired_persona_hides_and_prepare_render_tolerate_non_list_facts(tmp_path):
    """retired_persona_hides and _prepare_render must not crash when raw
    persona contains sections whose 'facts' value is None, str, dict, or int,
    while valid list tombstones still hide matching reflections."""
    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat(timespec="seconds")

    persona = {
        "master": {
            "facts": [
                {"id": "p_valid_ret", "text": "Retired private line", **_retired()},
            ],
        },
        "neko": {"facts": None},
        "relationship": {"facts": "bad"},
        "custom_bad": {"facts": {"unexpected": True}},
        "custom_int": {"facts": 42},
        "@subject/group_chat:qq:999": {
            "subject_kind": "group_chat",
            "subject_id": "qq:999",
            "scope": "group_chat:qq:999",
            "facts": None,
        },
        "@subject/group_chat:qq:888": {
            "subject_kind": "group_chat",
            "facts": "corrupt",
        },
    }

    hides = env.pm.retired_persona_hides(persona)
    assert hides({"text": "Retired private line"}) is True
    assert hides({"text": "Unrelated private line"}) is False

    confirmed = [
        {
            "id": "r_hidden",
            "text": "Retired private line",
            "entity": "master",
            "status": "confirmed",
            "created_at": now_iso,
            "reinforcement": 2.0,
            "disputation": 0.0,
            "rein_last_signal_at": now_iso,
        },
        {
            "id": "r_visible",
            "text": "Visible private reflection",
            "entity": "master",
            "status": "confirmed",
            "created_at": now_iso,
            "reinforcement": 2.0,
            "disputation": 0.0,
            "rein_last_signal_at": now_iso,
        },
    ]
    prep = env.pm._prepare_render(persona, [], confirmed)
    kept_texts = [r["text"] for r in prep.reflections]
    assert "Retired private line" not in kept_texts
    assert "Visible private reflection" in kept_texts


# ── 5. memory/reflection/promotion.py ───────────────────────────────────


@pytest.mark.asyncio
async def test_promotion_passes_skip_permanently_suppressed_reflections(tmp_path):
    """Score-driven, stale, sync, time-driven Pass 1, and confirmed_at reset
    must all skip permanently suppressed reflections."""
    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat(timespec="seconds")
    old_iso = (datetime.now() - timedelta(days=WEAK_MEMORY_AUTO_CONFIRM_DAYS + 5)).isoformat(timespec="seconds")

    # 5a. _aauto_promote_score_driven skips suppressed confirmed reflections
    confirmed_sup = {
        "id": "r_conf_sup",
        "text": "Suppressed confirmed",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": now_iso,
        "reinforcement": float(EVIDENCE_PROMOTED_THRESHOLD) + 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": now_iso,
        "disp_last_signal_at": None,
        **_retired(),
    }
    confirmed_live = {
        "id": "r_conf_live",
        "text": "Live confirmed",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": now_iso,
        "reinforcement": float(EVIDENCE_PROMOTED_THRESHOLD) + 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": now_iso,
        "disp_last_signal_at": None,
    }
    await env.engine.asave_reflections(NAME, [confirmed_sup, confirmed_live])
    promote_mock = AsyncMock(return_value="promoted")
    with patch.object(env.engine, "_apromote_with_merge", promote_mock):
        attempts = await env.engine._aauto_promote_score_driven(NAME)
    assert attempts == 1
    assert [call.args[1]["id"] for call in promote_mock.await_args_list] == ["r_conf_live"]

    # 5b. _aauto_promote_stale_locked skips suppressed pending reflections
    pending_sup = {
        "id": "r_pend_sup",
        "text": "Suppressed pending",
        "entity": "master",
        "status": "pending",
        "source_fact_ids": [],
        "created_at": old_iso,
        "reinforcement": float(EVIDENCE_CONFIRMED_THRESHOLD) + 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": now_iso,
        "disp_last_signal_at": None,
        **_retired(),
    }
    pending_live = {
        "id": "r_pend_live",
        "text": "Live pending",
        "entity": "master",
        "status": "pending",
        "source_fact_ids": [],
        "created_at": old_iso,
        "reinforcement": float(EVIDENCE_CONFIRMED_THRESHOLD) + 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": now_iso,
        "disp_last_signal_at": None,
    }
    await env.engine.asave_reflections(NAME, [dict(pending_sup), dict(pending_live)])
    transitions = await env.engine._aauto_promote_stale_locked(NAME)
    assert transitions == 1
    after_stale = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert after_stale["r_pend_sup"]["status"] == "pending"
    assert after_stale["r_pend_live"]["status"] == "confirmed"

    # 5c. Deprecated sync auto_promote_stale skips suppressed pending reflections
    await env.engine.asave_reflections(NAME, [dict(pending_sup), dict(pending_live)])
    sync_transitions = env.engine.auto_promote_stale(NAME)
    assert sync_transitions == 1
    after_sync = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert after_sync["r_pend_sup"]["status"] == "pending"
    assert after_sync["r_pend_live"]["status"] == "confirmed"

    # 5d. aauto_promote_time_driven Pass 1 skips suppressed pending reflections
    await env.engine.asave_reflections(NAME, [
        {**pending_sup, "reinforcement": 0.0, "rein_last_signal_at": None},
        {**pending_live, "reinforcement": 0.0, "rein_last_signal_at": None},
    ])
    td_transitions = await env.engine.aauto_promote_time_driven(NAME)
    assert td_transitions == 1
    after_td = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert after_td["r_pend_sup"]["status"] == "pending"
    assert after_td["r_pend_live"]["status"] == "confirmed"

    # 5e. areset_confirmed_at_to_now skips suppressed confirmed reflections
    old_confirmed_at = "2025-01-01T00:00:00"
    await env.engine.asave_reflections(NAME, [
        {**confirmed_sup, "confirmed_at": old_confirmed_at},
        {**confirmed_live, "confirmed_at": old_confirmed_at},
    ])
    reset_count = await env.engine.areset_confirmed_at_to_now(NAME)
    assert reset_count == 1
    after_reset = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert after_reset["r_conf_sup"]["confirmed_at"] == old_confirmed_at
    assert after_reset["r_conf_live"]["confirmed_at"] != old_confirmed_at


@pytest.mark.asyncio
async def test_arecheck_one_legacy_reflection_guards_and_loads_archived_facts(tmp_path):
    """arecheck_one_legacy_reflection must skip suppressed and malformed
    reflections, load archived source facts via aload_facts_full (scoped to
    target), and abort if the reflection is suppressed while the LLM runs."""
    env = _install(str(tmp_path))
    group = MemorySubject.group_chat("qq", "100")

    # Place the private source fact ONLY in facts_archive.json (absent from active
    # facts.json), followed by a group-scoped fact sharing the SAME id
    # ("f_archived_priv"). Because load_facts_full appends active then archive,
    # indexing all_facts before filtering by scope would let the later same-ID
    # group fact overwrite the private archived fact; f_group_leak in facts.json
    # separately verifies that distinct cross-scope IDs cannot leak into the prompt.
    char_dir = os.path.join(str(tmp_path), NAME)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, "facts_archive.json"), "w", encoding="utf-8") as fh:
        json.dump(
            [
                {
                    "id": "f_archived_priv",
                    "text": "Archived private fact about Kyoto trip",
                    "entity": "master",
                    "created_at": "2026-01-10T00:00:00",
                    "absorbed": True,
                },
                {
                    "id": "f_archived_priv",
                    "text": "Same-ID group fact that must not shadow private archived fact",
                    "entity": "group_chat",
                    "created_at": "2026-01-11T00:00:00",
                    "absorbed": True,
                    **group.as_entry_fields(),
                },
            ],
            fh,
            ensure_ascii=False,
        )
    with open(os.path.join(char_dir, "facts.json"), "w", encoding="utf-8") as fh:
        json.dump(
            [
                {
                    "id": "f_group_leak",
                    "text": "Group secret that must not enter private recheck",
                    "entity": "group_chat",
                    "created_at": "2026-01-10T00:00:00",
                    **group.as_entry_fields(),
                },
            ],
            fh,
            ensure_ascii=False,
        )

    r_suppressed = {
        "id": "r_sup_v1",
        "text": "Suppressed oldest v1",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": "2026-01-01T00:00:00",
        "schema_version": 1,
        **_retired(),
    }
    r_malformed = {
        "id": "r_mal_v1",
        "text": "Malformed second oldest v1",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": "2026-01-02T00:00:00",
        "schema_version": 1,
        "subject_kind": "group_chat",
    }
    r_valid = {
        "id": "r_valid_v1",
        "text": "Valid third v1 reflection",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": ["f_archived_priv", "f_group_leak"],
        "created_at": "2026-01-03T00:00:00",
        "schema_version": 1,
    }
    await env.engine.asave_reflections(NAME, [r_suppressed, r_malformed, r_valid])

    captured_prompts: list[str] = []
    resp = MagicMock()
    resp.content = json.dumps({"temporal_scope": "pattern", "event_when": None})

    async def _ainvoke(prompt, *_a, **_k):
        captured_prompts.append(prompt)
        return resp

    fake_llm = MagicMock()
    fake_llm.ainvoke = _ainvoke
    fake_llm.aclose = AsyncMock(return_value=None)

    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        ok = await env.engine.arecheck_one_legacy_reflection(NAME)

    assert ok is True
    assert len(captured_prompts) == 1
    assert "Valid third v1 reflection" in captured_prompts[0]
    assert "Archived private fact about Kyoto trip" in captured_prompts[0]
    assert "Same-ID group fact that must not shadow private archived fact" not in captured_prompts[0]
    assert "Group secret that must not enter private recheck" not in captured_prompts[0]

    reloaded = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert reloaded["r_valid_v1"]["schema_version"] == 2
    assert reloaded["r_valid_v1"]["temporal_scope"] == "pattern"
    assert reloaded["r_sup_v1"]["schema_version"] == 1
    assert reloaded["r_mal_v1"]["schema_version"] == 1

    # Second call finds no eligible v1 reflection left (suppressed & malformed remain skipped).
    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        ok_second = await env.engine.arecheck_one_legacy_reflection(NAME)
    assert ok_second is False
    assert len(captured_prompts) == 1


@pytest.mark.asyncio
async def test_arecheck_one_legacy_reflection_aborts_if_suppressed_mid_flight(tmp_path):
    """If a reflection becomes permanently suppressed while the recheck LLM is
    running, the write-lock phase must abort without upgrading schema_version."""
    env = _install(str(tmp_path))
    r_race = {
        "id": "r_race_v1",
        "text": "Race reflection",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": "2026-01-03T00:00:00",
        "schema_version": 1,
    }
    await env.engine.asave_reflections(NAME, [r_race])

    resp = MagicMock()
    resp.content = json.dumps({"temporal_scope": "pattern", "event_when": None})

    async def _ainvoke(_prompt, *_a, **_k):
        rows = await env.engine._aload_reflections_full(NAME)
        rows[0].update(_retired())
        await env.engine.asave_reflections(NAME, rows)
        return resp

    fake_llm = MagicMock()
    fake_llm.ainvoke = _ainvoke
    fake_llm.aclose = AsyncMock(return_value=None)

    with patch("utils.llm_client.create_chat_llm", return_value=fake_llm):
        ok = await env.engine.arecheck_one_legacy_reflection(NAME)

    assert ok is False
    reloaded = await env.engine._aload_reflections_full(NAME)
    assert reloaded[0]["schema_version"] == 1
    assert PERMANENT_SUPPRESSION_KEY in reloaded[0]
