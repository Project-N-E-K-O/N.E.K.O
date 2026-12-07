from __future__ import annotations

from pathlib import Path

import pytest

from plugin.core.state import state
from plugin.server.application.config import hot_update_service as module
from plugin.server.domain.errors import ServerDomainError


class _QuarantinedHost:
    _neko_startup_quarantined = True

    def __init__(self) -> None:
        self.update_calls = 0

    async def send_config_update(self, **_kwargs: object) -> dict[str, object]:
        self.update_calls += 1
        return {"handler_called": True}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_temporary_update_rejects_quarantined_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _QuarantinedHost()
    monkeypatch.setattr(state, "plugin_hosts", {"demo": host})

    with pytest.raises(ServerDomainError) as exc_info:
        await module.hot_update_plugin_config(
            plugin_id="demo",
            updates={"runtime": {"enabled": True}},
            mode="temporary",
        )

    assert exc_info.value.code == "PLUGIN_NOT_RUNNING"
    assert host.update_calls == 0


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_permanent_update_persists_without_reloading_quarantined_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _QuarantinedHost()
    persisted_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(state, "plugin_hosts", {"demo": host})
    monkeypatch.setattr(
        module,
        "update_plugin_config",
        lambda plugin_id, updates: (
            persisted_calls.append((plugin_id, updates))
            or {"success": True, "plugin_id": plugin_id}
        ),
    )

    result = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"runtime": {"enabled": True}},
        mode="permanent",
    )

    assert result["hot_reloaded"] is False
    assert persisted_calls == [("demo", {"runtime": {"enabled": True}})]
    assert host.update_calls == 0


class _RunningHost:
    def __init__(self) -> None:
        self.configs: list[dict[str, object]] = []

    async def send_config_update(self, *, config: dict[str, object], **_kwargs: object) -> dict[str, object]:
        self.configs.append(config)
        return {"success": True}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["temporary", "permanent"])
async def test_hot_update_drops_reserved_permissions_table(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    host = _RunningHost()
    persisted: list[dict[str, object]] = []
    monkeypatch.setattr(module, "_get_host_sync", lambda _plugin_id: host)
    monkeypatch.setattr(
        module,
        "update_plugin_config",
        lambda plugin_id, updates: persisted.append(updates) or {"success": True},
    )
    monkeypatch.setattr(
        module,
        "resolve_plugin_config",
        lambda _plugin_id, **_kwargs: {"effective_config": {"runtime": {"enabled": True}}},
    )

    await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"runtime": {"enabled": True}, "permissions": {"ask": {}}},
        mode=mode,
    )

    assert host.configs == [{"runtime": {"enabled": True}}]
    assert persisted == ([{"runtime": {"enabled": True}}] if mode == "permanent" else [])


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_permanent_update_with_profile_targets_profile_not_base_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_calls: list[object] = []
    profile_calls: list[tuple[str, str, dict[str, object]]] = []

    class _RunningHost:
        def __init__(self) -> None:
            self.sent: list[dict[str, object]] = []

        async def send_config_update(
            self,
            *,
            config: dict[str, object],
            mode: str = "temporary",
            profile: str | None = None,
            timeout: float = 10.0,
            replace: bool = False,
        ) -> dict[str, object]:
            self.sent.append(
                {
                    "config": config,
                    "mode": mode,
                    "profile": profile,
                    "timeout": timeout,
                    "replace": replace,
                }
            )
            return {"handler_called": True}

    def _fake_update_profile(*, plugin_id: str, profile_name: str, updates: dict[str, object]) -> dict[str, object]:
        profile_calls.append((plugin_id, profile_name, updates))
        return {
            "success": True,
            "plugin_id": plugin_id,
            "profile": profile_name,
            "active_profile": "work",
            "config": updates,
        }

    monkeypatch.setattr(module, "update_plugin_config", lambda *a, **k: base_calls.append((a, k)))
    monkeypatch.setattr(module, "update_profile_config", _fake_update_profile)
    monkeypatch.setattr(
        module,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {"effective_config": {"feature": {"x": 2, "y": 3}}},
    )

    # 1. Host stopped -> writes profile, does not touch base config.
    monkeypatch.setattr(state, "plugin_hosts", {})
    stopped_res = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"x": 2}},
        mode="permanent",
        profile="work",
    )
    assert stopped_res["hot_reloaded"] is False
    assert stopped_res["profile"] == "work"
    assert base_calls == []
    assert profile_calls == [("demo", "work", {"feature": {"x": 2}})]

    # 2. Host running and profile != active_profile -> updates profile only, skips live reload.
    host = _RunningHost()
    monkeypatch.setattr(state, "plugin_hosts", {"demo": host})
    inactive_res = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"x": 9}},
        mode="permanent",
        profile="other",
    )
    assert inactive_res["hot_reloaded"] is False
    assert inactive_res["profile"] == "other"
    assert host.sent == []
    assert base_calls == []

    # 3. Host running and profile == active_profile -> updates profile and hot reloads full snapshot (retaining y=3).
    active_res = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"x": 2}},
        mode="permanent",
        profile="work",
    )
    assert active_res["hot_reloaded"] is True
    assert active_res["profile"] == "work"
    assert host.sent == [
        {"config": {"feature": {"x": 2, "y": 3}}, "mode": "permanent", "profile": "work", "timeout": 10.0, "replace": True}
    ]
    assert base_calls == []

    # 3b. Host running and alias profile shares active file (affected_active=True) -> triggers hot reload.
    host.sent.clear()
    monkeypatch.setattr(
        module,
        "update_profile_config",
        lambda *, plugin_id, profile_name, updates: {
            "success": True,
            "plugin_id": plugin_id,
            "profile": profile_name,
            "active_profile": "work",
            "affected_active": True,
            "config": updates,
        },
    )
    alias_res = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"x": 2}},
        mode="permanent",
        profile="alias_of_work",
    )
    assert alias_res["hot_reloaded"] is True
    assert len(host.sent) == 1
    assert host.sent[0]["replace"] is True

    # 4. Whitespace and path-traversal profile names raise INVALID_ARGUMENT.
    for bad_profile in ("   ", "../plugin", "..\\plugin", "nested/name", ".", ".."):
        with pytest.raises(ServerDomainError) as exc_info:
            await module.hot_update_plugin_config(
                plugin_id="demo",
                updates={"feature": {"x": 2}},
                mode="permanent",
                profile=bad_profile,
            )
        assert exc_info.value.code == "INVALID_ARGUMENT"
        assert exc_info.value.status_code == 400


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "child_result",
    [
        {"mode": "permanent", "config_applied": False, "stale": True, "handler_called": False},
        {"mode": "permanent", "config_applied": False, "handler_called": False},
    ],
)
async def test_hot_update_stale_or_unapplied_child_reply_skips_fingerprint_and_returns_false(
    monkeypatch: pytest.MonkeyPatch,
    child_result: dict[str, object],
) -> None:
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config

    initial_fp = fingerprint_config({"feature": {"x": 1}})

    class _StaleHost:
        def __init__(self) -> None:
            self._config_rev = 1
            self._live_config: dict[str, object] | None = None
            self.applied_config_fingerprint: str | None = initial_fp
            self.applied_config_loaded_at: str | None = None

        async def send_config_update(self, **_kwargs: object) -> dict[str, object]:
            return dict(child_result)

    host = _StaleHost()
    monkeypatch.setattr(module, "_get_host_sync", lambda _pid: host)
    monkeypatch.setattr(module, "update_plugin_config", lambda _pid, _u: {"success": True})
    monkeypatch.setattr(
        module,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": {"feature": {"x": 2}},
            "config_fingerprint": fingerprint_config({"feature": {"x": 2}}),
        },
    )

    resp = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates={"feature": {"x": 2}},
        mode="permanent",
    )

    assert resp["success"] is True
    assert resp["hot_reloaded"] is False
    assert resp["config_applied"] is False
    assert host.applied_config_fingerprint == initial_fp
    assert host.applied_config_loaded_at is None


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_sync_mode_without_handler_keeps_pending_state_and_requires_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.infrastructure.config_fingerprint import fingerprint_config

    initial_fp = fingerprint_config({"feature": {"x": 1}})
    persisted_cfg = {"feature": {"x": 2}}

    class _NoHandlerHost:
        def __init__(self) -> None:
            self._config_rev = 1
            self._live_config: dict[str, object] | None = {"feature": {"x": 99}}
            self.applied_config_fingerprint: str | None = initial_fp
            self.applied_config_loaded_at: str | None = None

        async def send_config_update(self, **_kwargs: object) -> dict[str, object]:
            return {"mode": "sync", "config_applied": True, "handler_called": False}

    host = _NoHandlerHost()
    monkeypatch.setattr(module, "_get_host_sync", lambda _pid: host)
    monkeypatch.setattr(
        module,
        "resolve_plugin_config",
        lambda _pid, **_kwargs: {
            "effective_config": dict(persisted_cfg),
            "config_fingerprint": fingerprint_config(persisted_cfg),
        },
    )

    resp = await module.hot_update_plugin_config(
        plugin_id="demo",
        updates=None,
        mode="sync",
    )

    assert resp["success"] is True
    assert resp["mode"] == "sync"
    assert resp["hot_reloaded"] is False
    assert resp["requires_reload"] is True
    assert resp["handler_called"] is False
    assert resp["config_applied"] is True
    assert host._live_config is None
    assert host.applied_config_fingerprint == initial_fp
    assert host.applied_config_loaded_at is None


@pytest.mark.plugin_unit
def test_host_config_state_helpers_dispatch_to_plugin_host_and_support_partial_fakes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from plugin.core import host as host_module

    # 1. Partial duck-typed fake without optional fields works with all HostConfigState helpers.
    partial_fake = SimpleNamespace(_config_rev=0)
    rev, live = host_module.read_host_live_config_locked(partial_fake)
    assert rev == 1
    assert live is None
    assert partial_fake._config_rev == 1

    next_rev, prev_live = host_module.apply_host_live_config_state(
        partial_fake,
        mode="temporary",
        full_snapshot={"feature": {"x": 1}},
    )
    assert next_rev == 2
    assert prev_live is None
    assert partial_fake._live_config == {"feature": {"x": 1}}

    _, live_copy = host_module.read_host_live_config_locked(partial_fake)
    assert live_copy == {"feature": {"x": 1}}
    assert live_copy is not None
    live_copy["feature"]["x"] = 999
    assert partial_fake._live_config == {"feature": {"x": 1}}

    host_module.restore_host_live_config_sync(
        plugin_id="demo_partial",
        host=partial_fake,
        expected_rev=2,
        prev_live_config=None,
    )
    assert partial_fake._live_config is None

    committed_rev = host_module.commit_host_persisted_config_revision_locked(
        partial_fake,
        "sha256:persisted",
    )
    assert committed_rev == 3
    assert partial_fake._config_rev == 3
    assert partial_fake.applied_config_fingerprint == "sha256:persisted"
    assert isinstance(partial_fake.applied_config_loaded_at, str)

    # 2. Real PluginHost dispatches through its first-class typed methods.
    class _FakeTransport:
        downlink_endpoint = "ipc://down"
        uplink_endpoint = "ipc://up"
        message_uplink_endpoint = "ipc://msg"

        def close(self) -> None:
            return None

    monkeypatch.setattr(host_module, "HostTransport", _FakeTransport)
    monkeypatch.setattr(
        host_module,
        "PluginCommunicationResourceManager",
        lambda **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        host_module.multiprocessing,
        "Event",
        lambda: SimpleNamespace(set=lambda: None),
    )
    monkeypatch.setattr(
        host_module.multiprocessing,
        "Process",
        lambda **_kwargs: SimpleNamespace(pid=None, is_alive=lambda: False),
    )

    manifest_path = tmp_path / "plugin.toml"
    manifest_path.write_text("[plugin]\nid='demo_real'\n", encoding="utf-8")
    real_host = host_module.PluginHost(
        plugin_id="demo_real",
        entry_point="demo:Plugin",
        config_path=manifest_path,
        source_only=True,
    )
    try:
        r_rev, r_live = host_module.read_host_live_config_locked(real_host)
        assert (r_rev, r_live) == (1, None)

        r_next, r_prev = host_module.apply_host_live_config_state(
            real_host,
            mode="temporary",
            full_snapshot={"feature": {"y": 2}},
        )
        assert (r_next, r_prev) == (2, None)
        assert real_host._live_config == {"feature": {"y": 2}}

        host_module.commit_host_applied_config_sync(
            plugin_id="demo_real",
            host=real_host,
            snapshot_fingerprint="sha256:applied-2",
            effective_rev=2,
        )
        assert real_host.applied_config_fingerprint == "sha256:applied-2"
        assert real_host.applied_config_loaded_at is not None

        final_rev = host_module.commit_host_persisted_config_revision_locked(
            real_host,
            "sha256:persisted-3",
        )
        assert final_rev == 3
        assert real_host._config_rev == 3
        assert real_host._live_config is None
        assert real_host.applied_config_fingerprint == "sha256:persisted-3"
    finally:
        host_module._PLUGIN_HOSTS.discard(real_host)
