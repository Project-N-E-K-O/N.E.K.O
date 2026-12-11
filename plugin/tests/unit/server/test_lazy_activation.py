"""Unit tests for opt-in lazy activation, standby projection, coalesced wake, and idle freeze."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from plugin.config.schema import PluginRuntimeSchema
from plugin.core.state import state
from plugin.core.tenant_policy_types import PluginAssignmentOverride
from plugin.runs import trigger_service
from plugin.server.application.plugins import query_service, registry_service
from plugin.server.application.runtime.lazy_activation_service import (
    LazyActivationService,
    normalize_can_freeze_decision,
    parse_wake_at_iso,
    resolve_activation_config,
)
from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
from plugin.server.infrastructure.tenant_policy import TenantPolicyStore

pytestmark = pytest.mark.plugin_unit


def _sample_meta(
    plugin_id: str,
    *,
    activation: str = "on_demand",
    idle_freeze_seconds: int | None = 60,
    auto_start: bool = True,
    enabled: bool = True,
    with_preview: bool = True,
    source: str = "builtin",
    plugin_type: str = "plugin",
    service_enabled: bool = False,
    dependencies: list[dict[str, Any]] | None = None,
    config_path: str = "",
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "id": plugin_id,
        "name": f"Plugin {plugin_id}",
        "description": "Demo",
        "version": "1.0.0",
        "source": source,
        "plugin_type": plugin_type,
        "runtime_enabled": enabled,
        "runtime_auto_start": auto_start,
        "runtime_activation": activation,
        "runtime_idle_freeze_seconds": idle_freeze_seconds,
        "entries_preview": (
            [
                {
                    "id": "ping",
                    "name": "Ping",
                    "description": "Ping entry",
                    "event_key": f"{plugin_id}.ping",
                    "timeout": 12.0,
                }
            ]
            if with_preview
            else []
        ),
    }
    if service_enabled:
        meta["service"] = {"enabled": True, "websocket": False}
    if dependencies is not None:
        meta["dependencies"] = dependencies
    if config_path:
        meta["config_path"] = config_path
    return meta


@pytest.fixture
def isolated_lazy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = TenantPolicyStore(path=tmp_path / "policy.json", fault_dedup_seconds=0.0)
    service = LazyActivationService(policy_store=store, sweep_interval=10.0)
    monkeypatch.setattr(
        "plugin.server.infrastructure.tenant_policy.get_tenant_policy_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service.get_lazy_activation_service",
        lambda: service,
    )
    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.is_autostart_approved",
        lambda _pid: True,
    )
    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.get_autostart_pending_snapshot",
        lambda: frozenset(),
    )
    monkeypatch.setattr(
        "plugin.server.infrastructure.autostart_approvals.get_autostart_pending_snapshot_status",
        lambda: (frozenset(), True),
    )
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service.is_autostart_approved",
        lambda _pid: True,
    )
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service.get_autostart_pending_snapshot_status",
        lambda: (frozenset(), True),
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.registry_service.is_autostart_approved",
        lambda _pid: True,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.query_service.get_autostart_pending_snapshot",
        lambda: frozenset(),
    )

    saved_plugins = dict(state.plugins)
    saved_hosts = dict(state.plugin_hosts)
    saved_handlers = dict(state.event_handlers)
    saved_frozen = set(state.get_frozen_plugins())
    try:
        state.plugins.clear()
        state.plugin_hosts.clear()
        state.event_handlers.clear()
        state.invalidate_snapshot_cache()
        for pid in list(saved_frozen):
            state.unmark_plugin_frozen(pid)
        yield store, service
    finally:
        service.reset_for_tests()
        state.plugins.clear()
        state.plugins.update(saved_plugins)
        state.plugin_hosts.clear()
        state.plugin_hosts.update(saved_hosts)
        state.event_handlers.clear()
        state.event_handlers.update(saved_handlers)
        state.invalidate_snapshot_cache()
        for pid in list(state.get_frozen_plugins()):
            state.unmark_plugin_frozen(pid)
        for pid in saved_frozen:
            state.mark_plugin_frozen(pid)


def test_plugin_runtime_schema_validates_activation_and_idle_freeze() -> None:
    default_cfg = PluginRuntimeSchema()
    assert default_cfg.activation == "always"
    assert default_cfg.idle_freeze_seconds is None

    opt_in = PluginRuntimeSchema(activation=" ON_DEMAND ", idle_freeze_seconds=300)
    assert opt_in.activation == "on_demand"
    assert opt_in.idle_freeze_seconds == 300

    with pytest.raises(ValidationError):
        PluginRuntimeSchema(activation="lazy")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PluginRuntimeSchema(idle_freeze_seconds=5)
    with pytest.raises(ValidationError):
        PluginRuntimeSchema(idle_freeze_seconds=True)  # type: ignore[arg-type]


def test_assignment_override_persists_activation_and_precedence(tmp_path: Path) -> None:
    store = TenantPolicyStore(path=tmp_path / "policy.json")
    ov = store.set_assignment(
        "demo",
        target_mode="auto",
        activation_mode="on_demand",
        idle_freeze_seconds=120,
    )
    assert ov is not None
    assert ov.activation_mode == "on_demand"
    assert ov.idle_freeze_seconds == 120

    reloaded = store.policy_snapshot().user_overrides["demo"]
    assert reloaded.activation_mode == "on_demand"
    assert reloaded.idle_freeze_seconds == 120

    # Precedence: user override beats manifest; 0 disables idle freeze.
    meta = _sample_meta("demo", activation="always", idle_freeze_seconds=300)
    assert resolve_activation_config("demo", meta, policy_store=store) == ("on_demand", 120)

    store.set_assignment("demo", target_mode="auto", activation_mode="on_demand", idle_freeze_seconds=0)
    assert resolve_activation_config("demo", meta, policy_store=store) == ("on_demand", None)

    store.set_assignment("demo", target_mode="auto", activation_mode="always")
    assert resolve_activation_config("demo", meta, policy_store=store) == ("always", None)

    # Omitting activation fields preserves existing values.
    store.set_assignment("demo", target_mode="dedicated")
    preserved = store.policy_snapshot().user_overrides["demo"]
    assert preserved.target_mode == "dedicated"
    assert preserved.activation_mode == "always"
    assert preserved.idle_freeze_seconds == 0

    # Deleting a custom pool clears placement while preserving activation settings.
    store.create_pool(pool_id="custom_lazy_pool")
    store.set_assignment(
        "demo",
        target_mode="shared",
        pool_id="custom_lazy_pool",
        activation_mode="on_demand",
        idle_freeze_seconds=0,
    )
    store.delete_pool("custom_lazy_pool")
    after_pool_del = store.policy_snapshot().user_overrides["demo"]
    assert after_pool_del.target_mode == "auto"
    assert after_pool_del.pool_id is None
    assert after_pool_del.activation_mode == "on_demand"
    assert after_pool_del.idle_freeze_seconds == 0

    # Explicitly resetting every field to default clears the override.
    cleared = store.set_assignment(
        "demo",
        target_mode="auto",
        activation_mode="auto",
        idle_freeze_seconds=None,
    )
    assert cleared is None
    assert "demo" not in store.policy_snapshot().user_overrides

    with pytest.raises(ValueError):
        store.set_assignment("demo", target_mode="auto", idle_freeze_seconds=5)
    with pytest.raises(ValueError):
        store.set_assignment("demo", target_mode="auto", idle_freeze_seconds=True)  # type: ignore[arg-type]

    # Corrupted disk values degrade defensively.
    parsed = PluginAssignmentOverride.from_dict(
        "demo",
        {"target_mode": "auto", "activation_mode": "bogus", "idle_freeze_seconds": 3},
    )
    assert parsed.activation_mode == "auto"
    assert parsed.idle_freeze_seconds is None


def test_autostart_deferral_respects_eligibility_and_dependency_closure(isolated_lazy_env) -> None:
    _store, _service = isolated_lazy_env
    state.plugins["lazy_ok"] = _sample_meta("lazy_ok", activation="on_demand")
    state.plugins["eager_default"] = _sample_meta("eager_default", activation="always")
    state.plugins["lazy_no_preview"] = _sample_meta(
        "lazy_no_preview", activation="on_demand", with_preview=False
    )
    state.plugins["lazy_adapter"] = _sample_meta(
        "lazy_adapter", activation="on_demand", plugin_type="adapter"
    )
    state.plugins["lazy_service"] = _sample_meta(
        "lazy_service", activation="on_demand", service_enabled=True
    )
    # lazy_provider is on_demand, but eager_consumer depends on it -> must start eagerly.
    state.plugins["lazy_provider"] = _sample_meta("lazy_provider", activation="on_demand")
    state.plugins["eager_consumer"] = _sample_meta(
        "eager_consumer",
        activation="always",
        dependencies=[{"id": "lazy_provider"}],
    )

    autostart_ids = set(registry_service._get_autostart_plugin_ids_sync())
    assert "lazy_ok" not in autostart_ids
    assert "eager_default" in autostart_ids
    assert "lazy_no_preview" in autostart_ids
    assert "lazy_adapter" in autostart_ids
    assert "lazy_service" in autostart_ids
    assert "lazy_provider" in autostart_ids
    assert "eager_consumer" in autostart_ids


def test_query_projection_reports_standby_and_honors_manual_stop(isolated_lazy_env) -> None:
    _store, service = isolated_lazy_env
    state.plugins["lazy_ok"] = _sample_meta("lazy_ok", activation="on_demand", idle_freeze_seconds=90)
    state.plugins["always_off"] = _sample_meta("always_off", activation="always", auto_start=False)

    full_rows = {row["id"]: row for row in query_service._build_plugin_list_sync()}
    summary_rows = {row["id"]: row for row in query_service._build_plugin_summary_sync()}

    for rows in (full_rows, summary_rows):
        assert rows["lazy_ok"]["status"] == "standby"
        assert rows["lazy_ok"]["lazy_activatable"] is True
        assert rows["lazy_ok"]["runtime_activation"] == "on_demand"
        assert rows["lazy_ok"]["runtime_idle_freeze_seconds"] == 90
        assert rows["always_off"]["status"] == "stopped"
        assert rows["always_off"]["lazy_activatable"] is False

    # Manual stop must keep the plugin stopped instead of standby.
    service.mark_manually_stopped("lazy_ok")
    after_stop = {row["id"]: row for row in query_service._build_plugin_list_sync()}
    assert after_stop["lazy_ok"]["status"] == "stopped"
    assert after_stop["lazy_ok"]["lazy_activatable"] is False

    # Starting/re-enabling clears manual stop.
    service.clear_manually_stopped("lazy_ok")
    after_clear = {row["id"]: row for row in query_service._build_plugin_list_sync()}
    assert after_clear["lazy_ok"]["status"] == "standby"


class _FakeHost:
    def __init__(
        self,
        plugin_id: str,
        *,
        idle_secs: float = 0.0,
        in_flight: int = 0,
        can_freeze_reply: Any = None,
        freeze_ok: bool = True,
    ) -> None:
        self.plugin_id = plugin_id
        self.isolation_mode = "dedicated"
        self.pool_id = None
        self.last_startup_ms = 12.5
        self._alive = True
        self._idle_secs = idle_secs
        self.in_flight_count = in_flight
        self._can_freeze_reply = can_freeze_reply
        self._freeze_ok = freeze_ok
        self.can_freeze_calls = 0
        self.freeze_calls = 0

    def is_alive(self) -> bool:
        return self._alive

    def idle_seconds(self, _now_monotonic: float | None = None) -> float:
        return 0.0 if self.in_flight_count > 0 else self._idle_secs

    def health_check(self) -> Any:
        return type("Health", (), {"alive": self._alive, "status": "running", "pid": 1234, "exitcode": None})()

    async def trigger(self, entry_id: str, args: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        del timeout
        return {"success": True, "data": {"entry_id": entry_id, "args": args}}

    async def can_freeze(self, timeout: float = 5.0) -> Any:
        del timeout
        self.can_freeze_calls += 1
        return self._can_freeze_reply

    async def freeze(self, timeout: float = 5.0) -> dict[str, Any]:
        del timeout
        self.freeze_calls += 1
        if self._freeze_ok:
            self._alive = False
            return {"success": True, "data": {"frozen": True}}
        return {"success": False, "error": "freeze rejected"}


@pytest.mark.asyncio
async def test_trigger_coalesces_concurrent_wakes_and_shields_from_single_cancel(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store, _service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["lazy_p"] = _sample_meta("lazy_p", activation="on_demand")

    start_calls = 0
    gate = asyncio.Event()
    started = asyncio.Event()

    async def _fake_start(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        nonlocal start_calls
        start_calls += 1
        assert plugin_id == "lazy_p"
        assert restore_state is True
        assert refresh_registry is False
        started.set()
        await gate.wait()
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService.start_plugin",
        _fake_start,
    )
    monkeypatch.setattr(trigger_service, "_enqueue_trigger_event", lambda _ev: None)

    tasks = [
        asyncio.create_task(
            trigger_service.trigger_plugin(
                plugin_id="lazy_p",
                entry_id="ping",
                args={"idx": idx},
            )
        )
        for idx in range(5)
    ]
    await asyncio.wait_for(started.wait(), timeout=2.0)
    # Cancel one caller while wake is in flight; remaining callers must still succeed.
    tasks[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[0]
    gate.set()

    results = await asyncio.gather(*tasks[1:])
    assert start_calls == 1
    assert all(res.success is True for res in results)


@pytest.mark.asyncio
async def test_idle_freeze_veto_allow_and_wake_at_schedule(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store, service = isolated_lazy_env
    state.plugins["lazy_worker"] = _sample_meta(
        "lazy_worker", activation="on_demand", idle_freeze_seconds=30
    )

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.clear_plugin_llm_tools",
        AsyncMock(return_value={"ok": True}),
    )
    emitted_events: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service._emit_lifecycle_event",
        lambda **kwargs: emitted_events.append(kwargs),
    )

    # 1. Busy plugin (in_flight > 0) must not even be probed.
    busy_host = _FakeHost("lazy_worker", idle_secs=120.0, in_flight=1, can_freeze_reply=True)
    state.plugin_hosts["lazy_worker"] = busy_host
    res = await service.run_sweep_once(now_epoch=1000.0)
    assert res == {"woken": [], "frozen": [], "vetoed": []}
    assert busy_host.can_freeze_calls == 0

    # 2. Idle plugin vetoed by can_freeze stays running and records veto telemetry.
    veto_host = _FakeHost(
        "lazy_worker",
        idle_secs=60.0,
        can_freeze_reply={"allow": False, "reason": "download_in_progress"},
    )
    state.plugin_hosts["lazy_worker"] = veto_host
    res = await service.run_sweep_once(now_epoch=1000.0)
    assert res == {"woken": [], "frozen": [], "vetoed": ["lazy_worker"]}
    assert veto_host.freeze_calls == 0
    assert state.plugin_hosts.get("lazy_worker") is veto_host
    tel = service.get_plugin_telemetry("lazy_worker", state.plugins["lazy_worker"], host=veto_host)
    assert tel["last_freeze_veto"]["reason"] == "download_in_progress"

    # 3. Idle plugin allowing freeze with wake_at transitions to standby and schedules wake.
    wake_dt = datetime.fromtimestamp(1500.0, tz=timezone.utc)
    allow_host = _FakeHost(
        "lazy_worker",
        idle_secs=60.0,
        can_freeze_reply={"allow": True, "wake_at": wake_dt.isoformat()},
    )
    state.plugin_hosts["lazy_worker"] = allow_host
    res = await service.run_sweep_once(now_epoch=1000.0)
    assert res == {"woken": [], "frozen": ["lazy_worker"], "vetoed": []}
    assert allow_host.freeze_calls == 1
    assert "lazy_worker" not in state.plugin_hosts
    assert service.is_standby_sync("lazy_worker") is True
    assert service.get_next_wake_at("lazy_worker") == wake_dt.isoformat()
    assert any(
        ev.get("event_type") == "plugin_idle_frozen"
        and ev.get("plugin_id") == "lazy_worker"
        and ev.get("data") == {"wake_at": wake_dt.isoformat()}
        for ev in emitted_events
    )

    # 4. Before wake_at, sweep does not wake it.
    woken_calls: list[str] = []

    async def _fake_wake(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        del restore_state, refresh_registry
        woken_calls.append(plugin_id)
        state.plugin_hosts[plugin_id] = _FakeHost(plugin_id, idle_secs=0.0)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService.start_plugin",
        _fake_wake,
    )

    res = await service.run_sweep_once(now_epoch=1400.0)
    assert res["woken"] == []
    assert woken_calls == []

    # 5. At wake_at, sweep wakes the plugin automatically and clears alarm.
    res = await service.run_sweep_once(now_epoch=1500.0)
    assert res["woken"] == ["lazy_worker"]
    assert woken_calls == ["lazy_worker"]
    assert service.get_next_wake_at("lazy_worker") is None


@pytest.mark.asyncio
async def test_manual_stop_cancels_scheduled_wake_and_prevents_resurrection(
    isolated_lazy_env,
) -> None:
    _store, service = isolated_lazy_env
    state.plugins["lazy_worker"] = _sample_meta("lazy_worker", activation="on_demand")
    service.schedule_wake("lazy_worker", 1500.0, "2026-12-11T00:00:00+00:00")
    service.mark_manually_stopped("lazy_worker")

    assert service.get_next_wake_at("lazy_worker") is None
    res = await service.run_sweep_once(now_epoch=2000.0)
    assert res["woken"] == []


def test_can_freeze_normalization_and_wake_at_parsing() -> None:
    assert normalize_can_freeze_decision(None).allow is True
    assert normalize_can_freeze_decision(False).allow is False
    assert normalize_can_freeze_decision({"error": "boom"}).allow is False
    assert normalize_can_freeze_decision({"allow": "yes"}).allow is False
    assert normalize_can_freeze_decision(123).allow is False

    parsed = parse_wake_at_iso("2026-12-11T10:00:00Z")
    assert parsed is not None
    assert parsed[1].endswith("+00:00")
    assert parse_wake_at_iso("not-a-date") is None


@pytest.mark.asyncio
async def test_runtime_overview_exposes_lazy_activation_and_standby_pool(
    isolated_lazy_env,
) -> None:
    store, _service = isolated_lazy_env
    state.plugins["lazy_card"] = _sample_meta("lazy_card", activation="on_demand", idle_freeze_seconds=45)
    scheduler = RuntimeSchedulerService(policy_store=store)
    overview = await scheduler.get_overview(refresh_telemetry=False)

    assert "standby_pool" in overview
    assert overview["standby_pool"]["ready_count"] == 0
    rows = {row["plugin_id"]: row for row in overview["plugins"]}
    lazy_info = rows["lazy_card"]["lazy_activation"]
    assert lazy_info["activation_mode"] == "on_demand"
    assert lazy_info["idle_freeze_seconds"] == 45
    assert lazy_info["standby"] is True
    assert lazy_info["next_wake_at"] is None


@pytest.mark.asyncio
async def test_denied_plugin_is_never_standby_and_blocked_before_lazy_wake(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.domain.errors import ServerDomainError

    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["denied_lazy"] = _sample_meta("denied_lazy", activation="on_demand")

    monkeypatch.setattr(
        "plugin.server.application.plugins.consent_service.denied_plugin_ids",
        lambda ids: {pid for pid in ids if pid == "denied_lazy"},
    )
    assert service.is_standby_sync("denied_lazy") is False
    rows = {row["id"]: row for row in query_service._build_plugin_list_sync()}
    assert rows["denied_lazy"]["status"] == "stopped"
    assert rows["denied_lazy"]["lazy_activatable"] is False

    with pytest.raises(ServerDomainError) as exc_info:
        await service.ensure_awake("denied_lazy", reason="trigger")
    assert exc_info.value.code == "PLUGIN_CONSENT_DENIED"


@pytest.mark.asyncio
async def test_manual_start_without_autostart_is_not_idle_frozen(
    isolated_lazy_env,
) -> None:
    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["manual_only"] = _sample_meta(
            "manual_only",
            activation="on_demand",
            idle_freeze_seconds=30,
            auto_start=False,
        )
    host = _FakeHost("manual_only", idle_secs=120.0, can_freeze_reply=True)
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["manual_only"] = host

    res = await service.run_sweep_once(now_epoch=1000.0)
    assert res == {"woken": [], "frozen": [], "vetoed": []}
    assert host.can_freeze_calls == 0
    assert host.freeze_calls == 0


@pytest.mark.asyncio
async def test_stop_plugin_handles_standby_plugin_and_cancels_wake(
    isolated_lazy_env,
) -> None:
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["lazy_stop"] = _sample_meta("lazy_stop", activation="on_demand")
    service.schedule_wake("lazy_stop", 2000.0, "2026-12-11T12:00:00+00:00")
    assert service.is_standby_sync("lazy_stop") is True

    res = await PluginLifecycleService().stop_plugin("lazy_stop")
    assert res["success"] is True
    assert res["was_standby"] is True
    assert service.is_manually_stopped("lazy_stop") is True
    assert service.is_standby_sync("lazy_stop") is False
    assert service.get_next_wake_at("lazy_stop") is None


def test_autostart_closure_resolves_entry_and_provider_dependencies(isolated_lazy_env) -> None:
    _store, _service = isolated_lazy_env
    state.plugins["entry_provider"] = _sample_meta("entry_provider", activation="on_demand")
    state.plugins["alt_provider"] = _sample_meta("alt_provider", activation="on_demand")
    state.plugins["unrelated_lazy"] = _sample_meta("unrelated_lazy", activation="on_demand")
    state.plugins["eager_entry_user"] = _sample_meta(
        "eager_entry_user",
        activation="always",
        dependencies=[
            {"entry": "entry_provider:ping"},
            {"providers": ["alt_provider"]},
        ],
    )

    autostart_ids = set(registry_service._get_autostart_plugin_ids_sync())
    assert "entry_provider" in autostart_ids
    assert "alt_provider" in autostart_ids
    assert "unrelated_lazy" not in autostart_ids


def test_standby_trigger_redacts_write_only_args_and_scales_wake_headroom(
    isolated_lazy_env,
) -> None:
    from plugin.runs import manager as runs_manager

    _store, _service = isolated_lazy_env
    meta = _sample_meta("secret_lazy", activation="on_demand")
    meta["runtime_timeout"] = 120.0
    meta["entries_preview"][0]["input_schema"] = {
        "type": "object",
        "properties": {
            "opaque_key": {"type": "string", "writeOnly": True},
            "label": {"type": "string"},
        },
    }
    with state.acquire_plugins_write_lock():
        state.plugins["secret_lazy"] = meta

    redacted = trigger_service._redact_trigger_args(
        plugin_id="secret_lazy",
        entry_id="ping",
        args={"opaque_key": "super-secret", "label": "visible"},
    )
    assert redacted["opaque_key"] == "<redacted>"
    assert redacted["label"] == "visible"

    timeout, headroom = runs_manager._resolve_run_guard_budget(
        {},
        plugin_id="secret_lazy",
        entry_id="ping",
    )
    assert timeout == 12.0
    assert headroom == 125.0


@pytest.mark.asyncio
async def test_trigger_retries_through_standby_wake_when_host_is_freezing(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.core.host import HostFreezingError

    _store, _service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["race_lazy"] = _sample_meta("race_lazy", activation="on_demand")

    class _FreezingHost(_FakeHost):
        is_freezing = True

        async def trigger(self, entry_id: str, args: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
            del entry_id, args, timeout
            raise HostFreezingError("freezing")

    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["race_lazy"] = _FreezingHost("race_lazy")

    woke = 0

    async def _fake_start(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        nonlocal woke
        del restore_state, refresh_registry
        woke += 1
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService.start_plugin",
        _fake_start,
    )
    monkeypatch.setattr(trigger_service, "_enqueue_trigger_event", lambda _ev: None)

    result = await trigger_service.trigger_plugin(
        plugin_id="race_lazy",
        entry_id="ping",
        args={"x": 1},
    )
    assert woke == 1
    assert result.success is True


def test_preview_timeout_zero_preserves_infinite_and_managed_meta_keys_include_activation() -> None:
    from plugin.server.routes.runtime_scheduler import AssignmentRequest

    assert "runtime_activation" in registry_service._MANAGED_META_KEYS
    assert "runtime_idle_freeze_seconds" in registry_service._MANAGED_META_KEYS
    assert "runtime_timeout" in registry_service._MANAGED_META_KEYS

    with state.acquire_plugins_write_lock():
        state.plugins["inf_lazy"] = {
            "id": "inf_lazy",
            "entries_preview": [{"id": "long_job", "timeout": 0}],
        }
    try:
        assert trigger_service.resolve_entry_execution_timeout("inf_lazy", "long_job", 30.0) is None
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.pop("inf_lazy", None)

    with pytest.raises(ValidationError):
        AssignmentRequest(target_mode="auto", idle_freeze_seconds=False)  # type: ignore[arg-type]


