from __future__ import annotations

import asyncio
import copy
import json
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from plugin.core.host import evict_cached_plugin_modules
from plugin.core.state import state
from plugin.server.application.plugins import source_switch as source_switch_module
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionRequest,
    PluginInstallationTransaction,
)
from plugin.server.application.plugins.source_switch import (
    SourceSwitchError,
    switch_builtin_to_generation,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import HostStateStore

pytestmark = pytest.mark.plugin_unit


@pytest.fixture(autouse=True)
def _restore_study_companion_module_cache():
    """Keep source-switch cache eviction from leaking into later tests."""

    plugin_id = "study_companion"
    module_roots = (f"plugins.{plugin_id}", f"plugin.plugins.{plugin_id}")
    saved_modules = {
        name: module
        for name, module in sys.modules.items()
        if any(name == root or name.startswith(f"{root}.") for root in module_roots)
    }
    saved_parent_children = {
        parent_name: getattr(sys.modules.get(parent_name), plugin_id, None)
        for parent_name in ("plugins", "plugin.plugins")
    }
    try:
        yield
    finally:
        evict_cached_plugin_modules(plugin_id)
        sys.modules.update(saved_modules)
        for parent_name, child_module in saved_parent_children.items():
            parent_module = sys.modules.get(parent_name)
            if parent_module is not None and child_module is not None:
                setattr(parent_module, plugin_id, child_module)


def _plan(token: str) -> dict[str, object]:
    return {
        "action": "override_builtin",
        "plugin_id": "study_companion",
        "current_source": "builtin",
        "target_source": "market",
        "confirmation_token": token,
    }


def _tx_request(
    *,
    plugin_id: str = "study_companion",
    reset_permissions_on_channel_change: bool = True,
    autostart_approved: bool | None = False,
) -> InstallTransactionRequest:
    return InstallTransactionRequest(
        plugin_id=plugin_id,
        channel="market",
        reason="user_requested",
        source_detail={"plugin_market_id": "mk-study", "version": "2.0.0"},
        package_id=plugin_id,
        profile_installed=False,
        autostart_approved=autostart_approved,
        reset_permissions_on_channel_change=reset_permissions_on_channel_change,
        migrate_profiles=False,
    )


def _make_env(
    tmp_path: Path,
    *,
    create_builtin: bool = True,
) -> tuple[Path, Path, Path, HostStateStore, PluginCodeCatalog]:
    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True, exist_ok=True)
    builtin_root.mkdir(parents=True, exist_ok=True)
    builtin_dir = builtin_root / "study_companion"
    if create_builtin:
        builtin_dir.mkdir(parents=True, exist_ok=True)
        (builtin_dir / "plugin.toml").write_text(
            "[plugin]\nid = 'study_companion'\nversion = '1.0.0'\n",
            encoding="utf-8",
        )
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=list,
    )
    return exec_root, builtin_root, builtin_dir, store, catalog


def _write_market_manifest(gen_dir: Path, *, plugin_id: str = "study_companion") -> None:
    (gen_dir / "plugin.toml").write_text(
        f"[plugin]\nid = '{plugin_id}'\nversion = '2.0.0'\n",
        encoding="utf-8",
    )


async def _async_value(value: Any) -> Any:
    return value


def _write_off_loop(write: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a write of ``plugin_host_state.json`` in a worker thread and wait.

    On Windows a replace fails while anything else holds the file open, such
    as a scanner looking at the write just before. The shared write waits
    that out only off an event loop (``utils/file_utils.py``); from the loop
    it fails at once. The product makes these calls in worker threads too.
    The loop is held here as it was by the write itself, so nothing else
    runs between a write and the next line of a test.
    """
    with ThreadPoolExecutor(max_workers=1) as writer:
        return writer.submit(write, *args, **kwargs).result()


@pytest.mark.asyncio
async def test_switch_rejects_dotted_or_empty_plugin_id_before_transaction_callbacks() -> None:
    async def unexpected(*_args: object) -> object:
        raise AssertionError("transaction callback must not run")

    with pytest.raises(ValueError, match="must not contain dots"):
        await switch_builtin_to_generation(
            plugin_id="study.companion",
            confirmation_token="token",
            request=_tx_request(plugin_id="study.companion"),
            rebuild_plan=unexpected,
            prepare_payload=unexpected,
        )

    with pytest.raises(ValueError, match="requires plugin id and confirmation token"):
        await switch_builtin_to_generation(
            plugin_id="",
            confirmation_token="token",
            request=_tx_request(plugin_id=""),
            rebuild_plan=unexpected,
            prepare_payload=unexpected,
        )

    with pytest.raises(ValueError, match="requires plugin id and confirmation token"):
        await switch_builtin_to_generation(
            plugin_id="study_companion",
            confirmation_token="",
            request=_tx_request(),
            rebuild_plan=unexpected,
            prepare_payload=unexpected,
        )


@pytest.mark.asyncio
async def test_switch_builtin_to_generation_promotes_user_code_without_touching_state(
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, builtin_dir, store, catalog = _make_env(tmp_path)
    state_db = tmp_path / "plugins" / "study_companion" / "data" / "study.db"
    state_db.parent.mkdir(parents=True)
    state_db.write_bytes(b"database-before")
    events: list[str] = []
    running = True
    plugins_backup = copy.deepcopy(state.plugins)

    async def refresh() -> None:
        active = catalog.resolve_active_dir("study_companion", include_projects=False)
        source_dir = active if active is not None else builtin_dir
        with state.acquire_plugins_write_lock():
            state.plugins["study_companion"] = {
                "config_path": str(source_dir / "plugin.toml"),
                "effective_source": "user" if source_dir != builtin_dir else "builtin",
            }

    async def is_running(_plugin_id: str) -> bool:
        return running

    async def stop(_plugin_id: str) -> None:
        nonlocal running
        running = False
        events.append("stop")

    async def start(_plugin_id: str) -> None:
        nonlocal running
        running = True
        events.append("start")

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        _write_market_manifest(new_plugin_dir)
        return {"prepared": True}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=is_running,
        stop_plugin=stop,
        start_plugin=start,
        refresh_registry=refresh,
        evict_modules=lambda _pid: None,
        dependencies_pending_fn=lambda *_a, **_kw: False,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    try:
        result = await switch_builtin_to_generation(
            plugin_id="study_companion",
            confirmation_token="token",
            request=_tx_request(),
            rebuild_plan=lambda: _async_value(_plan("token")),
            prepare_payload=prepare_payload,
            transaction=tx,
        )

        assert result.code == "override_completed"
        assert result.effective_source == "market"
        assert result.restarted is True
        assert result.rel_code_path is not None and result.rel_code_path.startswith(".g/")
        assert result.plugin_dir is not None and result.plugin_dir.parent.parent == exec_root / ".g"
        assert (result.plugin_dir / "plugin.toml").is_file()
        assert events == ["stop", "start"]
        assert state_db.read_bytes() == b"database-before"

        entry = store.get_plugin_entry("study_companion")
        assert entry is not None
        inst = store.get_install_record("study_companion")
        assert inst is not None
        assert inst["channel"] == "market"
        assert inst["rel_code_path"] == result.rel_code_path
        assert entry["runtime"]["autostart_gate"] == "pending"
        assert catalog.resolve_active_dir("study_companion", include_projects=False) == result.plugin_dir
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


@pytest.mark.asyncio
async def test_switch_skips_restart_when_dependencies_pending(tmp_path: Path) -> None:
    _exec_root, _builtin_root, _builtin_dir, store, catalog = _make_env(tmp_path)
    events: list[str] = []

    async def stop(_pid: str) -> None:
        events.append("stop")

    async def start(_pid: str) -> None:
        events.append("start")

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        _write_market_manifest(new_plugin_dir)
        return {"prepared": True}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: _async_value(True),
        stop_plugin=stop,
        start_plugin=start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        dependencies_pending_fn=lambda *_a, **_kw: True,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    result = await switch_builtin_to_generation(
        plugin_id="study_companion",
        confirmation_token="token",
        request=_tx_request(),
        rebuild_plan=lambda: _async_value(_plan("token")),
        prepare_payload=prepare_payload,
        transaction=tx,
    )

    assert result.code == "override_completed"
    assert result.restarted is False
    assert events == ["stop"]


@pytest.mark.asyncio
async def test_switch_start_failure_rolls_back_generation_host_state_and_builtin_runtime(
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, builtin_dir, store, catalog = _make_env(tmp_path)
    builtin_config = builtin_dir / "plugin.toml"
    state_db = tmp_path / "plugins" / "study_companion" / "data" / "study.db"
    state_db.parent.mkdir(parents=True)
    state_db.write_bytes(b"stable-db")
    running = True
    plugins_backup = copy.deepcopy(state.plugins)

    async def refresh() -> None:
        active = catalog.resolve_active_dir("study_companion", include_projects=False)
        source_dir = active if active is not None else builtin_dir
        with state.acquire_plugins_write_lock():
            state.plugins["study_companion"] = {"config_path": str(source_dir / "plugin.toml")}

    async def is_running(_plugin_id: str) -> bool:
        return running

    async def stop(_plugin_id: str) -> None:
        nonlocal running
        running = False

    async def start(_plugin_id: str) -> None:
        nonlocal running
        active = catalog.resolve_active_dir("study_companion", include_projects=False)
        if active is not None and active != builtin_dir:
            raise RuntimeError("market failed to start")
        running = True

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        _write_market_manifest(new_plugin_dir)
        return {"prepared": True}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=is_running,
        stop_plugin=stop,
        start_plugin=start,
        refresh_registry=refresh,
        evict_modules=lambda _pid: None,
        dependencies_pending_fn=lambda *_a, **_kw: False,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    try:
        with pytest.raises(SourceSwitchError) as exc_info:
            await switch_builtin_to_generation(
                plugin_id="study_companion",
                confirmation_token="token",
                request=_tx_request(),
                rebuild_plan=lambda: _async_value(_plan("token")),
                prepare_payload=prepare_payload,
                transaction=tx,
            )

        assert exc_info.value.code == "override_start_failed"
        assert exc_info.value.rollback_code == "override_rollback_completed"
        assert exc_info.value.as_payload() == {
            "code": "override_start_failed",
            "stage": "restart",
            "error_type": "RuntimeError",
            "rollback_code": "override_rollback_completed",
            "running": False,
            "restored": True,
        }
        assert store.get_install_record("study_companion") is None
        assert list((exec_root / ".g").iterdir()) == [] if (exec_root / ".g").exists() else True
        assert catalog.resolve_active_dir("study_companion", include_projects=False) == builtin_dir
        assert running is True
        assert state_db.read_bytes() == b"stable-db"
        with state.acquire_plugins_read_lock():
            assert state.plugins["study_companion"]["config_path"] == str(builtin_config)
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


@pytest.mark.asyncio
async def test_switch_registry_load_failure_rolls_back_disabled_builtin(
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, builtin_dir, store, catalog = _make_env(tmp_path)
    builtin_config = builtin_dir / "plugin.toml"
    plugins_backup = copy.deepcopy(state.plugins)
    start_calls: list[str] = []

    async def refresh() -> None:
        active = catalog.resolve_active_dir("study_companion", include_projects=False)
        with state.acquire_plugins_write_lock():
            if active is not None and active != builtin_dir:
                state.plugins["study_companion"] = {
                    "config_path": str(active / "plugin.toml"),
                    "runtime_load_state": "failed",
                    "runtime_load_error_type": "ModuleNotFoundError",
                    "runtime_load_error_phase": "import_module",
                }
            else:
                state.plugins["study_companion"] = {
                    "config_path": str(builtin_config),
                    "runtime_load_state": "ready",
                }

    async def validate_promoted_source(new_plugin_dir: Path) -> None:
        effective = await asyncio.to_thread(
            source_switch_module._effective_config_path_sync,
            "study_companion",
        )
        expected = (new_plugin_dir / "plugin.toml").resolve(strict=False)
        if effective != expected:
            raise RuntimeError("registry did not select the promoted user source")
        load_failure = await asyncio.to_thread(
            source_switch_module._runtime_load_failure_sync,
            "study_companion",
        )
        if load_failure is not None:
            error_type, error_phase = load_failure
            raise RuntimeError(
                "registry could not load the promoted user source "
                f"({error_type} during {error_phase})"
            )

    async def start(plugin_id: str) -> None:
        start_calls.append(plugin_id)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        _write_market_manifest(new_plugin_dir)
        return {"prepared": True}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: _async_value(False),
        stop_plugin=lambda _pid: _async_value(None),
        start_plugin=start,
        refresh_registry=refresh,
        evict_modules=lambda _pid: None,
        dependencies_pending_fn=lambda *_a, **_kw: False,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    try:
        with pytest.raises(SourceSwitchError) as exc_info:
            await switch_builtin_to_generation(
                plugin_id="study_companion",
                confirmation_token="token",
                request=_tx_request(),
                rebuild_plan=lambda: _async_value(_plan("token")),
                prepare_payload=prepare_payload,
                validate_promoted_source=validate_promoted_source,
                transaction=tx,
            )

        assert exc_info.value.stage == "post_commit_validate"
        assert exc_info.value.rollback_code == "override_rollback_completed"
        assert "ModuleNotFoundError during import_module" in str(exc_info.value.cause)
        assert store.get_install_record("study_companion") is None
        assert list((exec_root / ".g").iterdir()) == [] if (exec_root / ".g").exists() else True
        assert start_calls == []
        with state.acquire_plugins_read_lock():
            assert state.plugins["study_companion"]["config_path"] == str(builtin_config)
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cancel_stage",
    (
        "prepare",
        "stop",
        "invalidate_cache",
        "refresh_registry",
        "post_commit_validate",
        "restart",
    ),
)
async def test_switch_cancellation_completes_rollback_and_reraises_cancelled_error(
    tmp_path: Path,
    cancel_stage: str,
) -> None:
    exec_root, _builtin_root, builtin_dir, store, catalog = _make_env(tmp_path)
    builtin_config = builtin_dir / "plugin.toml"
    state_db = tmp_path / "state" / "study_companion" / "data" / "study.db"
    state_db.parent.mkdir(parents=True)
    state_db.write_bytes(b"persistent-state")

    plugins_backup = copy.deepcopy(state.plugins)
    running = True
    cancelled = False

    def cancel_once(stage: str) -> None:
        nonlocal cancelled
        if cancel_stage == stage and not cancelled:
            cancelled = True
            raise asyncio.CancelledError()

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        _write_market_manifest(new_plugin_dir)
        cancel_once("prepare")
        return {"prepared": True}

    def evict_modules(_plugin_id: str) -> None:
        cancel_once("invalidate_cache")

    async def refresh() -> None:
        active = catalog.resolve_active_dir("study_companion", include_projects=False)
        source_dir = active if active is not None else builtin_dir
        with state.acquire_plugins_write_lock():
            state.plugins["study_companion"] = {"config_path": str(source_dir / "plugin.toml")}
        cancel_once("refresh_registry")

    async def validate_promoted_source(_new_plugin_dir: Path) -> None:
        cancel_once("post_commit_validate")

    async def is_running(_plugin_id: str) -> bool:
        return running

    async def stop(_plugin_id: str) -> None:
        nonlocal running
        running = False
        cancel_once("stop")

    async def start(_plugin_id: str) -> None:
        nonlocal running
        running = True
        cancel_once("restart")

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=is_running,
        stop_plugin=stop,
        start_plugin=start,
        refresh_registry=refresh,
        evict_modules=evict_modules,
        dependencies_pending_fn=lambda *_a, **_kw: False,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    try:
        with state.acquire_plugins_write_lock():
            state.plugins["study_companion"] = {"config_path": str(builtin_config)}

        with pytest.raises(asyncio.CancelledError):
            await switch_builtin_to_generation(
                plugin_id="study_companion",
                confirmation_token="token",
                request=_tx_request(),
                rebuild_plan=lambda: _async_value(_plan("token")),
                prepare_payload=prepare_payload,
                validate_promoted_source=validate_promoted_source,
                transaction=tx,
            )

        assert cancelled is True
        assert store.get_install_record("study_companion") is None
        assert list((exec_root / ".g").iterdir()) == [] if (exec_root / ".g").exists() else True
        assert catalog.resolve_active_dir("study_companion", include_projects=False) == builtin_dir
        assert running is True
        assert state_db.read_bytes() == b"persistent-state"
        with state.acquire_plugins_read_lock():
            assert state.plugins["study_companion"]["config_path"] == str(builtin_config)
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


@pytest.mark.asyncio
async def test_switch_rejects_changed_source_before_mutating(tmp_path: Path) -> None:
    exec_root, _builtin_root, _builtin_dir, store, catalog = _make_env(tmp_path)
    prepare_called = False

    async def prepare_payload(_new_plugin_dir: Path) -> dict[str, Any]:
        nonlocal prepare_called
        prepare_called = True
        return {}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: _async_value(False),
        refresh_registry=None,
        check_root_separation=False,
    )

    plan = _plan("token")
    plan["current_source"] = "market"
    with pytest.raises(SourceSwitchError) as exc_info:
        await switch_builtin_to_generation(
            plugin_id="study_companion",
            confirmation_token="token",
            request=_tx_request(),
            rebuild_plan=lambda: _async_value(plan),
            prepare_payload=prepare_payload,
            transaction=tx,
        )

    assert exc_info.value.code == "override_source_changed"
    assert exc_info.value.stage == "rebuild_plan"
    assert prepare_called is False
    assert not (exec_root / ".g").exists()
    assert store.get_install_record("study_companion") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["prepare_error", "missing_manifest", "mismatched_id"])
async def test_switch_pre_commit_failure_cleans_up_without_mutating_host_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    exec_root, _builtin_root, _builtin_dir, store, catalog = _make_env(tmp_path)
    before_rev = store.state_rev
    mutate_calls = 0

    original_mutate = store.mutate

    def spy_mutate(*args: Any, **kwargs: Any) -> Any:
        nonlocal mutate_calls
        mutate_calls += 1
        return original_mutate(*args, **kwargs)

    monkeypatch.setattr(store, "mutate", spy_mutate)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        if failure_mode == "prepare_error":
            raise PermissionError("prepare failed")
        if failure_mode == "mismatched_id":
            _write_market_manifest(new_plugin_dir, plugin_id="other_plugin")
        return {"prepared": True}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: _async_value(False),
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        dependencies_pending_fn=lambda *_a, **_kw: False,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    with pytest.raises(SourceSwitchError) as exc_info:
        await switch_builtin_to_generation(
            plugin_id="study_companion",
            confirmation_token="token",
            request=_tx_request(),
            rebuild_plan=lambda: _async_value(_plan("token")),
            prepare_payload=prepare_payload,
            transaction=tx,
        )

    assert exc_info.value.rollback_code == "override_rollback_completed"
    assert mutate_calls == 0
    assert store.state_rev == before_rev
    assert list((exec_root / ".g").iterdir()) == [] if (exec_root / ".g").exists() else True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "running_start_fails",
        "rollback_flip_fails",
        "rollback_flip_fails_after_denial",
        "stopped_succeeds",
    ],
)
async def test_switch_keeps_builtin_grants_with_the_builtin_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    """Builtin grants stay bound to builtin on rollback and reset on commit."""
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import (
        PluginPermissionStore,
        PluginSource,
    )

    _exec_root, _builtin_root, builtin_dir, host_store, catalog = _make_env(tmp_path)
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_store.path))

    def _current(_plugin_id: str) -> PluginSource | None:
        inst = host_store.get_install_record("study_companion")
        if isinstance(inst, dict) and not bool(inst.get("removed", False)):
            channel = inst.get("channel")
            if channel == "market":
                detail = inst.get("source_detail") or {}
                return PluginSource("market", detail.get("plugin_market_id"))
            if isinstance(channel, str):
                return PluginSource(channel)
        return PluginSource("builtin")

    monkeypatch.setattr(permission_service, "current_source", _current)
    perm_store = PluginPermissionStore(
        source_resolver=_current,
        host_state_store=host_store,
    )
    monkeypatch.setattr(permission_service, "permission_store", perm_store)

    running = scenario in (
        "running_start_fails",
        "rollback_flip_fails",
        "rollback_flip_fails_after_denial",
    )
    builtin = PluginSource("builtin")
    if scenario == "rollback_flip_fails_after_denial":
        _write_off_loop(
            perm_store.apply_legacy_decision, "study_companion", "denied", source=builtin
        )
        _write_off_loop(
            perm_store.decide,
            "study_companion",
            "plugin_sdk.main_agent.memory:read",
            "granted",
            source=builtin,
        )
        record = perm_store.read("study_companion")
        assert record.get("legacy_denied") is True
        assert record["permissions"]["plugin_sdk.main_agent.memory:read"]["state"] == "granted"
    else:
        _write_off_loop(
            perm_store.decide,
            "study_companion",
            "plugin_sdk.main_agent.memory:read",
            "granted",
            source=builtin,
        )

    if scenario in ("rollback_flip_fails", "rollback_flip_fails_after_denial"):
        original_mutate = host_store.mutate

        def fail_on_rollback_mutate(mutator: Any, *, skip_if_unchanged: bool = False) -> Any:
            if getattr(mutator, "__name__", "") == "_apply_rollback_flip":
                raise OSError("host state write failed during rollback")
            return original_mutate(mutator, skip_if_unchanged=skip_if_unchanged)

        monkeypatch.setattr(host_store, "mutate", fail_on_rollback_mutate)

    plugins_backup = copy.deepcopy(state.plugins)

    async def refresh() -> None:
        active = catalog.resolve_active_dir("study_companion", include_projects=False)
        source_dir = active if active is not None else builtin_dir
        with state.acquire_plugins_write_lock():
            state.plugins["study_companion"] = {"config_path": str(source_dir / "plugin.toml")}

    async def is_running(_plugin_id: str) -> bool:
        return running

    async def stop(_plugin_id: str) -> None:
        nonlocal running
        running = False

    async def start(plugin_id: str) -> None:
        nonlocal running
        _write_off_loop(permission_service.reconcile_permission_source, plugin_id)
        active = catalog.resolve_active_dir(plugin_id, include_projects=False)
        if active is not None and active != builtin_dir:
            raise RuntimeError("market failed to start")
        running = True

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
        _write_market_manifest(new_plugin_dir)
        return {"prepared": True}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=host_store,
        is_running=is_running,
        stop_plugin=stop,
        start_plugin=start,
        refresh_registry=refresh,
        evict_modules=lambda _pid: None,
        dependencies_pending_fn=lambda *_a, **_kw: False,
        reusable_vendor_key_fn=lambda *_a, **_kw: None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    try:
        if scenario == "running_start_fails":
            with pytest.raises(SourceSwitchError) as exc_info:
                await switch_builtin_to_generation(
                    plugin_id="study_companion",
                    confirmation_token="token",
                    request=_tx_request(),
                    rebuild_plan=lambda: _async_value(_plan("token")),
                    prepare_payload=prepare_payload,
                    transaction=tx,
                )
            assert exc_info.value.rollback_code == "override_rollback_completed"
            record = perm_store.read("study_companion")
            assert record["source"] == {"channel": "builtin", "fingerprint": None}
            assert "plugin_sdk.main_agent.memory:read" in record["permissions"]
        elif scenario == "rollback_flip_fails":
            with pytest.raises(SourceSwitchError) as exc_info:
                await switch_builtin_to_generation(
                    plugin_id="study_companion",
                    confirmation_token="token",
                    request=_tx_request(),
                    rebuild_plan=lambda: _async_value(_plan("token")),
                    prepare_payload=prepare_payload,
                    transaction=tx,
                )
            assert exc_info.value.rollback_code == "override_rollback_incomplete"
            record = perm_store.read("study_companion")
            assert record["permissions"] == {}
            assert record["grants_reset"]["reason"] == "source_changed"
        elif scenario == "rollback_flip_fails_after_denial":
            with pytest.raises(SourceSwitchError) as exc_info:
                await switch_builtin_to_generation(
                    plugin_id="study_companion",
                    confirmation_token="token",
                    request=_tx_request(),
                    rebuild_plan=lambda: _async_value(_plan("token")),
                    prepare_payload=prepare_payload,
                    transaction=tx,
                )
            assert exc_info.value.rollback_code == "override_rollback_incomplete"
            record = perm_store.read("study_companion")
            assert record["permissions"] == {}
            assert record.get("legacy_denied") is True
            assert record.get("legacy_denial_superseded") is True
            assert permission_service.consent_record("study_companion") == {}
        else:
            await switch_builtin_to_generation(
                plugin_id="study_companion",
                confirmation_token="token",
                request=_tx_request(),
                rebuild_plan=lambda: _async_value(_plan("token")),
                prepare_payload=prepare_payload,
                transaction=tx,
            )
            _write_off_loop(permission_service.reconcile_permission_source, "study_companion")
            record = perm_store.read("study_companion")
            assert record["source"] == {"channel": "market", "fingerprint": "mk-study"}
            assert record["permissions"] == {}
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


@pytest.mark.asyncio
async def test_switch_corrupt_host_state_fails_closed_before_stopping_or_mutating(
    tmp_path: Path,
) -> None:
    exec_root, _builtin_root, _builtin_dir, store, catalog = _make_env(tmp_path)
    store.path.write_text("{corrupt", encoding="utf-8")
    calls: list[str] = []

    async def prepare_payload(_new_plugin_dir: Path) -> dict[str, Any]:
        calls.append("prepare")
        return {}

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=lambda _pid: _async_value(True),
        stop_plugin=lambda _pid: _async_value(calls.append("stop")),
        start_plugin=lambda _pid: _async_value(calls.append("start")),
        refresh_registry=None,
        check_root_separation=False,
    )

    with pytest.raises(ServerDomainError) as exc_info:
        await switch_builtin_to_generation(
            plugin_id="study_companion",
            confirmation_token="token",
            request=_tx_request(),
            rebuild_plan=lambda: _async_value(_plan("token")),
            prepare_payload=prepare_payload,
            transaction=tx,
        )

    assert exc_info.value.code == "PLUGIN_HOST_STATE_CORRUPT"
    assert calls == []
    assert not (exec_root / ".g").exists()
