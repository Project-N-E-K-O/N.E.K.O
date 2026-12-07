from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugin.core import host as host_module
from plugin.core.context import PluginContext
from plugin.core.rpc import RpcContext
from plugin.server.infrastructure.config_fingerprint import fingerprint_config
from plugin.server.infrastructure.config_locking import get_plugin_update_lock
from plugin.server.messaging.handlers import plugin_config as rpc_handlers


def _make_rpc_ctx(plugin_id: str) -> RpcContext:
    return RpcContext(
        request_id="req-1",
        from_plugin=plugin_id,
        deadline=time.monotonic() + 10.0,
        trace_id="trace-1",
        depth=0,
    )


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["update", "replace"])
async def test_plugin_config_commit_resolves_authoritative_config_under_lock(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    plugin_id = f"demo_b10_{operation}"
    pre_lock_cfg = {"plugin": {"id": plugin_id}, "feature": {"value": 1}}
    authoritative_cfg = {"plugin": {"id": plugin_id}, "feature": {"value": 99}}
    fake_host = SimpleNamespace(
        _config_rev=1,
        _live_config=None,
        applied_config_fingerprint="old-fp",
        applied_config_loaded_at=None,
    )
    monkeypatch.setattr(rpc_handlers, "_get_live_host_sync", lambda _pid: fake_host)

    from plugin.server.application.config import command_service as command_service_mod

    def _fake_persist(
        pid: str,
        _payload: dict[str, object],
        *,
        commit_guard: object = None,
    ) -> dict[str, object]:
        assert pid == plugin_id
        assert commit_guard is not None
        return {"success": True, "plugin_id": plugin_id, "config": pre_lock_cfg}

    if operation == "update":
        monkeypatch.setattr(
            command_service_mod, "infrastructure_update_plugin_config", _fake_persist
        )
        req: dict[str, object] = {"updates": {"feature": {"value": 1}}}
        handler = rpc_handlers.handle_plugin_config_update
    else:
        monkeypatch.setattr(
            command_service_mod, "infrastructure_replace_plugin_config", _fake_persist
        )
        req = {"config": {"feature": {"value": 1}}}
        handler = rpc_handlers.handle_plugin_config_replace

    resolve_calls: list[str] = []

    def _fake_resolve(pid: str, **_kwargs: object) -> dict[str, object]:
        resolve_calls.append(pid)
        return {
            "effective_config": authoritative_cfg,
            "config_fingerprint": fingerprint_config(authoritative_cfg),
        }

    monkeypatch.setattr(rpc_handlers, "resolve_plugin_config", _fake_resolve)

    resp = await handler(_make_rpc_ctx(plugin_id), req)
    assert resolve_calls == [plugin_id]
    assert resp["config"] == authoritative_cfg
    assert resp["full_config"] == authoritative_cfg
    assert resp["config_fingerprint"] == fingerprint_config(authoritative_cfg)
    assert fake_host.applied_config_fingerprint == fingerprint_config(authoritative_cfg)
    assert fake_host._config_rev == 2


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_get_reads_rev_and_disk_config_under_single_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_id = "demo_b25_get"
    disk_cfg = {"plugin": {"id": plugin_id}, "feature": {"value": 1}}
    fake_host = SimpleNamespace(_config_rev=2, _live_config=None)
    monkeypatch.setattr(rpc_handlers, "_get_live_host_sync", lambda _pid: fake_host)

    lock = get_plugin_update_lock(plugin_id)
    held_during_disk_load: list[bool] = []

    def _fake_load_plugin_config(pid: str) -> dict[str, object]:
        assert pid == plugin_id
        # Verify the per-plugin update lock is already held by this worker thread
        # across both the host rev read and the disk read.
        held_during_disk_load.append(lock._is_owned())  # type: ignore[attr-defined]
        return {
            "plugin_id": plugin_id,
            "config": disk_cfg,
            "config_fingerprint": fingerprint_config(disk_cfg),
        }

    monkeypatch.setattr(rpc_handlers, "load_plugin_config", _fake_load_plugin_config)

    resp = await rpc_handlers.handle_plugin_config_get(_make_rpc_ctx(plugin_id), {})
    assert held_during_disk_load == [True]
    assert resp["config_rev"] == 2
    assert resp["config"] == disk_cfg


@pytest.mark.plugin_unit
def test_resolve_child_plugin_external_vendor_dir_searches_aux_entries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    user_root = tmp_path / "user_plugins"
    plugin_dir = user_root / ".g" / "deadbeef" / "alias_plugin"
    plugin_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='alias_plugin'\n", encoding="utf-8")

    vendor_key = "a" * 32
    vendor_dir = user_root / ".v" / vendor_key
    vendor_dir.mkdir(parents=True)

    class _FakeCatalog:
        def resolve_rel_code_path(self, rel: str, *, root_id: str) -> Path:
            assert root_id == "user"
            return (user_root / rel).resolve(strict=False)

        def resolve_vendor_dir(self, vk: str) -> Path:
            return user_root / ".v" / vk

    class _FakeStore:
        corrupt_locked = False

        def refresh_if_changed(self) -> bool:
            return False

        def get_install_record(self, _pid: str) -> None:
            return None

        def snapshot(self) -> dict[str, object]:
            return {
                "installs": {
                    "user:.g/deadbeef/alias_plugin": {
                        "plugin_id": "other_id",
                        "root_id": "user",
                        "rel_code_path": ".g/deadbeef/alias_plugin",
                        "vendor_key": vendor_key,
                        "removed": False,
                    }
                }
            }

    from plugin.server.application.plugins import code_catalog as code_catalog_mod
    from plugin.server.infrastructure import host_state_store as store_mod

    monkeypatch.delenv("NEKO_PLUGIN_VENDOR_KEY", raising=False)
    monkeypatch.setattr(code_catalog_mod, "PluginCodeCatalog", _FakeCatalog)
    monkeypatch.setattr(store_mod, "get_host_state_store", lambda: _FakeStore())

    resolved = host_module.resolve_child_plugin_external_vendor_dir(
        config_path, plugin_id="alias_plugin"
    )
    assert resolved == vendor_dir


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_host_start_does_not_clobber_higher_config_rev_committed_during_startup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    plugin_dir = tmp_path / "demo_startup"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo_startup'\nentry='demo:Plugin'\n", encoding="utf-8")

    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda _l: None)
    host = host_module.PluginHost("demo_startup", "demo:Plugin", config_path, source_only=True)
    try:
        fp_rev1 = fingerprint_config({"plugin": {"id": "demo_startup"}, "v": 1})
        fp_rev2 = fingerprint_config({"plugin": {"id": "demo_startup"}, "v": 2})

        async def _fake_comm_start() -> None:
            return None

        async def _fake_prepare_wait() -> None:
            return None

        async def _fake_wait_for_startup(**_kwargs: object) -> dict[str, object]:
            # Simulate a config commit (rev=2) happening during startup before handshake returns.
            host._config_rev = 2
            host.applied_config_fingerprint = fp_rev2
            return {"status": "ready", "config_fingerprint": fp_rev1}

        started = False

        def _fake_start_process(**_kwargs: object) -> None:
            nonlocal started
            started = True

        monkeypatch.setattr(host.comm_manager, "start", _fake_comm_start)
        monkeypatch.setattr(host.comm_manager, "prepare_startup_wait", _fake_prepare_wait)
        monkeypatch.setattr(host.comm_manager, "wait_for_startup", _fake_wait_for_startup)
        monkeypatch.setattr(host, "_prepare_startup_config_snapshot", lambda: ({"v": 1}, 1, fp_rev1))
        monkeypatch.setattr(host, "_start_process", _fake_start_process)
        monkeypatch.setattr(
            host,
            "process",
            SimpleNamespace(pid=1234, exitcode=None, is_alive=lambda: started),
        )

        await host.start(startup_timeout=2.0)
        assert host.applied_config_fingerprint == fp_rev2
    finally:
        host._revoke_model_gateway_access()
        host._revoke_service_access()
        host_module.state.remove_downlink_sender("demo_startup")
        host.transport.close()


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_host_send_config_update_timeout_replace_and_stale_semantics(
    tmp_path: Path,
) -> None:
    plugin_dir = tmp_path / "demo_send_cfg"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text(
        "[plugin]\nid='demo_send_cfg'\nentry='demo:Plugin'\n[feature]\nv=1\n",
        encoding="utf-8",
    )

    host = host_module.PluginHost("demo_send_cfg", "demo:Plugin", config_path, source_only=True)
    try:
        initial_fp = fingerprint_config({"feature": {"v": 1}})
        host._config_rev = 1
        host.applied_config_fingerprint = initial_fp

        # 1. TimeoutError in temporary mode must NOT revert _live_config or advance fingerprint.
        async def _timeout_send(*_args: object, **_kwargs: object) -> dict[str, object]:
            raise TimeoutError("timed out")

        host.comm_manager._send_command_and_wait = _timeout_send  # type: ignore[method-assign]
        with pytest.raises(TimeoutError):
            await host.send_config_update({"feature": {"v": 2}}, mode="temporary", replace=False)
        assert host._live_config is not None
        assert host._live_config["feature"] == {"v": 2}
        assert host.applied_config_fingerprint == initial_fp
        assert host._config_rev == 2

        # 2. replace=True without explicit config_rev advances _config_rev and applied_config_fingerprint on success.
        full_snapshot = {"plugin": {"id": "demo_send_cfg", "entry": "demo:Plugin"}, "feature": {"v": 3}}

        async def _ok_send(*_args: object, **_kwargs: object) -> dict[str, object]:
            return {"mode": "permanent", "config_applied": True, "handler_called": True}

        host.comm_manager._send_command_and_wait = _ok_send  # type: ignore[method-assign]
        await host.send_config_update(full_snapshot, mode="permanent", replace=True)
        assert host._config_rev == 3
        assert host.applied_config_fingerprint == fingerprint_config(full_snapshot)

        # 3. stale=True / config_applied=False must NOT advance _config_rev or applied_config_fingerprint.
        stale_snapshot = {"plugin": {"id": "demo_send_cfg", "entry": "demo:Plugin"}, "feature": {"v": 4}}

        async def _stale_send(*_args: object, **_kwargs: object) -> dict[str, object]:
            return {"mode": "permanent", "config_applied": False, "stale": True, "handler_called": False}

        host.comm_manager._send_command_and_wait = _stale_send  # type: ignore[method-assign]
        await host.send_config_update(stale_snapshot, mode="permanent", replace=True)
        assert host._config_rev == 3
        assert host.applied_config_fingerprint == fingerprint_config(full_snapshot)

        # 4. mode="sync" with handler_called=False must NOT advance applied_config_fingerprint.
        sync_snapshot = {"plugin": {"id": "demo_send_cfg", "entry": "demo:Plugin"}, "feature": {"v": 5}}

        async def _sync_no_handler_send(*_args: object, **_kwargs: object) -> dict[str, object]:
            return {"mode": "sync", "config_applied": True, "handler_called": False}

        host.comm_manager._send_command_and_wait = _sync_no_handler_send  # type: ignore[method-assign]
        await host.send_config_update(sync_snapshot, mode="sync", replace=True)
        assert host.applied_config_fingerprint == fingerprint_config(full_snapshot)
    finally:
        host._revoke_model_gateway_access()
        host._revoke_service_access()
        host.transport.close()


@pytest.mark.plugin_unit
def test_context_get_effective_config_copy_returns_isolated_copy(tmp_path: Path) -> None:
    ctx = PluginContext(
        plugin_id="demo_ctx",
        config_path=tmp_path / "plugin.toml",
        logger=host_module.logger,
        status_queue=None,
    )
    assert ctx.get_effective_config_copy() is None
    ctx._apply_config_snapshot({"feature": {"x": 1}}, config_rev=1, notify=False)
    copied = ctx.get_effective_config_copy()
    assert copied == {"feature": {"x": 1}}
    assert copied is not None
    copied["feature"]["x"] = 999
    assert ctx.get_effective_config_copy() == {"feature": {"x": 1}}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_mutating_rpc_handlers_hold_single_lock_across_persist_and_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from plugin.server.application.config import command_service as command_service_mod

    plugin_id = "demo_single_lock_rpc"
    fake_host = SimpleNamespace(
        _config_rev=1,
        _live_config={"plugin": {"id": plugin_id}, "feature": {"v": 0}},
        applied_config_fingerprint="old-fp",
        applied_config_loaded_at=None,
    )
    monkeypatch.setattr(rpc_handlers, "_get_live_host_sync", lambda _pid: fake_host)

    lock = get_plugin_update_lock(plugin_id)
    observations: list[bool] = []

    def _probe_lock_from_other_thread() -> bool:
        acquired = lock.acquire(blocking=False)
        if acquired:
            lock.release()
        return acquired

    def _fake_infra_update(pid: str, updates: dict[str, object], commit_guard=None) -> dict[str, object]:
        del commit_guard
        assert pid == plugin_id
        # Verify outer lock is held during persist by checking non-blocking acquire from another thread fails.
        result: list[bool] = []
        t = threading.Thread(target=lambda: result.append(_probe_lock_from_other_thread()))
        t.start()
        t.join(timeout=2)
        observations.append(result[0])
        return {"success": True, "plugin_id": pid, "config": updates}

    updated_cfg = {"plugin": {"id": plugin_id}, "feature": {"v": 2}}

    def _fake_resolve(pid: str, **_kwargs: object) -> dict[str, object]:
        assert pid == plugin_id
        result: list[bool] = []
        t = threading.Thread(target=lambda: result.append(_probe_lock_from_other_thread()))
        t.start()
        t.join(timeout=2)
        observations.append(result[0])
        return {
            "effective_config": updated_cfg,
            "config_fingerprint": fingerprint_config(updated_cfg),
        }

    monkeypatch.setattr(command_service_mod, "infrastructure_update_plugin_config", _fake_infra_update)
    monkeypatch.setattr(rpc_handlers, "resolve_plugin_config", _fake_resolve)

    resp = await rpc_handlers.handle_plugin_config_update(
        _make_rpc_ctx(plugin_id),
        {"updates": {"feature": {"v": 2}}},
    )

    assert observations == [False, False]
    assert resp["config_rev"] == 2
    assert fake_host._config_rev == 2
    assert fake_host._live_config is None
    assert fake_host.applied_config_fingerprint == fingerprint_config(updated_cfg)


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler_name", "infra_attr", "request_payload"),
    [
        ("handle_plugin_config_update", "infrastructure_update_plugin_config", {"updates": {"feature": {"v": 2}}}),
        ("handle_plugin_config_replace", "infrastructure_replace_plugin_config", {"config": {"feature": {"v": 2}}}),
        (
            "handle_plugin_config_profile_upsert",
            "infrastructure_upsert_profile_config",
            {"profile_name": "work", "config": {"feature": {"v": 2}}, "make_active": True},
        ),
        (
            "handle_plugin_config_profile_delete",
            "infrastructure_delete_profile_config",
            {"profile_name": "work"},
        ),
        (
            "handle_plugin_config_profile_activate",
            "infrastructure_set_active_profile",
            {"profile_name": "work"},
        ),
    ],
)
async def test_mutating_rpc_handlers_verify_host_identity_before_commit(
    monkeypatch: pytest.MonkeyPatch,
    handler_name: str,
    infra_attr: str,
    request_payload: dict[str, object],
) -> None:
    from plugin.server.application.config import command_service as command_service_mod

    plugin_id = f"demo_host_swap_{infra_attr}"
    captured_host = SimpleNamespace(
        _config_rev=1,
        _live_config=None,
        applied_config_fingerprint="captured-fp",
        applied_config_loaded_at=None,
    )
    replacement_host = SimpleNamespace(
        _config_rev=10,
        _live_config={"feature": {"v": 999}},
        applied_config_fingerprint="replacement-fp",
        applied_config_loaded_at="2026-01-01T00:00:00Z",
    )
    current_host: list[object] = [captured_host]

    monkeypatch.setattr(rpc_handlers, "_get_live_host_sync", lambda _pid: current_host[0])

    def _fake_persist(*_args: object, **_kwargs: object) -> dict[str, object]:
        # Simulate plugin restart swapping the host instance mid-flight.
        current_host[0] = replacement_host
        return {
            "success": True,
            "plugin_id": plugin_id,
            "affected_active": True,
        }

    monkeypatch.setattr(command_service_mod, infra_attr, _fake_persist)
    monkeypatch.setattr(
        rpc_handlers,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": {"plugin": {"id": plugin_id}, "feature": {"v": 2}},
            "config_fingerprint": "new-fp",
        },
    )

    handler = getattr(rpc_handlers, handler_name)
    resp = await handler(_make_rpc_ctx(plugin_id), request_payload)

    assert "config_rev" not in resp
    assert captured_host._config_rev == 1
    assert replacement_host._config_rev == 10
    assert replacement_host._live_config == {"feature": {"v": 999}}
    assert replacement_host.applied_config_fingerprint == "replacement-fp"
    assert replacement_host.applied_config_loaded_at == "2026-01-01T00:00:00Z"
