# -*- coding: utf-8 -*-
"""Unit tests for cloudsave local deletion 30s grace buffer and batch deletion quota circuit-breaker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
from utils import cloudsave_runtime
from utils.cloudsave_runtime import CloudsaveOperationError


@pytest.mark.unit
def test_cloudsave_delete_grace_buffer_defers_and_cancels_on_reappear(tmp_path):
    """Missing managed memory files are retained in cloudsave for 30s and recovered if they reappear."""
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Mina")
    facts_file = Path(cm.memory_dir) / "Mina" / "facts.json"
    facts_file.write_text(json.dumps([{"id": "f1", "text": "keep me"}]), encoding="utf-8")

    now = [1000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    cloud_facts = cm.cloudsave_dir / "memory" / "Mina" / "facts.json"
    assert cloud_facts.is_file()

    # Transient disappearance (e.g. antivirus/editor replace glitch): t=1005s -> deferred.
    facts_file.unlink()
    now[0] = 1005.0
    res_t1 = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert cloud_facts.is_file(), "cloud copy must stay intact during 30s grace window"
    assert "memory/Mina/facts.json" in res_t1["deferred_deletions"]
    assert "memory/Mina/facts.json" in res_t1["manifest"]["files"]

    # Still within grace window at t=1025s -> still deferred.
    now[0] = 1025.0
    res_t2 = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert cloud_facts.is_file()
    assert "memory/Mina/facts.json" in res_t2["deferred_deletions"]

    # File reappears locally -> grace timer clears cleanly.
    facts_file.write_text(json.dumps([{"id": "f1", "text": "restored"}]), encoding="utf-8")
    now[0] = 1028.0
    res_t3 = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert res_t3["deferred_deletions"] == []
    state = cm.load_cloudsave_local_state()
    assert "pending_local_deletions" not in state

    # Disappears again at t=1100s, still absent past 30s at t=1135s -> deletion finally propagates.
    facts_file.unlink()
    now[0] = 1100.0
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert cloud_facts.is_file()
    now[0] = 1135.0
    res_t4 = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert res_t4["deferred_deletions"] == []
    assert not cloud_facts.exists()


@pytest.mark.unit
def test_cloudsave_per_sync_delete_quota_trips_breaker_and_respects_override(tmp_path):
    """Exceeding the per-sync managed-memory deletion quota aborts before unlinking cloud files."""
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Nori")
    mem_dir = Path(cm.memory_dir) / "Nori"
    files = ("facts.json", "persona.json", "reflections.json", "facts_archive.json")
    for fname in files:
        (mem_dir / fname).write_text("[]", encoding="utf-8")

    now = [2000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])

    # Remove 4 managed files simultaneously (exceeding max_deletes_per_sync=2 after grace).
    for fname in files:
        (mem_dir / fname).unlink()

    now[0] = 2010.0
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, max_deletes_per_sync=2, now_fn=lambda: now[0])
    for fname in files:
        assert (cm.cloudsave_dir / "memory" / "Nori" / fname).is_file()

    # Past 30s grace -> quota circuit-breaker trips and preserves every cloud file.
    now[0] = 2050.0
    with pytest.raises(CloudsaveOperationError) as exc_info:
        cloudsave_runtime.export_local_cloudsave_snapshot(cm, max_deletes_per_sync=2, now_fn=lambda: now[0])
    assert exc_info.value.code == "CLOUDSAVE_DELETE_QUOTA_EXCEEDED"
    for fname in files:
        assert (cm.cloudsave_dir / "memory" / "Nori" / fname).is_file()

    # Explicit opt-in bypasses the breaker for intentional bulk cleanup.
    cloudsave_runtime.export_local_cloudsave_snapshot(
        cm, allow_bulk_delete=True, max_deletes_per_sync=2, now_fn=lambda: now[0]
    )
    for fname in files:
        assert not (cm.cloudsave_dir / "memory" / "Nori" / fname).exists()


@pytest.mark.unit
def test_cloudsave_untombstoned_character_mass_drop_trips_breaker(tmp_path):
    """Dropping >= 50% of untombstoned characters in one export aborts; tombstoned deletion is allowed."""
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Aoi")
    chars = cm.load_characters()
    chars["猫娘"]["Sora"] = dict(chars["猫娘"]["Aoi"], 昵称="Sora")
    cm.save_characters(chars, bypass_write_fence=True)

    cloudsave_runtime.export_local_cloudsave_snapshot(cm)

    # Simulate accidental wipe of Sora from characters.json WITHOUT a tombstone (1 of 2 = 50%).
    chars["猫娘"].pop("Sora")
    cm.save_characters(chars, bypass_write_fence=True)

    with pytest.raises(CloudsaveOperationError) as exc_info:
        cloudsave_runtime.export_local_cloudsave_snapshot(cm)
    assert exc_info.value.code == "CLOUDSAVE_DELETE_QUOTA_EXCEEDED"
    assert (cm.cloudsave_dir / "bindings" / "Sora.json").is_file()

    # Recording an intentional tombstone permits the deletion cleanly.
    tombstones_state = {
        "schema_version": 1,
        "tombstones": [
            {
                "character_name": "Sora",
                "deleted_at": "2026-12-03T00:00:00Z",
                "sequence_number": 9,
            }
        ],
    }
    cm.character_tombstones_state_path.parent.mkdir(parents=True, exist_ok=True)
    cm.character_tombstones_state_path.write_text(json.dumps(tombstones_state), encoding="utf-8")
    cloudsave_runtime.export_local_cloudsave_snapshot(cm)
    assert not (cm.cloudsave_dir / "bindings" / "Sora.json").exists()
