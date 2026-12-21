"""Deterministic fault-injection tests for the unified 2-phase uninstall transaction."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import threading

import pytest

from plugin import settings
from plugin.server.application.plugins import lifecycle_service as lifecycle_module
from plugin.server.application.plugins import operation_lock as operation_lock_module
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.gc import PluginGarbageCollector
from plugin.server.application.plugins.installation_transactions.transaction import (
    PluginInstallationTransaction,
    UninstallPluginError,
    UninstallTransactionError,
    UninstallTransactionResult,
    uninstall_plugin,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.runtime_overrides import runtime_override_key
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_default_permissions_entry,
    make_default_plugin_entry,
    make_install_key,
)

pytestmark = pytest.mark.plugin_unit


@pytest.fixture(autouse=True)
def _isolate_operation_file_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Never let unit tests contend with a running user's Core process."""
    monkeypatch.setenv(
        "NEKO_PLUGIN_OPERATION_LOCK_PATH",
        str(tmp_path / "operation.lock"),
    )


class _UninstallHarness:
    """Isolated roots, HostStateStore, PluginCodeCatalog, and lifecycle doubles."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        plugin_names: tuple[str, ...] = ("demo",),
        use_generation: bool = True,
        channel: str = "imported",
    ) -> None:
        self.tmp_path = tmp_path
        self.exec_root = tmp_path / "exec"
        self.builtin_root = tmp_path / "builtin"
        self.state_root = tmp_path / "state" / "plugins"
        self.runtime_data_root = tmp_path / "runtime_data"
        self.exec_root.mkdir(parents=True, exist_ok=True)
        self.builtin_root.mkdir(parents=True, exist_ok=True)
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.runtime_data_root.mkdir(parents=True, exist_ok=True)

        self.store = HostStateStore(path=tmp_path / "plugin_host_state.json")
        self.catalog = PluginCodeCatalog(
            user_exec_root=self.exec_root,
            builtin_root=self.builtin_root,
            host_state_store=self.store,
        )
        self.gc = PluginGarbageCollector(
            user_exec_root=self.exec_root,
            host_state_store=self.store,
            catalog=self.catalog,
        )

        self.plugin_dirs: dict[str, Path] = {}
        self.rel_code_paths: dict[str, str] = {}
        for name in plugin_names:
            self.make_plugin(name, use_generation=use_generation, channel=channel)

        # Persistent state_dir artifacts that uninstall must NEVER touch.
        self.config_file = self.state_root / "demo" / "config" / "plugin.toml"
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text("value = 1\n", encoding="utf-8")
        self.data_file = self.state_root / "demo" / "data" / "data.db"
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        self.data_file.write_bytes(b"persistent-data")
        self.cache_file = self.state_root / "demo" / "cache" / "blob"
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_bytes(b"cached-blob")

        # Regenerable runtime caches that uninstall MUST purge.
        self.meta_cache_dir = (
            self.runtime_data_root / "plugin-runtime" / "meta-cache" / "demo"
        )
        self.meta_cache_dir.mkdir(parents=True, exist_ok=True)
        (self.meta_cache_dir / "meta.json").write_text("{}", encoding="utf-8")
        report_hash = hashlib.sha256(b"demo").hexdigest()
        self.capability_report = (
            self.runtime_data_root
            / "plugin-runtime"
            / "capability-reports"
            / f"{report_hash}.json"
        )
        self.capability_report.parent.mkdir(parents=True, exist_ok=True)
        self.capability_report.write_text("{}", encoding="utf-8")

        self.running: set[str] = set()
        self.stop_calls: list[str] = []
        self.start_calls: list[str] = []
        self.refresh_calls = 0
        self.evicted: list[str] = []
        self.revoked_hot_reload: list[str] = []
        self.forgotten_consent: list[str] = []
        self.forgotten_capability: list[str] = []
        self.scheduled_capability: list[str] = []
        self.removed_runtime_meta: list[str] = []
        self.cleared_llm_tools: list[str] = []
        self.stop_error: BaseException | None = None
        self.start_error: BaseException | None = None
        self.log: list[str] = []

    def make_plugin(
        self,
        name: str,
        *,
        use_generation: bool = True,
        channel: str = "imported",
    ) -> Path:
        if use_generation:
            rel_path, plugin_dir = self.catalog.allocate_generation_dir(name)
        else:
            rel_path = name
            plugin_dir = (self.exec_root / name).resolve(strict=False)
            plugin_dir.mkdir(parents=True, exist_ok=True)
        (plugin_dir / "plugin.toml").write_text(
            f'[plugin]\nid = "{name}"\nversion = "1.0.0"\n',
            encoding="utf-8",
        )
        self.plugin_dirs[name] = plugin_dir
        self.rel_code_paths[name] = rel_path

        def _seed(draft: dict) -> None:
            draft.setdefault("installs", {})[make_install_key("user", rel_path)] = {
                "root_id": "user",
                "rel_code_path": rel_path,
                "channel": channel,
                "reason": "user_requested",
                "source_detail": (
                    {"package_filename": f"{name}.neko", "package_sha256": "a" * 64}
                    if channel == "imported"
                    else None
                ),
                "vendor_key": None,
                "installed_at": "2026-08-29T00:00:00.000000Z",
                "updated_at": "2026-08-29T00:00:00.000000Z",
                "last_seen_at": "2026-08-29T00:00:00.000000Z",
                "plugin_id": name,
                "removed": False,
            }
            entry = draft["plugins"].setdefault(name, make_default_plugin_entry())
            entry["runtime"]["enabled"] = True
            entry["runtime"]["auto_start"] = True
            perms = make_default_permissions_entry()
            perms["source"] = {"channel": channel, "fingerprint": "a" * 64}
            perms["permissions"] = {
                "plugin_sdk.main_agent.memory:read": {
                    "state": "granted",
                    "condition": "in_use",
                    "decided_at": "2026-08-29T00:00:00.000000Z",
                }
            }
            perms["updated_at"] = "2026-08-29T00:00:00.000000Z"
            entry["permissions"] = perms

        self.store.mutate(_seed)
        return plugin_dir

    def add_builtin(self, name: str = "demo") -> Path:
        builtin_dir = self.builtin_root / name
        builtin_dir.mkdir(parents=True, exist_ok=True)
        (builtin_dir / "plugin.toml").write_text(
            f'[plugin]\nid = "{name}"\nversion = "0.9.0"\n',
            encoding="utf-8",
        )
        return builtin_dir

    @property
    def plugin_dir(self) -> Path:
        return self.plugin_dirs["demo"]

    def persistent_hashes(self) -> dict[Path, str]:
        return {
            path: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (self.config_file, self.data_file, self.cache_file)
        }

    def build_tx(self) -> PluginInstallationTransaction:
        async def _is_running(plugin_id: str) -> bool:
            return plugin_id in self.running

        async def _stop(plugin_id: str) -> None:
            self.log.append(f"stop:{plugin_id}")
            if self.stop_error is not None:
                raise self.stop_error
            self.stop_calls.append(plugin_id)
            self.running.discard(plugin_id)

        async def _start(plugin_id: str) -> None:
            self.log.append(f"start:{plugin_id}")
            if self.start_error is not None:
                raise self.start_error
            self.start_calls.append(plugin_id)
            self.running.add(plugin_id)

        async def _refresh() -> None:
            self.refresh_calls += 1
            self.log.append("refresh")

        return PluginInstallationTransaction(
            catalog=self.catalog,
            host_state_store=self.store,
            gc=self.gc,
            is_running=_is_running,
            stop_plugin=_stop,
            start_plugin=_start,
            refresh_registry=_refresh,
            evict_modules=self.evicted.append,
            remove_runtime_metadata=self.removed_runtime_meta.append,
            clear_llm_tools=self.cleared_llm_tools.append,
            revoke_hot_reload_recovery=self.revoked_hot_reload.append,
            forget_consent=self.forgotten_consent.append,
            schedule_capability_analysis=self.scheduled_capability.append,
            forget_capability_analysis=self.forgotten_capability.append,
            runtime_data_root=self.runtime_data_root,
            check_root_separation=False,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("builtin", [False, True])
async def test_uninstall_takes_the_push_exemption_in_the_committing_write(tmp_path, monkeypatch, builtin):
    """Nothing after the commit may be needed for it: that can fail, or never run."""
    from plugin.server.infrastructure.plugin_permissions import PluginPermissionStore, PluginSource

    harness = _UninstallHarness(tmp_path)
    if builtin:
        harness.add_builtin()
    permissions = PluginPermissionStore(harness.store)
    permissions.set_push_every_tool("demo", True, source=PluginSource("imported", "a" * 64))
    assert permissions.push_every_tool_ids() == ["demo"]
    seen = []
    mutate = harness.store.mutate

    def _recording(*args, **kwargs):
        result = mutate(*args, **kwargs)
        seen.append(permissions.push_every_tool_ids())
        return result

    monkeypatch.setattr(harness.store, "mutate", _recording)
    assert (await harness.build_tx().uninstall("demo")).restored_builtin is builtin
    assert seen[0] == [], "gone with the write that removed the install"


@pytest.mark.asyncio
async def test_uninstall_leaves_toggles_shared_with_an_active_generation(tmp_path):
    harness = _UninstallHarness(tmp_path)
    old = harness.plugin_dir
    newer = harness.make_plugin("demo")
    scoped = runtime_override_key("demo", newer / "plugin.toml", conflicting=True)

    def seed(draft):
        entry = draft["plugins"][scoped] = make_default_plugin_entry()
        entry["runtime"].update(enabled=False, auto_start=False)
        draft["plugins"]["demo"]["runtime"]["preference_source"] = scoped

    harness.store.mutate(seed)
    await harness.build_tx().uninstall("demo", plugin_dir=old)
    assert not old.exists() and newer.exists()
    assert harness.store.get_runtime_record(scoped)["enabled"] is False
    assert harness.store.get_runtime_record(scoped)["auto_start"] is False
    assert harness.store.get_runtime_record("demo")["preference_source"] == scoped


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["removed", "sibling", "legacy"])
async def test_uninstall_with_tracked_sibling_clears_only_owned_bare_toggles(tmp_path, owner):
    harness = _UninstallHarness(tmp_path)
    sibling = harness.exec_root / "demo-copy"
    sibling.mkdir()
    (sibling / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    source_dir = harness.plugin_dir if owner == "removed" else sibling
    source = runtime_override_key("demo", source_dir / "plugin.toml", conflicting=True)

    def seed(draft):
        original = draft["installs"][make_install_key("user", harness.rel_code_paths["demo"])]
        draft["installs"][make_install_key("user", sibling.name)] = {
            **original, "rel_code_path": sibling.name,
        }
        runtime = draft["plugins"]["demo"]["runtime"]
        runtime["autostart_gate"] = "pending"
        if owner != "legacy":
            runtime["preference_source"] = source

    harness.store.mutate(seed)
    before = harness.store.get_plugin_entry("demo")
    await harness.build_tx().uninstall("demo", plugin_dir=harness.plugin_dir)
    assert sibling.is_dir() and not harness.plugin_dir.exists()
    if owner == "removed":
        before["runtime"] = {"enabled": None, "auto_start": None, "autostart_gate": "pending"}
    assert harness.store.get_plugin_entry("demo") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("other_owner", [False, True])
async def test_uninstall_clears_only_the_removed_generations_preferences(tmp_path, other_owner):
    harness = _UninstallHarness(tmp_path)
    scoped = runtime_override_key("demo", harness.plugin_dir / "plugin.toml", conflicting=True)
    sibling = runtime_override_key("demo", tmp_path / "another" / "plugin.toml", conflicting=True)

    def seed(draft):
        entry = draft["plugins"][scoped] = make_default_plugin_entry()
        entry["runtime"].update(enabled=False, auto_start=False)
        if other_owner:
            draft["plugins"]["demo"]["runtime"]["preference_source"] = sibling

    harness.store.mutate(seed)
    result = await harness.build_tx().uninstall("demo")
    assert result.preference_action == "cleared"
    assert harness.store.get_plugin_entry(scoped) is None
    if other_owner:
        retained = harness.store.get_runtime_record("demo")
        assert retained["enabled"] is True and retained["auto_start"] is True
        assert retained["preference_source"] == sibling
    else:
        assert harness.store.get_plugin_entry("demo") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["pending", "approved", "none"])
async def test_uninstall_preserves_pending_autostart_for_other_source(tmp_path, monkeypatch, gate):
    from plugin.server.infrastructure import autostart_approvals

    harness = _UninstallHarness(tmp_path)
    monkeypatch.setattr(autostart_approvals, "get_host_state_store", lambda: harness.store)
    sibling = runtime_override_key("demo", tmp_path / "another" / "demo" / "plugin.toml", conflicting=True)

    def seed(draft):
        draft["plugins"]["demo"]["runtime"].update(preference_source=sibling, autostart_gate=gate)

    harness.store.mutate(seed)
    await harness.build_tx().uninstall("demo")
    assert autostart_approvals.is_autostart_approved("demo") is (gate != "pending")
    runtime = harness.store.get_runtime_record("demo")
    assert runtime["autostart_gate"] == ("pending" if gate == "pending" else "none")
    assert runtime["preference_source"] == sibling and runtime["auto_start"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("after_cli", ["pending", "separated", "approved"])
async def test_uninstall_keeps_shared_pending_gate_for_cli_subdirectory(tmp_path, monkeypatch, after_cli):
    from plugin.server.application.plugin_cli.service import _mark_new_install_awaiting_autostart
    from plugin.server.infrastructure import autostart_approvals, runtime_overrides

    harness = _UninstallHarness(tmp_path)
    store = harness.store
    monkeypatch.setattr(autostart_approvals, "get_host_state_store", lambda: store)
    monkeypatch.setattr(runtime_overrides, "get_host_state_store", lambda: store)
    managed = runtime_override_key("demo", harness.plugin_dir / "plugin.toml", conflicting=True)
    target = harness.exec_root / "custom" / "demo"
    target.mkdir(parents=True)
    manifest = target / "plugin.toml"
    manifest.write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    sibling = runtime_override_key("demo", manifest, conflicting=True)

    def seed(draft):
        draft["plugins"]["demo"]["runtime"].update(preference_source=managed, autostart_gate="approved")

    store.mutate(seed)
    assert _mark_new_install_awaiting_autostart({
        "installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(target)}],
    }) == []
    assert store.get_runtime_record("demo")["preference_source"] == managed
    assert not autostart_approvals.is_autostart_approved("demo")
    assert store.get_runtime_record(sibling)["auto_start"] is False
    before = store.get_plugin_entry(sibling)
    if after_cli == "separated":
        runtime_overrides.separate_conflicting_preferences("demo", {managed, sibling}, registered_source=None)
    elif after_cli == "approved":
        assert autostart_approvals.clear_autostart_pending("demo")

    await harness.build_tx().uninstall("demo")

    assert not store.iter_installs() and manifest.exists()
    assert store.get_plugin_entry(sibling) == before
    assert store.get_plugin_entry(managed) is None
    if after_cli == "approved":
        assert store.get_plugin_entry("demo") is None
    else:
        expected = make_default_plugin_entry()
        expected["runtime"]["autostart_gate"] = "pending"
        assert store.get_plugin_entry("demo") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("use_generation", [True, False], ids=["gen", "legacy_flat"])
async def test_uninstall_success_commits_atomically_cleans_caches_and_preserves_state(
    tmp_path: Path,
    use_generation: bool,
) -> None:
    harness = _UninstallHarness(tmp_path, use_generation=use_generation)
    harness.running.add("demo")
    before_hashes = harness.persistent_hashes()
    tx = harness.build_tx()

    result = await tx.uninstall("demo")

    assert isinstance(result, UninstallTransactionResult)
    assert result.plugin_id == "demo"
    assert result.deleted_from_disk is True
    assert result.cleanup_pending is False
    assert result.restored_builtin is False
    assert result.preference_action == "cleared"
    assert result.filesystem_rollback == "not_needed"
    assert result.runtime_restart == "not_needed"
    assert harness.stop_calls == ["demo"]
    assert harness.start_calls == []
    assert harness.refresh_calls == 1
    assert harness.evicted == ["demo"]
    assert harness.revoked_hot_reload == ["demo"]
    assert harness.forgotten_consent == ["demo"]
    assert harness.forgotten_capability == ["demo"]
    assert harness.removed_runtime_meta == ["demo"]
    assert harness.cleared_llm_tools == ["demo"]
    # Code directory and empty .g/<8hex> parent removed; pending_gc drained.
    assert not harness.plugin_dir.exists()
    assert harness.store.get_plugin_entry("demo") is None
    assert harness.store.list_pending_gc() == []
    # Regenerable runtime caches purged.
    assert not harness.meta_cache_dir.exists()
    assert not harness.capability_report.exists()
    # Persistent state_dir (config/, data/, cache/) untouched.
    assert harness.persistent_hashes() == before_hashes


@pytest.mark.asyncio
async def test_uninstall_refuses_manual_builtin_and_corrupt_state_before_stop(
    tmp_path: Path,
) -> None:
    # 1. Manual channel refused with 409 PLUGIN_MANUAL_NOT_MANAGED
    manual = _UninstallHarness(tmp_path / "manual", channel="manual")
    manual.running.add("demo")
    with pytest.raises(UninstallTransactionError) as exc_manual:
        await manual.build_tx().uninstall("demo")
    assert exc_manual.value.code == "PLUGIN_MANUAL_NOT_MANAGED"
    assert exc_manual.value.status_code == 409
    assert manual.stop_calls == []
    assert manual.plugin_dir.is_dir()

    # 2. Builtin plugin refused with 403 PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN
    builtin_only = _UninstallHarness(tmp_path / "builtin_only", plugin_names=())
    builtin_only.add_builtin("core_plugin")
    with pytest.raises(UninstallTransactionError) as exc_builtin:
        await builtin_only.build_tx().uninstall("core_plugin")
    assert exc_builtin.value.code == "PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN"
    assert exc_builtin.value.status_code == 403
    assert (builtin_only.builtin_root / "core_plugin").is_dir()

    # 3. Corrupt HostStateStore fails closed with 503 INSTALL_SOURCE_READ_ONLY
    corrupt = _UninstallHarness(tmp_path / "corrupt")
    corrupt.store.path.write_text("{corrupt json", encoding="utf-8")
    corrupt.store.reset_cache()
    with pytest.raises(UninstallTransactionError) as exc_corrupt:
        await corrupt.build_tx().uninstall(
            "demo",
            config_path=corrupt.plugin_dir / "plugin.toml",
        )
    assert exc_corrupt.value.code == "INSTALL_SOURCE_READ_ONLY"
    assert exc_corrupt.value.status_code == 503
    assert corrupt.plugin_dir.is_dir()


@pytest.mark.asyncio
async def test_uninstall_stop_failure_keeps_original_runtime_and_files(
    tmp_path: Path,
) -> None:
    harness = _UninstallHarness(tmp_path)
    harness.running.add("demo")
    harness.stop_error = ServerDomainError(
        code="PLUGIN_STOP_FAILED",
        message="stop timed out",
        status_code=500,
    )
    before_entry = harness.store.get_plugin_entry("demo")

    with pytest.raises(UninstallTransactionError) as exc_info:
        await harness.build_tx().uninstall("demo")

    assert exc_info.value.code == "PLUGIN_STOP_FAILED"
    assert exc_info.value.stage == "stop"
    assert exc_info.value.runtime_restart == "succeeded"
    assert harness.start_calls == ["demo"]
    assert harness.plugin_dir.is_dir()
    assert harness.store.get_plugin_entry("demo") == before_entry
    assert harness.store.list_pending_gc() == []


@pytest.mark.asyncio
async def test_uninstall_commit_flip_failure_restarts_running_plugin_and_preserves_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _UninstallHarness(tmp_path)
    harness.running.add("demo")
    before_entry = harness.store.get_plugin_entry("demo")

    def _fail_mutate(_fn, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(harness.store, "mutate", _fail_mutate)

    with pytest.raises(UninstallTransactionError) as exc_info:
        await harness.build_tx().uninstall("demo")

    assert exc_info.value.code == "PLUGIN_DELETE_FAILED"
    assert exc_info.value.stage == "commit_flip"
    assert exc_info.value.runtime_restart == "succeeded"
    assert harness.stop_calls == ["demo"]
    assert harness.start_calls == ["demo"]
    assert harness.plugin_dir.is_dir()
    assert harness.store.get_plugin_entry("demo") == before_entry
    assert harness.revoked_hot_reload == []


@pytest.mark.asyncio
async def test_uninstall_commit_flip_failure_does_not_start_stopped_plugin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _UninstallHarness(tmp_path)

    def _fail_mutate(_fn, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(harness.store, "mutate", _fail_mutate)

    with pytest.raises(UninstallTransactionError) as exc_info:
        await harness.build_tx().uninstall("demo")

    assert exc_info.value.stage == "commit_flip"
    assert exc_info.value.runtime_restart == "not_needed"
    assert harness.start_calls == []
    assert harness.plugin_dir.is_dir()


@pytest.mark.asyncio
async def test_uninstall_restores_running_plugin_then_propagates_system_exit(
    tmp_path: Path,
) -> None:
    harness = _UninstallHarness(tmp_path)
    harness.running.add("demo")
    harness.stop_error = SystemExit(2)

    tx = harness.build_tx()
    with pytest.raises(SystemExit) as exc_info:
        await tx.uninstall.__wrapped__(tx, "demo")

    assert exc_info.value.code == 2
    assert harness.start_calls == ["demo"]
    assert harness.plugin_dir.is_dir()


@pytest.mark.asyncio
async def test_uninstall_restore_builtin_keeps_preferences_and_restarts(
    tmp_path: Path,
) -> None:
    harness = _UninstallHarness(tmp_path)
    harness.add_builtin("demo")
    harness.running.add("demo")

    result = await harness.build_tx().uninstall("demo")

    assert result.restored_builtin is True
    assert result.preference_action == "preserved"
    assert result.runtime_restart == "succeeded"
    assert result.runtime_restart_error is None
    assert harness.start_calls == ["demo"]
    assert harness.scheduled_capability == ["demo"]
    entry = harness.store.get_plugin_entry("demo")
    assert entry is not None
    assert harness.store.get_install_record("demo") is None
    assert entry["runtime"]["enabled"] is True
    assert entry["runtime"]["auto_start"] is True
    assert entry["runtime"]["autostart_gate"] == "approved"
    assert (entry["permissions"].get("permissions") or {}) == {}


@pytest.mark.asyncio
async def test_uninstall_builtin_restart_failure_stays_committed_and_reports_error(
    tmp_path: Path,
) -> None:
    harness = _UninstallHarness(tmp_path)
    harness.add_builtin("demo")
    harness.running.add("demo")
    harness.start_error = RuntimeError("builtin crashed on start")

    result = await harness.build_tx().uninstall("demo")

    assert result.restored_builtin is True
    assert result.deleted_from_disk is True
    assert result.runtime_restart == "failed"
    assert result.runtime_restart_error is not None
    assert result.runtime_restart_error["code"] == "PLUGIN_BUILTIN_RESTORE_START_FAILED"
    assert not harness.plugin_dir.exists()


@pytest.mark.asyncio
async def test_uninstall_locked_code_dir_defers_to_pending_gc_and_recovers_at_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _UninstallHarness(tmp_path)
    locked = True

    def _maybe_locked_delete(target: Path) -> bool:
        resolved = target.resolve(strict=False)
        locked_paths = {
            harness.plugin_dir.resolve(strict=False),
            harness.plugin_dir.parent.resolve(strict=False),
        }
        if locked and resolved in locked_paths:
            raise PermissionError(32, "Windows sharing violation", str(target))
        from plugin.utils.long_path import rmtree_long

        rmtree_long(target)
        return not target.exists()

    import plugin.server.application.plugins.gc as gc_module

    monkeypatch.setattr(gc_module, "_delete_target_long", _maybe_locked_delete)

    result = await harness.build_tx().uninstall("demo")

    assert result.cleanup_pending is True
    assert result.deleted_from_disk is False
    assert harness.plugin_dir.is_dir()
    assert harness.store.get_install_record("demo") is None
    pending = harness.store.list_pending_gc()
    assert [item["rel_path"] for item in pending] == [harness.rel_code_paths["demo"]]
    # Catalog immediately hides the uninstalled pending_gc generation.
    assert harness.catalog.resolve_active_dir("demo", include_projects=False) is None

    # Next startup GC after handle release deletes it and drains pending_gc.
    locked = False
    report = harness.gc.run()
    assert report.pending_gc_deleted == (harness.rel_code_paths["demo"],)
    assert report.pending_gc_failed == ()
    assert not harness.plugin_dir.exists()
    assert harness.store.list_pending_gc() == []


@pytest.mark.asyncio
async def test_uninstall_serializes_concurrent_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _UninstallHarness(tmp_path, plugin_names=("first", "second"))
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    second_acquire_attempted = asyncio.Event()

    original_acquire = operation_lock_module._PROCESS_LOCK.acquire

    def _watching_acquire(timeout: float | None = None):
        if first_entered.is_set():
            second_acquire_attempted.set()
        return original_acquire(timeout)

    monkeypatch.setattr(operation_lock_module._PROCESS_LOCK, "acquire", _watching_acquire)

    tx = harness.build_tx()
    original_refresh = tx._refresh_registry

    async def _gated_refresh() -> None:
        if not first_entered.is_set():
            first_entered.set()
            await release_first.wait()
        await original_refresh()

    tx._refresh_registry = _gated_refresh  # type: ignore[assignment]

    first_task = asyncio.create_task(tx.uninstall("first"))
    await first_entered.wait()
    second_task = asyncio.create_task(tx.uninstall("second"))
    await asyncio.wait_for(second_acquire_attempted.wait(), timeout=2.0)
    assert not second_task.done()
    assert harness.plugin_dirs["second"].is_dir()

    release_first.set()
    r1, r2 = await asyncio.gather(first_task, second_task)
    assert r1.deleted_from_disk is True
    assert r2.deleted_from_disk is True
    assert not harness.plugin_dirs["first"].exists()
    assert not harness.plugin_dirs["second"].exists()


@pytest.mark.asyncio
async def test_uninstall_cancelled_waiter_propagates_without_mutation(
    tmp_path: Path,
) -> None:
    harness = _UninstallHarness(tmp_path)
    tx = harness.build_tx()

    async with operation_lock_module.plugin_operation_lock.hold():
        waiter = asyncio.create_task(tx.uninstall("demo"))
        await asyncio.sleep(0.05)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

    assert harness.plugin_dir.is_dir()
    assert harness.store.get_install_record("demo") is not None


@pytest.mark.asyncio
async def test_delete_plugin_rejects_workbench_project_and_returns_response_shape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = lifecycle_module.PluginLifecycleService()

    # Workbench project refusal
    monkeypatch.setattr(
        lifecycle_module,
        "_project_source_dir_sync",
        lambda pid: tmp_path / "proj" if pid == "my_proj" else None,
    )
    with pytest.raises(ServerDomainError) as exc_proj:
        await service.delete_plugin("my_proj")
    assert exc_proj.value.code == "PLUGIN_PROJECT_REMOVE_REQUIRED"
    assert exc_proj.value.status_code == 409

    # Managed plugin success response shape
    fake_result = UninstallTransactionResult(
        plugin_id="demo",
        plugin_dir=tmp_path / "exec" / ".g" / "12345678" / "demo",
        deleted_from_disk=True,
        deleted_profile_dir=None,
        restored_builtin=False,
        preference_action="cleared",
        filesystem_rollback="not_needed",
        runtime_restart="not_needed",
        cleanup_pending=False,
    )

    async def _fake_uninstall(pid: str) -> UninstallTransactionResult:
        assert pid == "demo"
        return fake_result

    emitted: list[dict] = []
    monkeypatch.setattr(lifecycle_module, "uninstall_plugin", _fake_uninstall)
    monkeypatch.setattr(lifecycle_module, "emit_lifecycle_event", emitted.append)

    response = await service.delete_plugin("demo")

    assert response["success"] is True
    assert response["plugin_id"] == "demo"
    assert response["deleted_from_disk"] is True
    assert response["cleanup_pending"] is False
    assert response["preference_action"] == "cleared"
    assert any(ev.get("type") == "plugin_deleted" for ev in emitted)


@pytest.mark.asyncio
async def test_uninstall_plugin_wrapper_uses_code_catalog_and_host_state_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_root = tmp_path / "exec"
    state_root = tmp_path / "state" / "plugins"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True)
    state_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)

    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "host_state.json"))
    monkeypatch.setattr(settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: state_root)
    from plugin.server.infrastructure.host_state_store import (
        get_host_state_store,
        reset_host_state_store_for_testing,
    )

    reset_host_state_store_for_testing()
    store = get_host_state_store()
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=builtin_root,
        host_state_store=store,
    )
    rel_path, gen_dir = catalog.allocate_generation_dir("demo")
    (gen_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    def _seed(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_path)] = {
            "root_id": "user",
            "rel_code_path": rel_path,
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {
                "plugin_market_id": "m-1",
                "version": "1.0.0",
                "package_url": "https://example.test/demo.neko",
            },
            "vendor_key": None,
            "installed_at": "2026-08-29T00:00:00.000000Z",
            "updated_at": "2026-08-29T00:00:00.000000Z",
            "last_seen_at": "2026-08-29T00:00:00.000000Z",
            "plugin_id": "demo",
            "removed": False,
        }

    store.mutate(_seed)
    monkeypatch.setattr(lifecycle_module, "_plugin_is_running_sync", lambda _pid: False)
    from plugin.server.application.plugins import registry_service

    async def _noop_refresh(self) -> dict[str, object]:
        return {"success": True}

    monkeypatch.setattr(registry_service.PluginRegistryService, "refresh_registry", _noop_refresh)

    result = await uninstall_plugin("demo")

    assert result.deleted_from_disk is True
    assert result.plugin_dir == gen_dir
    assert not gen_dir.exists()
    assert store.get_install_record("demo") is None
    reset_host_state_store_for_testing()


@pytest.mark.asyncio
async def test_uninstall_forgets_permissions_and_notifies_changed_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.infrastructure import plugin_permissions

    harness = _UninstallHarness(tmp_path)
    forgotten: list[str] = []
    notified: list[frozenset[str]] = []

    def _fake_forget(draft: dict, pid: str) -> bool:
        forgotten.append(pid)
        draft["plugins"][pid]["permissions"] = make_default_permissions_entry()
        return True

    def _fake_notify(pids: frozenset[str]) -> None:
        notified.append(pids)

    monkeypatch.setattr(
        plugin_permissions,
        "forget_permissions_in_draft",
        _fake_forget,
        raising=False,
    )
    monkeypatch.setattr(
        plugin_permissions,
        "notify_permissions_changed",
        _fake_notify,
        raising=False,
    )

    await harness.build_tx().uninstall("demo")
    assert forgotten == ["demo"]
    assert notified == [frozenset({"demo"})]


@pytest.mark.asyncio
async def test_uninstall_plugin_resolves_active_dir_inside_operation_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_root = tmp_path / "exec"
    state_root = tmp_path / "state" / "plugins"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True)
    state_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)

    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "host_state.json"))
    monkeypatch.setattr(settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: state_root)
    from plugin.server.application.plugins import registry_service
    from plugin.server.infrastructure.host_state_store import (
        get_host_state_store,
        reset_host_state_store_for_testing,
    )

    reset_host_state_store_for_testing()
    try:
        store = get_host_state_store()
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
        )
        rel_old, old_dir = catalog.allocate_generation_dir("demo")
        (old_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
        store.mutate(
            lambda d: d.setdefault("installs", {}).update(
                {
                    make_install_key("user", rel_old): {
                        "root_id": "user",
                        "rel_code_path": rel_old,
                        "channel": "market",
                        "reason": "user_requested",
                        "source_detail": None,
                        "vendor_key": None,
                        "installed_at": "2026-08-29T00:00:00.000000Z",
                        "updated_at": "2026-08-29T00:00:00.000000Z",
                        "last_seen_at": "2026-08-29T00:00:00.000000Z",
                        "plugin_id": "demo",
                        "removed": False,
                    }
                }
            )
        )

        monkeypatch.setattr(lifecycle_module, "_plugin_is_running_sync", lambda _pid: False)

        async def _noop_refresh(self) -> dict[str, object]:
            return {"success": True}

        monkeypatch.setattr(
            registry_service.PluginRegistryService, "refresh_registry", _noop_refresh
        )

        # Hold the operation lock while starting uninstall_plugin, then swap the active
        # generation before releasing the lock. uninstall_plugin must resolve the new dir!
        async with operation_lock_module.plugin_operation_lock.hold():
            uninstall_task = asyncio.create_task(uninstall_plugin("demo"))
            await asyncio.sleep(0.05)

            rel_new, new_dir = catalog.allocate_generation_dir("demo")
            (new_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
            store.mutate(
                lambda d: (
                    d["installs"].pop(make_install_key("user", rel_old), None),
                    d["installs"].__setitem__(
                        make_install_key("user", rel_new),
                        {
                            "root_id": "user",
                            "rel_code_path": rel_new,
                            "channel": "market",
                            "reason": "user_requested",
                            "source_detail": None,
                            "vendor_key": None,
                            "installed_at": "2026-08-29T00:00:00.000000Z",
                            "updated_at": "2026-08-29T00:00:01.000000Z",
                            "last_seen_at": "2026-08-29T00:00:01.000000Z",
                            "plugin_id": "demo",
                            "removed": False,
                        },
                    ),
                )
            )

        result = await uninstall_task
        assert result.plugin_dir == new_dir
        assert result.deleted_from_disk is True
        assert not new_dir.exists()
        assert store.get_install_record("demo") is None
    finally:
        reset_host_state_store_for_testing()
