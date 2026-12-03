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


@pytest.mark.unit
def test_single_character_upload_preserves_other_characters_pending_delete_timers(tmp_path):
    """Uploading character B must not clear or reset character A's pending deletion grace timer."""
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Alice")
    chars = cm.load_characters()
    chars["猫娘"]["Bob"] = dict(chars["猫娘"]["Alice"], 昵称="Bob")
    cm.save_characters(chars, bypass_write_fence=True)
    (Path(cm.memory_dir) / "Bob").mkdir(parents=True, exist_ok=True)
    (Path(cm.memory_dir) / "Alice" / "facts.json").write_text('[{"id":"a1"}]', encoding="utf-8")
    (Path(cm.memory_dir) / "Bob" / "facts.json").write_text('[{"id":"b1"}]', encoding="utf-8")

    now = [3000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])

    # Delete Alice's facts.json at t=3010 -> grace timer recorded for Alice.
    (Path(cm.memory_dir) / "Alice" / "facts.json").unlink()
    now[0] = 3010.0
    cloudsave_runtime.export_cloudsave_character_unit(cm, "Alice", overwrite=True, now_fn=lambda: now[0])
    state_after_alice = cm.load_cloudsave_local_state()
    assert state_after_alice["pending_local_deletions"]["memory/Alice/facts.json"] == 3010.0

    # Upload Bob at t=3020 -> Alice's timer MUST remain intact at 3010.0.
    now[0] = 3020.0
    cloudsave_runtime.export_cloudsave_character_unit(cm, "Bob", overwrite=True, now_fn=lambda: now[0])
    state_after_bob = cm.load_cloudsave_local_state()
    assert state_after_bob["pending_local_deletions"]["memory/Alice/facts.json"] == 3010.0

    # At t=3045 (>30s after 3010.0), Alice's timer expires cleanly without having been reset.
    now[0] = 3045.0
    res = cloudsave_runtime.export_cloudsave_character_unit(cm, "Alice", overwrite=True, now_fn=lambda: now[0])
    assert res["deferred_deletions"] == []
    assert not (cm.cloudsave_dir / "memory" / "Alice" / "facts.json").exists()


@pytest.mark.unit
def test_single_character_restore_reads_grace_deferred_legacy_flat_memory_file(tmp_path):
    """During the 30s grace window, single-character restore still reads a grace-retained legacy flat memory copy."""
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Yuki")
    local_facts = Path(cm.memory_dir) / "Yuki" / "facts.json"
    local_facts.write_text(json.dumps([{"id": "f1", "text": "saved in flat"}]), encoding="utf-8")

    # Simulate a legacy flat-only cloudsave (only memory/Yuki/facts.json, no characters/Yuki/memory/).
    import shutil

    now = [4000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    shutil.rmtree(cm.cloudsave_dir / "characters" / "Yuki", ignore_errors=True)
    assert (cm.cloudsave_dir / "memory" / "Yuki" / "facts.json").is_file()
    assert not (cm.cloudsave_dir / "characters" / "Yuki" / "memory" / "facts.json").exists()

    # Delete local facts.json and run single-character upload (writes characters/Yuki/profile.json,
    # defers deleting legacy memory/Yuki/facts.json during grace window).
    local_facts.unlink()
    now[0] = 4005.0
    res = cloudsave_runtime.export_cloudsave_character_unit(cm, "Yuki", overwrite=True, now_fn=lambda: now[0])
    assert "memory/Yuki/facts.json" in res["deferred_deletions"]
    assert (cm.cloudsave_dir / "characters" / "Yuki" / "profile.json").is_file()

    # Single-character restore within grace window recovers the retained flat copy!
    cloudsave_runtime.import_cloudsave_character_unit(cm, "Yuki", overwrite=True)
    assert local_facts.is_file()
    assert json.loads(local_facts.read_text(encoding="utf-8"))[0]["id"] == "f1"


@pytest.mark.unit
def test_cloudsave_import_shard_dir_cleanup_does_not_affect_character_named_fact_archive(tmp_path):
    """Removing ``memory/Alice/fact_archive`` during import never touches a separate character named ``fact_archive``."""
    import shutil
    from utils.recent_file import (
        get_recent_pending_unlocked,
        set_recent_pending_unlocked,
    )

    source_cm = _make_config_manager(tmp_path / "src")
    target_cm = _make_config_manager(tmp_path / "dst")
    _write_runtime_state(source_cm, character_name="Alice")
    cloudsave_runtime.export_cloudsave_character_unit(source_cm, "Alice", overwrite=True)

    # Target has Alice (with stale fact_archive/ shards) AND a distinct character literally named "fact_archive".
    _write_runtime_state(target_cm, character_name="Alice")
    chars = target_cm.load_characters()
    chars["猫娘"]["fact_archive"] = dict(chars["猫娘"]["Alice"], 昵称="fact_archive")
    target_cm.save_characters(chars, bypass_write_fence=True)
    stale_shard_dir = Path(target_cm.memory_dir) / "Alice" / "fact_archive"
    stale_shard_dir.mkdir(parents=True, exist_ok=True)
    (stale_shard_dir / "2026-01-01_aaaaaaaa.json").write_text("[]", encoding="utf-8")

    other_char_recent = Path(target_cm.memory_dir) / "fact_archive" / "recent.json"
    other_char_recent.parent.mkdir(parents=True, exist_ok=True)
    other_char_recent.write_text("[]", encoding="utf-8")
    set_recent_pending_unlocked(other_char_recent, [{"role": "user", "content": "keep me"}])

    try:
        shutil.rmtree(target_cm.cloudsave_dir, ignore_errors=True)
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir)
        # Character-collection merge import only applies Alice, leaving local character "fact_archive" intact.
        cloudsave_runtime.import_local_cloudsave_snapshot(target_cm)
        assert not stale_shard_dir.exists()
        assert get_recent_pending_unlocked(other_char_recent) == [{"role": "user", "content": "keep me"}]
    finally:
        set_recent_pending_unlocked(other_char_recent, [])
