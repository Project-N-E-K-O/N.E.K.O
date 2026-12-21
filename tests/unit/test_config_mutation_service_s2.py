"""Unit and contract tests for Wave 2 ConfigMutationService Slice 2 delegations."""

from __future__ import annotations

import ast
import asyncio
import gc
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.fake_clock import patch_module_clock
from utils.cloudsave_runtime import MaintenanceModeError
from utils.config_manager import (
    ConfigManager,
    RetryMutationOutcome,
    create_fork_safe_lock,
    create_fork_safe_rlock,
    get_mutation_service,
    imported_voices,
    mutation_service,
    read_cache,
)

pytestmark = pytest.mark.unit


def _make_light_manager(tmp_path: Path) -> ConfigManager:
    """Create a bare ConfigManager via __new__ without triggering user-root migration."""
    cm = ConfigManager.__new__(ConfigManager)
    cm.docs_dir = tmp_path
    cm.app_docs_dir = tmp_path
    cm.anchor_root = tmp_path / "anchor"
    cm.config_dir = tmp_path / "config"
    cm.project_config_dir = tmp_path / "project_config"
    cm.memory_dir = tmp_path / "memory"
    cm.workshop_dir = tmp_path / "workshop"
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    cm.project_config_dir.mkdir(parents=True, exist_ok=True)
    cm.memory_dir.mkdir(parents=True, exist_ok=True)
    cm.load_root_state = lambda: {"mode": "normal"}
    return cm


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Fork-safe tracked manager/per-file locks
# ---------------------------------------------------------------------------


def test_characters_and_per_file_locks_are_fork_safe_and_reset_in_place(tmp_path):
    """Tracked _ForkSafeLock/_ForkSafeRLock instances reset in-place on POSIX fork."""
    cm = _make_light_manager(tmp_path)
    svc = get_mutation_service(cm)

    reload_lock = svc.characters_reload_lock()
    cache_lock = svc.characters_cache_lock()
    file_lock = svc.json_file_lock("fork_s2_probe.json")

    assert isinstance(reload_lock, mutation_service._ForkSafeRLock)
    assert isinstance(cache_lock, mutation_service._ForkSafeLock)
    assert isinstance(file_lock, mutation_service._ForkSafeLock)
    assert cm._characters_reload_lock is reload_lock
    assert cm._characters_cache_lock is cache_lock

    old_reload_raw = reload_lock._lock
    old_cache_raw = cache_lock._lock
    old_file_raw = file_lock._lock

    # Simulate another (parent) thread holding all three locks across os.fork().
    parent_holding = threading.Event()
    release_parent = threading.Event()

    def _parent_holder() -> None:
        old_reload_raw.acquire()
        old_cache_raw.acquire()
        old_file_raw.acquire()
        try:
            parent_holding.set()
            release_parent.wait(timeout=5)
        finally:
            old_file_raw.release()
            old_cache_raw.release()
            old_reload_raw.release()

    t = threading.Thread(target=_parent_holder)
    t.start()
    try:
        assert parent_holding.wait(timeout=5)
        mutation_service._reset_mutation_locks_after_fork()

        # Wrapper identities stay intact while OS locks are replaced in-place.
        assert svc.characters_reload_lock() is reload_lock
        assert svc.characters_cache_lock() is cache_lock
        assert reload_lock._lock is not old_reload_raw
        assert cache_lock._lock is not old_cache_raw
        assert file_lock._lock is not old_file_raw

        # Forked child acquires every lock immediately without deadlocking.
        assert reload_lock.acquire(blocking=False) is True
        reload_lock.release()
        assert cache_lock.acquire(blocking=False) is True
        cache_lock.release()
        assert file_lock.acquire(blocking=False) is True
        file_lock.release()
    finally:
        release_parent.set()
        t.join(timeout=5)
        assert not t.is_alive()

    # Forking thread holding a tracked RLock reentrantly preserves hold depth.
    with reload_lock:
        with reload_lock:
            mutation_service._reset_mutation_locks_after_fork()
            assert reload_lock._depth == 2
        assert reload_lock._depth == 1
    assert reload_lock._depth == 0
    assert reload_lock._owner_tid is None

    # WeakSet tracking must not retain dead locks after garbage collection.
    ephemeral_lock = create_fork_safe_lock()
    ephemeral_rlock = create_fork_safe_rlock()
    assert ephemeral_lock in mutation_service._TRACKED_FORK_SAFE_LOCKS
    assert ephemeral_rlock in mutation_service._TRACKED_FORK_SAFE_LOCKS
    ephemeral_ids = {id(ephemeral_lock), id(ephemeral_rlock)}
    del ephemeral_lock, ephemeral_rlock
    gc.collect()
    assert not (ephemeral_ids & {id(item) for item in list(mutation_service._TRACKED_FORK_SAFE_LOCKS)})


def test_storage_roots_init_creates_fork_safe_character_locks(tmp_path, monkeypatch):
    """Real ConfigManager instances initialize characters locks as _ForkSafe* wrappers."""
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda *_: tmp_path)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda *_: [tmp_path])
    monkeypatch.setattr(ConfigManager, "get_legacy_app_root_candidates", lambda *_: [])
    monkeypatch.setattr(ConfigManager, "_get_project_root", lambda *_: tmp_path)

    cm = ConfigManager("N.E.K.O")
    assert isinstance(cm._characters_reload_lock, mutation_service._ForkSafeRLock)
    assert isinstance(cm._characters_cache_lock, mutation_service._ForkSafeLock)
    assert cm.mutation_service.characters_reload_lock() is cm._characters_reload_lock
    assert cm.mutation_service.characters_cache_lock() is cm._characters_cache_lock


# ---------------------------------------------------------------------------
# core_config.py Slice 2 delegations and async migration duals
# ---------------------------------------------------------------------------


def test_migrate_retired_subscription_models_delegates_retry_and_preserves_fields(tmp_path, monkeypatch):
    """Transient OSError retries via ConfigMutationService; FileLockTimeout and bad JSON abort at once."""
    from filelock import FileLock, Timeout as FileLockTimeout
    from utils.config_manager import core_config as core_config_mod
    from utils.subscriptions.store import SubscriptionStore

    cm = _make_light_manager(tmp_path)
    subs_path = cm.local_state_dir / "subscriptions.json"
    subs_path.parent.mkdir(parents=True, exist_ok=True)
    initial_doc = {
        "version": 1,
        "extra_note": "keep-me",
        "plans": {
            "bailian_coding_plan": {
                "enabled": True,
                "api_key": "sk-test",
                "region": "cn",
                "tiers": {"conversation": "qwen3.5-plus", "memory": "glm-5"},
            }
        },
    }
    subs_path.write_text(json.dumps(initial_doc, ensure_ascii=False), encoding="utf-8")

    sleeps: list[float] = []
    patch_module_clock(monkeypatch, core_config_mod, sleep=sleeps.append)

    real_write = SubscriptionStore._write
    attempts = 0

    def _flaky_write(self, value):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError(5, "sharing violation")
        return real_write(self, value)

    monkeypatch.setattr(SubscriptionStore, "_write", _flaky_write)

    assert cm._migrate_retired_subscription_models() is True
    assert attempts == 3
    assert len(sleeps) == 2
    saved = _read_json(subs_path)
    assert saved["extra_note"] == "keep-me"
    assert saved["plans"]["bailian_coding_plan"]["tiers"]["conversation"] == "qwen3.7-plus"
    assert saved["plans"]["bailian_coding_plan"]["tiers"]["memory"] == "glm-5"

    # FileLockTimeout must abort immediately with zero sleep retries.
    subs_path.write_text(json.dumps(initial_doc, ensure_ascii=False), encoding="utf-8")
    read_cache.invalidate(subs_path)
    sleeps.clear()
    lock_calls = 0

    def _locked_out(self, *args, **kwargs):
        nonlocal lock_calls
        lock_calls += 1
        raise FileLockTimeout(self.lock_file)

    monkeypatch.setattr(FileLock, "acquire", _locked_out)
    assert cm._migrate_retired_subscription_models() is False
    assert lock_calls == 1
    assert sleeps == []


def test_mutate_locked_json_file_with_retry_handles_abort_and_non_os_errors(tmp_path):
    """mutate_locked_json_file_with_retry retries OSError only and aborts on configured exceptions."""
    cm = _make_light_manager(tmp_path)
    path = tmp_path / "ext.json"
    path.write_text(json.dumps({"v": 1}), encoding="utf-8")

    lock = create_fork_safe_lock()
    aborted: list[Exception] = []
    errors: list[Exception] = []
    sleeps: list[float] = []

    # Missing file triggers abort_exceptions without retry.
    missing_outcome = cm.mutation_service.mutate_locked_json_file_with_retry(
        tmp_path / "missing.json",
        lambda doc: (True, doc),
        lock=lock,
        writer=lambda _doc: None,
        attempts=3,
        sleep_fn=sleeps.append,
        abort_exceptions=(FileNotFoundError,),
        on_abort=aborted.append,
    )
    assert missing_outcome == RetryMutationOutcome(False)
    assert len(aborted) == 1
    assert sleeps == []

    # Corrupt JSON triggers on_error without retry.
    path.write_text("{corrupt", encoding="utf-8")
    corrupt_outcome = cm.mutation_service.mutate_locked_json_file_with_retry(
        path,
        lambda doc: (True, doc),
        lock=lock,
        writer=lambda _doc: None,
        attempts=3,
        sleep_fn=sleeps.append,
        on_error=errors.append,
    )
    assert corrupt_outcome == RetryMutationOutcome(False)
    assert len(errors) == 1
    assert sleeps == []


def test_strict_get_core_config_uses_mutation_service_json_read_lock(tmp_path):
    """get_core_config(strict=True) serializes behind core_config.json updates and rejects nested reads."""
    cm = _make_light_manager(tmp_path)
    core_path = cm.config_dir / "core_config.json"
    core_path.write_text(json.dumps({"coreApi": "qwen", "openclawTimeout": 12}), encoding="utf-8")

    entered = threading.Event()
    release = threading.Event()

    def _slow_update(cfg):
        entered.set()
        assert release.wait(timeout=5)
        cfg["openclawTimeout"] = 45

    writer = threading.Thread(target=cm.update_json_config, args=("core_config.json", _slow_update))
    writer.start()
    seen: list[float] = []
    try:
        assert entered.wait(timeout=5)
        reader = threading.Thread(target=lambda: seen.append(cm.get_core_config(strict=True)["OPENCLAW_TIMEOUT"]))
        reader.start()
        reader.join(timeout=0.15)
        assert reader.is_alive(), "strict read bypassed core_config.json mutation lock"
    finally:
        release.set()
        writer.join(timeout=5)
    reader.join(timeout=5)
    assert seen == [45.0]

    # Nested strict read from inside a core_config.json mutator must fail fast.
    with pytest.raises(RuntimeError, match="snapshot read"):
        cm.update_json_config("core_config.json", lambda _cfg: cm.get_core_config(strict=True))


@pytest.mark.asyncio
async def test_core_config_async_migration_duals_run_off_loop_and_shield_cancel(tmp_path):
    """amigrate_* duals offload work, honor monkeypatches, and shield cancellation."""
    cm = _make_light_manager(tmp_path)
    core_path = cm.config_dir / "core_config.json"
    core_path.write_text(
        json.dumps({
            "openclawUrl": "http://127.0.0.1:8089",
            "summaryModel": "legacy-summary",
            "decisionModelProvider": "custom",
            "decisionModelId": "decision-model-preview",
        }),
        encoding="utf-8",
    )

    loop_tid = threading.get_ident()
    observed_tids: list[int] = []

    orig_openclaw = cm.migrate_openclaw_url_port
    orig_tiers = cm.migrate_renamed_tiers
    orig_retired = cm.migrate_retired_model_ids

    def _wrap(fn):
        def _inner():
            observed_tids.append(threading.get_ident())
            return fn()
        return _inner

    cm.migrate_openclaw_url_port = _wrap(orig_openclaw)
    cm.migrate_renamed_tiers = _wrap(orig_tiers)
    cm.migrate_retired_model_ids = _wrap(orig_retired)

    assert await cm.amigrate_openclaw_url_port() is True
    assert await cm.amigrate_renamed_tiers() is True
    assert await cm.amigrate_retired_model_ids() is True
    assert len(observed_tids) == 3
    assert all(tid != loop_tid for tid in observed_tids)

    saved = _read_json(core_path)
    assert saved["openclawUrl"] == "http://127.0.0.1:8088"
    assert saved["decisionModelId"] == "decision-model"

    # Cancellation shielding: caller waits for in-flight migration write before unwinding.
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def _slow_migration():
        entered.set()
        assert release.wait(timeout=5)
        finished.set()
        return True

    cm.migrate_openclaw_url_port = _slow_migration
    task = asyncio.create_task(cm.amigrate_openclaw_url_port())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done(), "cancelled amigrate_* unwound before worker settled"
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert finished.is_set()


# ---------------------------------------------------------------------------
# characters.py Slice 2 delegations (backfill, bare __new__, repair, seed_cache)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_backfill_character_uids_serializes_with_save_characters_and_async_dual(tmp_path):
    """backfill_character_uids holds characters_reload_lock across raw read->save and has shielded async dual."""
    cm = _make_light_manager(tmp_path)
    char_path = cm.config_dir / "characters.json"
    char_path.write_text(
        json.dumps({"当前猫娘": "小八", "猫娘": {"小八": {"昵称": "小八"}}}, ensure_ascii=False),
        encoding="utf-8",
    )

    entered = threading.Event()
    release = threading.Event()
    orig_save = cm.save_characters
    save_calls = 0

    def _parked_first_save(data, character_json_path=None, **kwargs):
        nonlocal save_calls
        save_calls += 1
        if save_calls == 1:
            with cm.mutation_service.characters_reload_lock():
                entered.set()
                assert release.wait(timeout=5)
                return orig_save(data, character_json_path=character_json_path, **kwargs)
        return orig_save(data, character_json_path=character_json_path, **kwargs)

    cm.save_characters = _parked_first_save

    # First writer adds a second character while holding characters_reload_lock.
    writer = threading.Thread(
        target=cm.save_characters,
        args=({"当前猫娘": "小八", "猫娘": {"小八": {"昵称": "小八"}, "新猫娘": {"昵称": "新猫娘"}}},),
    )
    writer.start()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        backfill_task = asyncio.create_task(cm.abackfill_character_uids())
        await asyncio.sleep(0.08)
        assert not backfill_task.done(), "backfill_character_uids did not wait for characters_reload_lock"
    finally:
        release.set()
        writer.join(timeout=5)

    assert await asyncio.wait_for(backfill_task, timeout=5) is True
    persisted = _read_json(char_path)
    assert set(persisted["猫娘"].keys()) == {"小八", "新猫娘"}
    assert persisted["猫娘"]["小八"]["_reserved"]["character_uid"]
    assert persisted["猫娘"]["新猫娘"]["_reserved"]["character_uid"]

    # Second run is a no-op and writes nothing.
    cm.save_characters = orig_save
    assert await cm.abackfill_character_uids() is False


def test_load_characters_and_get_character_data_work_on_bare_new_manager(tmp_path):
    """Bare __new__ managers resolve character locks and dirty-cache fallbacks via ConfigMutationService."""
    cm = _make_light_manager(tmp_path)
    char_path = cm.config_dir / "characters.json"
    char_path.write_text(
        json.dumps(
            {
                "当前猫娘": "不存在的角色",
                "主人": {"档案名": "测试主人"},
                "猫娘": {"小八": {"昵称": "小八"}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # First load under maintenance mode triggers migration failure -> mark_characters_cache_dirty.
    cm.load_root_state = lambda: {"mode": "maintenance_readonly"}
    loaded = cm.load_characters()
    assert loaded["猫娘"]["小八"]["_reserved"]["character_id"]
    assert cm._characters_dirty is True
    assert isinstance(cm._characters_reload_lock, mutation_service._ForkSafeRLock)
    assert isinstance(cm._characters_cache_lock, mutation_service._ForkSafeLock)

    # get_character_data repairs invalid 当前猫娘 in-memory when save_characters fails under fence.
    _, her_name, *_ = cm.get_character_data()
    assert her_name == "小八"
    assert cm._characters_cache["当前猫娘"] == "小八"
    assert cm._characters_dirty is True

    # Lifting maintenance mode allows authoritative reload + clean persistence.
    cm.load_root_state = lambda: {"mode": "normal"}
    authoritative = cm.load_characters(require_authoritative=True)
    assert authoritative["猫娘"]["小八"]["_reserved"]["character_id"]
    assert cm._characters_dirty is False
    assert _read_json(char_path)["猫娘"]["小八"]["_reserved"]["character_id"]


@pytest.mark.asyncio
async def test_repair_invalid_page_current_sync_and_async_duals(tmp_path):
    """repair_invalid_page_current and arepair_invalid_page_current share one locked repair path."""
    cm = _make_light_manager(tmp_path)
    char_path = cm.config_dir / "characters.json"
    cid = "character_" + "a" * 32
    payload = {
        "当前猫娘": "已删除",
        "猫娘": {"小八": {"_reserved": {"character_id": cid}}},
    }
    char_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    # Sync dual repairs pointer without priming full cache.
    assert cm.repair_invalid_page_current() == "小八"
    assert _read_json(char_path)["当前猫娘"] == "小八"
    assert getattr(cm, "_characters_cache", None) is None

    # Async dual runs off the event loop and honors sync method monkeypatch.
    char_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    loop_tid = threading.get_ident()
    observed: list[int] = []
    orig_repair = cm.repair_invalid_page_current

    def _spy_repair():
        observed.append(threading.get_ident())
        return orig_repair()

    cm.repair_invalid_page_current = _spy_repair
    assert await cm.arepair_invalid_page_current() == "小八"
    assert len(observed) == 1 and observed[0] != loop_tid


@pytest.mark.asyncio
async def test_asave_characters_forwards_seed_cache_false_and_keeps_legacy_compat(tmp_path):
    """asave_characters forwards seed_cache=False while keeping 3-arg save_characters mocks working."""
    cm = _make_light_manager(tmp_path)
    char_path = str(cm.config_dir / "characters.json")
    await cm.asave_characters(
        {"当前猫娘": "小八", "猫娘": {"小八": {"昵称": "小八"}}},
        char_path,
        seed_cache=False,
    )
    assert _read_json(Path(char_path))["当前猫娘"] == "小八"
    assert getattr(cm, "_characters_cache", None) is None

    # Legacy 3-arg monkeypatch without seed_cache parameter still works for default seed_cache=True.
    seen: list[tuple] = []

    def _legacy_save(data, character_json_path=None, *, bypass_write_fence=False):
        seen.append((data["当前猫娘"], character_json_path, bypass_write_fence))

    cm.save_characters = _legacy_save
    await cm.asave_characters({"当前猫娘": "旧桩", "猫娘": {}}, char_path, bypass_write_fence=True)
    assert seen == [("旧桩", char_path, True)]


# ---------------------------------------------------------------------------
# voice_storage.py & imported_voices.py Slice 2 delegations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cleanup_invalid_voice_ids_delegates_to_mutate_characters_and_async_dual(tmp_path):
    """cleanup_invalid_voice_ids serializes via ConfigMutationService.mutate_characters and exposes async dual."""
    cm = _make_light_manager(tmp_path)
    cm._region_verdict_is_provisional = lambda *_a: False
    cm.get_core_config = lambda: {"CORE_API_TYPE": "qwen", "ENABLE_CUSTOM_API": False}
    cm.validate_voice_id = lambda vid: vid == "valid-voice"

    char_path = cm.config_dir / "characters.json"
    char_path.write_text(
        json.dumps(
            {
                "当前猫娘": "小八",
                "猫娘": {
                    "小八": {"_reserved": {"voice_id": "stale-voice", "character_id": "character_" + "1" * 32}},
                    "小九": {"_reserved": {"voice_id": "valid-voice", "character_id": "character_" + "2" * 32}},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    mutate_calls = 0
    orig_mutate = cm.mutation_service.mutate_characters

    def _spy_mutate(*args, **kwargs):
        nonlocal mutate_calls
        mutate_calls += 1
        return orig_mutate(*args, **kwargs)

    cm.mutation_service.mutate_characters = _spy_mutate

    loop_tid = threading.get_ident()
    observed_tids: list[int] = []
    orig_cleanup = cm.cleanup_invalid_voice_ids

    def _spy_cleanup():
        observed_tids.append(threading.get_ident())
        return orig_cleanup()

    cm.cleanup_invalid_voice_ids = _spy_cleanup
    cleaned, legacy = await cm.acleanup_invalid_voice_ids()

    assert cleaned == 1
    assert legacy == []
    assert mutate_calls == 1
    assert len(observed_tids) == 1 and observed_tids[0] != loop_tid
    persisted = _read_json(char_path)
    assert persisted["猫娘"]["小八"]["_reserved"]["voice_id"] == ""
    assert persisted["猫娘"]["小九"]["_reserved"]["voice_id"] == "valid-voice"

    # Subsequent cleanup is a no-op and does not rewrite characters.json.
    cm.save_characters = lambda *a, **k: pytest.fail("no-op cleanup must not save")
    assert cm.cleanup_invalid_voice_ids() == (0, [])


@pytest.mark.asyncio
async def test_imported_voice_mutations_delegate_to_mutation_service_and_async_duals(tmp_path, monkeypatch):
    """All four imported_voices RMW methods delegate to mutate_voice_storage and run async duals off-loop."""
    cm = _make_light_manager(tmp_path)
    voice_path = cm.config_dir / "voice_storage.json"
    voice_path.write_text(json.dumps({}), encoding="utf-8")
    cm._current_imported_scope = lambda provider, voice_data=None: "scope-1"

    mutate_calls = 0
    orig_mutate = cm.mutation_service.mutate_voice_storage

    def _spy_mutate(mutator):
        nonlocal mutate_calls
        mutate_calls += 1
        return orig_mutate(mutator)

    cm.mutation_service.mutate_voice_storage = _spy_mutate

    # 1. aimport_remote_voice -> import_remote_voice -> mutate_voice_storage
    local_ref, record, created = await cm.aimport_remote_voice(
        "scope-1", "minimax", "remote-1", {"display_name": "Voice A"},
    )
    assert created is True
    assert record["display_name"] == "Voice A"
    assert mutate_calls == 1

    # Duplicate import returns created=False without rewriting disk.
    with patch.object(cm, "save_voice_storage", side_effect=AssertionError("duplicate import must not save")):
        dup_ref, _, dup_created = await cm.aimport_remote_voice(
            "scope-1", "minimax", "remote-1", {"display_name": "Voice A"},
        )
    assert dup_ref == local_ref
    assert dup_created is False
    assert mutate_calls == 2

    # 2. aupdate_imported_voice -> update_imported_voice -> mutate_voice_storage
    updated = await cm.aupdate_imported_voice(
        local_ref,
        "scope-1",
        {
            "display_name": "Voice B",
            "overwrite_operation_id": "op-1",
            "overwrite_submission_phase": "prepared",
            "overwrite_status": "processing",
        },
        expected_record_revision=0,
        return_receipt=True,
    )
    assert updated.applied is True
    assert updated.record["_record_revision"] == 1
    assert mutate_calls == 3

    # 3. atransition_imported_voice_overwrite -> transition_imported_voice_overwrite -> mutate_voice_storage
    transitioned = await cm.atransition_imported_voice_overwrite(
        local_ref,
        "scope-1",
        action="recover",
        expected_operation_id="op-1",
        expected_record_revision=1,
    )
    assert transitioned.applied is True
    assert transitioned.record["overwrite_status"] == "failed"
    assert transitioned.record["_record_revision"] == 2
    assert mutate_calls == 4

    # 4. adelete_imported_voice -> delete_imported_voice -> mutate_voice_storage
    assert await cm.adelete_imported_voice(local_ref) is True
    assert mutate_calls == 5
    assert _read_json(voice_path)["__REMOTE_VOICES__scope-1"] == {}

    # Maintenance fence prevents writes and rolls back cleanly without corrupting disk.
    voice_path.write_text(json.dumps({"existing": {"v": {"name": "keep"}}}), encoding="utf-8")
    before = voice_path.read_bytes()
    cm.load_root_state = lambda: {"mode": "maintenance_readonly"}
    with pytest.raises(MaintenanceModeError):
        cm.import_remote_voice("scope-1", "minimax", "remote-2", {"display_name": "Blocked"})
    assert voice_path.read_bytes() == before

    # Monkeypatching imported_voices.VOICE_STORAGE_LOCK still intercepts decorated mutations.
    trace: list[str] = []

    class _LockSpy:
        def __enter__(self):
            trace.append("enter")
            return self

        def __exit__(self, *_a):
            trace.append("exit")
            return False

    monkeypatch.setattr(imported_voices, "VOICE_STORAGE_LOCK", _LockSpy())
    assert cm.delete_imported_voice("voice_nonexistent") is False
    assert trace == ["enter", "exit"]


@pytest.mark.asyncio
async def test_voice_storage_async_duals_route_through_mutation_service_run_async(tmp_path):
    """VoiceStorageMixin async duals execute off-loop through ConfigMutationService.run_async."""
    cm = _make_light_manager(tmp_path)
    (cm.config_dir / "voice_storage.json").write_text(json.dumps({}), encoding="utf-8")
    cm._current_voice_storage_key = lambda: "api-key-current"
    cm._get_cosyvoice_storage_keys = lambda *_a, **_k: []

    loop_tid = threading.get_ident()
    run_async_calls: list[str] = []
    worker_tids: list[int] = []
    orig_run_async = cm.mutation_service.run_async

    async def _spy_run_async(func, *args, **kwargs):
        run_async_calls.append(getattr(func, "__name__", ""))

        def _wrapped(*inner_args, **inner_kwargs):
            worker_tids.append(threading.get_ident())
            return func(*inner_args, **inner_kwargs)

        return await orig_run_async(_wrapped, *args, **kwargs)

    cm.mutation_service.run_async = _spy_run_async

    await cm.asave_voice_for_current_api("v-cur", {"name": "Current"})
    await cm.asave_voice_for_api_key("api-key-other", "v-other", {"name": "Other"})
    assert await cm.adelete_voice_for_current_api("v-cur") is True

    assert run_async_calls == [
        "save_voice_for_current_api",
        "save_voice_for_api_key",
        "delete_voice_for_current_api",
    ]
    assert all(tid != loop_tid for tid in worker_tids)
    stored = _read_json(cm.config_dir / "voice_storage.json")
    assert stored["api-key-current"] == {}
    assert "v-other" in stored["api-key-other"]


# ---------------------------------------------------------------------------
# storage_roots.py _save_json_file delegation & Slice 2 structural contracts
# ---------------------------------------------------------------------------


def test_save_json_file_delegates_to_write_json_atomic_and_invalidates_cache(tmp_path, monkeypatch):
    """_save_json_file routes through ConfigMutationService.write_json_atomic and honors module writer patch."""
    from utils.config_manager import storage_roots as storage_roots_mod

    cm = _make_light_manager(tmp_path)
    state_path = tmp_path / "local_state.json"
    state_path.write_text(json.dumps({"v": 1}), encoding="utf-8")
    assert json.loads(read_cache.read_text(state_path)) == {"v": 1}

    invalidated: list[Path] = []
    real_invalidate = read_cache.invalidate
    monkeypatch.setattr(
        read_cache,
        "invalidate",
        lambda target: (invalidated.append(Path(target)), real_invalidate(target))[1],
    )

    cm._save_json_file(state_path, {"v": 2})
    assert invalidated == [state_path]
    assert json.loads(read_cache.read_text(state_path)) == {"v": 2}

    # Monkeypatching storage_roots.atomic_write_json still intercepts _save_json_file.
    intercepted: list[tuple[Path, dict]] = []
    monkeypatch.setattr(
        storage_roots_mod,
        "atomic_write_json",
        lambda p, d, **_kw: intercepted.append((Path(p), dict(d))),
    )
    cm._save_json_file(state_path, {"v": 3})
    assert intercepted == [(state_path, {"v": 3})]


def test_slice2_modules_delegate_character_locks_and_async_duals_via_mutation_service():
    """Structural contract: Slice 2 modules route character locks and async mutations through ConfigMutationService."""
    pkg_dir = Path(mutation_service.__file__).resolve().parent

    # 1. characters.py must not touch self._characters_{reload,cache}_lock directly in with-statements.
    chars_tree = ast.parse((pkg_dir / "characters.py").read_bytes())
    direct_lock_withs = [
        node.lineno
        for node in ast.walk(chars_tree)
        if isinstance(node, ast.With)
        for item in node.items
        if isinstance(item.context_expr, ast.Attribute)
        and isinstance(item.context_expr.value, ast.Name)
        and item.context_expr.value.id == "self"
        and item.context_expr.attr in ("_characters_reload_lock", "_characters_cache_lock")
    ]
    assert direct_lock_withs == []

    # 2. Slice 2 mixins must not call run_async_mutation directly; they route through get_mutation_service(self).
    for filename in ("core_config.py", "characters.py", "voice_storage.py", "imported_voices.py"):
        tree = ast.parse((pkg_dir / filename).read_bytes())
        direct_calls = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == "run_async_mutation")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "run_async_mutation")
            )
        ]
        assert direct_calls == [], f"{filename} still calls run_async_mutation directly at {direct_calls}"
