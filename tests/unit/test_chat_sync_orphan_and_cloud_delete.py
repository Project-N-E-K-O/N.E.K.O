"""Tests for orphan chat-sync binding tombstones, low-frequency retirement polling, and cloud deletion."""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest

from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.unit.test_character_profile_sync import (
    DOMAIN,
    EnteredLock,
    OTHER_OWNER,
    OWNER,
    ProfileService,
    RetiredProfileService,
    UID,
    config,  # noqa: F401
    retiring_runtime,
    setup_runtime,
)

from services.chat_sync.profile_sync import DesktopProfileAdapter
from services.chat_sync.runtime import DesktopSyncState
from services.chat_sync.scheduler import ORPHAN_RETIREMENT_INTERVAL_MS
from services.chat_sync.writer import store_connection


class CloudDeleteService(ProfileService):
    """Simulate cloud character deletion and profile status endpoints without network."""

    def __init__(self):
        super().__init__()
        self.delete_status = 200
        self.delete_body = None
        self.delete_calls = []
        self.profile_status = 200
        self.profile_body = None

    async def request(self, request):
        if request.method == "DELETE" and request.url.path.endswith(f"/prototype/chat-sync/characters/{UID}"):
            self.requests.append(request)
            payload = json.loads(request.content.decode("utf-8"))
            self.delete_calls.append({"raw": request.content, "json": payload, "headers": dict(request.headers)})
            if self.on_request:
                await self.on_request(request)
            if self.delete_status >= 300:
                return httpx.Response(self.delete_status, json=self.delete_body or {"detail": "unavailable"})
            if self.delete_body is not None:
                return httpx.Response(self.delete_status, json=self.delete_body)
            return httpx.Response(
                200,
                json={
                    "ownerId": self.owner,
                    "characterSyncId": UID,
                    "operationId": payload["operationId"],
                    "deleted": True,
                },
            )
        if request.method == "GET" and request.url.path.endswith(f"/{UID}/profile"):
            self.requests.append(request)
            if self.on_request:
                await self.on_request(request)
            if self.profile_status >= 300:
                return httpx.Response(self.profile_status, json=self.profile_body or {"detail": "unavailable"})
            return httpx.Response(
                200,
                json={"ownerId": self.owner, "characterSyncId": UID, "revision": 1, "profileHash": "a" * 64},
            )
        return await super().request(request)


@pytest.mark.asyncio
async def test_orphan_tombstone_stops_30s_polling_and_checks_only_at_low_frequency(tmp_path, config, monkeypatch):
    """A locally deleted role stops polling every 30s and only rechecks after the 6h interval."""
    runtime, service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        # Remove the local character and mark tombstone via local delete hook.
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        binding = runtime.state.binding(UID)
        assert binding is not None
        assert binding["enabled"] == 0
        assert binding["local_deleted_at"] is not None

        service.requests.clear()
        # First pass checks cloud once, sees 200, and schedules the 6h low-frequency gate.
        await runtime.reconcile_deleted_characters()
        profile_gets = [r for r in service.requests if r.method == "GET" and r.url.path.endswith("/profile")]
        assert len(profile_gets) == 1

        # Repeated ticks at 30s and just under 6h must make zero additional profile requests.
        runtime.test_clock[0] += 30_000
        def broken_import_read(domain):
            raise sqlite3.OperationalError("temporary profile read error")

        with monkeypatch.context() as m:
            m.setattr(runtime.profiles.store, "unfinished_import", broken_import_read)
            await runtime.reconcile_deleted_characters()
        runtime.test_clock[0] += ORPHAN_RETIREMENT_INTERVAL_MS - 30_001
        await runtime.reconcile_deleted_characters()
        profile_gets = [r for r in service.requests if r.method == "GET" and r.url.path.endswith("/profile")]
        assert len(profile_gets) == 1

        # Once the 6h interval elapses, exactly one more verification poll is admitted.
        runtime.test_clock[0] += 1
        await runtime.reconcile_deleted_characters()
        profile_gets = [r for r in service.requests if r.method == "GET" and r.url.path.endswith("/profile")]
        assert len(profile_gets) == 2
        assert runtime.state.binding(UID) is not None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_orphan_tombstone_is_purged_when_cloud_returns_410(tmp_path, config, monkeypatch):
    """A tombstoned binding is completely cleaned up once the cloud reports 410 character_deleted."""
    from main_routers.characters_router import crud
    from services.chat_sync import host as chat_sync_host

    runtime, service, _session = await retiring_runtime(tmp_path, config)
    try:
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        assert runtime.state.binding(UID)["local_deleted_at"] is not None

        # Wire real _delete_synced_character missing-UID path (returns True immediately).
        monkeypatch.setattr(crud, "get_config_manager", lambda: config)
        monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
        monkeypatch.setattr(
            chat_sync_host,
            "_delete_character",
            lambda uid, before_delete: crud._delete_synced_character(uid, before_delete),
        )

        await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_config_read_failure_and_rename_do_not_tombstone_binding(tmp_path, config):
    """Unreadable config never triggers orphan tombstoning, and renaming keeps the same UID live."""
    runtime, service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        # Simulate transient config read failure.
        original_load = config.aload_characters

        async def broken_load():
            raise OSError("transient disk error")

        config.aload_characters = broken_load
        assert await runtime.migrate_orphan_bindings() == 0
        assert runtime._orphan_migration_done is False
        await runtime.reconcile_deleted_characters()
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None

        # Restore config and rename character while keeping its durable UID.
        config.aload_characters = original_load
        config.data["猫娘"]["RenamedSynthetic"] = config.data["猫娘"].pop("Synthetic")
        assert await runtime.migrate_orphan_bindings() == 0
        assert runtime._orphan_migration_done is True
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_orphan_migration_is_idempotent_and_skips_unfinished_imports(tmp_path, config):
    """Startup migration tombstones only true orphans, skips unfinished imports, and upgrades legacy schemas."""
    # First create a legacy state.sqlite3 without the local_deleted_at column, under a valid writer witness.
    from services.chat_sync.writer import ChatSyncWriter
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_writer = ChatSyncWriter(legacy_dir, tmp_path / "legacy-witness.json")
    with legacy_writer.initialize():
        legacy_db = legacy_dir / "state.sqlite3"
        with closing(store_connection(legacy_db)) as conn, conn:
            conn.executescript("""
                CREATE TABLE sync_settings (singleton INTEGER PRIMARY KEY CHECK (singleton=1), device_id TEXT NOT NULL, service_url TEXT);
                CREATE TABLE sync_new_roles (character_uid TEXT PRIMARY KEY, request TEXT NOT NULL, next_at INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE sync_choices (character_uid TEXT PRIMARY KEY, enabled INTEGER NOT NULL);
                CREATE TABLE sync_bindings (
                    character_uid TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    binding_id TEXT,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    generation INTEGER NOT NULL DEFAULT 1,
                    activation_state TEXT
                );
                INSERT INTO sync_settings VALUES (1, '11111111111111111111111111111111', 'https://sync.test');
            """)
        upgraded = DesktopSyncState(legacy_db)
    with closing(upgraded._connect()) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(sync_bindings)")}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "local_deleted_at" in cols
    assert "sync_cloud_deletions" in tables

    # Now verify migration with both an orphan binding and an unfinished import.
    runtime, _service, _session = setup_runtime(tmp_path / "rt", CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        # Remove local character to make UID a historical orphan.
        config.data["猫娘"].pop("Synthetic")

        # Add a second binding that has an unfinished import intent.
        importing_uid = "b" * 32
        from services.chat_sync.ledger import ChatDomain
        importing_domain = ChatDomain(OWNER, importing_uid)
        runtime.state.prepare_binding(importing_domain)
        runtime.profiles.store.import_intent(importing_domain.key(), {"revision": 1, "profileHash": "f" * 64, "profile": {"name": "New"}})

        # First migration tombstones UID and skips importing_uid.
        assert await runtime.migrate_orphan_bindings() == 1
        tombstoned = runtime.state.binding(UID)
        assert tombstoned["enabled"] == 0
        assert tombstoned["local_deleted_at"] is not None
        assert runtime.state.binding(importing_uid)["local_deleted_at"] is None

        # Second migration is strictly idempotent (no further changes or generation bumps).
        runtime._orphan_migration_done = False
        assert await runtime.migrate_orphan_bindings() == 0
        assert runtime.state.binding(UID) == tombstoned
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_status", [200, 410, 503])
async def test_retirement_cannot_consume_inflight_cloud_delete_intent(tmp_path, config, delete_status):
    """A concurrent retirement may observe 410 before DELETE delivers its receipt."""
    runtime, service, _ = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    runtime.profiles.adapter.delete = AsyncMock(return_value=True)
    waiting = EnteredLock(runtime.profiles.lock)
    runtime.profiles.lock = waiting
    retirement = None

    async def before_receipt(request):
        nonlocal retirement
        if request.method != "DELETE":
            return
        service.profile_status = 410
        service.profile_body = {"detail": "character_deleted"}
        waiting.entered.clear()
        retirement = asyncio.create_task(runtime.reconcile_deleted_characters())
        blocked = asyncio.create_task(waiting.entered.wait())
        try:
            # Release the receipt only when retirement is waiting for the profile
            # lock or has already finished, without relying on scheduling delays.
            done, _ = await asyncio.wait({retirement, blocked}, return_when=asyncio.FIRST_COMPLETED, timeout=10)
            assert done
        finally:
            blocked.cancel()
            await asyncio.gather(blocked, return_exceptions=True)

    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID)
        service.delete_status = delete_status
        if delete_status == 410:
            service.delete_body = {"detail": "character_deleted"}
        service.on_request = before_receipt
        if delete_status == 503:
            with pytest.raises(ValueError) as error:
                await runtime.profiles.delete_cloud_role(UID)
            assert error.value.status_code == 503
        else:
            result = await runtime.profiles.delete_cloud_role(UID)
            assert result == {"characterSyncId": UID, "deleted": True}
        await asyncio.wait_for(retirement, 10)
        assert len(service.delete_calls) == 1
        assert runtime.profiles.adapter.delete.await_count == (1 if delete_status == 503 else 0)
        assert runtime.state.binding(UID) is None
        with closing(runtime.state._connect()) as conn:
            assert conn.execute("SELECT count(*) FROM sync_cloud_deletions").fetchone()[0] == 0
    finally:
        if retirement is not None:
            await asyncio.gather(retirement, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_delete_cloud_role_persists_operation_id_validates_receipt_and_cleans_tombstone(tmp_path, config):
    """Explicit cloud deletion reuses operationId across retries, checks 4-field receipts, and purges tombstone."""
    runtime, service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        await runtime.profiles.local(UID)

        # Bound local character cannot be deleted from the cloud directly.
        with pytest.raises(ValueError, match="chat_sync_delete_bound_forbidden"):
            await runtime.profiles.delete_cloud_role(UID)
        assert service.delete_calls == []

        # Local delete creates tombstone; now cloud deletion is permitted.
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        assert runtime.state.binding(UID)["local_deleted_at"] is not None

        # First attempt fails transiently with 503: operationId stays persisted for retry.
        service.delete_status = 503
        with pytest.raises(ValueError):
            await runtime.profiles.delete_cloud_role(UID)
        assert len(service.delete_calls) == 1
        first_op_id = service.delete_calls[0]["json"]["operationId"]
        assert service.delete_calls[0]["raw"] == json.dumps(
            {"operationId": first_op_id}, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")

        # Malformed receipt (missing or wrong fields) is rejected without clearing intent.
        service.delete_status = 200
        service.delete_body = {"ownerId": OWNER, "characterSyncId": UID, "operationId": first_op_id, "deleted": False}
        with pytest.raises(ValueError, match="invalid_chat_sync_response"):
            await runtime.profiles.delete_cloud_role(UID)
        assert len(service.delete_calls) == 2
        assert service.delete_calls[1]["json"]["operationId"] == first_op_id

        # Valid 4-field receipt completes deletion and cleans intent + tombstoned binding + domain rows.
        service.delete_body = None
        result = await runtime.profiles.delete_cloud_role(UID)
        assert result == {"characterSyncId": UID, "deleted": True}
        assert len(service.delete_calls) == 3
        assert service.delete_calls[2]["json"]["operationId"] == first_op_id
        assert runtime.state.binding(UID) is None
        with closing(runtime.state._connect()) as conn:
            assert conn.execute("SELECT count(*) FROM sync_cloud_deletions").fetchone()[0] == 0
        with closing(store_connection(runtime.state.path.parent / "profiles.sqlite3")) as conn:
            assert conn.execute("SELECT count(*) FROM profile_state WHERE domain=?", (DOMAIN.key(),)).fetchone()[0] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_delete_cloud_role_treats_410_as_deleted_and_rejects_session_or_bound_changes(tmp_path, config):
    """410 character_deleted finishes cleanup; session change and unbound-with-active-binding fail closed."""
    runtime, service, session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        # Remove local character WITHOUT tombstoning binding yet -> non-tombstoned binding still blocks delete.
        config.data["猫娘"].pop("Synthetic")
        with pytest.raises(ValueError, match="chat_sync_delete_bound_forbidden"):
            await runtime.profiles.delete_cloud_role(UID)
        assert service.delete_calls == []

        # Tombstone binding, then simulate session change before send -> rejected without DELETE.
        assert await runtime.on_character_deleted(UID) is True
        original_token = session["snapshot"]["access_token"]

        async def logout_on_identity(request):
            if request.url.path.endswith("/identity"):
                session["snapshot"]["access_token"] = "changed-token"

        service.on_request = logout_on_identity
        with pytest.raises(ValueError, match="chat_sync_session_changed"):
            await runtime.profiles.delete_cloud_role(UID)
        assert service.delete_calls == []

        # Restore session and return 410 character_deleted -> treated as already deleted and cleaned up.
        service.on_request = None
        session["snapshot"]["access_token"] = original_token
        service.delete_status = 410
        service.delete_body = {"detail": "character_deleted"}
        result = await runtime.profiles.delete_cloud_role(UID)
        assert result == {"characterSyncId": UID, "deleted": True}
        assert runtime.state.binding(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_crud_delete_calls_tombstone_hook_on_success_and_rescue_but_not_on_rollback(tmp_path, monkeypatch):
    """Local delete in crud.py notifies chat sync after commit (normal & rescue), never on rollback or remote delete."""
    from main_routers.characters_router import crud
    from tests.unit.test_character_memory_regression import _make_config_manager
    from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid_normal = "1" * 32
    uid_fail = "2" * 32
    uid_rescue = "3" * 32
    uid_remote = "4" * 32
    chars = cm.load_characters()
    chars["猫娘"] = {
        "KeepMe": {"昵称": "keep", "_reserved": {"character_uid": "0" * 32}},
        "DeleteNormal": {"昵称": "norm", "_reserved": {"character_uid": uid_normal}},
        "DeleteRollback": {"昵称": "fail", "_reserved": {"character_uid": uid_fail}},
        ".": {"昵称": "bad", "_reserved": {"character_uid": uid_rescue}},
        "DeleteRemote": {"昵称": "rem", "_reserved": {"character_uid": uid_remote}},
    }
    chars["当前猫娘"] = "KeepMe"
    cm.save_characters(chars, bypass_write_fence=True)

    notified = []

    async def fake_on_deleted(config_mgr, uid):
        notified.append((config_mgr, uid))
        return True

    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {})
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=True))
    monkeypatch.setattr(crud._chat_sync_host, "_on_character_deleted", fake_on_deleted)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)

    # 1. Normal delete succeeds -> hook called with uid_normal.
    res = await crud._delete_catgirl_by_name("DeleteNormal")
    assert isinstance(res, dict) and res.get("success") is True
    assert [uid for _, uid in notified] == [uid_normal]

    # 2. Failed/rolled-back delete -> hook NOT called.
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=False))
    res_fail = await crud._delete_catgirl_by_name("DeleteRollback")
    assert getattr(res_fail, "status_code", None) == 500
    assert [uid for _, uid in notified] == [uid_normal]

    # 3. Unsafe-name rescue delete succeeds -> hook called with uid_rescue.
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=True))
    res_rescue = await crud._delete_catgirl_by_name(".")
    assert isinstance(res_rescue, dict) and res_rescue.get("success") is True
    assert [uid for _, uid in notified] == [uid_normal, uid_rescue]

    # 4. Remote retirement delete (_delete_synced_character) -> hook NOT called so active() binding check stays intact.
    assert await crud._delete_synced_character(uid_remote, AsyncMock()) is True
    assert [uid for _, uid in notified] == [uid_normal, uid_rescue]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken_mode", ["missing", "list_json"])
async def test_authoritative_read_rejects_default_fallback_on_missing_or_corrupt_config(tmp_path, broken_mode):
    """Missing or corrupt characters.json must not fall back to default roles and disable live bindings or allow cloud delete."""
    from tests.unit.test_character_memory_regression import _make_config_manager

    cm = _make_config_manager(tmp_path / "cm")
    char_path = cm.get_runtime_config_path("characters.json")
    char_path.parent.mkdir(parents=True, exist_ok=True)
    # Write a valid character first so we can enable binding.
    valid_payload = {
        "当前猫娘": "LiveRole",
        "猫娘": {"LiveRole": {"昵称": "live", "设定": "saved", "_reserved": {"character_uid": UID}}},
    }
    char_path.write_text(json.dumps(valid_payload), encoding="utf-8")

    runtime, service, _session = setup_runtime(tmp_path / "rt", CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(cm)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "LiveRole")

        # Now break characters.json and clear in-memory cache so non-authoritative read would return defaults.
        cm._characters_cache = None
        cm._characters_cache_dirty = False
        if broken_mode == "missing":
            char_path.unlink()
        else:
            char_path.write_text("[]", encoding="utf-8")

        # Orphan migration and retirement reconciliation must treat config as unreadable (None) and keep live binding intact.
        assert await runtime.migrate_orphan_bindings() == 0
        assert runtime._orphan_migration_done is False
        await runtime.reconcile_deleted_characters()
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None

        # Cloud deletion must also fail closed on unreadable config even for an unbound UID.
        unbound_uid = "9" * 32
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.delete_cloud_role(unbound_uid)
        assert service.delete_calls == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_orphan_scan_waits_for_character_config_mutation_lock_during_rolled_back_delete(tmp_path, config):
    """Holding character_config_mutation_lock prevents orphan scans from tombstoning an uncommitted delete that rolls back."""
    from utils.character_memory import character_config_mutation_lock

    runtime, _service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        await runtime.profiles.local(UID)

        saved_entry = config.data["猫娘"]["Synthetic"]
        scan_task = None
        async with character_config_mutation_lock:
            # Simulate CRUD saving config without the role before reload fails and rolls back.
            config.data["猫娘"].pop("Synthetic")
            scan_task = asyncio.create_task(runtime.migrate_orphan_bindings())
            await asyncio.sleep(0.05)
            assert not scan_task.done()
            # Rollback restores the character before releasing the mutation lock.
            config.data["猫娘"]["Synthetic"] = saved_entry

        assert await scan_task == 0
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_post_delete_commit_cleanups_still_notify_sync_when_cancelled_during_avatar_cleanup(monkeypatch):
    """Caller cancellation during avatar cleanup must not skip the chat sync tombstone notification."""
    from main_routers.characters_router import crud

    avatar_started = asyncio.Event()
    avatar_release = asyncio.Event()
    notified = []

    async def slow_avatar_cleanup(directory, uid):
        avatar_started.set()
        await avatar_release.wait()
        return True

    async def fake_notify(cm, uid):
        notified.append(uid)

    monkeypatch.setattr(crud, "_cleanup_deleted_chat_avatar", slow_avatar_cleanup)
    monkeypatch.setattr(crud, "_notify_local_character_deleted", fake_notify)

    # Simulate _cleanup_deleted_chat_avatar raising CancelledError after finishing its own retirement work.
    async def cancelling_avatar(directory, uid):
        avatar_started.set()
        await avatar_release.wait()
        raise asyncio.CancelledError

    monkeypatch.setattr(crud, "_cleanup_deleted_chat_avatar", cancelling_avatar)

    task = asyncio.create_task(crud._run_post_delete_commit_cleanups(SimpleNamespace(), None, UID))
    await avatar_started.wait()
    task.cancel()
    avatar_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert notified == [UID]


@pytest.mark.asyncio
async def test_410_retirement_clears_stale_cloud_deletion_intent_and_queue_failure_keeps_tombstone_retryable(tmp_path, config, monkeypatch):
    """Stale sync_cloud_deletions rows converge on 410 purge, and mid-tombstone queue failure leaves local_deleted_at NULL."""
    from main_routers.characters_router import crud
    from services.chat_sync import host as chat_sync_host
    from services.chat_sync import runtime as runtime_mod

    runtime, _service, _session = await retiring_runtime(tmp_path, config)
    try:
        config.data["猫娘"].pop("Synthetic")
        # Simulate a failure while clearing originals.sqlite3 mid-tombstone: enabled becomes 0 but local_deleted_at stays NULL.
        real_store_connection = runtime_mod.store_connection
        failed_once = {"flag": False}

        def flaky_store_connection(path):
            if str(path).endswith("originals.sqlite3") and not failed_once["flag"]:
                failed_once["flag"] = True
                raise sqlite3.OperationalError("synthetic queue cleanup failure")
            return real_store_connection(path)

        monkeypatch.setattr(runtime_mod, "store_connection", flaky_store_connection)
        assert await runtime.migrate_orphan_bindings() == 0
        partial = runtime.state.binding(UID)
        assert partial["enabled"] == 0
        assert partial["local_deleted_at"] is None

        # Retry succeeds, clears queues, and stamps local_deleted_at.
        assert await runtime.migrate_orphan_bindings() == 1
        assert runtime.state.binding(UID)["local_deleted_at"] is not None

        # Plant a stale cloud deletion intent, then let 410 retirement purge everything including sync_cloud_deletions.
        runtime.state.get_or_create_cloud_deletion(OWNER, UID)
        other_intent = runtime.state.get_or_create_cloud_deletion(OTHER_OWNER, UID)
        monkeypatch.setattr(crud, "get_config_manager", lambda: config)
        monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
        monkeypatch.setattr(
            chat_sync_host,
            "_delete_character",
            lambda uid, before_delete: crud._delete_synced_character(uid, before_delete),
        )
        await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID) is None
        with closing(runtime.state._connect()) as conn:
            assert conn.execute("SELECT count(*) FROM sync_cloud_deletions WHERE character_uid=?", (UID,)).fetchone()[0] == 1
        assert runtime.state.get_or_create_cloud_deletion(OTHER_OWNER, UID) == other_intent
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_maintenance_mode_error_is_normalized_for_orphan_scan_and_cloud_delete(tmp_path, config):
    """MaintenanceModeError from authoritative config load must not crash scheduler_tick or allow cloud delete."""
    from utils.cloudsave_runtime import MaintenanceModeError

    runtime, service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        async def maintenance_load(**_kwargs):
            raise MaintenanceModeError("maintenance_readonly")

        config.aload_characters = maintenance_load

        # Orphan migration and reconcile treat MaintenanceModeError as unavailable config, never crashing.
        assert await runtime.migrate_orphan_bindings() == 0
        assert runtime._orphan_migration_done is False
        await runtime.reconcile_deleted_characters()
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None

        # Cloud deletion fails closed with chat_sync_unavailable.
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.delete_cloud_role("8" * 32)
        assert service.delete_calls == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_tombstone_clears_recent_and_long_term_memory_pending_and_purge_forgets_before_deleting_binding(tmp_path, config):
    """Tombstoning clears recent/long-term memory outbound state; purge calls forget() before removing binding."""
    from services.chat_sync.recent import RecentMemorySync

    runtime, _service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        # Attach recent_memory and a mock long_term_memory adapter to verify cleanup & ordering.
        recent_sync = RecentMemorySync(runtime.state.path, SimpleNamespace())
        runtime.recent_memory = recent_sync
        recent_sync.prepare(DOMAIN.key(), {"upserts": [{"id": "m1"}], "removedIds": []}, [{"id": "m1"}])
        assert recent_sync.state(DOMAIN.key())["pending"] is not None

        forgotten = []
        fail_forget = {"flag": False}

        def fake_forget(uid):
            forgotten.append(uid)
            if fail_forget["flag"]:
                raise OSError("synthetic forget failure")

        runtime.long_term_memory = SimpleNamespace(adapter=SimpleNamespace(forget=fake_forget))

        # Local delete tombstone clears recent_memory_state.pending and calls long_term_memory.adapter.forget(uid).
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        assert recent_sync.state(DOMAIN.key())["pending"] is None
        assert recent_sync.state(DOMAIN.key())["base"] == []
        assert forgotten == [UID]

        # If forget(uid) fails during _purge_cloud_deleted_character, sync_bindings and sync_cloud_deletions remain intact
        # AND the writer is not quarantined, so a subsequent retry succeeds cleanly.
        intent = runtime.state.get_or_create_cloud_deletion(OWNER, UID)
        runtime.state.mark_cloud_deleted(OWNER, UID, intent["operation_id"])
        _, fingerprint = await runtime._session()
        epoch = runtime.writer.epoch()
        fail_forget["flag"] = True
        with pytest.raises(OSError, match="synthetic forget failure"):
            runtime._purge_cloud_deleted_character(OWNER, UID, intent["operation_id"], fingerprint, epoch)
        assert runtime.state.binding(UID) is not None
        with closing(runtime.state._connect()) as conn:
            assert conn.execute("SELECT count(*) FROM sync_cloud_deletions WHERE character_uid=?", (UID,)).fetchone()[0] == 1

        # Once forget(uid) succeeds, binding and deletion intent are deleted cleanly.
        fail_forget["flag"] = False
        runtime._purge_cloud_deleted_character(OWNER, UID, intent["operation_id"], fingerprint, epoch)
        assert runtime.state.binding(UID) is None
        with closing(runtime.state._connect()) as conn:
            assert conn.execute("SELECT count(*) FROM sync_cloud_deletions WHERE character_uid=?", (UID,)).fetchone()[0] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", ["immediate", "migration", "poll"])
async def test_local_delete_preserves_chat_deletions_and_clears_stale_profile_import(tmp_path, config, monkeypatch, recovery):
    """Explicit local delete preserves unsent chat_deletions until cloud purge and clears obsolete profile_imports."""
    service = CloudDeleteService()
    runtime, _, _ = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        directory = runtime.state.path.parent

        # Seed both an unsent user message deletion and a stale unfinished profile_imports marker.
        with closing(store_connection(directory / "originals.sqlite3")) as conn, conn:
            conn.execute(
                "INSERT INTO chat_deletions(domain,deletion_id,payload,sha256) VALUES (?,?,?,?)",
                (DOMAIN.key(), "del-1", b"{}", "0" * 64),
            )
        runtime.profiles.store.import_intent(
            DOMAIN.key(), {"revision": 1, "profileHash": "f" * 64, "profile": {"name": "Synthetic"}}
        )
        assert runtime.profiles.store.unfinished_import(DOMAIN.key()) is not None

        # Explicit local delete tombstones the binding, preserves chat_deletions, and clears profile_imports.
        binding_id = runtime.state.binding(UID)["binding_id"]
        runtime.profiles.store.queue_default_version(binding_id, "stale")
        config.data["猫娘"].pop("Synthetic")
        if recovery == "immediate":
            assert await runtime.on_character_deleted(UID) is True
        else:
            def unavailable(*args, **kwargs):
                raise sqlite3.OperationalError("queue temporarily unavailable")

            with monkeypatch.context() as m:
                m.setattr(runtime, "_clear_local_delete_queues_locked", unavailable)
                with pytest.raises(sqlite3.OperationalError):
                    await runtime.on_character_deleted(UID)
            assert runtime.profiles.store.unfinished_import(DOMAIN.key()) is not None
            # The pre-migration desktop UPDATE cannot reactivate a partially cleaned binding.
            with closing(runtime.state._connect()) as conn, conn:
                assert conn.execute("UPDATE sync_bindings SET enabled=1 WHERE character_uid=?", (UID,)).rowcount == 0
            service.requests.clear()
            with pytest.raises(ValueError, match="chat_sync_binding_changed"):
                await runtime.enable(UID, "Synthetic")
            assert not any(r.method in {"PUT", "POST"} for r in service.requests)
            if recovery == "migration":
                assert await runtime.migrate_orphan_bindings() == 1
            else:
                await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID)["local_deleted_at"] is not None
        from services.chat_sync.runtime import queue_default_prompt_version
        config.app_docs_dir = tmp_path
        monkeypatch.setattr("services.chat_sync.runtime.get_desktop_chat_sync_runtime", AsyncMock(return_value=runtime))
        await queue_default_prompt_version(config, UID, "delayed")
        assert runtime.profiles.store.pending_default_version(binding_id) is None
        assert runtime.profiles.store.unfinished_import(DOMAIN.key()) is None
        with closing(store_connection(directory / "originals.sqlite3")) as conn:
            assert conn.execute("SELECT count(*) FROM chat_deletions WHERE domain=?", (DOMAIN.key(),)).fetchone()[0] == 1

        # Cloud deletion now succeeds (not stuck on stale profile_imports) and purges chat_deletions.
        result = await runtime.profiles.delete_cloud_role(UID)
        assert result == {"characterSyncId": UID, "deleted": True}
        with closing(store_connection(directory / "originals.sqlite3")) as conn:
            assert conn.execute("SELECT count(*) FROM chat_deletions WHERE domain=?", (DOMAIN.key(),)).fetchone()[0] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unexpected_runtime_error_and_non_authoritative_disk_config_fail_closed(tmp_path, config):
    """Unexpected config RuntimeError does not crash orphan scans, and disk-backed configs must support require_authoritative."""
    from services.chat_sync.profile_sync import aload_authoritative_characters

    runtime, service, _ = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        async def runtime_error_load(**_kwargs):
            raise RuntimeError("unexpected_config_save_failure")

        config.aload_characters = runtime_error_load
        assert await runtime.migrate_orphan_bindings() == 0
        await runtime.reconcile_deleted_characters()
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.delete_cloud_role("8" * 32)
        assert service.delete_calls == []

        class LegacyDiskConfig:
            def load_characters(self):
                return {"猫娘": {}}

            async def aload_characters(self):
                return {"猫娘": {}}

        with pytest.raises(ValueError, match="character_config_not_authoritative"):
            await aload_authoritative_characters(LegacyDiskConfig())
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["identity", "purge"])
@pytest.mark.parametrize("resume", ["deadline", "new_login"])
async def test_confirmed_cleanup_backs_off_before_identity_and_never_replays_delete(
    tmp_path, config, monkeypatch, failure, resume,
):
    runtime, service, session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        config.data["猫娘"].pop("Synthetic")
        intent = runtime.state.get_or_create_cloud_deletion(OWNER, UID)
        runtime.state.mark_cloud_deleted(OWNER, UID, intent["operation_id"])
        identity = AsyncMock(wraps=runtime._identity)
        monkeypatch.setattr(runtime, "_identity", identity)
        with monkeypatch.context() as m:
            if failure == "identity":
                identity.side_effect = ValueError("chat_sync_network_unavailable")
            else:
                def locked(*args):
                    raise sqlite3.OperationalError("locked")

                m.setattr(runtime, "_purge_cloud_deleted_character", locked)
            await runtime.reconcile_deleted_characters()
            runtime.test_clock[0] += 30_000
            await runtime.reconcile_deleted_characters()
            assert identity.await_count == 1
            assert runtime.state.confirmed_cloud_deletions()

        identity.side_effect = None
        if resume == "new_login":
            session["snapshot"]["access_token"] = "fresh-token"
        else:
            runtime.test_clock[0] += 5 * 60_000
        await runtime.reconcile_deleted_characters()
        assert identity.await_count == 2
        assert not runtime.state.confirmed_cloud_deletions()
        assert not any(r.method == "DELETE" for r in service.requests)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud_purge", [False, True])
async def test_legacy_unbound_deletion_survives_local_cleanup_until_recovery_or_cloud_purge(tmp_path, config, cloud_purge):
    from services.chat_sync.ledger import ChatOriginal
    from services.chat_sync.source import ChatOriginalSource

    runtime, _, _ = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        path = runtime.state.path.parent / "sources.sqlite3"
        source = ChatOriginalSource(path)
        pending, sent, live = ("1" * 32, "2" * 32, "3" * 32)
        for message_id in (pending, sent, live):
            source.commit_unbound(UID, message_id, ChatOriginal("user", "synthetic"))
        with closing(store_connection(path)) as conn, conn:
            conn.execute("UPDATE source_unbound SET deleted=1, deletion_pending=(record_id=?) WHERE record_id!=?",
                         (pending, live))
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID)
        with closing(store_connection(path)) as conn:
            assert conn.execute("SELECT record_id,original FROM source_unbound WHERE uid=?", (UID,)).fetchall() == [
                (pending, None)
            ]
        if cloud_purge:
            await runtime.profiles.delete_cloud_role(UID)
        runtime.prepare_writer_recovery()
        with closing(store_connection(path)) as conn:
            rows = conn.execute("SELECT owner,message_id FROM source_recovery_delete_ids WHERE uid=?", (UID,)).fetchall()
            assert rows == ([] if cloud_purge else [(None, pending)])
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_confirmed_unbound_delete_resumes_only_local_cleanup_for_matching_owner(tmp_path, config):
    runtime, service, session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        confirmed = runtime.state.get_or_create_cloud_deletion(OWNER, UID)
        pending = runtime.state.get_or_create_cloud_deletion(OWNER, "e" * 32)
        runtime.state.mark_cloud_deleted(OWNER, UID, confirmed["operation_id"])
        # Neither a live local character nor an unrelated login permits purging.
        await runtime.reconcile_deleted_characters()
        assert runtime.state.confirmed_cloud_deletions()
        config.data["猫娘"].pop("Synthetic")
        service.owner = OTHER_OWNER
        session["snapshot"]["access_token"] = "other-owner-token"
        await runtime.reconcile_deleted_characters()
        assert runtime.state.confirmed_cloud_deletions()
        service.owner = OWNER
        session["snapshot"]["access_token"] = "owner-token"
        runtime.profiles.store.import_intent(DOMAIN.key(), {"revision": 1})
        await runtime.reconcile_deleted_characters()
        assert runtime.state.confirmed_cloud_deletions()
        runtime.profiles.store.complete_import(DOMAIN.key())
        await runtime.scheduler_tick()
        await runtime._flights["retirement"]
        assert not runtime.state.confirmed_cloud_deletions()
        assert runtime.state.get_or_create_cloud_deletion(OWNER, "e" * 32) == pending
        assert not any(r.method == "DELETE" for r in service.requests)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unbound_intent_recovery_requires_authoritative_missing_uid(tmp_path, config, monkeypatch):
    runtime, _, _ = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        runtime.state.save_choice(UID, True)
        runtime.state.queue_new_role(UID, {"requestId": "req-1"})
        await runtime.migrate_orphan_bindings()
        assert runtime.state.choices()[UID]
        config.data["猫娘"].pop("Synthetic")
        with monkeypatch.context() as m:
            def fail_read(uid):
                raise sqlite3.OperationalError("temporary read error")

            m.setattr(runtime.state, "binding", fail_read)
            with pytest.raises(sqlite3.OperationalError):
                await runtime.on_character_deleted(UID)
            m.setattr(runtime, "_local_character_uids", AsyncMock(return_value=None))
            await runtime.migrate_orphan_bindings()
            assert runtime.state.new_role(UID) is not None
            assert runtime.state.choices()[UID]
        await runtime.scheduler_tick()
        assert UID not in runtime.state.choices()
        assert runtime.state.new_role(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unbound_local_delete_clears_saved_role_intents_without_spurious_writes(tmp_path, config):
    """Deleting an unbound role clears sync_new_roles/sync_choices and skips writes when no intent exists."""
    runtime, _service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        unbound_uid = "d" * 32
        other_unbound_uid = "e" * 32
        epoch = runtime.writer.epoch()
        runtime.state.save_choice(unbound_uid, True)
        runtime.state.queue_new_role(
            unbound_uid,
            {"requestId": "req-1", "displayName": "Draft", "canonical": "{}", "epoch": list(epoch)},
        )
        assert runtime.state.new_role(unbound_uid) is not None
        assert runtime.state.choices().get(unbound_uid) is True

        # Deleting the unbound role removes both saved intent rows.
        assert await runtime.on_character_deleted(unbound_uid) is False
        assert runtime.state.new_role(unbound_uid) is None
        assert unbound_uid not in runtime.state.choices()

        # Deleting an unrelated unbound role with no intents does not advance the writer head.
        head_before = runtime.writer.check()["heads"]["state.sqlite3"]
        assert await runtime.on_character_deleted(other_unbound_uid) is False
        head_after = runtime.writer.check()["heads"]["state.sqlite3"]
        assert head_after == head_before
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_corrupt_null_character_entry_is_rejected_and_does_not_tombstone_or_delete(tmp_path, config):
    """A corrupted null/non-dict character entry fails closed in orphan scans and cloud deletion."""
    runtime, service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        # Corrupt Synthetic's entry to null while keeping the top-level dict structure.
        config.data["猫娘"]["Synthetic"] = None
        assert await runtime.migrate_orphan_bindings() == 0
        assert runtime._orphan_migration_done is False
        await runtime.reconcile_deleted_characters()
        binding = runtime.state.binding(UID)
        assert binding["enabled"] == 1
        assert binding["local_deleted_at"] is None
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.delete_cloud_role("9" * 32)
        assert service.delete_calls == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_delete_cloud_role_blocks_send_if_session_changes_during_before_send_reads(tmp_path, config):
    """Account switch occurring during before_send's local checks must abort before HTTP DELETE."""
    service = CloudDeleteService()
    runtime, _, session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        target_uid = "7" * 32
        real_has_local = runtime.profiles.adapter.has_local_character
        calls = {"count": 0}

        async def switch_session_on_second_check(uid):
            calls["count"] += 1
            result = await real_has_local(uid)
            if calls["count"] == 2:
                # Simulate account switch right after before_send reads local config.
                session["snapshot"]["access_token"] = "switched-account-token"
                session["snapshot"]["local_user_id"] = "other-user"
            return result

        runtime.profiles.adapter.has_local_character = switch_session_on_second_check
        with pytest.raises(ValueError, match="chat_sync_session_changed"):
            await runtime.profiles.delete_cloud_role(target_uid)
        assert service.delete_calls == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_sync_choice_waits_for_character_mutation_lock_and_rejects_after_delete(tmp_path, config):
    """In-flight sync choice cannot recreate sync_new_roles/sync_choices after a concurrent local delete."""
    from utils.character_memory import character_config_mutation_lock

    runtime, _service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        async with character_config_mutation_lock:
            choice_task = asyncio.create_task(runtime.save_character_sync_choice(UID, "Synthetic", True))
            await asyncio.sleep(0)
            assert not choice_task.done()
            # Local deletion commits and clears intents before releasing the lock.
            config.data["猫娘"].pop("Synthetic")
            await runtime.on_character_deleted(UID)
        with pytest.raises(ValueError, match="chat_sync_character_not_found"):
            await choice_task
        assert runtime.state.new_role(UID) is None
        assert UID not in runtime.state.choices()
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [False, True])
async def test_mismatched_account_does_not_consume_tombstone_six_hour_budget(tmp_path, config, timeout):
    """Logging into account B does not block account A's first tombstone retirement check."""
    service = CloudDeleteService()
    runtime, _, session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        service.profile_requests.clear()

        # Account B is logged in: owner mismatch skips GET, fences session B against 30s polling,
        # and must NOT consume A's 6-hour due_at.
        service.requests.clear()
        service.owner = OTHER_OWNER
        session["snapshot"]["access_token"] = "other-owner-token"
        async def identity_timeout(request):
            if request.url.path.endswith("/identity"):
                raise httpx.ReadTimeout("identity timeout", request=request)

        if timeout:
            service.on_request = identity_timeout
        await runtime.reconcile_deleted_characters()
        assert runtime.scheduler.due_at(DOMAIN.key(), "retirement") == 0
        identity_gets = [req for req in service.requests if req.url.path.endswith("/identity")]
        profile_gets = [req for req in service.requests if req.url.path.endswith(f"/{UID}/profile")]
        assert len(identity_gets) == 1
        assert len(profile_gets) == 0

        # Advancing 30s while still on account B must NOT re-poll identity or profile.
        runtime.test_clock[0] += 30_000
        await runtime.reconcile_deleted_characters()
        identity_gets = [req for req in service.requests if req.url.path.endswith("/identity")]
        profile_gets = [req for req in service.requests if req.url.path.endswith(f"/{UID}/profile")]
        assert len(identity_gets) == 1
        assert len(profile_gets) == 0

        # Switching back to account A within 6 hours runs A's first check immediately.
        service.on_request = None
        service.owner = OWNER
        session["snapshot"]["access_token"] = "owner-a-token"
        await runtime.reconcile_deleted_characters()
        profile_gets = [req for req in service.requests if req.url.path.endswith(f"/{UID}/profile")]
        assert len(profile_gets) == 1

        # Subsequent check within 6 hours under A is suppressed by persisted due_at.
        runtime.test_clock[0] += 60_000
        await runtime.reconcile_deleted_characters()
        profile_gets = [req for req in service.requests if req.url.path.endswith(f"/{UID}/profile")]
        assert len(profile_gets) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_orphan_reconcile_throttles_on_outage_and_local_cleanup_failure_and_stops_on_quarantine(tmp_path, config, monkeypatch):
    """Outages and local cleanup errors still enforce the 6h cadence, and WriterQuarantined sends no remote requests."""
    from services.chat_sync import runtime as runtime_mod
    from services.chat_sync.writer import WriterQuarantined

    service = CloudDeleteService()
    runtime, _, _session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        service.requests.clear()

        # Case 1: Service outage (503) still persists the 6-hour interval at claim time.
        service.profile_status = 503
        await runtime.reconcile_deleted_characters()
        first_count = len(service.requests)
        assert first_count > 0
        runtime.test_clock[0] += 30_000
        await runtime.reconcile_deleted_characters()
        assert len(service.requests) == first_count

        # Case 2: Local queue cleanup failure on an untombstoned orphan still uses the 6h cadence when cloud returns 200.
        runtime.test_clock[0] += ORPHAN_RETIREMENT_INTERVAL_MS + 1_000
        with closing(runtime.state._connect()) as conn, conn:
            conn.execute("UPDATE sync_bindings SET local_deleted_at=NULL WHERE character_uid=?", (UID,))
        service.profile_status = 200
        service.requests.clear()
        real_store_connection = runtime_mod.store_connection

        def fail_originals(path):
            if str(path).endswith("originals.sqlite3"):
                raise sqlite3.OperationalError("synthetic queue open error")
            return real_store_connection(path)

        monkeypatch.setattr(runtime_mod, "store_connection", fail_originals)
        await runtime.reconcile_deleted_characters()
        profile_gets = [req for req in service.requests if req.url.path.endswith(f"/{UID}/profile")]
        assert len(profile_gets) == 1
        runtime.test_clock[0] += 30_000
        await runtime.reconcile_deleted_characters()
        profile_gets = [req for req in service.requests if req.url.path.endswith(f"/{UID}/profile")]
        assert len(profile_gets) == 1

        # Case 3: WriterQuarantined aborts reconciliation without issuing any remote HTTP requests.
        runtime.test_clock[0] += ORPHAN_RETIREMENT_INTERVAL_MS + 1_000
        service.requests.clear()
        monkeypatch.setattr(
            runtime, "_tombstone_local_deleted_binding",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(WriterQuarantined()),
        )
        await runtime.reconcile_deleted_characters()
        assert service.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_profile_approve_cannot_repopulate_outbox_after_local_delete_and_sibling_corrupt_allows_choice(tmp_path, config):
    """Profile approve rejects tombstoned bindings, and a corrupt sibling does not block toggling a healthy role."""
    runtime, _service, _session = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        local = await runtime.profiles.local(UID)

        # Corrupting an unrelated sibling entry must not prevent toggling sync on the healthy Synthetic role.
        config.data["猫娘"]["CorruptSibling"] = None
        await runtime.save_character_sync_choice(UID, "Synthetic", False)
        assert runtime.state.binding(UID)["enabled"] == 0
        config.data["猫娘"].pop("CorruptSibling")

        # Once locally deleted & tombstoned, profile approve is rejected and leaves profile_outbox empty.
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        with pytest.raises(ValueError, match="chat_sync_not_bound"):
            await runtime.profiles.approve(UID, local["local_hash"], local["head_revision"])
        with closing(store_connection(runtime.state.path.parent / "profiles.sqlite3")) as conn:
            assert conn.execute("SELECT count(*) FROM profile_outbox WHERE domain=?", (DOMAIN.key(),)).fetchone()[0] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_orphan_reconcile_preserves_six_hour_due_on_read_timeout_and_session_unavailable(tmp_path, config, monkeypatch):
    """Profile timeouts retain the 6h deadline while login failures back off per session."""
    service = CloudDeleteService()
    runtime, _, _session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        config.data["猫娘"].pop("Synthetic")
        assert await runtime.on_character_deleted(UID) is True
        service.requests.clear()

        # 1) httpx.ReadTimeout on /profile must preserve the 6-hour due_at across 31s intervals.
        timeout_calls = {"count": 0}

        async def raise_timeout(request):
            if request.url.path.endswith(f"/{UID}/profile"):
                timeout_calls["count"] += 1
                raise httpx.ReadTimeout("simulated timeout", request=request)

        service.on_request = raise_timeout
        for _ in range(3):
            await runtime.reconcile_deleted_characters()
            runtime.test_clock[0] += 31_000
        assert timeout_calls["count"] == 1

        # Once the 6-hour interval expires, reconciliation runs again.
        runtime.test_clock[0] += ORPHAN_RETIREMENT_INTERVAL_MS
        await runtime.reconcile_deleted_characters()
        assert timeout_calls["count"] == 2

        # 2) chat_sync_session_unavailable suppresses retries on the next scheduler tick.
        runtime.test_clock[0] += ORPHAN_RETIREMENT_INTERVAL_MS + 1_000
        service.on_request = None
        session_calls = {"count": 0}

        async def unavailable_session():
            session_calls["count"] += 1
            raise ValueError("chat_sync_session_unavailable")

        monkeypatch.setattr(runtime, "_session", unavailable_session)
        await runtime.reconcile_deleted_characters()
        runtime.test_clock[0] += 31_000
        await runtime.reconcile_deleted_characters()
        assert session_calls["count"] == 1

        # 3) Normal sync channels (e.g. pull) still clear due_at=0 on chat_sync_network_unavailable.
        assert runtime.scheduler.claim(DOMAIN.key(), "pull", 1, "sess") is True
        assert runtime.scheduler.due_at(DOMAIN.key(), "pull") > 0
        runtime.scheduler.failure(DOMAIN.key(), "pull", 1, "sess", ValueError("chat_sync_network_unavailable"))
        assert runtime.scheduler.due_at(DOMAIN.key(), "pull") == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_corrupt_character_uid_and_before_send_require_epoch_session_switch_fail_closed(tmp_path, config, monkeypatch):
    """Malformed _reserved.character_uid fails closed, and account switch during require_epoch aborts DELETE."""
    service = CloudDeleteService()
    runtime, _, session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        # 1) Corrupting _reserved.character_uid must not cause Synthetic to be tombstoned as missing.
        config.data["猫娘"]["Synthetic"]["_reserved"]["character_uid"] = "corrupted-uid"
        assert await runtime.migrate_orphan_bindings() == 0
        await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID)["enabled"] == 1
        assert runtime.state.binding(UID)["local_deleted_at"] is None
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.delete_cloud_role("9" * 32)
        assert service.delete_calls == []

        # Restore valid UID, then verify session switch during require_epoch inside before_send blocks DELETE.
        config.data["猫娘"]["Synthetic"]["_reserved"]["character_uid"] = UID
        target_uid = "6" * 32
        real_require_epoch = runtime.writer.require_epoch
        real_has_local = runtime.profiles.adapter.has_local_character
        roster_reads = 0

        async def track_roster_read(uid):
            nonlocal roster_reads
            result = await real_has_local(uid)
            roster_reads += 1
            return result

        def switch_during_final_require_epoch(expected):
            result = real_require_epoch(expected)
            # Switch after the before_send roster check, independent of identity request internals.
            if roster_reads == 2:
                session["snapshot"]["access_token"] = "switched-during-writer-wait"
                session["snapshot"]["local_user_id"] = "other-user"
            return result

        monkeypatch.setattr(runtime.profiles.adapter, "has_local_character", track_roster_read)
        monkeypatch.setattr(runtime.writer, "require_epoch", switch_during_final_require_epoch)
        with pytest.raises(ValueError, match="chat_sync_session_changed"):
            await runtime.profiles.delete_cloud_role(target_uid)
        assert roster_reads == 2
        assert not any(r.method == "DELETE" and r.url.path.endswith("/" + target_uid) for r in service.requests)
    finally:
        await runtime.close()


def test_pending_cleanup_invalidates_pre_delete_activation_of_paused_binding(tmp_path):
    state = DesktopSyncState(tmp_path / "state.sqlite3")
    state.activate(state.prepare_binding(DOMAIN), "b" * 32)
    state.pause(UID)
    stale = state.prepare_binding(DOMAIN)
    pending = state.disable_for_local_delete(UID, expected_binding=stale)
    cleaned = state.clear_delete_cleanup_pending(UID, expected_binding=pending)
    assert state.clear_delete_cleanup_pending(UID) == cleaned
    with pytest.raises(ValueError, match="chat_sync_binding_changed"):
        state.activate(stale, "c" * 32)
    assert state.activate(state.prepare_binding(DOMAIN), "d" * 32)["enabled"]


@pytest.mark.parametrize("paused", [False, True])
def test_legacy_reactivation_clears_stale_tombstone_on_upgrade(tmp_path, paused):
    path = tmp_path / "state.sqlite3"
    state = DesktopSyncState(path)
    state.activate(state.prepare_binding(DOMAIN), "b" * 32)
    state.mark_local_deleted(UID, 1000)
    assert DesktopSyncState(path).binding(UID)["local_deleted_at"] == 1000
    with closing(state._connect()) as conn, conn:
        if not paused:
            # Exercise the upgrade repair for a database that predates the trigger.
            conn.execute("DROP TRIGGER clear_legacy_activation_tombstone")
        conn.execute("UPDATE sync_bindings SET enabled=1, generation=generation+1, "
                     "activation_state='confirmed', binding_id=? WHERE character_uid=?", ("c" * 32, UID))
    if paused:
        state.pause(UID)
    upgraded = DesktopSyncState(path).binding(UID)
    assert bool(upgraded["enabled"]) is not paused
    assert upgraded["local_deleted_at"] is None
    assert DesktopSyncState(path).binding(UID) == upgraded


@pytest.mark.asyncio
async def test_orphan_identity_failure_retries_same_login_after_five_minutes(tmp_path, config, monkeypatch):
    runtime, service, _ = setup_runtime(tmp_path, CloudDeleteService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        config.data["猫娘"].pop("Synthetic")
        await runtime.on_character_deleted(UID)
        identity = AsyncMock(side_effect=[ValueError("chat_sync_network_unavailable"), OWNER])
        monkeypatch.setattr(runtime, "_identity", identity)
        service.requests.clear()
        await runtime.reconcile_deleted_characters()
        runtime.test_clock[0] += 5 * 60_000 - 1
        await runtime.reconcile_deleted_characters()
        assert identity.await_count == 1
        assert runtime.scheduler.due_at(DOMAIN.key(), "retirement") == 0
        runtime.test_clock[0] += 1
        await runtime.reconcile_deleted_characters()
        assert identity.await_count == 2
        assert len([r for r in service.requests if r.url.path.endswith("/profile")]) == 1
        assert runtime.scheduler.due_at(DOMAIN.key(), "retirement") == runtime.test_clock[0] + ORPHAN_RETIREMENT_INTERVAL_MS
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_interrupted_delete_cleanup_blocks_reactivation_and_import_rejects_concurrent_delete(tmp_path, config, monkeypatch):
    """Pending delete cleanup blocks direct activation and finishes before re-import; mid-import delete fails complete_import."""
    from services.chat_sync import host as chat_sync_host
    from tests.unit.test_character_profile_sync import head

    service = ProfileService()
    runtime, _, _session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")

        # 1) Simulate forget() failing during local delete -> delete_cleanup_pending stays 1.
        fail_forget = {"flag": True}
        forgotten = []

        def flaky_forget(uid):
            forgotten.append(uid)
            if fail_forget["flag"]:
                raise OSError("locked long-term snapshot")

        runtime.long_term_memory = SimpleNamespace(adapter=SimpleNamespace(forget=flaky_forget))
        config.data["猫娘"].pop("Synthetic")
        with pytest.raises(OSError, match="locked long-term snapshot"):
            await runtime.on_character_deleted(UID)
        pending_binding = runtime.state.binding(UID)
        assert pending_binding["enabled"] == 0
        assert pending_binding["local_deleted_at"] is None
        assert pending_binding["delete_cleanup_pending"] == 1

        # Direct activate() refuses while delete_cleanup_pending == 1.
        with pytest.raises(ValueError, match="chat_sync_binding_changed"):
            runtime.state.activate(pending_binding, "a" * 32)

        # Re-importing while forget() still fails aborts cleanly without reactivating or quarantining.
        service.head = head(
            {"schemaVersion": 1, "name": "Synthetic", "nickname": "N", "systemPrompt": "P", "fields": [], "persona": None},
            1,
        )
        with pytest.raises(OSError, match="locked long-term snapshot"):
            await runtime.profiles.import_role(UID, service.head["revision"], service.head["profileHash"])
        assert runtime.state.binding(UID)["enabled"] == 0
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1
        runtime.writer.check()

        # Once forget() succeeds, re-import clears delete_cleanup_pending; if local delete runs during
        # init_one_catgirl, import_role must raise chat_sync_binding_changed instead of returning enabled=True.
        fail_forget["flag"] = False

        async def delete_during_init(name, is_new=False):
            config.data["猫娘"].pop(name, None)
            await runtime.on_character_deleted(UID)

        monkeypatch.setattr(chat_sync_host, "get_init_one_catgirl", lambda: delete_during_init)
        with pytest.raises(ValueError, match="chat_sync_binding_changed"):
            await runtime.profiles.import_role(UID, service.head["revision"], service.head["profileHash"])
        assert runtime.state.binding(UID)["enabled"] == 0
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unfinished_import_read_error_on_one_role_does_not_block_other_role_410_reconcile(tmp_path, config, monkeypatch):
    """A profiles.sqlite3 error reading unfinished_import for one missing role still lets another role purge on 410."""
    from main_routers.characters_router import crud
    from services.chat_sync import host as chat_sync_host

    runtime, _service, _session = await retiring_runtime(tmp_path, config)
    try:
        other_uid = "b" * 32
        # Add a second binding whose local role is missing and whose unfinished_import read raises sqlite3.Error.
        from services.chat_sync.ledger import ChatDomain
        other_domain = ChatDomain(OWNER, other_uid).key()
        runtime.state.prepare_binding(ChatDomain(OWNER, other_uid))
        config.data["猫娘"].pop("Other")

        real_unfinished = runtime.profiles.store.unfinished_import

        def flaky_unfinished(domain):
            if domain == other_domain:
                raise sqlite3.OperationalError("corrupt import row")
            return real_unfinished(domain)

        monkeypatch.setattr(runtime.profiles.store, "unfinished_import", flaky_unfinished)
        monkeypatch.setattr(runtime.profiles.adapter, "delete", AsyncMock(return_value=True))
        await runtime.reconcile_deleted_characters()
        # UID (whose cloud profile returns 410) was still purged cleanly despite other_uid's import read error.
        assert runtime.state.binding(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_local_tombstone_cleanup_error_does_not_block_independent_410_retirement(tmp_path, config, monkeypatch):
    """A transient queue-DB error during local orphan tombstoning still lets cloud 410 purge proceed."""
    from main_routers.characters_router import crud
    from services.chat_sync import host as chat_sync_host
    from services.chat_sync import runtime as runtime_mod

    runtime, _service, _session = await retiring_runtime(tmp_path, config)
    try:
        config.data["猫娘"].pop("Synthetic")
        real_store_connection = runtime_mod.store_connection
        failed_once = {"flag": False}

        def fail_first_originals(path):
            if str(path).endswith("originals.sqlite3") and not failed_once["flag"]:
                failed_once["flag"] = True
                raise sqlite3.OperationalError("synthetic queue open error")
            return real_store_connection(path)

        monkeypatch.setattr(runtime_mod, "store_connection", fail_first_originals)
        monkeypatch.setattr(crud, "get_config_manager", lambda: config)
        monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
        monkeypatch.setattr(
            chat_sync_host,
            "_delete_character",
            lambda uid, before_delete: crud._delete_synced_character(uid, before_delete),
        )
        await runtime.reconcile_deleted_characters()
        assert failed_once["flag"] is True
        # Despite the failed local tombstone queue cleanup, remote 410 still purged the binding.
        assert runtime.state.binding(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_enable_finishes_pending_delete_cleanup_for_restored_character_and_keeps_guards(tmp_path, config, monkeypatch):
    """Restored same-UID roles can re-enable after interrupted delete cleanup without weakening guards."""
    service = ProfileService()
    runtime, _, session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    runtime.current_character_uid_provider = AsyncMock(return_value=UID)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        saved_card = dict(config.data["猫娘"]["Synthetic"])

        fail_forget = {"flag": True}
        forget_calls = []

        def flaky_forget(uid):
            forget_calls.append(uid)
            if fail_forget["flag"]:
                raise OSError("locked long-term snapshot")

        runtime.long_term_memory = SimpleNamespace(adapter=SimpleNamespace(forget=flaky_forget))
        config.data["猫娘"].pop("Synthetic")
        with pytest.raises(OSError, match="locked long-term snapshot"):
            await runtime.on_character_deleted(UID)
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1
        assert len(forget_calls) == 1

        # 1) While the local character is still absent, enable() refuses and does not clear pending cleanup.
        with pytest.raises(ValueError, match="chat_sync_binding_changed"):
            await runtime.enable(UID, "Synthetic")
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1
        assert len(forget_calls) == 1

        # 2) Restore local card from backup; while forget() still fails, enable() aborts without quarantining.
        config.data["猫娘"]["Synthetic"] = dict(saved_card)
        with pytest.raises(OSError, match="locked long-term snapshot"):
            await runtime.enable(UID, "Synthetic")
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1
        assert runtime.state.binding(UID)["enabled"] == 0
        assert len(forget_calls) == 2
        runtime.writer.check()

        # 3) Mismatched account cannot clear pending cleanup or call forget().
        other_owner = "00000000-0000-4000-8000-000000000099"
        real_identity = runtime._identity
        monkeypatch.setattr(runtime, "_identity", AsyncMock(return_value=other_owner))
        with pytest.raises(ValueError, match="chat_sync_account_mismatch"):
            await runtime.enable(UID, "Synthetic")
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1
        assert len(forget_calls) == 2
        monkeypatch.setattr(runtime, "_identity", real_identity)

        # 4) Save sync choice ON, clear forget() fault, fail PUT once with ConnectError, then retry:
        #    clear_delete_cleanup_pending advances sync_new_roles.resumeGeneration so the retry succeeds.
        fail_forget["flag"] = False
        await runtime.save_character_sync_choice(UID, "Synthetic", True, include_history=True)
        pending_request = runtime.state.new_role(UID)
        assert pending_request["resumeGeneration"] == runtime.state.binding(UID)["generation"]
        presence = await runtime.session_presence_provider()

        fail_put_once = {"flag": True}
        real_request = runtime._request

        async def flaky_put(method, path, token, **kwargs):
            if method == "PUT" and path.endswith(f"/characters/{UID}") and fail_put_once["flag"]:
                fail_put_once["flag"] = False
                raise ValueError("chat_sync_network_unavailable")
            return await real_request(method, path, token, **kwargs)

        monkeypatch.setattr(runtime, "_request", flaky_put)
        await runtime._consume_sync_choice(UID, runtime.state.new_role(UID), presence)
        mid_binding = runtime.state.binding(UID)
        assert mid_binding["delete_cleanup_pending"] == 0
        assert mid_binding["enabled"] == 0
        retried_request = runtime.state.new_role(UID)
        assert retried_request is not None
        assert retried_request["resumeGeneration"] == mid_binding["generation"]

        # Retry succeeds now that the transient network error cleared.
        await runtime._consume_sync_choice(UID, retried_request, presence)
        final_binding = runtime.state.binding(UID)
        assert final_binding["enabled"] == 1
        assert final_binding["delete_cleanup_pending"] == 0
        assert runtime.state.new_role(UID) is None

        # 5) Direct enable() on a restored role with delete_cleanup_pending=1 also finishes cleanup cleanly.
        fail_forget["flag"] = True
        config.data["猫娘"].pop("Synthetic")
        with pytest.raises(OSError, match="locked long-term snapshot"):
            await runtime.on_character_deleted(UID)
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1
        config.data["猫娘"]["Synthetic"] = dict(saved_card)
        fail_forget["flag"] = False
        direct = await runtime.enable(UID, "Synthetic")
        assert direct["enabled"] == 1
        assert direct["delete_cleanup_pending"] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_enable_pending_delete_cleanup_respects_concurrent_pause(tmp_path, config, monkeypatch):
    """A concurrent pause before or after pending delete cleanup must block stale enable() from re-enabling."""
    service = ProfileService()
    runtime, _, _session = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        saved_card = dict(config.data["猫娘"]["Synthetic"])

        fail_forget = {"flag": True}

        def flaky_forget(_uid):
            if fail_forget["flag"]:
                raise OSError("locked long-term snapshot")

        runtime.long_term_memory = SimpleNamespace(adapter=SimpleNamespace(forget=flaky_forget))
        config.data["猫娘"].pop("Synthetic")
        with pytest.raises(OSError, match="locked long-term snapshot"):
            await runtime.on_character_deleted(UID)
        assert runtime.state.binding(UID)["delete_cleanup_pending"] == 1

        # Restore card from backup and clear the forget() fault.
        config.data["猫娘"]["Synthetic"] = dict(saved_card)
        fail_forget["flag"] = False

        # 1) User pauses AFTER enable() reads the pending binding and BEFORE cleanup acquires _commit_lock.
        real_has_local = runtime.profiles.adapter.has_local_character
        pause_before_cleanup = {"armed": True}

        async def pause_during_local_check(uid, **kwargs):
            result = await real_has_local(uid, **kwargs)
            if pause_before_cleanup["armed"]:
                pause_before_cleanup["armed"] = False
                await runtime.pause(uid)
            return result

        monkeypatch.setattr(runtime.profiles.adapter, "has_local_character", pause_during_local_check)
        with pytest.raises(ValueError, match="chat_sync_binding_changed"):
            await runtime.enable(UID, "Synthetic")
        after_first = runtime.state.binding(UID)
        assert after_first["enabled"] == 0
        assert after_first["delete_cleanup_pending"] == 1

        # 2) User pauses AFTER cleanup clears delete_cleanup_pending and BEFORE activate().
        real_request = runtime._request
        pause_after_cleanup = {"armed": True}

        async def pause_during_put(method, path, token, **kwargs):
            if pause_after_cleanup["armed"] and method == "PUT" and path.endswith(f"/characters/{UID}"):
                pause_after_cleanup["armed"] = False
                await runtime.pause(UID)
            return await real_request(method, path, token, **kwargs)

        monkeypatch.setattr(runtime, "_request", pause_during_put)
        with pytest.raises(ValueError, match="chat_sync_binding_changed"):
            await runtime.enable(UID, "Synthetic")
        after_second = runtime.state.binding(UID)
        assert after_second["enabled"] == 0
        assert after_second["delete_cleanup_pending"] == 0
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_import_role_completes_when_paused_during_init_but_rejects_silent_local_delete(tmp_path, config, monkeypatch):
    """Manual pause during init_one_catgirl completes import with enabled=False; silent local delete still fails."""
    from services.chat_sync import host as chat_sync_host
    from tests.unit.test_character_profile_sync import Config, head

    # 1) User manually pauses sync during init_one_catgirl -> import completes cleanly with enabled=False.
    service = ProfileService()
    runtime, _, _session = setup_runtime(tmp_path / "paused", service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        config.data["猫娘"].pop("Synthetic")
        service.head = head(
            {"schemaVersion": 1, "name": "Synthetic", "nickname": "N", "systemPrompt": "P", "fields": [], "persona": None},
            1,
        )

        async def pause_during_init(_name, is_new=False):
            await runtime.pause(UID)

        monkeypatch.setattr(chat_sync_host, "get_init_one_catgirl", lambda: pause_during_init)
        result = await runtime.profiles.import_role(UID, service.head["revision"], service.head["profileHash"])
        assert result["characterSyncId"] == UID
        assert result["enabled"] is False
        assert runtime.state.binding(UID)["enabled"] == 0
        assert runtime.profiles.store.unfinished_import(DOMAIN.key()) is None

        # Re-importing the already imported, paused role keeps it paused instead of silently re-enabling.
        again = await runtime.profiles.import_role(UID, service.head["revision"], service.head["profileHash"])
        assert again["existing"] is True
        assert again["enabled"] is False
        assert runtime.state.binding(UID)["enabled"] == 0
    finally:
        await runtime.close()

    # 2) Local delete during init_one_catgirl WITHOUT on_character_deleted firing must still fail finalize_import.
    silent_config = Config()
    silent_config.data["猫娘"].pop("Synthetic")
    silent_service = ProfileService()
    silent_service.head = head(
        {"schemaVersion": 1, "name": "Vanished", "nickname": "V", "systemPrompt": "P", "fields": [], "persona": None},
        1,
    )
    silent_runtime, _, _silent_session = setup_runtime(tmp_path / "silent_delete", silent_service)
    silent_runtime.profiles.adapter = DesktopProfileAdapter(silent_config)
    try:
        await silent_runtime.configure("https://sync.test")

        async def silent_delete_during_init(name, is_new=False):
            silent_config.data["猫娘"].pop(name, None)

        monkeypatch.setattr(chat_sync_host, "get_init_one_catgirl", lambda: silent_delete_during_init)
        with pytest.raises(ValueError, match="chat_sync_binding_changed"):
            await silent_runtime.profiles.import_role(UID, silent_service.head["revision"], silent_service.head["profileHash"])
        assert silent_runtime.profiles.store.unfinished_import(DOMAIN.key()) is not None
    finally:
        await silent_runtime.close()
