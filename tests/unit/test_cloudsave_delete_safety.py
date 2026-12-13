# -*- coding: utf-8 -*-
"""Unit tests for cloudsave local deletion 30s grace buffer and batch deletion quota circuit-breaker."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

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


@pytest.mark.unit
def test_cloudsave_character_rename_exempt_from_delete_safety_net(tmp_path):
    """Renaming a character while keeping its ``character_uid`` never trips the delete circuit-breaker."""
    import shutil
    from utils.cloudsave_runtime._shared import MANAGED_MEMORY_FILENAMES
    from utils.config_manager.reserved_schema import assign_new_character_uid

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Alice")
    chars = cm.load_characters()
    chars["猫娘"]["Bob"] = {
        "昵称": "Bob",
        "档案": "friend",
    }
    assign_new_character_uid(chars["猫娘"]["Alice"])
    assign_new_character_uid(chars["猫娘"]["Bob"])
    cm.save_characters(chars, bypass_write_fence=True)

    bob_mem = Path(cm.memory_dir) / "Bob"
    bob_mem.mkdir(parents=True, exist_ok=True)
    # Populate 12 managed memory files (> old quota of 8) to exercise both character-ratio and per-sync limits.
    for fname in list(MANAGED_MEMORY_FILENAMES)[:12]:
        (bob_mem / fname).write_text("[]", encoding="utf-8")

    now = [6000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert (cm.cloudsave_dir / "memory" / "Bob" / "facts.json").is_file()

    # Rename Bob -> Bobby (preserving character_uid, NO tombstone written, matching characters_router/crud.py).
    chars2 = cm.load_characters()
    bob_payload = chars2["猫娘"].pop("Bob")
    bob_payload["昵称"] = "Bobby"
    chars2["猫娘"]["Bobby"] = bob_payload
    cm.save_characters(chars2, bypass_write_fence=True)
    shutil.move(str(bob_mem), str(Path(cm.memory_dir) / "Bobby"))

    now[0] = 6005.0
    result = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert result["deferred_deletions"] == []
    assert not (cm.cloudsave_dir / "memory" / "Bob").exists()
    assert (cm.cloudsave_dir / "memory" / "Bobby" / "facts.json").is_file()


@pytest.mark.unit
def test_cloudsave_quota_block_persists_reappeared_timer_reset(tmp_path):
    """When quota rejection aborts an export, reappeared files still persist their grace-timer reset."""
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Kira")
    mem_dir = Path(cm.memory_dir) / "Kira"
    managed = ("facts.json", "persona.json", "reflections.json")
    for fname in managed:
        (mem_dir / fname).write_text("[]", encoding="utf-8")

    now = [7000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])

    # All 3 disappear at t=7100 -> all 3 enter pending_local_deletions.
    for fname in managed:
        (mem_dir / fname).unlink()
    now[0] = 7100.0
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, max_deletes_per_sync=1, now_fn=lambda: now[0])

    # At t=7140 (past 30s grace), facts.json reappears while persona & reflections remain missing (2 > quota 1).
    (mem_dir / "facts.json").write_text("[]", encoding="utf-8")
    now[0] = 7140.0
    with pytest.raises(CloudsaveOperationError) as exc_info:
        cloudsave_runtime.export_local_cloudsave_snapshot(cm, max_deletes_per_sync=1, now_fn=lambda: now[0])
    assert exc_info.value.code == "CLOUDSAVE_DELETE_QUOTA_EXCEEDED"

    # Reconciled state on disk must clear facts.json while retaining the unexecuted expired timers.
    pending_after_block = cm.load_cloudsave_local_state().get("pending_local_deletions", {})
    assert "memory/Kira/facts.json" not in pending_after_block
    assert pending_after_block.get("memory/Kira/persona.json") == 7100.0
    assert pending_after_block.get("memory/Kira/reflections.json") == 7100.0

    # At t=7141, restore persona & reflections and delete facts.json again -> facts.json gets a fresh 30s grace!
    (mem_dir / "persona.json").write_text("[]", encoding="utf-8")
    (mem_dir / "reflections.json").write_text("[]", encoding="utf-8")
    (mem_dir / "facts.json").unlink()
    now[0] = 7141.0
    res = cloudsave_runtime.export_local_cloudsave_snapshot(cm, max_deletes_per_sync=1, now_fn=lambda: now[0])
    assert "memory/Kira/facts.json" in res["deferred_deletions"]
    assert (cm.cloudsave_dir / "memory" / "Kira" / "facts.json").is_file()


@pytest.mark.unit
def test_cloudsave_router_upload_maps_quota_exceeded_409_and_allow_bulk_delete(monkeypatch):
    """Cloudsave upload endpoint validates ``allow_bulk_delete`` strictly and maps quota blocks to HTTP 409."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers import cloudsave_router as router_mod

    captured: dict[str, object] = {}

    def _fake_export(cm, character_name, *, overwrite=False, allow_bulk_delete=False):
        captured["character_name"] = character_name
        captured["overwrite"] = overwrite
        captured["allow_bulk_delete"] = allow_bulk_delete
        if not allow_bulk_delete:
            raise CloudsaveOperationError(
                "CLOUDSAVE_DELETE_QUOTA_EXCEEDED",
                "too many deletions",
                character_name=character_name,
                details={"delete_count": 5, "max_deletes_per_sync": 2},
            )
        return {"character_name": character_name, "sequence_number": 2, "detail": None, "meta": {}}

    async def _no_enrich(payload):
        return payload

    monkeypatch.setattr(router_mod, "export_cloudsave_character_unit", _fake_export)
    monkeypatch.setattr(router_mod, "get_config_manager", lambda: SimpleNamespace(cloudsave_dir="quota"))
    monkeypatch.setattr(router_mod, "is_cloudsave_provider_available", lambda _cm: True)
    monkeypatch.setattr(router_mod, "_build_steam_autocloud_payload", lambda _cm: {})
    monkeypatch.setattr(router_mod, "_enrich_cloudsave_payload_with_workshop_status", _no_enrich)

    app = FastAPI()
    app.include_router(router_mod.router)
    client = TestClient(app)

    # Non-boolean allow_bulk_delete is rejected with HTTP 400.
    bad = client.post(
        "/api/cloudsave/character/Alice/upload",
        json={"overwrite": True, "allow_bulk_delete": "true"},
    )
    assert bad.status_code == 400

    # Quota exceeded maps to HTTP 409 with structured details.
    blocked = client.post(
        "/api/cloudsave/character/Alice/upload",
        json={"overwrite": True},
    )
    assert blocked.status_code == 409
    body = blocked.json()
    assert body["code"] == "CLOUDSAVE_DELETE_QUOTA_EXCEEDED"
    assert body["details"]["delete_count"] == 5

    # Explicit allow_bulk_delete=True passes through cleanly.
    ok = client.post(
        "/api/cloudsave/character/Alice/upload",
        json={"overwrite": True, "allow_bulk_delete": True},
    )
    assert ok.status_code == 200
    assert captured["allow_bulk_delete"] is True


@pytest.mark.unit
def test_cloudsave_grace_window_retains_character_recovery_entry_and_cleans_up_after_expiry(tmp_path):
    """When 1 of 3 untombstoned characters disappears locally, its cloud recovery entry stays restorable during grace."""
    from utils.config_manager.reserved_schema import assign_new_character_uid

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Alice")
    chars = cm.load_characters()
    for extra in ("Bob", "Cara"):
        chars["猫娘"][extra] = {"昵称": extra, "档案": f"profile {extra}"}
        assign_new_character_uid(chars["猫娘"][extra])
        mem = Path(cm.memory_dir) / extra
        mem.mkdir(parents=True, exist_ok=True)
        (mem / "facts.json").write_text(json.dumps([{"id": f"f-{extra}", "text": extra}]), encoding="utf-8")
    assign_new_character_uid(chars["猫娘"]["Alice"])
    cm.save_characters(chars, bypass_write_fence=True)

    now = [8000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert (cm.cloudsave_dir / "characters" / "Cara" / "profile.json").is_file()

    # Cara vanishes locally without a tombstone (1/3 < 0.5 character ratio breaker).
    chars2 = cm.load_characters()
    chars2["猫娘"].pop("Cara")
    cm.save_characters(chars2, bypass_write_fence=True)
    (Path(cm.memory_dir) / "Cara" / "facts.json").unlink()

    # During 30s grace window, Cara's descriptors + memory stay discoverable/restorable via single-character
    # cloudsave unit AND a full-runtime snapshot import still succeeds cleanly without catalog/bindings mismatch.
    now[0] = 8010.0
    res_grace = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert "characters/Cara/profile.json" in res_grace["deferred_deletions"]
    assert (cm.cloudsave_dir / "characters" / "Cara" / "profile.json").is_file()
    detail = cloudsave_runtime.build_cloudsave_character_detail(cm, "Cara")
    assert detail is not None
    assert detail["item"]["relation_state"] == "cloud_only"
    assert "download" in detail["item"]["available_actions"]

    import shutil

    # Verify full-runtime import succeeds during the grace window (3-way consistency preserved).
    target_cm = _make_config_manager(tmp_path / "full_import_target")
    shutil.rmtree(target_cm.cloudsave_dir, ignore_errors=True)
    shutil.copytree(cm.cloudsave_dir, target_cm.cloudsave_dir)
    cloudsave_runtime.import_local_cloudsave_snapshot(target_cm)
    assert set((target_cm.load_characters().get("猫娘") or {}).keys()) == {"Alice", "Bob"}
    assert not (Path(target_cm.memory_dir) / "Cara").exists()

    # And single-character cloudsave download restores Cara + Cara's deferred facts.json completely.
    cloudsave_runtime.import_cloudsave_character_unit(target_cm, "Cara", overwrite=True)
    assert "Cara" in (target_cm.load_characters().get("猫娘") or {})
    assert json.loads((Path(target_cm.memory_dir) / "Cara" / "facts.json").read_text(encoding="utf-8"))[0]["id"] == "f-Cara"

    # After 30s grace expires, Cara's descriptors and memory files are cleaned up together.
    now[0] = 8050.0
    res_expired = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert res_expired["deferred_deletions"] == []
    assert not (cm.cloudsave_dir / "characters" / "Cara" / "profile.json").exists()
    assert not (cm.cloudsave_dir / "memory" / "Cara" / "facts.json").exists()
    assert cloudsave_runtime.build_cloudsave_character_detail(cm, "Cara") is None


@pytest.mark.unit
def test_cloudsave_rename_does_not_exempt_missing_memory_file(tmp_path):
    """Renaming a character only exempts cloud memory files that exist under the new name; missing ones stay in grace."""
    import shutil
    from utils.config_manager.reserved_schema import assign_new_character_uid

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Alice")
    chars = cm.load_characters()
    chars["猫娘"]["Bob"] = {"昵称": "Bob", "档案": "friend"}
    assign_new_character_uid(chars["猫娘"]["Alice"])
    assign_new_character_uid(chars["猫娘"]["Bob"])
    cm.save_characters(chars, bypass_write_fence=True)

    bob_mem = Path(cm.memory_dir) / "Bob"
    bob_mem.mkdir(parents=True, exist_ok=True)
    (bob_mem / "facts.json").write_text(json.dumps([{"id": "f1", "text": "precious"}]), encoding="utf-8")
    (bob_mem / "persona.json").write_text(json.dumps({"master": {"facts": []}}), encoding="utf-8")

    now = [9000.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])

    # Locally Bob's facts.json goes missing BEFORE renaming Bob -> Bobby.
    (bob_mem / "facts.json").unlink()
    chars2 = cm.load_characters()
    bob_payload = chars2["猫娘"].pop("Bob")
    bob_payload["昵称"] = "Bobby"
    chars2["猫娘"]["Bobby"] = bob_payload
    cm.save_characters(chars2, bypass_write_fence=True)
    shutil.move(str(bob_mem), str(Path(cm.memory_dir) / "Bobby"))

    now[0] = 9005.0
    res = cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    # persona.json moved cleanly to Bobby -> Bob's old persona.json is deleted immediately.
    assert not (cm.cloudsave_dir / "memory" / "Bob" / "persona.json").exists()
    assert (cm.cloudsave_dir / "memory" / "Bobby" / "persona.json").is_file()
    # facts.json was missing under Bobby -> Bob's cloud copy + recovery entry stay protected for 30s grace.
    assert "memory/Bob/facts.json" in res["deferred_deletions"]
    assert (cm.cloudsave_dir / "memory" / "Bob" / "facts.json").is_file()
    assert (cm.cloudsave_dir / "characters" / "Bob" / "profile.json").is_file()

    # Full-runtime snapshot import succeeds cleanly during the grace window (catalog/bindings match profiles),
    # and Bob remains recoverable via single-character cloudsave download until grace expires.
    target_cm = _make_config_manager(tmp_path / "rename_full_import_target")
    shutil.rmtree(target_cm.cloudsave_dir, ignore_errors=True)
    shutil.copytree(cm.cloudsave_dir, target_cm.cloudsave_dir)
    cloudsave_runtime.import_local_cloudsave_snapshot(target_cm)
    assert set((target_cm.load_characters().get("猫娘") or {}).keys()) == {"Alice", "Bobby"}
    assert cloudsave_runtime.build_cloudsave_character_detail(target_cm, "Bob") is not None
    cloudsave_runtime.import_cloudsave_character_unit(target_cm, "Bob", overwrite=True)
    assert json.loads((Path(target_cm.memory_dir) / "Bob" / "facts.json").read_text(encoding="utf-8"))[0]["id"] == "f1"


@pytest.mark.unit
def test_cloudsave_grace_window_then_other_character_upload_keeps_collection_import_consistent(tmp_path):
    """Full export entering grace -> single-character upload of another character -> snapshot import stays consistent."""
    import shutil
    from utils.config_manager.reserved_schema import assign_new_character_uid

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Alice")
    chars = cm.load_characters()
    for extra in ("Bob", "Cara"):
        chars["猫娘"][extra] = {"昵称": extra, "档案": f"profile {extra}"}
        assign_new_character_uid(chars["猫娘"][extra])
        mem = Path(cm.memory_dir) / extra
        mem.mkdir(parents=True, exist_ok=True)
        (mem / "facts.json").write_text(json.dumps([{"id": f"f-{extra}", "text": extra}]), encoding="utf-8")
    assign_new_character_uid(chars["猫娘"]["Alice"])
    cm.save_characters(chars, bypass_write_fence=True)

    now = [9500.0]
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])

    # Cara vanishes locally without tombstone -> full export puts Cara into grace (removes top-level bindings/Cara.json).
    chars2 = cm.load_characters()
    chars2["猫娘"].pop("Cara")
    cm.save_characters(chars2, bypass_write_fence=True)
    (Path(cm.memory_dir) / "Cara" / "facts.json").unlink()
    now[0] = 9510.0
    cloudsave_runtime.export_local_cloudsave_snapshot(cm, now_fn=lambda: now[0])
    assert not (cm.cloudsave_bindings_dir / "Cara.json").exists()
    assert (cm.cloudsave_dir / "characters" / "Cara" / "profile.json").is_file()

    # Single-character upload of Alice builds character_collection.json including Cara; bindings/Cara.json must stay aligned.
    cloudsave_runtime.export_cloudsave_character_unit(cm, "Alice", overwrite=True, now_fn=lambda: now[0])
    assert (cm.cloudsave_bindings_dir / "Cara.json").is_file()

    # Importing that character_collection snapshot into a fresh client must succeed cleanly with Cara intact.
    target_cm = _make_config_manager(tmp_path / "collection_import_target")
    shutil.rmtree(target_cm.cloudsave_dir, ignore_errors=True)
    shutil.copytree(cm.cloudsave_dir, target_cm.cloudsave_dir)
    cloudsave_runtime.import_local_cloudsave_snapshot(target_cm)
    assert {"Alice", "Bob", "Cara"} <= set((target_cm.load_characters().get("猫娘") or {}).keys())
    assert json.loads((Path(target_cm.memory_dir) / "Cara" / "facts.json").read_text(encoding="utf-8"))[0]["id"] == "f-Cara"
