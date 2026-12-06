from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from plugin.sdk.shared.permissions import LEGACY_PERMISSION_NAMES
from plugin.server.application import install_source as install_source_module
from plugin.server.application.install_source.models import (
    LockEntry,
    SourceDetailImported,
    SourceDetailMarket,
)
from plugin.server.application.plugins import permission_service
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.plugin_permissions import (
    LEGACY_APPROVED,
    LEGACY_DENIAL_SUPERSEDED,
    LEGACY_DENIED,
    PluginPermissionStore,
    PluginSource,
)

pytestmark = pytest.mark.plugin_unit

MEMORY_READ = LEGACY_PERMISSION_NAMES["memory.read"]
CONVERSATIONS_READ = LEGACY_PERMISSION_NAMES["conversations.read"]
MESSAGES_PUSH = LEGACY_PERMISSION_NAMES["messages.push"]

MARKET = PluginSource("market", "m-1")
MANUAL = PluginSource("manual")


class ConfigManager:
    def __init__(self, root: Path):
        self.root = root
        self.fail: Exception | None = None
        self.fail_name: str | None = None
        self.saves = 0

    def get_runtime_config_path(self, name):
        return self.root / name

    def assert_json_config_writable(self, name):
        if self.fail is not None:
            raise self.fail
        if self.fail_name is not None and self.fail_name == name:
            raise OSError("disk full")
        self.saves += 1


@pytest.fixture
def manager(tmp_path):
    return ConfigManager(tmp_path / "config")


def _write_legacy(manager: ConfigManager, document) -> Path:
    manager.root.mkdir(parents=True, exist_ok=True)
    path = manager.root / "plugin_consents.json"
    payload = document if isinstance(document, str) else json.dumps(document)
    path.write_text(payload, encoding="utf-8")
    return path


def _legacy(plugins: dict) -> dict:
    return {"schema_version": 2, "plugins": plugins}


def _new_file(manager: ConfigManager) -> Path:
    return manager.root / "plugin_host_state.json"


def _archived_legacy(manager: ConfigManager, filename: str = "plugin_consents.json") -> Path | None:
    archive_root = manager.root / ".migrated-v1-archive"
    if not archive_root.exists():
        return None
    matches = sorted(archive_root.glob(f"*/{filename}"))
    return matches[-1] if matches else None


def _host_state_doc(**overrides) -> dict:
    doc = {
        "schema_version": 1,
        "state_rev": 1,
        "exec_root_scope": "default",
        "permission_switch": {"checks_disabled": False, "updated_at": None},
        "installs": {},
        "plugins": {},
        "vendor_refs": {},
        "pending_gc": [],
        "legacy_layout_migrated_ids": [],
    }
    doc.update(overrides)
    return doc


# ---------------------------------------------------------------------------
# Legacy import
# ---------------------------------------------------------------------------


def test_legacy_approval_imports_as_anytime_legacy_any_with_new_ids(manager):
    legacy_path = _write_legacy(
        manager,
        _legacy(
            {
                "reader": {
                    "decision": "approved",
                    "approved_capabilities": [
                        "memory.read",
                        "conversations.read",
                        "messages.push",
                    ],
                    "version": "1.0",
                    "decided_at": "2026-01-02T03:04:05+00:00",
                }
            }
        ),
    )
    store = PluginPermissionStore(manager, source_resolver=lambda _pid: MARKET)

    record = store.read("reader")

    assert set(record["permissions"]) == {MEMORY_READ, CONVERSATIONS_READ, MESSAGES_PUSH}
    for grant in record["permissions"].values():
        assert grant == {
            "state": "granted",
            "condition": "anytime",
            "legacy_any": True,
            "scope": "all",
            "decided_at": "2026-01-02T03:04:05+00:00",
        }
    assert record["source"] == {"channel": "market", "fingerprint": "m-1"}
    summary = store.legacy_import()
    assert summary["status"] == "imported"
    assert summary["plugins"] == 1
    assert summary["imported_at"]
    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == 1
    assert on_disk["imported_at"] == summary["imported_at"]
    assert not legacy_path.exists()
    assert _archived_legacy(manager) is not None


def test_legacy_file_is_archived_byte_for_byte_unchanged(manager):
    original = json.dumps(
        _legacy(
            {
                "a": {"decision": "approved", "approved_capabilities": ["memory.read"]},
            }
        ),
        indent=4,
    )
    legacy_path = _write_legacy(manager, original)
    before = legacy_path.read_bytes()
    store = PluginPermissionStore(manager)

    store.read("a")
    archived = _archived_legacy(manager)
    assert archived is not None
    stat_archived = archived.stat().st_mtime_ns
    store.decide("a", MEMORY_READ, "denied")
    store.forget("a")

    assert not legacy_path.exists()
    assert archived.read_bytes() == before
    assert archived.stat().st_mtime_ns == stat_archived


def test_empty_plugin_id_aborts_import_fail_closed(manager):
    legacy_path = _write_legacy(
        manager,
        _legacy(
            {
                "": {"decision": "approved", "approved_capabilities": ["memory.read"]},
                "ok": {"decision": "approved", "approved_capabilities": ["memory.read"]},
            }
        ),
    )
    store = PluginPermissionStore(manager)

    assert store.read("") == {}
    assert set(store.read("ok")["permissions"]) == {MEMORY_READ}
    assert not legacy_path.exists()
    assert _new_file(manager).exists()


def test_legacy_denial_marks_the_whole_plugin_denied(manager):
    _write_legacy(
        manager,
        _legacy({"blocked": {"decision": "denied", "approved_capabilities": []}}),
    )
    store = PluginPermissionStore(manager)

    record = store.read("blocked")

    assert record[LEGACY_DENIED] is True
    assert record["permissions"] == {}


def test_unknown_names_are_skipped_and_malformed_records_abort_import(manager):
    _write_legacy(
        manager,
        _legacy(
            {
                "mixed": {
                    "decision": "approved",
                    "approved_capabilities": ["memory.read", "unknown.thing"],
                },
            }
        ),
    )
    store = PluginPermissionStore(manager)

    assert set(store.read("mixed")["permissions"]) == {MEMORY_READ}
    summary = store.legacy_import()
    assert (summary["status"], summary["plugins"]) == ("imported", 1)

    for bad_record in (
        {"not_a_dict": ["approved"]},
        {"no_decision": {"approved_capabilities": ["memory.read"]}},
        {"bad_list": {"decision": "approved", "approved_capabilities": "memory.read"}},
    ):
        bad_mgr = ConfigManager(manager.root / f"bad_{next(iter(bad_record))}")
        _write_legacy(bad_mgr, _legacy(bad_record))
        bad_store = PluginPermissionStore(bad_mgr)
        assert bad_store.read("x") == {}
        assert bad_store.legacy_import()["plugins"] == 0


def test_import_happens_once_even_if_legacy_file_changes_later(manager):
    legacy_path = _write_legacy(manager, _legacy({}))
    PluginPermissionStore(manager).read("x")
    legacy_path.write_text(
        json.dumps(_legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}})),
        encoding="utf-8",
    )

    assert PluginPermissionStore(manager).read("x") == {}


def test_missing_legacy_file_records_absent(manager):
    store = PluginPermissionStore(manager)

    assert store.read("x") == {}
    assert store.legacy_import()["status"] == "absent"
    assert not _new_file(manager).exists()


@pytest.mark.parametrize(
    "content",
    ["{not json", json.dumps({"schema_version": 1, "plugins": {}}), json.dumps([1])],
)
def test_unreadable_legacy_content_aborts_fail_closed_and_is_left_alone(manager, content):
    _write_legacy(manager, content)
    store = PluginPermissionStore(manager)

    assert store.read("x") == {}
    assert store.legacy_import()["plugins"] == 0


def test_legacy_io_error_fails_loudly_and_retries_next_time(manager):
    manager.root.mkdir(parents=True)
    # A directory where the file should be: reading it raises an OSError.
    (manager.root / "plugin_consents.json").mkdir()
    store = PluginPermissionStore(manager)

    with pytest.raises(ServerDomainError) as captured:
        store.read("x")
    assert captured.value.code == "PLUGIN_PERMISSIONS_READ_FAILED"
    assert captured.value.status_code == 503
    assert not _new_file(manager).exists()

    (manager.root / "plugin_consents.json").rmdir()
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )
    assert set(store.read("x")["permissions"]) == {MEMORY_READ}


def test_import_fails_loudly_when_first_save_fails_and_retries_next_time(manager):
    legacy_path = _write_legacy(
        manager,
        _legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )
    manager.fail = OSError("disk full")
    store = PluginPermissionStore(manager)

    with pytest.raises(ServerDomainError) as captured:
        store.read("x")
    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert not _new_file(manager).exists()
    assert legacy_path.exists()

    manager.fail = None
    store.decide("y", MEMORY_READ, "granted")
    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    assert set(on_disk["plugins"]) == {"x", "y"}
    assert on_disk["legacy_import"]["status"] == "imported"


def test_source_resolver_failure_imports_without_source(manager):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )

    def boom(_plugin_id):
        raise RuntimeError("lock unavailable")

    record = PluginPermissionStore(manager, source_resolver=boom).read("x")

    assert record["source"] is None
    assert set(record["permissions"]) == {MEMORY_READ}


# ---------------------------------------------------------------------------
# New store read / write failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("{broken", "PLUGIN_PERMISSIONS_CORRUPT"),
        (json.dumps([1]), "PLUGIN_PERMISSIONS_CORRUPT"),
        (json.dumps({"plugins": {}}), "PLUGIN_PERMISSIONS_CORRUPT"),
        (json.dumps({"schema_version": 0, "plugins": {}}), "PLUGIN_PERMISSIONS_CORRUPT"),
        (json.dumps({"schema_version": True, "plugins": {}}), "PLUGIN_PERMISSIONS_CORRUPT"),
        (json.dumps(_host_state_doc(plugins={"x": []})), "PLUGIN_PERMISSIONS_CORRUPT"),
        (
            json.dumps(_host_state_doc(plugins={"x": {"runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"}, "permissions": []}})),
            "PLUGIN_PERMISSIONS_CORRUPT",
        ),
        (
            json.dumps(_host_state_doc(plugins={"x": {"runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"}, "permissions": {"source": None, "permissions": {"p": "granted"}, "legacy_denied": True, "legacy_denial_superseded": False, "grants_reset": None, "source_changed_at": None}}})),
            "PLUGIN_PERMISSIONS_CORRUPT",
        ),
        (
            json.dumps(_host_state_doc(plugins={"x": {"runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"}, "permissions": {"source": None, "permissions": {"p": {"state": "maybe"}}, "legacy_denied": False, "legacy_denial_superseded": False, "grants_reset": None, "source_changed_at": None}}})),
            "PLUGIN_PERMISSIONS_CORRUPT",
        ),
        (
            json.dumps(_host_state_doc(plugins={"x": {"runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"}, "permissions": {"source": None, "permissions": {"p": {"state": []}}, "legacy_denied": False, "legacy_denial_superseded": False, "grants_reset": None, "source_changed_at": None}}})),
            "PLUGIN_PERMISSIONS_CORRUPT",
        ),
        (
            json.dumps(_host_state_doc(plugins={"x": {"runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"}, "permissions": {"source": None, "permissions": {"p": {"state": {}}}, "legacy_denied": False, "legacy_denial_superseded": False, "grants_reset": None, "source_changed_at": None}}})),
            "PLUGIN_PERMISSIONS_CORRUPT",
        ),
        (json.dumps({"schema_version": 2, "plugins": {}}), "PLUGIN_PERMISSIONS_UNSUPPORTED_VERSION"),
    ],
)
def test_unreadable_store_raises_and_is_never_overwritten(manager, content, code):
    manager.root.mkdir(parents=True)
    _new_file(manager).write_text(content, encoding="utf-8")
    store = PluginPermissionStore(manager)

    for call in (lambda: store.read("x"), lambda: store.decide("x", MEMORY_READ, "granted")):
        with pytest.raises(ServerDomainError) as captured:
            call()
        assert captured.value.code == code
        assert captured.value.status_code == 500
        assert captured.value.details["retryable"] is False
        assert captured.value.details["file"] == "plugin_host_state.json"
        assert captured.value.details["corrupt_locked"] is True
    assert _new_file(manager).read_text(encoding="utf-8") == content
    assert manager.saves == 0


def test_newer_store_version_reports_found_and_supported_versions(manager):
    manager.root.mkdir(parents=True)
    _new_file(manager).write_text(
        json.dumps({"schema_version": 7, "plugins": {}}), encoding="utf-8"
    )

    with pytest.raises(ServerDomainError) as captured:
        PluginPermissionStore(manager).read("x")

    assert captured.value.details["schema_version"] == 7
    assert captured.value.details["supported_schema_version"] == 1


def test_store_io_error_is_a_retryable_read_failure(manager):
    manager.root.mkdir(parents=True)
    _new_file(manager).mkdir()  # reading a directory raises an OSError

    with pytest.raises(ServerDomainError) as captured:
        PluginPermissionStore(manager).read("x")

    assert captured.value.code == "PLUGIN_PERMISSIONS_READ_FAILED"
    assert captured.value.status_code == 503
    assert captured.value.details["file"] == "plugin_host_state.json"
    assert captured.value.details["retryable"] is True


# ---------------------------------------------------------------------------
# Read API
# ---------------------------------------------------------------------------


async def _get(path: str):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from plugin.server.routes import plugin_permissions as routes

    app = FastAPI()
    app.include_router(routes.router)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        return await client.get(path)


@pytest.fixture
def api_store(monkeypatch, manager):
    store = PluginPermissionStore(manager, source_resolver=lambda _pid: None)
    monkeypatch.setattr(permission_service, "permission_store", store)
    monkeypatch.setattr(permission_service, "current_source", lambda _pid: None)
    return store


@pytest.mark.asyncio
async def test_read_api_returns_the_plugin_record(api_store):
    api_store.decide("demo", MEMORY_READ, "granted")

    response = await _get("/plugin-permissions/plugins/demo")

    assert response.status_code == 200
    body = response.json()
    assert body["plugin_id"] == "demo"
    assert body["permissions"][MEMORY_READ]["state"] == "granted"
    assert body["source_confirmed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "status", "code"),
    [
        ("{broken", 500, "PLUGIN_PERMISSIONS_CORRUPT"),
        (json.dumps({"schema_version": 9, "plugins": {}}), 500, "PLUGIN_PERMISSIONS_UNSUPPORTED_VERSION"),
    ],
)
async def test_read_api_reports_unreadable_store_with_a_stable_code(
    api_store, manager, content, status, code
):
    manager.root.mkdir(parents=True)
    _new_file(manager).write_text(content, encoding="utf-8")

    response = await _get("/plugin-permissions/plugins/demo")

    assert response.status_code == status
    assert response.headers["X-Error-Code"] == code
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert detail["message"]
    assert detail["details"]["retryable"] is False
    assert _new_file(manager).read_text(encoding="utf-8") == content


@pytest.mark.asyncio
async def test_read_api_reports_io_failure_as_retryable(api_store, manager):
    manager.root.mkdir(parents=True)
    _new_file(manager).mkdir()

    response = await _get("/plugin-permissions/plugins/demo")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "PLUGIN_PERMISSIONS_READ_FAILED"
    assert response.json()["detail"]["details"]["retryable"] is True


def test_write_failure_raises_and_keeps_previous_state(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted")
    manager.fail = PermissionError("locked")

    with pytest.raises(ServerDomainError) as captured:
        store.decide("x", MEMORY_READ, "denied")

    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert store.read("x")["permissions"][MEMORY_READ]["state"] == "granted"


def test_non_os_write_errors_are_reported_too(manager):
    store = PluginPermissionStore(manager)
    store.read("x")
    manager.fail = RuntimeError("maintenance mode")

    with pytest.raises(ServerDomainError) as captured:
        store.decide("x", MEMORY_READ, "granted")
    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert store.read("x") == {}


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


def test_user_decision_replaces_legacy_any_grant(manager):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )
    store = PluginPermissionStore(manager)

    record = store.decide("x", "memory.read", "granted", condition="anytime")

    grant = record["permissions"][MEMORY_READ]
    assert grant["condition"] == "anytime"
    assert "legacy_any" not in grant
    assert "memory.read" not in record["permissions"]


def test_decide_validates_input(manager):
    store = PluginPermissionStore(manager)
    with pytest.raises(ValueError):
        store.decide("x", MEMORY_READ, "once")
    with pytest.raises(ValueError):
        store.decide("x", MEMORY_READ, "granted", condition="sometimes")
    with pytest.raises(ValueError):
        store.decide("", MEMORY_READ, "granted")


def test_clear_returns_a_permission_to_undecided(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted")

    entry = store.clear("x", MEMORY_READ)["permissions"][MEMORY_READ]
    assert entry["state"] == "undecided" and entry["decided_at"]


def test_decide_and_clear_reject_ids_outside_the_vocabulary(manager):
    store = PluginPermissionStore(manager)

    for permission_id in ("system.unknown:read", "", None):
        with pytest.raises(ValueError):
            store.decide("x", permission_id, "granted")
        with pytest.raises(ValueError):
            store.clear("x", permission_id)
    assert store.read("x") == {}

    # Ids from the vocabulary pass through unchanged.
    record = store.decide("x", "system.fs:read", "granted")
    assert list(record["permissions"]) == ["system.fs:read"]


def test_legacy_names_resolve_to_permission_ids_in_decide_and_clear(manager):
    store = PluginPermissionStore(manager)

    record = store.decide("x", "memory.read", "granted")
    assert list(record["permissions"]) == [MEMORY_READ]

    assert store.clear("x", "memory.read")["permissions"][MEMORY_READ]["state"] == "undecided"


def test_clear_removes_a_stored_id_the_vocabulary_no_longer_has(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted")
    document = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    document["plugins"]["x"]["permissions"]["permissions"]["system.retired:read"] = {
        "state": "granted",
        "condition": "in_use",
        "scope": "all",
        "decided_at": "2026-01-01T00:00:00Z",
    }
    _new_file(manager).write_text(json.dumps(document), encoding="utf-8")
    store = PluginPermissionStore(manager)

    record = store.clear("x", "system.retired:read")

    assert list(record["permissions"]) == [MEMORY_READ]
    with pytest.raises(ValueError):
        store.clear("y", "system.retired:read")


def test_clearing_a_dropped_id_while_the_source_changes_commits_the_change(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)
    document = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    document["plugins"]["x"]["permissions"]["permissions"]["system.retired:read"] = {
        "state": "granted",
        "condition": "in_use",
        "scope": "all",
        "decided_at": "2026-01-01T00:00:00Z",
    }
    _new_file(manager).write_text(json.dumps(document), encoding="utf-8")
    store = PluginPermissionStore(manager)

    record = store.clear("x", "system.retired:read", source=MANUAL)

    assert record["permissions"] == {}
    assert record["source"] == MANUAL.to_dict()
    assert store.read("x")["source"] == MANUAL.to_dict()


def test_a_new_id_stored_here_reads_like_a_dropped_id_without_it_in_the_vocabulary(monkeypatch, manager):
    """A grant for system.network:listen, read by a build whose vocabulary
    does not have it, behaves like any id the vocabulary no longer has."""
    from types import MappingProxyType

    from plugin.sdk.shared.permissions import catalog

    listen = "system.network:listen"
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted")
    assert list(store.decide("x", listen, "granted")["permissions"]) == [MEMORY_READ, listen]

    older = MappingProxyType({key: spec for key, spec in catalog.PERMISSIONS.items() if key != listen})
    monkeypatch.setattr(catalog, "PERMISSIONS", older)
    store = PluginPermissionStore(manager)

    # Kept and readable, other grants untouched; no new decision for it.
    assert set(store.read("x")["permissions"]) == {MEMORY_READ, listen}
    with pytest.raises(ValueError):
        store.decide("x", listen, "denied")
    # Clearing it still works because the record holds it.
    assert list(store.clear("x", listen)["permissions"]) == [MEMORY_READ]


# ---------------------------------------------------------------------------
# Source binding
# ---------------------------------------------------------------------------


def test_unknown_source_keeps_last_known_source_and_grants(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)

    record = store.sync_source("x", None)

    assert record["source"] == MARKET.to_dict()
    assert MEMORY_READ in record["permissions"]


def test_first_known_source_binds_without_invalidating(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=None)

    record = store.sync_source("x", MARKET)

    assert record["source"] == MARKET.to_dict()
    assert MEMORY_READ in record["permissions"]
    assert record.get("source_changed_at") is None


def test_changed_source_discards_grants_and_never_restores_them(manager):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "denied", "approved_capabilities": []}}),
    )
    store = PluginPermissionStore(manager, source_resolver=lambda _pid: MARKET)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)

    switched = store.sync_source("x", MANUAL)
    assert switched["permissions"] == {}
    # A denial outlives the source change (KEPT_ON_SOURCE_CHANGE).
    assert switched[LEGACY_DENIED] is True
    assert switched["source"] == MANUAL.to_dict()
    assert switched["source_changed_at"]

    back = store.sync_source("x", MARKET)
    assert back["permissions"] == {}
    assert back["source"] == MARKET.to_dict()


def test_fingerprint_change_alone_is_a_source_change(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)

    record = store.sync_source("x", PluginSource("market", "m-2"))

    assert record["permissions"] == {}


def test_decide_under_a_new_source_starts_from_scratch(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)

    record = store.decide("x", CONVERSATIONS_READ, "denied", source=MANUAL)

    assert set(record["permissions"]) == {CONVERSATIONS_READ}


def test_sync_source_does_not_create_records(manager):
    store = PluginPermissionStore(manager)
    assert store.sync_source("x", MARKET) == {}
    assert store.read("x") == {}


# ---------------------------------------------------------------------------
# Forget / restore
# ---------------------------------------------------------------------------


def test_forget_removes_all_grants_and_restore_puts_them_back(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)
    store.decide("y", MEMORY_READ, "granted")

    removed = store.forget("x")

    assert store.read("x") == {}
    assert MEMORY_READ in store.read("y")["permissions"]
    assert store.forget("x") is None
    store.restore("x", removed)
    assert store.read("x") == removed


# ---------------------------------------------------------------------------
# Source resolution from the install-source lock
# ---------------------------------------------------------------------------


def _lock_entry(**overrides) -> LockEntry:
    values = dict(
        root_id="user",
        directory_name="demo",
        plugin_id="demo",
        channel="manual",
        reason="user_requested",
        installed_at="2026-01-01T00:00:00.000000Z",
        updated_at="2026-01-01T00:00:00.000000Z",
        last_seen_at="2026-01-01T00:00:00.000000Z",
    )
    values.update(overrides)
    return LockEntry(**values)


class FakeInstallSources:
    def __init__(self, entries, *, by_directory=None, degraded=False):
        self.entries = list(entries)
        self.by_directory = by_directory or {}
        self.is_degraded = degraded

    def entry_for_directory(self, directory_path, *, include_removed=False):
        entry = self.by_directory.get(Path(directory_path).name)
        if entry is None or (entry.removed and not include_removed):
            return None
        return entry

    def list_entries(self, *, include_removed=False):
        return [e for e in self.entries if include_removed or not e.removed]


@pytest.fixture
def install_sources(monkeypatch):
    holder = {"manager": None, "directory": None}
    monkeypatch.setattr(
        install_source_module, "get_install_source_manager", lambda: holder["manager"]
    )
    monkeypatch.setattr(
        permission_service, "_plugin_directory", lambda _pid, _candidates=None: holder["directory"]
    )
    return holder


def test_current_source_unknown_without_manager_or_when_degraded(install_sources):
    assert permission_service.current_source("demo") is None
    install_sources["manager"] = FakeInstallSources([_lock_entry()], degraded=True)
    assert permission_service.current_source("demo") is None


def test_current_source_market_and_imported_fingerprints(install_sources):
    market = _lock_entry(
        channel="market",
        source_detail=SourceDetailMarket(
            plugin_market_id="mk-7",
            version="1",
            package_url="",
            package_sha256="",
            payload_hash=None,
            channel="stable",
            published_at="",
        ),
    )
    install_sources["manager"] = FakeInstallSources([market])
    assert permission_service.current_source("demo") == PluginSource("market", "mk-7")

    imported = _lock_entry(
        channel="imported",
        source_detail=SourceDetailImported(package_filename="d.neko", package_sha256="ab" * 32),
    )
    install_sources["manager"] = FakeInstallSources([imported])
    assert permission_service.current_source("demo") == PluginSource("imported", "ab" * 32)

    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="builtin", root_id="builtin")])
    assert permission_service.current_source("demo") == PluginSource("builtin", None)


def test_current_source_prefers_the_loaded_directory(install_sources):
    by_dir = _lock_entry(directory_name="dir", plugin_id="", channel="manual")
    other = _lock_entry(directory_name="other", channel="imported")
    install_sources["manager"] = FakeInstallSources([by_dir, other], by_directory={"dir": by_dir})
    install_sources["directory"] = Path("/plugins/dir")

    assert permission_service.current_source("demo") == PluginSource("manual", None)


def test_current_source_rejects_directory_entry_of_another_plugin(install_sources):
    foreign = _lock_entry(directory_name="dir", plugin_id="someone_else")
    install_sources["manager"] = FakeInstallSources([foreign], by_directory={"dir": foreign})
    install_sources["directory"] = Path("/plugins/dir")

    assert permission_service.current_source("demo") is None


def test_current_source_scan_skips_removed_and_requires_a_unique_match(install_sources):
    live = _lock_entry(directory_name="a", channel="manual")
    removed = replace(_lock_entry(directory_name="b", channel="imported"), removed=True)
    install_sources["manager"] = FakeInstallSources([live, removed])
    assert permission_service.current_source("demo") == PluginSource("manual", None)

    twin = _lock_entry(directory_name="c", channel="imported")
    install_sources["manager"] = FakeInstallSources([live, twin])
    assert permission_service.current_source("demo") is None

    install_sources["manager"] = FakeInstallSources([_lock_entry(plugin_id="")])
    assert permission_service.current_source("demo") is None


def test_permission_record_falls_back_to_last_known_source(
    install_sources, monkeypatch, manager
):
    store = PluginPermissionStore(manager, source_resolver=permission_service.current_source)
    monkeypatch.setattr(permission_service, "permission_store", store)
    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])
    permission_service.decide_permission("demo", MEMORY_READ, "granted")

    install_sources["manager"] = None  # e.g. lock not initialised yet
    view = permission_service.permission_record("demo")
    assert view["source_confirmed"] is False
    assert view["source"] == MANUAL.to_dict()
    assert MEMORY_READ in view["permissions"]

    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])
    view = permission_service.permission_record("demo")
    assert view["source_confirmed"] is True
    assert MEMORY_READ in view["permissions"]

    install_sources["manager"] = FakeInstallSources(
        [
            _lock_entry(
                channel="imported",
                source_detail=SourceDetailImported(package_filename="p", package_sha256="cd" * 32),
            )
        ]
    )
    view = permission_service.permission_record("demo")
    assert view["source_confirmed"] is True
    assert view["permissions"] == {}


def test_legacy_import_takes_source_from_install_record(install_sources, manager):
    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])
    _write_legacy(
        manager,
        _legacy({"demo": {"decision": "approved", "approved_capabilities": ["messages.push"]}}),
    )
    store = PluginPermissionStore(manager, source_resolver=permission_service.current_source)

    assert store.read("demo")["source"] == MANUAL.to_dict()



def test_current_source_without_fingerprint_is_unknown(install_sources):
    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="market")])
    assert permission_service.current_source("demo") is None

    empty_hash = _lock_entry(
        channel="imported",
        source_detail=SourceDetailImported(package_filename="p", package_sha256=""),
    )
    install_sources["manager"] = FakeInstallSources([empty_hash])
    assert permission_service.current_source("demo") is None


def test_known_directory_without_lock_entry_is_unknown(install_sources):
    # Another root holds an active entry with the same plugin id; it must not
    # be picked when the loaded plugin's own directory has no entry.
    other_root = _lock_entry(root_id="builtin", channel="builtin", directory_name="demo")
    install_sources["manager"] = FakeInstallSources([other_root])
    install_sources["directory"] = Path("/user/plugins/demo")

    assert permission_service.current_source("demo") is None


def test_registry_lock_timeout_is_an_unknown_source(monkeypatch):
    from plugin.server.infrastructure import config_paths

    def busy(_plugin_id):
        raise TimeoutError("plugins_read")

    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", busy)
    # A unique entry exists: without the timeout handling the scan would use it.
    manager = FakeInstallSources([_lock_entry(channel="manual")])
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)

    assert permission_service.current_source("demo") is None


def test_first_binding_write_failure_still_returns_the_view(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=None)
    manager.fail = OSError("disk full")

    record = store.sync_source("x", MARKET)

    assert record["source"] == MARKET.to_dict()
    assert MEMORY_READ in record["permissions"]
    manager.fail = None
    assert store.read("x")["source"] is None  # not cached; retried next time
    assert store.sync_source("x", MARKET)["source"] == MARKET.to_dict()
    assert store.read("x")["source"] == MARKET.to_dict()


def test_source_change_write_failure_is_reported(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)
    manager.fail = OSError("disk full")

    with pytest.raises(ServerDomainError) as captured:
        store.sync_source("x", MANUAL)
    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"


def test_unchanged_source_does_not_write(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)
    saves = manager.saves

    store.sync_source("x", MARKET)

    assert manager.saves == saves


def test_clear_on_legacy_denied_record_stores_an_undecided_exception(manager):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "denied", "approved_capabilities": []}}),
    )
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted")

    record = store.clear("x", MEMORY_READ)

    assert record[LEGACY_DENIED] is True
    assert record["permissions"][MEMORY_READ]["state"] == "undecided"
    assert CONVERSATIONS_READ not in record["permissions"]  # still implicitly denied

    # Clearing a never-decided permission of a denied plugin also lifts it.
    record = store.clear("x", CONVERSATIONS_READ)
    assert record["permissions"][CONVERSATIONS_READ]["state"] == "undecided"


def test_clear_on_ordinary_record_keeps_a_timed_undecided_entry(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted")
    saves = manager.saves

    first = store.clear("x", MEMORY_READ)["permissions"][MEMORY_READ]
    assert first["state"] == "undecided" and first["decided_at"]
    assert store.clear("x", MEMORY_READ)["permissions"][MEMORY_READ] == first
    assert manager.saves == saves + 1


def test_permission_record_never_saves(install_sources, monkeypatch, manager):
    store = PluginPermissionStore(manager, source_resolver=permission_service.current_source)
    monkeypatch.setattr(permission_service, "permission_store", store)
    store.decide("demo", MEMORY_READ, "granted", source=MARKET)
    store.decide("unbound", MEMORY_READ, "granted", source=None)
    saves = manager.saves

    # A different source is shown as "no grants" but not persisted.
    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])
    assert permission_service.permission_record("demo")["permissions"] == {}
    assert MEMORY_READ in store.read("demo")["permissions"]
    # A first binding is shown but not persisted either.
    unbound = _lock_entry(plugin_id="unbound", directory_name="unbound", channel="manual")
    install_sources["manager"] = FakeInstallSources([unbound])
    assert permission_service.permission_record("unbound")["source"] == MANUAL.to_dict()
    assert store.read("unbound")["source"] is None
    assert manager.saves == saves


def test_stored_undecided_entries_load_and_repeat_clears_do_not_write(manager):
    manager.root.mkdir(parents=True)
    _new_file(manager).write_text(
        json.dumps(
            _host_state_doc(
                plugins={
                    "x": {
                        "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"},
                        "permissions": {
                            "source": None,
                            "permissions": {MEMORY_READ: {"state": "undecided", "scope": "all"}},
                            "legacy_denied": True,
                            "legacy_denial_superseded": False,
                            "grants_reset": None,
                            "source_changed_at": None,
                        },
                    }
                }
            )
        ),
        encoding="utf-8",
    )
    store = PluginPermissionStore(manager)

    record = store.clear("x", MEMORY_READ)
    assert record["permissions"][MEMORY_READ]["state"] == "undecided"
    # Nothing changed: the whole-plugin denial is not superseded either.
    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    assert manager.saves == 0


def test_view_reports_source_mismatch(install_sources, monkeypatch, manager):
    store = PluginPermissionStore(manager, source_resolver=permission_service.current_source)
    monkeypatch.setattr(permission_service, "permission_store", store)
    store.decide("demo", MEMORY_READ, "granted", source=MARKET)

    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])
    assert permission_service.permission_record("demo")["source_mismatch"] is True

    install_sources["manager"] = None
    assert permission_service.permission_record("demo")["source_mismatch"] is False
    assert permission_service.permission_record("nobody")["source_mismatch"] is False


# ---------------------------------------------------------------------------
# Start-time source reconciliation
# ---------------------------------------------------------------------------


def _with_service_store(monkeypatch, manager):
    store = PluginPermissionStore(manager, source_resolver=permission_service.current_source)
    monkeypatch.setattr(permission_service, "permission_store", store)
    return store


def test_reconcile_persists_a_source_change_and_never_revives_old_grants(
    install_sources, monkeypatch, manager
):
    store = _with_service_store(monkeypatch, manager)
    store.decide("demo", MEMORY_READ, "granted", source=MANUAL)
    imported = _lock_entry(
        channel="imported",
        source_detail=SourceDetailImported(package_filename="p", package_sha256="ef" * 32),
    )

    install_sources["manager"] = FakeInstallSources([imported])  # A -> B
    permission_service.reconcile_permission_source("demo")
    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))["plugins"]["demo"]["permissions"]
    assert on_disk["permissions"] == {}
    assert on_disk["source"] == {"channel": "imported", "fingerprint": "ef" * 32}

    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])  # B -> A
    permission_service.reconcile_permission_source("demo")
    assert store.read("demo")["permissions"] == {}
    assert permission_service.permission_record("demo")["permissions"] == {}


def test_reconcile_persists_the_first_known_source(install_sources, monkeypatch, manager):
    store = _with_service_store(monkeypatch, manager)
    store.decide("demo", MEMORY_READ, "granted", source=None)

    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])
    permission_service.reconcile_permission_source("demo")

    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))["plugins"]["demo"]["permissions"]
    assert on_disk["source"] == MANUAL.to_dict()
    assert MEMORY_READ in on_disk["permissions"]


def test_reconcile_with_unknown_source_keeps_grants(install_sources, monkeypatch, manager):
    store = _with_service_store(monkeypatch, manager)
    store.decide("demo", MEMORY_READ, "granted", source=MARKET)
    saves = manager.saves

    permission_service.reconcile_permission_source("demo")  # no install-source manager

    assert manager.saves == saves
    assert MEMORY_READ in store.read("demo")["permissions"]


@pytest.mark.parametrize("broken", ["corrupt", "write"])
def test_reconcile_never_raises(install_sources, monkeypatch, manager, broken):
    store = _with_service_store(monkeypatch, manager)
    if broken == "corrupt":
        manager.root.mkdir(parents=True)
        _new_file(manager).write_text("{broken", encoding="utf-8")
    else:
        store.decide("demo", MEMORY_READ, "granted", source=MARKET)
        manager.fail = OSError("disk full")
    install_sources["manager"] = FakeInstallSources([_lock_entry(channel="manual")])

    permission_service.reconcile_permission_source("demo")  # must not raise


# ---------------------------------------------------------------------------
# Consent flow mirror (transitional)
# ---------------------------------------------------------------------------


class SelectiveConfigManager(ConfigManager):
    """Fails saves of one file only."""


@pytest.fixture
def consent_flow(monkeypatch, tmp_path):
    from plugin.server.application.plugins import consent_service
    from plugin.server.infrastructure.plugin_consent import PluginConsentStore

    shared = SelectiveConfigManager(tmp_path / "shared")
    consents = PluginConsentStore(shared)
    permissions = PluginPermissionStore(shared, source_resolver=lambda _pid: None)
    report = {"status": "completed", "capabilities": [], "evidence": [], "warnings": []}
    monkeypatch.setattr(consent_service, "consent_store", consents)
    monkeypatch.setattr(consent_service, "plugin_source", lambda _pid: (tmp_path, "1"))
    monkeypatch.setattr(consent_service, "read_report", lambda *_a, **_k: dict(report))
    monkeypatch.setattr(permission_service, "permission_store", permissions)
    monkeypatch.setattr(permission_service, "current_source", lambda _pid: None)

    async def _not_running(self, plugin_id, **_kwargs):
        raise ServerDomainError("PLUGIN_NOT_RUNNING", "not running", 409)

    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "stop_plugin", _not_running)
    def seed(plugin_id, decision, capabilities=()):
        """Write a decision to the legacy consent file (before any import)."""
        path = shared.get_runtime_config_path("plugin_consents.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "plugins": {
                        plugin_id: {
                            "decision": decision,
                            "approved_capabilities": list(capabilities),
                            "version": "1",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    def legacy_bytes():
        path = shared.get_runtime_config_path("plugin_consents.json")
        return path.read_bytes() if path.exists() else None

    return {
        "service": consent_service,
        "seed": seed,
        "legacy_bytes": legacy_bytes,
        "consents": consents,
        "permissions": permissions,
        "report": report,
        "manager": shared,
    }


@pytest.mark.asyncio
async def test_revoke_after_import_is_mirrored(consent_flow):
    consent_flow["seed"]("demo", "approved", ["memory.read"])
    assert consent_flow["permissions"].read("demo")["permissions"][MEMORY_READ]["state"] == "granted"

    legacy = consent_flow["legacy_bytes"]()
    await consent_flow["service"].revoke_plugin("demo")

    assert consent_flow["legacy_bytes"]() == legacy
    record = consent_flow["permissions"].read("demo")
    assert MEMORY_READ not in record["permissions"]
    assert not record.get(LEGACY_DENIED)
    assert not record.get(LEGACY_APPROVED)


@pytest.mark.asyncio
async def test_approve_and_deny_are_mirrored_and_keep_permission_flow_decisions(consent_flow):
    service, permissions = consent_flow["service"], consent_flow["permissions"]
    permissions.read("demo")  # import happens before any consent decision
    permissions.decide("demo", CONVERSATIONS_READ, "denied")
    consent_flow["report"]["capabilities"] = ["memory.read", "conversations.read"]

    await service.approve_plugin(
        "demo",
        version="1",
        unconfirmed=["conversations.read", "memory.read"],
        analysis_status="completed",
    )
    record = permissions.read("demo")
    assert record["permissions"][MEMORY_READ]["legacy_any"] is True
    assert record["permissions"][MEMORY_READ]["condition"] == "anytime"
    # A decision made in the permission flow is not overwritten.
    assert record["permissions"][CONVERSATIONS_READ]["state"] == "denied"
    assert "legacy_any" not in record["permissions"][CONVERSATIONS_READ]

    await service.deny_plugin("demo")
    record = permissions.read("demo")
    assert record[LEGACY_DENIED] is True
    assert MEMORY_READ not in record["permissions"]
    assert record["permissions"][CONVERSATIONS_READ]["state"] == "denied"


@pytest.mark.asyncio
async def test_mirror_write_failure_fails_the_operation_and_a_retry_converges(consent_flow):
    from plugin.server.infrastructure.host_state_store import HOST_STATE_FILENAME

    service = consent_flow["service"]
    consent_flow["seed"]("demo", "approved", ["memory.read"])
    consent_flow["permissions"].read("demo")  # imported
    consent_flow["manager"].fail_name = HOST_STATE_FILENAME

    with pytest.raises(ServerDomainError) as captured:
        await service.revoke_plugin("demo")

    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert MEMORY_READ in consent_flow["permissions"].read("demo")["permissions"]

    consent_flow["manager"].fail_name = None
    legacy = consent_flow["legacy_bytes"]()
    await service.revoke_plugin("demo")
    assert MEMORY_READ not in consent_flow["permissions"].read("demo")["permissions"]
    assert consent_flow["legacy_bytes"]() == legacy


def test_apply_legacy_decision_is_idempotent(manager):
    store = PluginPermissionStore(manager)
    store.apply_legacy_decision("x", "approved", ["memory.read"])
    saves = manager.saves

    store.apply_legacy_decision("x", "approved", ["memory.read"])
    store.apply_legacy_decision("nobody", None)

    assert manager.saves == saves


@pytest.mark.asyncio
async def test_mirror_first_loads_and_imports_inside_the_consent_operation(consent_flow):
    consent_flow["seed"]("demo", "approved", ["memory.read"])

    # The permission store has not been read yet: the revoke itself imports.
    await consent_flow["service"].revoke_plugin("demo")

    assert MEMORY_READ not in consent_flow["permissions"].read("demo")["permissions"]
    assert consent_flow["permissions"].legacy_import()["plugins"] == 1


@pytest.mark.asyncio
async def test_deny_mirror_failure_leaves_both_stores_unchanged(consent_flow):
    from plugin.server.infrastructure.host_state_store import HOST_STATE_FILENAME

    consent_flow["seed"]("demo", "approved", ["memory.read"])
    consent_flow["permissions"].read("demo")
    consent_flow["manager"].fail_name = HOST_STATE_FILENAME

    with pytest.raises(ServerDomainError):
        await consent_flow["service"].deny_plugin("demo")

    assert consent_flow["consents"].read("demo")["decision"] == "approved"
    assert not consent_flow["permissions"].read("demo").get(LEGACY_DENIED)


def test_mirror_applies_source_rules(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", CONVERSATIONS_READ, "granted", source=MARKET)

    record = store.apply_legacy_decision("x", "approved", ["memory.read"], source=MANUAL)

    assert set(record["permissions"]) == {MEMORY_READ}  # old source's grants dropped
    assert record["source"] == MANUAL.to_dict()
    assert record["source_changed_at"]
    created = store.apply_legacy_decision("y", "denied", source=MARKET)
    assert created["source"] == MARKET.to_dict()
    assert created[LEGACY_DENIED] is True



@pytest.mark.asyncio
async def test_approval_after_a_source_change_asks_about_everything_again(consent_flow):
    service, permissions = consent_flow["service"], consent_flow["permissions"]
    consent_flow["seed"]("demo", "approved", ["memory.read"])
    permissions.read("demo")  # imported: memory:read granted
    permissions.sync_source("demo", MARKET)  # first binding
    permissions.sync_source("demo", MANUAL)  # source change discards grants
    consent_flow["report"]["capabilities"] = ["memory.read", "messages.push"]

    details = await asyncio.to_thread(service.consent_details, "demo")
    assert details["decision"] is None
    assert details["state"] == "confirm"
    assert details["unconfirmed"] == ["memory.read", "messages.push"]

    with pytest.raises(ServerDomainError) as captured:
        await service.approve_plugin(
            "demo", version="1", unconfirmed=["messages.push"], analysis_status="completed"
        )
    assert captured.value.code == "PLUGIN_CONSENT_CHANGED"
    await service.approve_plugin(
        "demo",
        version="1",
        unconfirmed=["memory.read", "messages.push"],
        analysis_status="completed",
    )

    assert set(permissions.read("demo")["permissions"]) == {MEMORY_READ, MESSAGES_PUSH}


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["approve", "deny", "revoke"])
async def test_consent_decisions_never_write_the_legacy_file(consent_flow, operation):
    service, permissions = consent_flow["service"], consent_flow["permissions"]
    consent_flow["seed"]("demo", "approved", ["memory.read"])
    consent_flow["report"]["capabilities"] = ["memory.read", "conversations.read"]
    permissions.read("demo")  # imported
    legacy = consent_flow["legacy_bytes"]()
    # Any write to the legacy file would fail the request.
    consent_flow["manager"].fail_name = "plugin_consents.json"

    if operation == "approve":
        details = await service.approve_plugin(
            "demo",
            version="1",
            unconfirmed=["conversations.read"],
            analysis_status="completed",
        )
        assert details["decision"] == "approved"
        assert permissions.read("demo")["permissions"][CONVERSATIONS_READ]["state"] == "granted"
    elif operation == "deny":
        details = await service.deny_plugin("demo")
        assert details["decision"] == "denied"
        assert permissions.read("demo")[LEGACY_DENIED] is True
    else:
        details = await service.revoke_plugin("demo")
        assert details["decision"] is None
        assert permissions.read("demo")["permissions"] == {}

    assert consent_flow["legacy_bytes"]() == legacy


def test_writes_fail_until_initial_import_commits_then_succeed(manager):
    _write_legacy(
        manager,
        _legacy({"other": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )
    manager.fail = OSError("disk full")
    store = PluginPermissionStore(manager)

    with pytest.raises(ServerDomainError) as captured:
        store.forget("demo")
    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert not _new_file(manager).exists()

    manager.fail = None
    assert store.forget("demo") is None
    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    assert set(on_disk["plugins"]) == {"other"}


def test_consent_approval_replaces_an_explicit_undecided_entry(manager):
    _write_legacy(manager, _legacy({"x": {"decision": "denied"}}))
    store = PluginPermissionStore(manager)
    store.clear("x", MEMORY_READ)  # legacy_denied record: explicit undecided
    store.decide("x", CONVERSATIONS_READ, "denied")

    record = store.apply_legacy_decision(
        "x", "approved", ["memory.read", "conversations.read"],
        newly_approved=["memory.read", "conversations.read"],
    )

    assert record["permissions"][MEMORY_READ]["state"] == "granted"
    assert record["permissions"][MEMORY_READ]["legacy_any"] is True
    # A real decision from the permission flow is still kept.
    assert record["permissions"][CONVERSATIONS_READ]["state"] == "denied"


def test_sync_source_after_import_only_fails_a_needed_write(manager):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )
    store = PluginPermissionStore(manager)
    assert MEMORY_READ in store.read("x")["permissions"]

    manager.fail = OSError("disk full")
    # Nothing to write: no error when source is unknown or plugin is absent.
    assert MEMORY_READ in store.sync_source("x", None)["permissions"]
    assert store.sync_source("nobody", MARKET) == {}
    # A first binding is logged, not raised.
    assert store.sync_source("x", MARKET)["source"] == MARKET.to_dict()
    # A real source change still reports the failed write.
    manager.fail = None
    store.sync_source("x", MARKET)
    manager.fail = OSError("disk full")
    with pytest.raises(ServerDomainError):
        store.sync_source("x", MANUAL)


@pytest.mark.parametrize(
    ("content", "status", "restored"),
    [
        (None, "taken", True),
        ("{broken", "unusable", True),
        ("dir", "unavailable", False),
    ],
)
def test_permission_snapshot_statuses(monkeypatch, manager, content, status, restored):
    store = PluginPermissionStore(manager)
    monkeypatch.setattr(permission_service, "permission_store", store)
    if content == "dir":
        manager.root.mkdir(parents=True)
        _new_file(manager).mkdir()  # transient-style read failure (OSError)
    elif content is not None:
        manager.root.mkdir(parents=True)
        _new_file(manager).write_text(content, encoding="utf-8")
    else:
        store.decide("x", MEMORY_READ, "granted")

    snapshot = permission_service.snapshot_permissions("x")

    assert snapshot.status == status
    assert snapshot.restore("x") is restored
    if status == "taken":
        assert MEMORY_READ in store.read("x")["permissions"]


def test_restore_of_an_unchanged_record_does_not_write(manager):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}}),
    )
    store = PluginPermissionStore(manager)
    record = store.read("x")
    manager.fail = OSError("disk full")

    store.restore("x", record)  # record unchanged: no write attempted


def test_unavailable_snapshot_only_matters_when_the_store_may_have_changed():
    snapshot = permission_service.PermissionSnapshot("unavailable")

    assert snapshot.restore("x", store_may_have_changed=False) is True
    assert snapshot.restore("x") is False

# ---------------------------------------------------------------------------
# Binding a record to a source the caller has confirmed
# ---------------------------------------------------------------------------


def test_bind_unbound_source_binds_only_records_without_a_source(manager):
    store = PluginPermissionStore(manager)
    store.decide("unbound", MEMORY_READ, "granted", source=None)
    store.decide("bound", MEMORY_READ, "granted", source=MARKET)

    assert store.bind_unbound_source("unbound", PluginSource("builtin")) is True
    assert store.bind_unbound_source("bound", PluginSource("builtin")) is False
    assert store.bind_unbound_source("absent", PluginSource("builtin")) is False

    reloaded = PluginPermissionStore(manager)
    assert reloaded.read("unbound")["source"] == {"channel": "builtin", "fingerprint": None}
    assert MEMORY_READ in reloaded.read("unbound")["permissions"]
    assert reloaded.read("bound")["source"] == MARKET.to_dict()
    assert reloaded.read("absent") == {}
    # A later different source is now a source change, not a first binding.
    assert reloaded.sync_source("unbound", MARKET)["permissions"] == {}


def test_bind_unbound_source_raises_when_it_cannot_save(manager):
    store = PluginPermissionStore(manager)
    store.decide("x", MEMORY_READ, "granted", source=None)
    manager.fail = OSError("disk full")

    with pytest.raises(ServerDomainError) as exc_info:
        store.bind_unbound_source("x", PluginSource("builtin"))

    assert exc_info.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert store.read("x")["source"] is None


def test_bind_unbound_source_binds_a_legacy_record_imported_without_a_source(manager):
    _write_legacy(
        manager,
        {
            "schema_version": 2,
            "plugins": {"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}},
        },
    )
    store = PluginPermissionStore(manager, source_resolver=lambda _plugin_id: None)

    assert store.bind_unbound_source("x", PluginSource("builtin")) is True

    record = PluginPermissionStore(manager).read("x")
    assert record["source"] == {"channel": "builtin", "fingerprint": None}
    assert record["permissions"][MEMORY_READ]["legacy_any"] is True


def test_bind_unbound_source_retries_after_failed_import_save(manager):
    """If the initial import cannot be saved to disk, bind_unbound_source fails
    loudly rather than pretending the record is persisted, and succeeds once writable."""
    _write_legacy(
        manager,
        {
            "schema_version": 2,
            "plugins": {"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}},
        },
    )
    manager.fail = OSError("disk full")
    store = PluginPermissionStore(manager, source_resolver=lambda _plugin_id: PluginSource("builtin"))

    with pytest.raises(ServerDomainError) as exc_info:
        store.bind_unbound_source("x", PluginSource("builtin"))
    assert exc_info.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"

    manager.fail = None
    assert store.bind_unbound_source("x", PluginSource("builtin")) is False
    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    assert on_disk["plugins"]["x"]["permissions"]["source"] == {"channel": "builtin", "fingerprint": None}


def test_holds_unbound_grant_counts_only_grants_of_a_source_less_record(manager):
    store = PluginPermissionStore(manager)
    store.decide("granted", MEMORY_READ, "granted", source=None)
    store.decide("denied", MEMORY_READ, "denied", source=None)
    store.decide("cleared", MEMORY_READ, "granted", source=None)
    store.clear("cleared", MEMORY_READ)
    store.decide("bound", MEMORY_READ, "granted", source=MARKET)

    assert store.holds_unbound_grant("granted") is True
    assert store.holds_unbound_grant("denied") is False
    assert store.holds_unbound_grant("cleared") is False
    assert store.holds_unbound_grant("bound") is False
    assert store.holds_unbound_grant("absent") is False


def test_holds_unbound_grant_counts_legacy_grants_and_not_legacy_denials(manager):
    _write_legacy(
        manager,
        {
            "schema_version": 2,
            "plugins": {
                "approved": {"decision": "approved", "approved_capabilities": ["memory.read"]},
                "denied": {"decision": "denied"},
            },
        },
    )
    store = PluginPermissionStore(manager, source_resolver=lambda _plugin_id: None)

    assert store.holds_unbound_grant("approved") is True
    assert store.holds_unbound_grant("denied") is False


def test_holds_unbound_grant_fails_until_import_commits_then_succeeds(manager):
    """A first-use import whose save failed must not be taken as on disk."""
    _write_legacy(
        manager,
        {
            "schema_version": 2,
            "plugins": {"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}},
        },
    )
    manager.fail = OSError("disk full")
    store = PluginPermissionStore(manager, source_resolver=lambda _plugin_id: PluginSource("builtin"))

    with pytest.raises(ServerDomainError) as exc_info:
        store.holds_unbound_grant("x")
    assert exc_info.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"

    manager.fail = None
    assert store.holds_unbound_grant("x") is False
    on_disk = json.loads(_new_file(manager).read_text(encoding="utf-8"))
    assert on_disk["plugins"]["x"]["permissions"]["source"] == {"channel": "builtin", "fingerprint": None}


def test_holds_unbound_grant_fails_closed_when_initial_import_cannot_commit(manager):
    """When a legacy file exists and cannot be committed to plugin_host_state.json,
    reads fail loudly until disk is writable rather than fabricating an empty store."""
    _write_legacy(
        manager,
        {
            "schema_version": 2,
            "plugins": {"x": {"decision": "approved", "approved_capabilities": ["memory.read"]}},
        },
    )
    manager.fail = OSError("disk full")
    store = PluginPermissionStore(manager, source_resolver=lambda _plugin_id: None)

    with pytest.raises(ServerDomainError):
        store.holds_unbound_grant("other")
    manager.fail = None
    assert store.holds_unbound_grant("other") is False
    assert store.holds_unbound_grant("x") is True


def test_forget_plugin_grants_drops_only_the_given_plugins(monkeypatch, manager):
    store = PluginPermissionStore(manager, source_resolver=lambda _plugin_id: None)
    monkeypatch.setattr(permission_service, "permission_store", store)
    for plugin_id in ("demo", "other"):
        store.decide(plugin_id, MEMORY_READ, "granted", source=None)

    assert permission_service.forget_plugin_grants(("demo",)) is True

    assert MEMORY_READ not in (store.read("demo") or {}).get("permissions", {})
    assert store.read("other")["permissions"][MEMORY_READ]["state"] == "granted"


class LockSnapshot:
    """A frozen lock state: what ``snapshot()`` returns."""

    def __init__(self, entries, by_directory=None):
        self.entries = list(entries)
        self.by_directory = dict(by_directory or {})


class SnapshotInstallSources:
    """Like the real manager: copy-on-write ``snapshot()``, and lookups that
    read the snapshot they are given (the current one otherwise)."""

    is_degraded = False

    def __init__(self, entries, *, by_directory=None):
        self.current = LockSnapshot(entries, by_directory)
        self.lookups = 0

    def publish(self, entries, by_directory=None):
        self.current = LockSnapshot(entries, by_directory)

    def snapshot(self):
        return self.current

    def entry_for_directory(self, directory_path, *, include_removed=False, snapshot=None, path_resolved=False):
        self.classified = (directory_path, path_resolved)
        entry = (snapshot or self.current).by_directory.get(Path(directory_path).name)
        if entry is None or (entry.removed and not include_removed):
            return None
        return entry

    def list_entries(self, *, include_removed=False, snapshot=None):
        self.lookups += 1
        return [e for e in (snapshot or self.current).entries if include_removed or not e.removed]


def test_current_source_is_cached_until_the_lock_or_registration_changes(monkeypatch):
    from plugin.server.infrastructure import config_paths

    registered = {"candidates": ()}
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: registered["candidates"])
    monkeypatch.setattr(permission_service, "_source_cache", {})
    manager = SnapshotInstallSources([_lock_entry(channel="manual")])
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)

    first = permission_service.current_source("demo")
    assert permission_service.current_source("demo") == first and manager.lookups == 1
    # Any change of the install-source lock publishes a new snapshot.
    manager.publish([_lock_entry(channel="builtin")])
    assert permission_service.current_source("demo").channel == "builtin" and manager.lookups == 2
    # A different registration is looked up again.
    registered["candidates"] = ("/nowhere/plugin.toml",)
    permission_service.current_source("demo")
    assert manager.lookups == 3
    permission_service.current_source("demo")
    assert manager.lookups == 3


def test_a_config_file_appearing_is_looked_up_again(monkeypatch, tmp_path):
    from plugin.server.infrastructure import config_paths

    first, second = tmp_path / "a" / "plugin.toml", tmp_path / "b" / "plugin.toml"
    second.parent.mkdir()
    second.write_text("", encoding="utf-8")
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(first), str(second)))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    manager = SnapshotInstallSources([_lock_entry(channel="manual")])
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    directories = []
    real = permission_service._plugin_directory
    monkeypatch.setattr(
        permission_service, "_plugin_directory",
        lambda pid, candidates=None: directories.append(real(pid, candidates)) or directories[-1],
    )
    permission_service.current_source("demo")
    permission_service.current_source("demo")
    assert directories == [second.parent.resolve()]
    first.parent.mkdir()
    first.write_text("", encoding="utf-8")  # the earlier candidate now wins
    permission_service.current_source("demo")
    assert directories[-1] == first.parent.resolve()


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_a_switched_symlink_on_the_config_path_is_looked_up_again(monkeypatch, tmp_path):
    from plugin.server.infrastructure import config_paths

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "plugin.toml").write_text("", encoding="utf-8")
    link = tmp_path / "link"
    os.symlink(tmp_path / "a", link)
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(link / "plugin.toml"),))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    manager = SnapshotInstallSources([_lock_entry(channel="manual")])
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    directories = []
    real = permission_service._plugin_directory
    monkeypatch.setattr(
        permission_service, "_plugin_directory",
        lambda pid, candidates=None: directories.append(real(pid, candidates)) or directories[-1],
    )
    permission_service.current_source("demo")
    permission_service.current_source("demo")
    assert directories == [(tmp_path / "a").resolve()]
    os.remove(link)
    os.symlink(tmp_path / "b", link)  # both files exist; the directory changed
    permission_service.current_source("demo")
    assert directories[-1] == (tmp_path / "b").resolve()


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_the_directory_is_chosen_from_the_paths_the_key_was_made_of(monkeypatch, tmp_path):
    # The link switches A -> B right after the key is made (and back later):
    # the source cached under A's key must be worked out from A.
    from plugin.server.infrastructure import config_paths

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "plugin.toml").write_text("", encoding="utf-8")
    link = tmp_path / "link"
    os.symlink(tmp_path / "a", link)
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(link / "plugin.toml"),))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    manager = SnapshotInstallSources([], by_directory={
        "a": _lock_entry(channel="manual", directory_name="a"),
        "b": _lock_entry(channel="builtin", directory_name="b"),
    })
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    real_key = permission_service._candidates_key

    def key_then_switch(candidates):
        key = real_key(candidates)
        os.remove(link)
        os.symlink(tmp_path / "b", link)
        return key

    monkeypatch.setattr(permission_service, "_candidates_key", key_then_switch)
    assert permission_service.current_source("demo").channel == "manual"


def test_a_config_file_gone_for_a_moment_does_not_file_another_source_under_its_key(monkeypatch, tmp_path):
    # A and B both exist when the key is made; A vanishes for the lookup and
    # comes back. The source under that key must still be A's.
    from plugin.server.infrastructure import config_paths

    first, second = tmp_path / "a" / "plugin.toml", tmp_path / "b" / "plugin.toml"
    for config in (first, second):
        config.parent.mkdir()
        config.write_text("", encoding="utf-8")
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(first), str(second)))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    manager = SnapshotInstallSources([], by_directory={
        "a": _lock_entry(channel="manual", directory_name="a"),
        "b": _lock_entry(channel="builtin", directory_name="b"),
    })
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    real_key = permission_service._candidates_key
    hidden = tmp_path / "a.hidden"

    def key_then_hide(candidates):
        key = real_key(candidates)
        first.rename(hidden)
        return key

    monkeypatch.setattr(permission_service, "_candidates_key", key_then_hide)
    assert permission_service.current_source("demo").channel == "manual"
    hidden.rename(first)
    monkeypatch.setattr(permission_service, "_candidates_key", real_key)
    assert permission_service.current_source("demo").channel == "manual"


def test_busy_registry_is_not_cached(monkeypatch):
    from plugin.server.infrastructure import config_paths

    monkeypatch.setattr(permission_service, "_source_cache", {})
    manager = SnapshotInstallSources([_lock_entry(channel="manual")])
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    busy = {"on": True}

    def candidates(_pid):
        if busy["on"]:
            raise TimeoutError("plugins_read")  # the registry read lock wait
        return ()

    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", candidates)
    assert permission_service.current_source("demo") is None
    assert permission_service._source_cache == {}
    busy["on"] = False  # once readable, the real answer is used and cached
    assert permission_service.current_source("demo").channel == "manual"
    assert "demo" in permission_service._source_cache


@pytest.mark.parametrize("registered", [False, True])
def test_cached_source_comes_from_the_snapshot_it_is_keyed_by(monkeypatch, tmp_path, registered):
    # Publish B, fail to save, roll back to the same snapshot object A while
    # the source is being read: what is cached under A must be A's source.
    from plugin.server.infrastructure import config_paths

    config = tmp_path / "demo" / "plugin.toml"
    config.parent.mkdir()
    config.write_text("", encoding="utf-8")
    candidates = (str(config),) if registered else ()
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: candidates)
    monkeypatch.setattr(permission_service, "_source_cache", {})
    entry_a, entry_b = _lock_entry(channel="manual"), _lock_entry(channel="builtin")
    manager = SnapshotInstallSources([entry_a], by_directory={"demo": entry_a})
    snapshot_a = manager.current

    def during_publish(read):
        def lookup(*args, **kwargs):
            manager.publish([entry_b], {"demo": entry_b})  # B published while we read
            try:
                return read(*args, **kwargs)
            finally:
                manager.current = snapshot_a  # rolled back: snapshot() is A again
        return lookup

    manager.list_entries = during_publish(manager.list_entries)
    manager.entry_for_directory = during_publish(manager.entry_for_directory)
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    assert permission_service.current_source("demo").channel == "manual"
    assert permission_service._source_cache["demo"][2] is snapshot_a
    assert permission_service._source_cache["demo"][4].channel == "manual"


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs unprivileged symlinks")
def test_a_resolved_directory_is_classified_as_given(tmp_path):
    # The plugin directory A is swapped for a link to B between the cache key
    # and the lock lookup: classifying the key's resolved path must still say A.
    from plugin.server.application.install_source.manager import classify_plugin_path

    user_root, builtin_root = tmp_path / "user", tmp_path / "builtin"
    for directory in (user_root / "a", user_root / "b", builtin_root):
        directory.mkdir(parents=True)
    resolved_a = (user_root / "a").resolve()
    (user_root / "a").rmdir()
    os.symlink(user_root / "b", user_root / "a")
    roots = {"builtin_root": builtin_root, "user_root": user_root}
    assert classify_plugin_path(resolved_a, **roots) == ("user", "b")  # resolves again: follows the link
    assert classify_plugin_path(resolved_a, **roots, already_resolved=True) == ("user", "a")


def test_current_source_classifies_the_key_s_resolved_directory_as_given(monkeypatch, tmp_path):
    from plugin.server.infrastructure import config_paths

    config = tmp_path / "demo" / "plugin.toml"
    config.parent.mkdir()
    config.write_text("", encoding="utf-8")
    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(config),))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    entry = _lock_entry(channel="manual")
    manager = SnapshotInstallSources([entry], by_directory={"demo": entry})
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: manager)
    assert permission_service.current_source("demo").channel == "manual"
    assert manager.classified == (config.parent.resolve(), True)


# ---------------------------------------------------------------------------
# A per-permission decision supersedes a whole-plugin denial
# ---------------------------------------------------------------------------


def _denied_store(manager, **kwargs):
    _write_legacy(
        manager,
        _legacy({"x": {"decision": "denied", "approved_capabilities": []}}),
    )
    store = PluginPermissionStore(manager, **kwargs)
    assert permission_service.consent_decision(store.read("x"))["decision"] == "denied"
    return store


def test_a_grant_supersedes_the_whole_plugin_denial(manager):
    store = _denied_store(manager)

    record = store.decide("x", MEMORY_READ, "granted")

    assert record[LEGACY_DENIAL_SUPERSEDED] is True
    # The permissions the denial covers keep reading denied.
    assert record[LEGACY_DENIED] is True
    assert CONVERSATIONS_READ not in record["permissions"]
    assert permission_service.consent_decision(record).get("decision") != "denied"
    # Saved, and the legacy file is not imported again by a fresh store.
    assert PluginPermissionStore(manager).read("x") == record


@pytest.mark.parametrize(
    "decide",
    [
        lambda store: store.decide("x", MEMORY_READ, "denied"),
        lambda store: store.decide("x", MEMORY_READ, "denied", condition="anytime"),
        lambda store: store.clear("x", MEMORY_READ),
        lambda store: store.clear("x", MEMORY_READ, answer=True),
    ],
    ids=["deny", "deny_anytime", "clear", "answer"],
)
def test_refusals_and_clears_keep_the_whole_plugin_denial(manager, decide):
    store = _denied_store(manager)

    record = decide(store)

    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    assert record[LEGACY_DENIED] is True
    assert permission_service.consent_decision(record)["decision"] == "denied"


def test_superseded_denial_survives_a_source_change(manager):
    store = _denied_store(manager, source_resolver=lambda _pid: MARKET)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)

    switched = store.sync_source("x", MANUAL)

    assert switched["permissions"] == {}
    assert switched[LEGACY_DENIED] is True and switched[LEGACY_DENIAL_SUPERSEDED] is True
    assert permission_service.consent_decision(switched) == {}


@pytest.mark.parametrize("decision", ["approved", "denied", None])
def test_consent_flow_decision_after_superseding_resets_the_markers(manager, decision):
    store = _denied_store(manager)
    assert store.decide("x", MEMORY_READ, "granted")[LEGACY_DENIAL_SUPERSEDED] is True

    record = store.apply_legacy_decision("x", decision, ["memory.read"] if decision else [])

    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    assert bool(record.get(LEGACY_DENIED)) is (decision == "denied")
    # A revocation keeps the grant made here, so the plugin still reads approved.
    expected = {"approved": "approved", "denied": "denied", None: "approved"}[decision]
    assert permission_service.consent_decision(record).get("decision") == expected


def test_decisions_on_a_record_without_a_denial_add_no_marker(manager):
    store = PluginPermissionStore(manager)
    record = store.decide("x", MEMORY_READ, "granted")
    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    record = store.clear("x", MEMORY_READ)
    assert not record.get(LEGACY_DENIAL_SUPERSEDED)


@pytest.fixture
def decision_flow(consent_flow, monkeypatch):
    from plugin.server.infrastructure import plugin_consent

    # The legacy file the permission store imports from.
    monkeypatch.setattr(plugin_consent, "consent_store", consent_flow["consents"])
    return consent_flow


def test_a_grant_lifts_the_plugin_from_denied_ids(decision_flow):
    from plugin.server.application.plugins import consent_service

    decision_flow["seed"]("demo", "denied")
    assert consent_service.denied_plugin_ids(["demo"]) == {"demo"}

    permission_service.decide_permission("demo", MEMORY_READ, "granted")

    assert consent_service.denied_plugin_ids(["demo"]) == set()
    # Unified store now reflects the per-permission grant (no longer denied).
    assert decision_flow["consents"].read("demo").get("decision") != "denied"


@pytest.mark.parametrize(
    "decide",
    [
        lambda pid: permission_service.decide_permission(pid, MEMORY_READ, "denied"),
        lambda pid: permission_service.clear_permission(pid, MEMORY_READ),
    ],
    ids=["deny", "clear"],
)
def test_refusals_and_clears_keep_the_plugin_in_denied_ids(decision_flow, decide):
    from plugin.server.application.plugins import consent_service

    decision_flow["seed"]("demo", "denied")
    legacy = decision_flow["legacy_bytes"]()

    decide("demo")

    assert consent_service.denied_plugin_ids(["demo"]) == {"demo"}
    archived = _archived_legacy(decision_flow["manager"])
    assert archived is not None
    assert archived.read_bytes() == legacy


def test_lifted_denial_does_not_come_back_on_a_fresh_import(decision_flow, monkeypatch):
    from plugin.server.application.plugins import consent_service
    from plugin.server.infrastructure.host_state_store import HOST_STATE_FILENAME

    decision_flow["seed"]("demo", "denied")
    permission_service.decide_permission("demo", MEMORY_READ, "granted")
    manager = decision_flow["manager"]
    # Legacy plugin_consents.json was archived on import; even if plugin_host_state.json
    # is deleted, a fresh store will not resurrect the archived legacy denial.
    manager.get_runtime_config_path(HOST_STATE_FILENAME).unlink()
    fresh = PluginPermissionStore(manager, source_resolver=lambda _pid: None)
    monkeypatch.setattr(permission_service, "permission_store", fresh)

    assert fresh.legacy_import()["status"] == "absent"
    assert fresh.read("demo") == {}
    assert consent_service.denied_plugin_ids(["demo"]) == set()


def test_legacy_approval_entry_is_kept(decision_flow):
    decision_flow["seed"]("demo", "approved", ["memory.read"])
    before = decision_flow["consents"].read("demo")

    record = permission_service.decide_permission("demo", CONVERSATIONS_READ, "granted")

    assert record["permissions"][CONVERSATIONS_READ]["state"] == "granted"
    after = decision_flow["consents"].read("demo")
    assert after["decision"] == before["decision"] == "approved"
    assert "memory.read" in after["approved_capabilities"]


def test_per_permission_decision_without_a_legacy_record(decision_flow):
    from plugin.server.application.plugins import consent_service

    record = permission_service.decide_permission("demo", MEMORY_READ, "granted")

    assert set(record["permissions"]) == {MEMORY_READ}
    assert record["permissions"][MEMORY_READ]["state"] == "granted"
    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    assert consent_service.denied_plugin_ids(["demo"]) == set()
    assert decision_flow["legacy_bytes"]() is None
    record = permission_service.clear_permission("demo", MEMORY_READ)
    assert record["permissions"][MEMORY_READ]["state"] == "undecided"


@pytest.mark.parametrize("failure", ["write", ValueError, RuntimeError])
def test_failed_legacy_cleanup_does_not_fail_the_decision(decision_flow, monkeypatch, failure):
    from plugin.server.application.plugins import consent_service

    decision_flow["seed"]("demo", "denied")
    legacy = decision_flow["legacy_bytes"]()
    # Simulate a legacy consent_store double that still reports "denied" and fails on cleanup.
    monkeypatch.setattr(decision_flow["consents"], "read", lambda _pid: {"decision": "denied"})
    if failure == "write":
        def _raise_write(_plugin_id):
            raise ServerDomainError("PLUGIN_CONSENT_WRITE_FAILED", "disk full", 503)

        monkeypatch.setattr(decision_flow["consents"], "delete", _raise_write)
    else:

        def _raise(_plugin_id):
            raise failure("cleanup failed")

        monkeypatch.setattr(decision_flow["consents"], "delete", _raise)
    warnings = []

    class _Logger:
        def warning(self, *args, **_kwargs):
            warnings.append(args)

    monkeypatch.setattr(permission_service, "logger", _Logger())

    record = permission_service.decide_permission("demo", MEMORY_READ, "granted")

    assert record["permissions"][MEMORY_READ]["state"] == "granted"
    assert consent_service.denied_plugin_ids(["demo"]) == set()
    archived = _archived_legacy(decision_flow["manager"])
    assert archived is not None and archived.read_bytes() == legacy
    assert len(warnings) == 1 and "legacy plugin denial not removed" in warnings[0][0]


def test_clear_that_changes_nothing_keeps_the_whole_plugin_denial(manager):
    store = _denied_store(manager)
    saves = manager.saves
    spawn = "system.process:spawn"  # no legacy name: undecided, not covered

    record = store.clear("x", spawn)

    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    assert manager.saves == saves
    assert permission_service.consent_decision(store.read("x"))["decision"] == "denied"

    # Storing the answer time alone changes no permission either.
    record = store.clear("x", spawn, answer=True)
    assert record["permissions"][spawn]["state"] == "undecided"
    assert not record.get(LEGACY_DENIAL_SUPERSEDED)
    assert permission_service.consent_decision(record)["decision"] == "denied"


def test_failed_store_write_leaves_the_legacy_file_alone(decision_flow):
    from plugin.server.application.plugins import consent_service
    from plugin.server.infrastructure.host_state_store import HOST_STATE_FILENAME

    decision_flow["seed"]("demo", "denied")
    decision_flow["permissions"].read("demo")  # import saved before the failure
    legacy = decision_flow["legacy_bytes"]()
    decision_flow["manager"].fail_name = HOST_STATE_FILENAME

    with pytest.raises(ServerDomainError):
        permission_service.decide_permission("demo", MEMORY_READ, "granted")
    with pytest.raises(ServerDomainError):
        permission_service.clear_permission("demo", MEMORY_READ)

    assert decision_flow["legacy_bytes"]() == legacy
    assert consent_service.denied_plugin_ids(["demo"]) == {"demo"}


@pytest.mark.parametrize(
    "take_back",
    [
        lambda pid: permission_service.decide_permission(pid, MEMORY_READ, "denied"),
        lambda pid: permission_service.clear_permission(pid, MEMORY_READ),
        lambda pid: permission_service.clear_permission(pid, MEMORY_READ, answer=True),
    ],
    ids=["deny", "clear", "answer"],
)
def test_taking_the_last_grant_back_restores_the_whole_plugin_denial(decision_flow, take_back):
    from plugin.server.application.plugins import consent_service

    decision_flow["seed"]("demo", "denied")
    permission_service.decide_permission("demo", MEMORY_READ, "granted")
    assert consent_service.denied_plugin_ids(["demo"]) == set()

    take_back("demo")

    record = decision_flow["permissions"].read("demo")
    assert not record.get(LEGACY_DENIAL_SUPERSEDED) and record[LEGACY_DENIED] is True
    assert consent_service.denied_plugin_ids(["demo"]) == {"demo"}
    # Granting again lifts it again.
    permission_service.decide_permission("demo", MEMORY_READ, "granted")
    assert consent_service.denied_plugin_ids(["demo"]) == set()


@pytest.mark.parametrize(
    "take_back",
    [
        lambda pid: permission_service.decide_permission(pid, MEMORY_READ, "denied"),
        lambda pid: permission_service.clear_permission(pid, MEMORY_READ),
    ],
    ids=["deny", "clear"],
)
def test_taking_one_of_two_grants_back_keeps_the_denial_lifted(decision_flow, take_back):
    from plugin.server.application.plugins import consent_service

    decision_flow["seed"]("demo", "denied")
    permission_service.decide_permission("demo", MEMORY_READ, "granted")
    permission_service.decide_permission("demo", "system.process:spawn", "granted")

    take_back("demo")

    assert decision_flow["permissions"].read("demo")[LEGACY_DENIAL_SUPERSEDED] is True
    assert consent_service.denied_plugin_ids(["demo"]) == set()


@pytest.mark.parametrize(
    "decide",
    [
        lambda store: store.decide("x", MEMORY_READ, "denied", source=MANUAL),
        lambda store: store.clear("x", MEMORY_READ, source=MANUAL),
        lambda store: store.clear("x", CONVERSATIONS_READ, source=MANUAL),
    ],
    ids=["deny", "clear_granted_before", "clear_other"],
)
def test_grants_dropped_by_a_source_change_keep_the_denial_lifted(manager, decide):
    store = _denied_store(manager, source_resolver=lambda _pid: MARKET)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)
    assert store.sync_source("x", MANUAL)["permissions"] == {}

    record = decide(store)

    assert record[LEGACY_DENIAL_SUPERSEDED] is True
    assert permission_service.consent_decision(record) == {}


def test_a_source_change_within_the_call_keeps_the_denial_lifted(manager):
    store = _denied_store(manager, source_resolver=lambda _pid: MARKET)
    store.decide("x", MEMORY_READ, "granted", source=MARKET)

    # The grant was made for the old source; the new one never had it.
    record = store.decide("x", MEMORY_READ, "denied", source=MANUAL)

    assert record[LEGACY_DENIAL_SUPERSEDED] is True


def test_b17_mutators_refresh_before_no_op_check_and_export_draft_helpers(manager):
    from plugin.server.infrastructure import host_state_store as hss
    from plugin.server.infrastructure import plugin_permissions as pp

    store = PluginPermissionStore(manager)
    # Initial load sees empty state (initialized_path cached).
    assert store.read("x") == {}

    # External writer adds a grant for "x" and "y" directly to plugin_host_state.json.
    ext = hss.HostStateStore(path=manager.root / hss.HOST_STATE_FILENAME)
    ext_store = PluginPermissionStore(host_state_store=ext)
    ext_store.decide("x", MEMORY_READ, "granted", source=None)
    ext_store.decide("y", MEMORY_READ, "granted", source=MARKET)

    # Stale snapshot in `store` must not cause early no-op return before store.mutate().
    assert store.bind_unbound_source("x", MANUAL) is True
    assert store.read("x")["source"] == MANUAL.to_dict()

    assert store.clear("x", MEMORY_READ)["permissions"][MEMORY_READ]["state"] == "undecided"
    assert store.drop_grants("y")["permissions"][MEMORY_READ]["state"] == "granted"
    assert store.read("y")["permissions"] == {}
    assert store.forget("x") is not None
    assert store.read("x") == {}

    # Draft helpers & notify helper
    notified: list[frozenset[str] | None] = []
    pp.add_change_listener(notified.append)
    try:
        draft = hss.make_empty_host_state()
        entry = hss.make_default_plugin_entry()
        entry["permissions"] = {
            "source": MARKET.to_dict(),
            "permissions": {MEMORY_READ: {"state": "granted", "condition": "in_use", "scope": "all"}},
            "legacy_denied": False,
            "legacy_denial_superseded": False,
            "grants_reset": None,
            "source_changed_at": None,
        }
        draft["plugins"]["z"] = entry

        assert pp.reset_permissions_for_source_change_in_draft(draft, "z") is True
        assert draft["plugins"]["z"]["permissions"]["permissions"] == {}
        assert isinstance(draft["plugins"]["z"]["permissions"]["grants_reset"], dict)
        assert pp.forget_permissions_in_draft(draft, "z") is True
        assert "z" not in draft["plugins"]
        assert pp.forget_permissions_in_draft(draft, "z") is False

        pp.notify_permissions_changed(frozenset({"z"}))
        assert frozenset({"z"}) in notified
    finally:
        pp.remove_change_listener(notified.append)


def test_p2_4_source_cache_hits_on_host_store_state_rev_and_invalidates_on_mutate(
    monkeypatch, tmp_path: Path
):
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure import config_paths
    from plugin.server.infrastructure.host_state_store import HostStateStore

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    plugin_dir = user_root / "demo"
    plugin_dir.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()
    mgr.record_import(
        directory_path=plugin_dir,
        package_filename="demo.neko",
        package_sha256="aa" * 32,
        plugin_id="demo",
    )

    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(manifest),))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: mgr)

    snap_calls = 0
    orig_snapshot = mgr.snapshot

    def _counting_snapshot():
        nonlocal snap_calls
        snap_calls += 1
        return orig_snapshot()

    monkeypatch.setattr(mgr, "snapshot", _counting_snapshot)

    # First call populates cache (1 snapshot call).
    first = permission_service.current_source("demo")
    assert first == PluginSource("imported", "aa" * 32)
    assert snap_calls == 1

    # Subsequent calls at identical state_rev must hit cache with ZERO snapshot() calls.
    second = permission_service.current_source("demo")
    third = permission_service.current_source("demo")
    assert second == first
    assert third == first
    assert snap_calls == 1

    # Mutating install source bumps state_rev and invalidates the cache.
    mgr.record_market(
        directory_path=plugin_dir,
        plugin_market_id="mkt-demo",
        version="2.0.0",
        package_url="https://example.invalid/demo.zip",
        package_sha256="bb" * 32,
        plugin_id="demo",
    )
    updated = permission_service.current_source("demo")
    assert updated == PluginSource("market", "mkt-demo")
    assert snap_calls == 2


def test_current_source_refreshes_external_writer_and_avoids_stale_snapshot_cache(
    monkeypatch, tmp_path: Path
):
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure import config_paths
    from plugin.server.infrastructure.host_state_store import HostStateStore

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    plugin_dir = user_root / "demo"
    plugin_dir.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    host_state_path = tmp_path / "plugin_host_state.json"
    store = HostStateStore(path=host_state_path)
    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()
    mgr.record_import(
        directory_path=plugin_dir,
        package_filename="demo.neko",
        package_sha256="aa" * 32,
        plugin_id="demo",
    )

    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(manifest),))
    monkeypatch.setattr(permission_service, "_source_cache", {})
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: mgr)

    assert permission_service.current_source("demo") == PluginSource("imported", "aa" * 32)

    # 1. External HostStateStore instance mutates disk -> current_source() must refresh and observe it.
    ext_store = HostStateStore(path=host_state_path)
    ext_mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=ext_store),
        host_state_store=ext_store,
    )
    ext_mgr.load()
    ext_mgr.record_market(
        directory_path=plugin_dir,
        plugin_market_id="mkt-ext",
        version="2.0.0",
        package_url="https://example.invalid/ext.zip",
        package_sha256="bb" * 32,
        plugin_id="demo",
    )

    assert permission_service.current_source("demo") == PluginSource("market", "mkt-ext")

    # 2. Concurrent state_rev bump during manager.snapshot() must NOT file old snapshot under new state_rev.
    permission_service._source_cache.clear()
    ext_mgr.record_import(
        directory_path=plugin_dir,
        package_filename="demo2.neko",
        package_sha256="cc" * 32,
        plugin_id="demo",
    )
    orig_snapshot = mgr.snapshot
    triggered = {"done": False}

    def _racy_snapshot():
        snap = orig_snapshot()
        if not triggered["done"]:
            triggered["done"] = True
            store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("concurrent"))
        return snap

    monkeypatch.setattr(mgr, "snapshot", _racy_snapshot)
    assert permission_service.current_source("demo") == PluginSource("imported", "cc" * 32)
    assert "demo" not in permission_service._source_cache


@pytest.mark.asyncio
async def test_p1_16_put_master_switch_serializes_with_plugin_operation_lock():
    import httpx
    from fastapi import FastAPI
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock
    from plugin.server.infrastructure import mutation_auth
    from plugin.server.routes import plugin_permission_switch

    assert hasattr(plugin_permission_switch.put_master_switch, "__wrapped__")

    writes: list[bool] = []
    orig_write = plugin_permission_switch._write

    def _spy_write(disabled: bool) -> dict:
        writes.append(disabled)
        return {"disabled": disabled, "sources": []}

    app = FastAPI()
    app.include_router(plugin_permission_switch.router)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))

    old_write = plugin_permission_switch._write
    plugin_permission_switch._write = _spy_write
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48916") as client:
            async with plugin_operation_lock.hold():
                req_task = asyncio.create_task(
                    client.put(
                        "/plugin-permissions/master-switch",
                        json={"disabled": True},
                        headers={"X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN},
                    )
                )
                await asyncio.sleep(0.05)
                assert writes == []
            resp = await req_task
            assert resp.status_code == 200
            assert writes == [True]
    finally:
        plugin_permission_switch._write = old_write
        assert plugin_permission_switch._write is orig_write


def test_source_cache_invalidates_on_snapshot_epoch_change_at_same_state_rev(
    monkeypatch, tmp_path: Path
):
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure import config_paths
    from plugin.server.infrastructure.host_state_store import HostStateStore

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    plugin_dir = user_root / "demo"
    plugin_dir.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()
    mgr.record_import(
        directory_path=plugin_dir,
        package_filename="demo.neko",
        package_sha256="aa" * 32,
        plugin_id="demo",
    )
    rev_before = store.state_rev

    monkeypatch.setattr(
        config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(manifest),)
    )
    monkeypatch.setattr(permission_service, "_source_cache", {})
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: mgr)

    first = permission_service.current_source("demo")
    assert first == PluginSource("imported", "aa" * 32)
    assert permission_service._source_cache["demo"][1] == rev_before

    # Replace plugin_host_state.json on disk at the EXACT same state_rev with a different source.
    doc = store.snapshot()
    for inst in doc["installs"].values():
        inst["channel"] = "market"
        inst["source_detail"] = {
            "plugin_market_id": "mkt-restored",
            "version": "1.0.0",
            "channel": "stable",
            "package_url": "https://example.invalid/demo.zip",
            "package_sha256": "bb" * 32,
            "payload_hash": "cc" * 32,
            "published_at": "2026-01-01T00:00:00Z",
        }
    doc["state_rev"] = rev_before
    store.path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    store.reset_cache()

    restored = permission_service.current_source("demo")
    assert store.state_rev == rev_before
    assert restored == PluginSource("market", "mkt-restored")


def test_current_source_user_gen_prefers_exact_rel_key_and_checks_same_physical_path(
    monkeypatch, tmp_path: Path
):
    import unicodedata

    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure import config_paths
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    builtin_root.mkdir(parents=True)

    nfc_name = unicodedata.normalize("NFC", "café")
    nfd_name = unicodedata.normalize("NFD", "café")
    assert nfc_name != nfd_name
    nfc_rel = f".g/11223344/{nfc_name}"
    nfd_rel = f".g/11223344/{nfd_name}"

    nfc_dir = user_root / ".g" / "11223344" / nfc_name
    nfc_dir.mkdir(parents=True)
    manifest = nfc_dir / "plugin.toml"
    manifest.write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")

    def _seed_both(draft: dict, *, nfc_pid: str = "demo") -> None:
        draft["installs"] = {
            make_install_key("user", nfc_rel): {
                "root_id": "user",
                "rel_code_path": nfc_rel,
                "plugin_id": nfc_pid,
                "channel": "imported",
                "reason": "user_requested",
                "source_detail": {
                    "package_filename": "nfc.neko",
                    "package_sha256": "aa" * 32,
                },
                "vendor_key": None,
                "installed_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
                "removed": False,
            },
            make_install_key("user", nfd_rel): {
                "root_id": "user",
                "rel_code_path": nfd_rel,
                "plugin_id": "demo",
                "channel": "market",
                "reason": "user_requested",
                "source_detail": {
                    "plugin_market_id": "mkt-nfd",
                    "version": "2.0.0",
                    "channel": "stable",
                    "package_url": "https://example.invalid/nfd.zip",
                    "package_sha256": "bb" * 32,
                    "payload_hash": "cc" * 32,
                    "published_at": "2026-02-01T00:00:00Z",
                },
                "vendor_key": None,
                "installed_at": "2026-02-01T00:00:00Z",
                "updated_at": "2026-02-01T00:00:00Z",
                "removed": False,
            },
        }

    store.mutate(_seed_both)
    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()

    monkeypatch.setattr(
        config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(manifest),)
    )
    monkeypatch.setattr(permission_service, "_source_cache", {})
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: mgr)

    # 1. Manager entries path: exact NFC key must win over newer NFD alias.
    assert permission_service.current_source("demo") == PluginSource("imported", "aa" * 32)

    # Exact entry belonging to a different plugin must reject rather than fall back to NFD alias.
    store.mutate(lambda d: _seed_both(d, nfc_pid="other_plugin"))
    assert permission_service.current_source("demo") is None

    # Normalized fallback on manager entries requires same_physical_path when exact key is absent,
    # and must resolve from manager entries without hitting the live HostStateStore fallback.
    def _seed_only_nfd(draft: dict) -> None:
        draft["installs"].pop(make_install_key("user", nfc_rel), None)

    store.mutate(_seed_only_nfd)
    orig_get_install_by_key = store.get_install_by_key
    orig_iter_installs = store.iter_installs
    fallback_calls: list[str] = []

    def _spy_get_by_key(install_key: str):
        fallback_calls.append(install_key)
        return orig_get_install_by_key(install_key)

    def _spy_iter_installs(*args, **kwargs):
        fallback_calls.append("iter")
        return orig_iter_installs(*args, **kwargs)

    monkeypatch.setattr(store, "get_install_by_key", _spy_get_by_key)
    monkeypatch.setattr(store, "iter_installs", _spy_iter_installs)

    monkeypatch.setattr(permission_service, "same_physical_path", lambda _a, _b: False)
    permission_service._source_cache.clear()
    assert permission_service.current_source("demo") is None

    monkeypatch.setattr(permission_service, "same_physical_path", lambda _a, _b: True)
    permission_service._source_cache.clear()
    fallback_calls.clear()
    assert permission_service.current_source("demo") == PluginSource("market", "mkt-nfd")
    assert fallback_calls == []

    # 2. HostStateStore snapshot branch (when list_entries does not yield the entry):
    store.mutate(lambda d: _seed_both(d, nfc_pid="demo"))
    monkeypatch.setattr(mgr, "list_entries", lambda **_kwargs: [])
    permission_service._source_cache.clear()
    assert permission_service.current_source("demo") == PluginSource("imported", "aa" * 32)

    store.mutate(lambda d: _seed_both(d, nfc_pid="other_plugin"))
    permission_service._source_cache.clear()
    assert permission_service.current_source("demo") is None

    # Normalized fallback on HostStateStore branch also requires same_physical_path.
    store.mutate(_seed_only_nfd)
    monkeypatch.setattr(permission_service, "same_physical_path", lambda _a, _b: False)
    permission_service._source_cache.clear()
    assert permission_service.current_source("demo") is None

    monkeypatch.setattr(permission_service, "same_physical_path", lambda _a, _b: True)
    permission_service._source_cache.clear()
    assert permission_service.current_source("demo") == PluginSource("market", "mkt-nfd")


def test_current_source_retries_when_host_store_mutates_between_snapshot_and_fallback(
    monkeypatch, tmp_path
):
    from plugin.server.application import install_source as install_source_module
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure import config_paths
    from plugin.server.infrastructure.host_state_store import HostStateStore, make_install_key

    user_root = tmp_path / "user"
    builtin_root = tmp_path / "builtin"
    plugin_dir = user_root / ".g" / "12345678" / "demo"
    plugin_dir.mkdir(parents=True)
    builtin_root.mkdir()
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text('[plugin]\nid = "demo"\nentry = "main:Plugin"\n', encoding="utf-8")

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    rel = ".g/12345678/demo"
    install_key = make_install_key("user", rel)
    store.mutate(lambda _d: None)

    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()

    def _write_market(draft: dict, market_id: str) -> None:
        draft["installs"][install_key] = {
            "root_id": "user",
            "rel_code_path": rel,
            "plugin_id": "demo",
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {
                "plugin_market_id": market_id,
                "version": "1.0.0",
                "channel": "stable",
                "package_url": "https://example.invalid/demo.zip",
                "package_sha256": "aa" * 32,
                "payload_hash": None,
                "published_at": "2026-01-01T00:00:00Z",
            },
            "vendor_key": None,
            "installed_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "removed": False,
        }

    calls = {"n": 0}
    always_mutate = {"enabled": False}

    def _racy_list_entries(**_kwargs):
        calls["n"] += 1
        if calls["n"] == 1 or always_mutate["enabled"]:
            store.mutate(lambda d: _write_market(d, f"mkt-{calls['n']}"))
        return []

    monkeypatch.setattr(mgr, "list_entries", _racy_list_entries)
    monkeypatch.setattr(
        config_paths, "_registered_plugin_config_candidates", lambda _pid: (str(manifest),)
    )
    monkeypatch.setattr(permission_service, "_source_cache", {})
    monkeypatch.setattr(install_source_module, "get_install_source_manager", lambda: mgr)

    # Concurrent host_store mutation between manager.snapshot() and HostStateStore fallback
    # must fail closed (None) without populating cache instead of mixing two revisions.
    assert permission_service.current_source("demo") is None
    assert calls["n"] == 1
    assert "demo" not in permission_service._source_cache

    # Next clean read without concurrent mutation sees the updated store and caches it.
    always_mutate["enabled"] = False
    assert permission_service.current_source("demo") == PluginSource("market", "mkt-1")
    assert calls["n"] == 2
    assert "demo" in permission_service._source_cache

    # Mutation during get_install_by_key (post-lookup check) must also fail closed without caching.
    permission_service._source_cache.clear()
    orig_get = store.get_install_by_key
    mutate_in_get = {"armed": True}

    def _racy_get_by_key(key: str):
        rec = orig_get(key)
        if mutate_in_get["armed"]:
            mutate_in_get["armed"] = False
            store.mutate(lambda d: _write_market(d, "mkt-after-get"))
        return rec

    monkeypatch.setattr(store, "get_install_by_key", _racy_get_by_key)
    assert permission_service.current_source("demo") is None
    assert "demo" not in permission_service._source_cache

    # Subsequent steady read returns the post-mutation source cleanly.
    assert permission_service.current_source("demo") == PluginSource("market", "mkt-after-get")
    assert "demo" in permission_service._source_cache
