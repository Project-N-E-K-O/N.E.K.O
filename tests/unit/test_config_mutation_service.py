"""Unit and contract tests for ``utils.config_manager.mutation_service``."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from utils.cloudsave_runtime import MaintenanceModeError
from utils.config_manager import (
    ConfigManager,
    ConfigMutationService,
    RetryMutationOutcome,
    asave_json_config,
    asave_workshop_config,
    get_mutation_service,
    imported_voices,
    json_update,
    mutation_service,
    read_cache,
    run_async_mutation,
)
from utils.config_manager.characters import CharactersMixin
from utils.config_manager.storage_roots import StorageRootsMixin
from utils.config_manager.voice_storage import VoiceStorageMixin
from utils.config_manager.workshop import WorkshopMixin

pytestmark = pytest.mark.unit


def _make_light_manager(tmp_path: Path) -> ConfigManager:
    """Create a bare ConfigManager via __new__ without triggering user-root migration."""
    cm = ConfigManager.__new__(ConfigManager)
    cm.docs_dir = tmp_path
    cm.app_docs_dir = tmp_path
    cm.anchor_root = tmp_path / "anchor"
    cm.config_dir = tmp_path / "config"
    cm.project_config_dir = tmp_path / "project_config"
    cm.workshop_dir = tmp_path / "workshop"
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    cm.project_config_dir.mkdir(parents=True, exist_ok=True)
    cm.load_root_state = lambda: {"mode": "normal"}
    return cm


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Lazy initialization, facade identity, and shared lock contracts
# ---------------------------------------------------------------------------


def test_get_mutation_service_is_lazy_and_thread_safe_on_bare_new_instances(tmp_path):
    """Concurrent calls on a __new__ instance must attach one shared service."""
    bare = StorageRootsMixin.__new__(StorageRootsMixin)
    bare.config_dir = tmp_path
    barrier = threading.Barrier(8)
    seen: list[ConfigMutationService] = []

    def _grab():
        barrier.wait(timeout=5)
        seen.append(bare.mutation_service)

    threads = [threading.Thread(target=_grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert len(seen) == 8
    assert len({id(svc) for svc in seen}) == 1
    assert seen[0] is get_mutation_service(bare)
    assert seen[0].manager is bare


def test_json_update_and_imported_voices_share_exact_lock_primitives():
    """Facade modules must share identical lock objects with mutation_service."""
    assert json_update._LOCKS is mutation_service._JSON_FILE_LOCKS
    assert json_update._LOCKS_GUARD is mutation_service._JSON_FILE_LOCKS_GUARD
    assert json_update._held is mutation_service._HELD_JSON_FILES
    assert imported_voices.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
    assert mutation_service.get_voice_storage_lock() is mutation_service.VOICE_STORAGE_LOCK

    # VOICE_STORAGE_LOCK must be reentrant on the same thread and exclusive across threads.
    cross_thread_acquired: list[bool] = []

    def _probe_other_thread() -> None:
        got = mutation_service.VOICE_STORAGE_LOCK.acquire(blocking=False)
        if got:
            mutation_service.VOICE_STORAGE_LOCK.release()
        cross_thread_acquired.append(got)

    with mutation_service.VOICE_STORAGE_LOCK:
        with imported_voices.VOICE_STORAGE_LOCK:
            probe = threading.Thread(target=_probe_other_thread)
            probe.start()
            probe.join(timeout=5)
            assert not probe.is_alive()

    assert cross_thread_acquired == [False]

    # Guard locks must preserve threading.Lock.locked() semantics.
    assert not mutation_service._JSON_FILE_LOCKS_GUARD.locked()
    with mutation_service._JSON_FILE_LOCKS_GUARD:
        assert mutation_service._JSON_FILE_LOCKS_GUARD.locked()
    assert not mutation_service._JSON_FILE_LOCKS_GUARD.locked()


# ---------------------------------------------------------------------------
# Atomic write, read-cache invalidation, and cloud-save write fence
# ---------------------------------------------------------------------------


def test_save_json_config_writes_atomically_and_invalidates_read_cache(tmp_path, monkeypatch):
    cm = _make_light_manager(tmp_path)
    filename = "sample_mutation.json"
    path = cm.config_dir / filename
    path.write_text(json.dumps({"v": 1}), encoding="utf-8")

    # Populate read_cache before the save.
    assert json.loads(read_cache.read_text(path)) == {"v": 1}

    invalidated: list[Path] = []
    real_invalidate = read_cache.invalidate

    def _spy_invalidate(target):
        invalidated.append(Path(target))
        return real_invalidate(target)

    monkeypatch.setattr(read_cache, "invalidate", _spy_invalidate)

    cm.save_json_config(filename, {"v": 2, "note": "updated"})

    assert invalidated == [path]
    assert json.loads(read_cache.read_text(path)) == {"v": 2, "note": "updated"}
    assert _read_json(path) == {"v": 2, "note": "updated"}


def test_save_json_config_enforces_fence_and_allows_explicit_bypass(tmp_path):
    cm = _make_light_manager(tmp_path)
    filename = "fenced.json"
    path = cm.config_dir / filename
    before = json.dumps({"v": 1}).encode("utf-8")
    path.write_bytes(before)
    cm.load_root_state = lambda: {"mode": "maintenance_readonly"}

    with pytest.raises(MaintenanceModeError):
        cm.save_json_config(filename, {"v": 2})
    assert path.read_bytes() == before

    cm.save_json_config(filename, {"v": 3}, bypass_write_fence=True)
    assert _read_json(path) == {"v": 3}


def test_save_json_config_rejects_non_finite_without_corrupting_existing_file(tmp_path):
    cm = _make_light_manager(tmp_path)
    filename = "finite_guard.json"
    path = cm.config_dir / filename
    before = json.dumps({"ok": True}).encode("utf-8")
    path.write_bytes(before)

    with pytest.raises(ValueError):
        cm.save_json_config(filename, {"bad": float("nan")})

    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# Concurrency serialization and lost-update prevention
# ---------------------------------------------------------------------------


def test_update_json_serializes_concurrent_threads_without_lost_updates(tmp_path):
    cm = _make_light_manager(tmp_path)
    filename = "concurrent_counter.json"
    path = cm.config_dir / filename
    path.write_text(json.dumps({"count": 0, "keep": "yes"}), encoding="utf-8")

    thread_count = 6
    per_thread = 20
    barrier = threading.Barrier(thread_count)

    def _worker():
        barrier.wait(timeout=5)
        for _ in range(per_thread):
            cm.mutation_service.update_json(filename, lambda d: d.__setitem__("count", d["count"] + 1))

    threads = [threading.Thread(target=_worker) for _ in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not any(t.is_alive() for t in threads)
    assert _read_json(path) == {"count": thread_count * per_thread, "keep": "yes"}


def test_mutate_voice_storage_serializes_concurrent_writes(tmp_path):
    cm = _make_light_manager(tmp_path)
    path = cm.config_dir / "voice_storage.json"
    path.write_text(json.dumps({}), encoding="utf-8")

    thread_count = 6
    per_thread = 10
    barrier = threading.Barrier(thread_count)

    def _worker(tid: int):
        barrier.wait(timeout=5)
        for i in range(per_thread):
            cm.save_voice_for_api_key("api-key-1", f"v-{tid}-{i}", {"name": f"voice-{tid}-{i}"})

    threads = [threading.Thread(target=_worker, args=(tid,)) for tid in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not any(t.is_alive() for t in threads)
    stored = _read_json(path)
    assert len(stored["api-key-1"]) == thread_count * per_thread


# ---------------------------------------------------------------------------
# Async duals (save_* / asave_*) and cancellation shielding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_save_duals_run_off_event_loop_and_persist(tmp_path):
    cm = _make_light_manager(tmp_path)
    loop_thread_id = threading.get_ident()
    observed_threads: list[int] = []

    orig_save_json = cm.save_json_config

    def _spy_save_json(filename, data, *, bypass_write_fence=False):
        observed_threads.append(threading.get_ident())
        return orig_save_json(filename, data, bypass_write_fence=bypass_write_fence)

    cm.save_json_config = _spy_save_json

    await cm.asave_json_config("async_dual.json", {"async": True})
    assert _read_json(cm.config_dir / "async_dual.json") == {"async": True}

    await cm.asave_voice_storage({"k": {"v1": {"label": "V1"}}})
    assert _read_json(cm.config_dir / "voice_storage.json") == {"k": {"v1": {"label": "V1"}}}

    await cm.asave_voice_for_api_key("k", "v2", {"label": "V2"})
    assert set(_read_json(cm.config_dir / "voice_storage.json")["k"].keys()) == {"v1", "v2"}

    await cm.asave_workshop_config({"user_mod_folder": "/mods", "auto_create_folder": True})
    assert _read_json(cm.config_dir / "workshop_config.json")["user_mod_folder"] == "/mods"

    char_payload = {"当前猫娘": "小八", "猫娘": {"小八": {"性别": "女"}}}
    await cm.asave_characters(char_payload)
    assert _read_json(cm.config_dir / "characters.json")["当前猫娘"] == "小八"

    await cm.asave_root_state(cm.build_default_root_state())
    await cm.asave_cloudsave_local_state(cm.build_default_cloudsave_local_state())
    await cm.asave_character_tombstones_state(cm.build_default_character_tombstones_state())
    assert cm.root_state_path.is_file()
    assert cm.cloudsave_local_state_path.is_file()
    assert cm.character_tombstones_state_path.is_file()

    assert observed_threads, "expected save_json_config to run via worker threads"
    assert all(tid != loop_thread_id for tid in observed_threads)


@pytest.mark.asyncio
async def test_run_async_mutation_shields_cancellation_until_worker_completes(tmp_path):
    """Cancelling a caller must wait for an in-flight disk write to settle."""
    cm = _make_light_manager(tmp_path)
    filename = "shielded_cancel.json"
    path = cm.config_dir / filename
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def _slow_save():
        entered.set()
        assert release.wait(5)
        cm.save_json_config(filename, {"committed": True})
        finished.set()

    task = asyncio.create_task(run_async_mutation(_slow_save, shield_cancel=True))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0.08)
        assert not task.done(), "cancellation unwound before worker thread finished"
        assert not finished.is_set()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)

    assert finished.is_set()
    assert _read_json(path) == {"committed": True}


@pytest.mark.asyncio
async def test_aupdate_json_does_not_block_event_loop_while_waiting_on_sync_writer(tmp_path):
    cm = _make_light_manager(tmp_path)
    filename = "loop_nonblocking.json"
    path = cm.config_dir / filename
    path.write_text(json.dumps({"base": 1}), encoding="utf-8")

    entered = threading.Event()
    release = threading.Event()

    def _sync_holder(doc):
        entered.set()
        assert release.wait(5)
        doc["sync"] = 1

    holder = threading.Thread(target=cm.mutation_service.update_json, args=(filename, _sync_holder))
    holder.start()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        pending = asyncio.create_task(
            cm.mutation_service.aupdate_json(filename, lambda d: d.__setitem__("async", 2))
        )
        ticks = 0
        for _ in range(5):
            await asyncio.sleep(0.015)
            ticks += 1
        assert ticks == 5
        assert not pending.done()
    finally:
        release.set()
        holder.join(5)

    await asyncio.wait_for(pending, 5)
    assert _read_json(path) == {"base": 1, "sync": 1, "async": 2}


# ---------------------------------------------------------------------------
# Rollback and failure isolation
# ---------------------------------------------------------------------------


def test_update_json_rolls_back_and_releases_lock_when_mutator_raises(tmp_path):
    cm = _make_light_manager(tmp_path)
    filename = "rollback_test.json"
    path = cm.config_dir / filename
    before = json.dumps({"k": "before"}).encode("utf-8")
    path.write_bytes(before)

    def _failing_mutator(doc):
        doc["k"] = "mutated"
        raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        cm.mutation_service.update_json(filename, _failing_mutator)

    assert path.read_bytes() == before
    # Lock must be released so subsequent writes succeed cleanly.
    cm.mutation_service.update_json(filename, lambda d: d.__setitem__("k", "after"))
    assert _read_json(path) == {"k": "after"}


def test_save_characters_leaves_cache_untouched_when_atomic_write_fails(tmp_path):
    cm = _make_light_manager(tmp_path)
    char_path = str(cm.config_dir / "characters.json")
    initial = {"当前猫娘": "小八", "猫娘": {"小八": {"性别": "女"}}}
    cm.save_characters(initial, character_json_path=char_path)

    cached_before = dict(cm._characters_cache)
    mtime_before = cm._characters_cache_mtime
    cm._characters_dirty = True

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        cm.mutation_service.save_characters(
            {"当前猫娘": "新角色", "猫娘": {"新角色": {}}},
            character_json_path=char_path,
            writer=_boom,
        )

    assert cm._characters_cache == cached_before
    assert cm._characters_cache_mtime == mtime_before
    assert cm._characters_dirty is True
    assert _read_json(Path(char_path)) == initial


def test_save_workshop_config_leaves_last_good_untouched_when_write_fails(tmp_path):
    cm = _make_light_manager(tmp_path)
    cm.save_workshop_config({"user_mod_folder": "/good"})
    gen_before = cm._workshop_config_generation
    good_before = dict(cm._last_good_workshop_config)

    with pytest.raises(OSError, match="readonly"):
        cm.mutation_service.save_workshop_config(
            {"user_mod_folder": "/broken"},
            writer=lambda *a, **k: (_ for _ in ()).throw(OSError("readonly")),
        )

    assert cm._workshop_config_generation == gen_before
    assert cm._last_good_workshop_config == good_before


def test_mutate_voice_storage_does_not_persist_when_mutator_raises(tmp_path):
    cm = _make_light_manager(tmp_path)
    path = cm.config_dir / "voice_storage.json"
    before = json.dumps({"k": {"v1": {"name": "keep"}}}).encode("utf-8")
    path.write_bytes(before)

    def _abort(storage):
        storage["k"]["v1"]["name"] = "dirty"
        raise ValueError("bad voice payload")

    with pytest.raises(ValueError, match="bad voice payload"):
        cm.mutation_service.mutate_voice_storage(_abort)

    assert path.read_bytes() == before
    # Lock must still be acquirable by another thread.
    acquired = []

    def _probe():
        with cm.mutation_service.voice_storage_lock():
            acquired.append(True)

    t = threading.Thread(target=_probe)
    t.start()
    t.join(timeout=5)
    assert acquired == [True]


# ---------------------------------------------------------------------------
# Lock ordering and reentrancy enforcement
# ---------------------------------------------------------------------------


def test_nested_update_and_snapshot_read_inside_mutator_fail_fast(tmp_path):
    cm = _make_light_manager(tmp_path)
    filename = "reentrancy_guard.json"

    with pytest.raises(RuntimeError, match="nested update"):
        cm.mutation_service.update_json(
            filename,
            lambda _doc: cm.mutation_service.update_json(filename, lambda inner: inner.update(x=1)),
        )

    with pytest.raises(RuntimeError, match="snapshot read"):
        cm.mutation_service.update_json(
            filename,
            lambda _doc: cm.mutation_service.read_json_snapshot(filename),
        )

    # Lock must be completely clean after both fast-fail rejections.
    cm.mutation_service.update_json(filename, lambda d: d.__setitem__("ok", True))
    assert _read_json(cm.config_dir / filename) == {"ok": True}


def test_save_characters_enforces_reload_before_cache_lock_order(tmp_path):
    """_characters_reload_lock must wrap disk write and strictly enclose _characters_cache_lock."""
    cm = _make_light_manager(tmp_path)
    events: list[str] = []

    class _TracingLock:
        def __init__(self, label: str):
            self._label = label
            self._lock = threading.RLock()

        def __enter__(self):
            self._lock.acquire()
            events.append(f"{self._label}_enter")
            return self

        def __exit__(self, exc_type, exc, tb):
            events.append(f"{self._label}_exit")
            self._lock.release()
            return False

    cm._characters_reload_lock = _TracingLock("reload")
    cm._characters_cache_lock = _TracingLock("cache")
    char_path = str(cm.config_dir / "characters.json")

    def _tracing_writer(path, data, **kwargs):
        events.append("write")
        Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    cm.mutation_service.save_characters(
        {"当前猫娘": "小八", "猫娘": {"小八": {}}},
        character_json_path=char_path,
        writer=_tracing_writer,
    )

    assert events == ["reload_enter", "write", "cache_enter", "cache_exit", "reload_exit"]


@pytest.mark.asyncio
async def test_asave_workshop_config_holds_workshop_config_lock(tmp_path):
    cm = _make_light_manager(tmp_path)
    events: list[str] = []

    class _TracingRLock:
        def __init__(self):
            self._lock = threading.RLock()

        def __enter__(self):
            self._lock.acquire()
            events.append("lock_enter")
            return self

        def __exit__(self, exc_type, exc, tb):
            events.append("lock_exit")
            self._lock.release()
            return False

    cm._workshop_config_lock = _TracingRLock()
    orig_save = cm.save_workshop_config

    def _spy_save(cfg):
        events.append("save")
        return orig_save(cfg)

    cm.save_workshop_config = _spy_save

    await cm.asave_workshop_config({"user_mod_folder": "/locked-mods"})

    assert events == ["lock_enter", "save", "lock_exit"]
    assert _read_json(cm.config_dir / "workshop_config.json") == {"user_mod_folder": "/locked-mods"}


# ---------------------------------------------------------------------------
# update_json_with_retry semantics
# ---------------------------------------------------------------------------


def test_update_json_with_retry_retries_transient_os_error_with_linear_backoff(tmp_path):
    cm = _make_light_manager(tmp_path)
    sleeps: list[float] = []
    os_errors: list[tuple[int, int]] = []
    call_count = 0

    def _flaky_updater(_mgr, _filename, mutator):
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise PermissionError(13, "locked")
        doc = {"a": 1}
        return mutator(doc)

    outcome = cm.mutation_service.update_json_with_retry(
        "retry_test.json",
        lambda d: d["a"] + 10,
        attempts=3,
        retry_delay_s=0.05,
        updater=_flaky_updater,
        sleep_fn=sleeps.append,
        on_os_error=lambda attempt, total, _exc: os_errors.append((attempt, total)),
    )

    assert outcome == RetryMutationOutcome(succeeded=True, result=11)
    assert os_errors == [(1, 3), (2, 3)]
    assert sleeps == [pytest.approx(0.05), pytest.approx(0.10)]


def test_update_json_with_retry_does_not_retry_maintenance_or_corrupt_errors(tmp_path):
    cm = _make_light_manager(tmp_path)
    sleeps: list[float] = []
    maintenance_hits: list[Exception] = []
    error_hits: list[Exception] = []

    def _raise_maintenance(*_args):
        raise MaintenanceModeError("restoring")

    outcome_m = cm.mutation_service.update_json_with_retry(
        "retry_test.json",
        lambda d: d,
        attempts=3,
        updater=_raise_maintenance,
        sleep_fn=sleeps.append,
        on_maintenance=maintenance_hits.append,
    )
    assert outcome_m == RetryMutationOutcome(succeeded=False, result=None)
    assert len(maintenance_hits) == 1
    assert sleeps == []

    def _raise_corrupt(*_args):
        raise ValueError("corrupt")

    outcome_e = cm.mutation_service.update_json_with_retry(
        "retry_test.json",
        lambda d: d,
        attempts=3,
        updater=_raise_corrupt,
        sleep_fn=sleeps.append,
        on_error=error_hits.append,
    )
    assert outcome_e == RetryMutationOutcome(succeeded=False, result=None)
    assert len(error_hits) == 1
    assert sleeps == []

    with pytest.raises(ValueError, match="attempts"):
        cm.mutation_service.update_json_with_retry("retry_test.json", lambda d: d, attempts=0)


# ---------------------------------------------------------------------------
# Monkeypatch and minimal mixin subclass seam compatibility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_monkeypatch_seams_remain_intact_across_delegated_mixins(tmp_path, monkeypatch):
    from utils.config_manager import characters as characters_mod
    from utils.config_manager import core_config as core_config_mod

    cm = _make_light_manager(tmp_path)

    # 1. characters.atomic_write_json monkeypatch intercepts save_characters.
    written_sentinels: list[tuple[str, dict]] = []

    def _sentinel_writer(path, data, **_kwargs):
        written_sentinels.append((str(path), dict(data)))

    monkeypatch.setattr(characters_mod, "atomic_write_json", _sentinel_writer)
    monkeypatch.setattr(characters_mod, "_characters_file_signature", lambda _p: (123, 45))

    cm.save_characters({"当前猫娘": "小八", "猫娘": {"小八": {}}})
    assert len(written_sentinels) == 1
    assert written_sentinels[0][1]["当前猫娘"] == "小八"
    assert cm._characters_cache_mtime == (123, 45)

    # 2. Legacy 3-arg monkeypatched cm.save_characters (no seed_cache kwarg) works with asave_characters.
    legacy_calls: list[tuple] = []

    def _legacy_save_characters(data, character_json_path=None, *, bypass_write_fence=False):
        legacy_calls.append((data["当前猫娘"], character_json_path, bypass_write_fence))

    monkeypatch.setattr(cm, "save_characters", _legacy_save_characters)
    await cm.asave_characters({"当前猫娘": "测试"}, "custom.json", bypass_write_fence=True)
    assert legacy_calls == [("测试", "custom.json", True)]

    # 2b. Legacy 2-arg monkeypatched cm.save_json_config (no bypass_write_fence kwarg) works with asave_json_config.
    legacy_json_calls: list[tuple] = []
    monkeypatch.setattr(cm, "save_json_config", lambda fn, data: legacy_json_calls.append((fn, data)))
    await cm.asave_json_config("legacy.json", {"x": 1})
    assert legacy_json_calls == [("legacy.json", {"x": 1})]

    # 3. core_config.update_json_config monkeypatch intercepts startup migrations.
    migration_calls: list[str] = []

    def _sentinel_update(_mgr, filename, _mutator):
        migration_calls.append(filename)
        return False

    monkeypatch.setattr(core_config_mod, "update_json_config", _sentinel_update)
    assert cm.migrate_openclaw_url_port() is False
    assert cm.migrate_renamed_tiers() is False
    assert cm._migrate_retired_decision_model() is False
    assert migration_calls == ["core_config.json", "core_config.json", "core_config.json"]


def test_minimal_mixin_subclasses_work_without_storage_roots_mixin(tmp_path, monkeypatch):
    """Tests frequently subclass WorkshopMixin or VoiceStorageMixin directly."""
    monkeypatch.setattr("utils.cloudsave_runtime.assert_cloudsave_writable", lambda *a, **kw: None)

    class _MiniWorkshop(WorkshopMixin):
        def __init__(self):
            self.path = tmp_path / "workshop_config.json"

        def get_runtime_config_path(self, _name):
            return self.path

        def ensure_config_directory(self):
            return None

    ws = _MiniWorkshop()
    ws.save_workshop_config({"user_mod_folder": "/mini"})
    assert _read_json(ws.path) == {"user_mod_folder": "/mini"}
    assert ws._last_good_workshop_config == {"user_mod_folder": "/mini"}

    class _MiniVoice(VoiceStorageMixin):
        def __init__(self):
            self.store = {}

        def load_voice_storage(self):
            return dict(self.store)

        def save_voice_storage(self, data):
            self.store = dict(data)

    mv = _MiniVoice()
    mv.save_voice_for_api_key("k1", "vid1", {"name": "n1"})
    assert mv.store == {"k1": {"vid1": {"name": "n1"}}}

    class _MiniChars(CharactersMixin):
        def __init__(self):
            self.path = tmp_path / "characters.json"

        def get_runtime_config_path(self, _name):
            return self.path

        def ensure_config_directory(self):
            return None

    mc = _MiniChars()
    mc.save_characters({"当前猫娘": "A", "猫娘": {"A": {}}}, bypass_write_fence=True)
    assert _read_json(mc.path)["当前猫娘"] == "A"


@pytest.mark.asyncio
async def test_package_facade_async_save_helpers_delegate_to_config_manager(tmp_path):
    from utils import config_manager as cm_pkg

    cm = _make_light_manager(tmp_path)
    with patch.object(cm_pkg, "get_config_manager", return_value=cm):
        await cm_pkg.asave_json_config("facade_async.json", {"ok": 1})
        await cm_pkg.asave_workshop_config({"user_mod_folder": "/facade"})

    assert _read_json(cm.config_dir / "facade_async.json") == {"ok": 1}
    assert _read_json(cm.config_dir / "workshop_config.json") == {"user_mod_folder": "/facade"}


def test_reset_mutation_locks_after_fork_preserves_identity_and_cross_module_mutex():
    """POSIX fork reset must replace inner locks in-place without splitting callers."""
    from main_routers.characters_router import imported_voice_preview
    from utils.voice_management import service as vm_service

    # Pre-reset identity across every production module importing VOICE_STORAGE_LOCK by value.
    assert vm_service.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
    assert imported_voice_preview.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
    assert imported_voices.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
    assert mutation_service.get_voice_storage_lock() is mutation_service.VOICE_STORAGE_LOCK

    # Seed per-file locks and held-file state, and simulate another parent thread
    # holding the pre-fork underlying locks when os.fork() occurs.
    mutation_service.json_config_lock("fork_probe.json")
    mutation_service._HELD_JSON_FILES.__dict__["filenames"] = {"stale.json"}
    old_voice_raw = mutation_service.VOICE_STORAGE_LOCK._lock
    old_guard_raw = mutation_service._JSON_FILE_LOCKS_GUARD._lock
    old_init_raw = mutation_service._SERVICE_INIT_GUARD._lock

    parent_holding = threading.Event()
    release_parent = threading.Event()

    def _simulate_parent_holder() -> None:
        old_voice_raw.acquire()
        old_guard_raw.acquire()
        try:
            parent_holding.set()
            release_parent.wait(timeout=5)
        finally:
            old_guard_raw.release()
            old_voice_raw.release()

    parent_thread = threading.Thread(target=_simulate_parent_holder)
    parent_thread.start()
    try:
        assert parent_holding.wait(timeout=5)

        mutation_service._reset_mutation_locks_after_fork()

        # Identity of every exported lock wrapper and container must be preserved.
        assert vm_service.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
        assert imported_voice_preview.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
        assert imported_voices.VOICE_STORAGE_LOCK is mutation_service.VOICE_STORAGE_LOCK
        assert mutation_service.get_voice_storage_lock() is mutation_service.VOICE_STORAGE_LOCK
        assert json_update._LOCKS is mutation_service._JSON_FILE_LOCKS
        assert json_update._LOCKS_GUARD is mutation_service._JSON_FILE_LOCKS_GUARD
        assert json_update._held is mutation_service._HELD_JSON_FILES

        # Containers cleared and underlying OS locks freshly recreated in-place.
        assert mutation_service._JSON_FILE_LOCKS == {}
        assert "filenames" not in mutation_service._HELD_JSON_FILES.__dict__
        assert mutation_service.VOICE_STORAGE_LOCK._lock is not old_voice_raw
        assert mutation_service._JSON_FILE_LOCKS_GUARD._lock is not old_guard_raw
        assert mutation_service._SERVICE_INIT_GUARD._lock is not old_init_raw

        # Child can immediately acquire the reset locks without deadlocking on the parent holder.
        assert mutation_service.VOICE_STORAGE_LOCK.acquire(blocking=False) is True
        mutation_service.VOICE_STORAGE_LOCK.release()
        assert mutation_service._JSON_FILE_LOCKS_GUARD.acquire(blocking=False) is True
        mutation_service._JSON_FILE_LOCKS_GUARD.release()
    finally:
        release_parent.set()
        parent_thread.join(timeout=5)
        assert not parent_thread.is_alive()

    # Real cross-thread mutual exclusion across by-value importers after fork reset.
    events: list[str] = []
    a_entered = threading.Event()
    allow_a_exit = threading.Event()
    b_started = threading.Event()

    def _holder_via_service() -> None:
        with vm_service.VOICE_STORAGE_LOCK:
            events.append("a_enter")
            a_entered.set()
            allow_a_exit.wait(timeout=5)
            events.append("a_exit")

    def _waiter_via_mutation_service() -> None:
        b_started.set()
        with mutation_service.get_voice_storage_lock():
            events.append("b_enter")
            events.append("b_exit")

    t_a = threading.Thread(target=_holder_via_service)
    t_b = threading.Thread(target=_waiter_via_mutation_service)
    t_a.start()
    try:
        assert a_entered.wait(timeout=5)
        assert mutation_service.get_voice_storage_lock().acquire(blocking=False) is False
        assert imported_voice_preview.VOICE_STORAGE_LOCK.acquire(blocking=False) is False
        assert imported_voices.VOICE_STORAGE_LOCK.acquire(blocking=False) is False

        t_b.start()
        assert b_started.wait(timeout=5)
        t_b.join(timeout=0.05)
        assert t_b.is_alive(), "get_voice_storage_lock() bypassed vm_service.VOICE_STORAGE_LOCK"
    finally:
        allow_a_exit.set()
        t_a.join(timeout=5)
        if t_b.ident is not None:
            t_b.join(timeout=5)

    assert events == ["a_enter", "a_exit", "b_enter", "b_exit"]


def test_voice_storage_transaction_honors_imported_voices_lock_monkeypatch(monkeypatch):
    """Monkeypatching ``imported_voices.VOICE_STORAGE_LOCK`` must still intercept decorated calls."""
    trace: list[str] = []

    class _TrackingLock:
        def __enter__(self):
            trace.append("enter")
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            trace.append("exit")
            return False

    monkeypatch.setattr(imported_voices, "VOICE_STORAGE_LOCK", _TrackingLock())

    class _Dummy:
        @imported_voices.voice_storage_transaction
        def op(self):
            trace.append("body")
            return "ok"

    assert _Dummy().op() == "ok"
    assert trace == ["enter", "body", "exit"]


def test_slotted_manager_reuses_fallback_locks_in_mutation_service(tmp_path):
    """Repeated ``get_mutation_service()`` on ``__slots__`` managers must share service and locks."""
    import gc

    class _SlottedManager:
        __slots__ = ("config_dir",)

        def __init__(self, config_dir: Path):
            self.config_dir = config_dir

    class _WeakSlottedManager:
        __slots__ = ("config_dir", "__weakref__")

        def __init__(self, config_dir: Path):
            self.config_dir = config_dir

    slotted = _SlottedManager(tmp_path)
    other_slotted = _SlottedManager(tmp_path)
    barrier = threading.Barrier(6)
    services: list[object] = []
    reloads: list[object] = []
    caches: list[object] = []
    workshops: list[object] = []
    last_goods: list[object] = []

    def _grab() -> None:
        barrier.wait(timeout=5)
        svc = mutation_service.get_mutation_service(slotted)
        services.append(svc)
        reloads.append(svc.characters_reload_lock())
        caches.append(svc.characters_cache_lock())
        workshops.append(svc.workshop_config_lock())
        last_goods.append(svc.workshop_last_good_lock())

    threads = [threading.Thread(target=_grab) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive()

    assert len({id(svc) for svc in services}) == 1
    assert len({id(lock) for lock in reloads}) == 1
    assert len({id(lock) for lock in caches}) == 1
    assert len({id(lock) for lock in workshops}) == 1
    assert len({id(lock) for lock in last_goods}) == 1
    assert mutation_service.get_mutation_service(slotted) is services[0]
    assert mutation_service.get_mutation_service(other_slotted) is not services[0]
    assert reloads[0] is mutation_service.get_mutation_service(slotted).characters_reload_lock()
    assert caches[0] is mutation_service.get_mutation_service(slotted).characters_cache_lock()
    assert workshops[0] is mutation_service.get_mutation_service(slotted).workshop_config_lock()
    assert last_goods[0] is mutation_service.get_mutation_service(slotted).workshop_last_good_lock()

    weak_mgr = _WeakSlottedManager(tmp_path)
    weak_id = id(weak_mgr)
    weak_svc_1 = mutation_service.get_mutation_service(weak_mgr)
    weak_svc_2 = mutation_service.get_mutation_service(weak_mgr)
    assert weak_svc_1 is weak_svc_2
    assert weak_svc_1.characters_reload_lock() is weak_svc_2.characters_reload_lock()
    assert weak_id in mutation_service._FALLBACK_SERVICES_WEAK
    del weak_svc_1, weak_svc_2, weak_mgr
    gc.collect()
    assert weak_id not in mutation_service._FALLBACK_SERVICES_WEAK

    # Regression for Greptile P1 / cloud-pr-review: GC collecting a cyclic weak
    # slotted manager while _SERVICE_INIT_GUARD is already held on the same
    # thread must not self-deadlock and must still evict the dead entry.
    class _CyclicWeakSlottedManager:
        __slots__ = ("config_dir", "peer", "__weakref__")

        def __init__(self, config_dir: Path):
            self.config_dir = config_dir
            self.peer = None

    cyclic_a = _CyclicWeakSlottedManager(tmp_path)
    cyclic_b = _CyclicWeakSlottedManager(tmp_path)
    cyclic_a.peer = cyclic_b
    cyclic_b.peer = cyclic_a
    cyclic_id = id(cyclic_a)
    mutation_service.get_mutation_service(cyclic_a)
    assert cyclic_id in mutation_service._FALLBACK_SERVICES_WEAK
    del cyclic_a, cyclic_b

    with mutation_service._SERVICE_INIT_GUARD:
        gc.collect()

    assert cyclic_id not in mutation_service._FALLBACK_SERVICES_WEAK


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_async_mutation_waits_for_worker_thread_under_bulk_task_cancel() -> None:
    """Bulk-cancelling asyncio.all_tasks() must not release caller lock before worker thread finishes."""
    import contextvars

    ctx_tag: contextvars.ContextVar[str] = contextvars.ContextVar("ctx_tag", default="unset")
    worker_started = threading.Event()
    allow_worker_exit = threading.Event()
    worker_finished = threading.Event()
    observed_ctx: list[str] = []
    lock_released_before_worker_done = False

    def _blocking_write() -> str:
        observed_ctx.append(ctx_tag.get())
        worker_started.set()
        allow_worker_exit.wait(timeout=5.0)
        worker_finished.set()
        return "written"

    request_lock = asyncio.Lock()

    async def _caller() -> None:
        nonlocal lock_released_before_worker_done
        ctx_tag.set("req-42")
        async with request_lock:
            try:
                await mutation_service.run_async_mutation(_blocking_write, shield_cancel=True)
            finally:
                if not worker_finished.is_set():
                    lock_released_before_worker_done = True

    caller_task = asyncio.create_task(_caller())
    await asyncio.to_thread(worker_started.wait, 5.0)
    assert worker_started.is_set()

    # Simulate shutdown sweeping all tasks other than the current test task.
    me = asyncio.current_task()
    for t in asyncio.all_tasks():
        if t is not me:
            t.cancel()

    await asyncio.sleep(0.03)
    assert not caller_task.done(), "caller must keep awaiting until worker thread completes"
    assert request_lock.locked()

    allow_worker_exit.set()
    with pytest.raises(asyncio.CancelledError):
        await caller_task

    assert worker_finished.is_set()
    assert lock_released_before_worker_done is False
    assert observed_ctx == ["req-42"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_top_level_asave_helpers_offload_get_config_manager(monkeypatch) -> None:
    """Top-level asave_json_config / asave_workshop_config must not call get_config_manager on loop thread."""
    loop_thread_id = threading.get_ident()
    observed_threads: list[int] = []
    saved: list[tuple[str, object]] = []

    class _StubMgr:
        async def asave_json_config(self, filename, data):
            saved.append(("json", (filename, data)))
            return True

        async def asave_workshop_config(self, config_data):
            saved.append(("workshop", config_data))
            return True

    def _fake_get_cm():
        observed_threads.append(threading.get_ident())
        return _StubMgr()

    monkeypatch.setattr("utils.config_manager.get_config_manager", _fake_get_cm)
    assert await asave_json_config("demo.json", {"a": 1}) is True
    assert await asave_workshop_config({"k": "v"}) is True
    assert len(observed_threads) == 2
    assert all(tid != loop_thread_id for tid in observed_threads)
    assert saved == [("json", ("demo.json", {"a": 1})), ("workshop", {"k": "v"})]


@pytest.mark.unit
def test_reset_mutation_locks_after_fork_preserves_holding_thread_depth_and_clears_foreign() -> None:
    """Fork reset re-acquires locks held by the forking thread and unlocks foreign-thread locks."""
    local_lock = mutation_service._ForkSafeLock()
    local_rlock = mutation_service._ForkSafeRLock()

    # 1. Holding thread calls fork reset inside nested with blocks: exits must NOT raise RuntimeError.
    with local_lock:
        old_lock = local_lock._lock
        local_lock._reset_after_fork()
        assert local_lock._lock is not old_lock
        assert local_lock.locked() is True
    assert local_lock.locked() is False

    with local_rlock:
        with local_rlock:
            old_rlock = local_rlock._lock
            local_rlock._reset_after_fork()
            assert local_rlock._lock is not old_rlock
            assert local_rlock._depth == 2
        assert local_rlock._depth == 1
    assert local_rlock._depth == 0
    assert local_rlock._owner_tid is None

    # 2. Locks held by another (dead after fork) thread reset to unlocked.
    foreign_lock = mutation_service._ForkSafeLock()
    assert foreign_lock.acquire()
    foreign_lock._owner_tid = -1
    foreign_lock._reset_after_fork()
    assert foreign_lock.locked() is False
    assert foreign_lock._owner_tid is None

    foreign_rlock = mutation_service._ForkSafeRLock()
    assert foreign_rlock.acquire()
    foreign_rlock._owner_tid = -1
    foreign_rlock._reset_after_fork()
    assert foreign_rlock._depth == 0
    assert foreign_rlock._owner_tid is None

    # 3. Module-level _reset_mutation_locks_after_fork keeps enclosing VOICE_STORAGE_LOCK / guard safe.
    with mutation_service.VOICE_STORAGE_LOCK:
        with mutation_service.VOICE_STORAGE_LOCK:
            with mutation_service._JSON_FILE_LOCKS_GUARD:
                mutation_service._reset_mutation_locks_after_fork()
                assert mutation_service._JSON_FILE_LOCKS_GUARD.locked() is True
                assert mutation_service.VOICE_STORAGE_LOCK._depth == 2
            assert mutation_service._JSON_FILE_LOCKS_GUARD.locked() is False
    assert mutation_service.VOICE_STORAGE_LOCK._depth == 0
