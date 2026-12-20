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
from plugin.core.runtime_registry import PluginLifecycleState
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
                    "input_schema": {"type": "object", "properties": {}},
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
    from plugin.core.standby_pool import StandbyShellPool

    store = TenantPolicyStore(path=tmp_path / "policy.json", fault_dedup_seconds=0.0)
    service = LazyActivationService(policy_store=store, sweep_interval=10.0)
    local_pool = StandbyShellPool(max_size=1)
    monkeypatch.setattr(service, "_schedule_standby_shell_warm", lambda: None)
    monkeypatch.setattr(
        "plugin.core.standby_pool.get_standby_shell_pool",
        lambda: local_pool,
    )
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
    saved_records = state.runtime_registry.list_records()
    saved_frozen_states = dict(state._frozen_states)
    saved_lifecycle_queue = state._lifecycle_queue
    with state._bus_store_lock:
        saved_lifecycle_store = list(state._lifecycle_store)
        saved_event_store = list(state._event_store)
    try:
        # Lifecycle records outlive the plugin tables, so drop them along with those.
        state.runtime_registry.clear_all(clear_lazy_state=True)
        state.event_handlers.clear()
        state._lifecycle_queue = None
        with state._bus_store_lock:
            state._lifecycle_store.clear()
            state._event_store.clear()
        state.invalidate_snapshot_cache()
        for pid in list(saved_frozen):
            state.unmark_plugin_frozen(pid)
        yield store, service
    finally:
        service.reset_for_tests()
        state.runtime_registry.clear_all(clear_lazy_state=True)
        state.plugins.update(saved_plugins)
        state.plugin_hosts.update(saved_hosts)
        state.runtime_registry._records.update(saved_records)
        state._frozen_states.update(saved_frozen_states)
        state.event_handlers.clear()
        state.event_handlers.update(saved_handlers)
        state._lifecycle_queue = saved_lifecycle_queue
        with state._bus_store_lock:
            state._lifecycle_store.clear()
            state._lifecycle_store.extend(saved_lifecycle_store)
            state._event_store.clear()
            state._event_store.extend(saved_event_store)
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
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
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
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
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
    assert headroom == 135.0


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
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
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
            "entries_preview": [
                {"id": "long_job", "timeout": 0},
                {"id": "meta_job", "timeout": None, "metadata": {"timeout": 600}},
                {"id": "extra_job", "timeout": None, "extra": {"timeout": 450}, "metadata": {"timeout": 600}},
                {"id": "meta_inf", "metadata": {"timeout": 0}},
                {"id": "bool_job", "timeout": True, "metadata": {"timeout": False}},
            ],
        }
    try:
        assert trigger_service.resolve_entry_execution_timeout("inf_lazy", "long_job", 30.0) is None
        assert trigger_service.resolve_entry_execution_timeout("inf_lazy", "meta_job", 300.0) == 600.0
        assert trigger_service.resolve_entry_execution_timeout("inf_lazy", "extra_job", 300.0) == 450.0
        assert trigger_service.resolve_entry_execution_timeout("inf_lazy", "meta_inf", 300.0) is None
        assert trigger_service.resolve_entry_execution_timeout("inf_lazy", "bool_job", 300.0) == 300.0
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.pop("inf_lazy", None)

    with pytest.raises(ValidationError):
        AssignmentRequest(target_mode="auto", idle_freeze_seconds=False)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_lazy_to_lazy_dependency_wakes_provider_before_consumer_and_breaks_cycles(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["lazy_provider"] = _sample_meta("lazy_provider", activation="on_demand")
        state.plugins["lazy_consumer"] = {
            **_sample_meta("lazy_consumer", activation="on_demand"),
            "dependencies": [{"entry": "lazy_provider:ping", "untested": ">=0.0.0"}],
        }
        state.plugins["lazy_conflict"] = _sample_meta("lazy_conflict", activation="on_demand")
        state.plugins["lazy_consumer"]["dependencies"].append(
            {"id": "lazy_conflict", "conflicts": True}
        )
        # Cyclic pair must also resolve without deadlock.
        state.plugins["cyc_a"] = {
            **_sample_meta("cyc_a", activation="on_demand"),
            "dependencies": [{"entry": "cyc_b:ping", "untested": ">=0.0.0"}],
        }
        state.plugins["cyc_b"] = {
            **_sample_meta("cyc_b", activation="on_demand"),
            "dependencies": [{"entry": "cyc_a:ping", "untested": ">=0.0.0"}],
        }

    start_order: list[str] = []

    async def _fake_start(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        del restore_state, refresh_registry
        assert _kwargs["autostart"] is True
        start_order.append(plugin_id)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _fake_start,
    )

    await service.ensure_awake("lazy_consumer", reason="trigger")
    assert start_order == ["lazy_provider", "lazy_consumer"]
    assert "lazy_conflict" not in start_order

    # Verify cycle-breaking terminates without deadlock and propagates a
    # simulated dependency-check error from start_plugin (provider-wake
    # ordering before _check_plugin_dependency is exercised by
    # test_explicit_start_plugin_wakes_standby_dependency_provider).
    from plugin.server.domain.errors import ServerDomainError

    async def _strict_dep_start(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        del restore_state, refresh_registry
        assert _kwargs["autostart"] is True
        start_order.append(plugin_id)
        if plugin_id in {"cyc_a", "cyc_b"}:
            raise ServerDomainError(
                code="PLUGIN_DEPENDENCY_CHECK_FAILED",
                message=f"unsatisfied cyclic entry dependency for '{plugin_id}'",
                status_code=400,
            )
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _strict_dep_start,
    )
    start_order.clear()
    with pytest.raises(ServerDomainError) as cyc_exc:
        await asyncio.wait_for(service.ensure_awake("cyc_a", reason="trigger"), timeout=3.0)
    assert cyc_exc.value.code == "PLUGIN_DEPENDENCY_CHECK_FAILED"
    assert set(start_order) == {"cyc_a", "cyc_b"}

    # Cumulative wake headroom includes standby providers in the chain.
    with state.acquire_plugins_write_lock():
        state.plugins["lazy_p2"] = {**_sample_meta("lazy_p2", activation="on_demand"), "runtime_timeout": 40.0}
        state.plugins["lazy_c2"] = {
            **_sample_meta("lazy_c2", activation="on_demand"),
            "runtime_timeout": 50.0,
            "dependencies": [{"entry": "lazy_p2:ping", "untested": ">=0.0.0"}],
        }
    assert service.resolve_cumulative_wake_headroom_sync("lazy_c2") == 120.0


@pytest.mark.asyncio
async def test_push_only_capabilities_excluded_from_standby_and_idle_freeze(
    isolated_lazy_env,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.events import EventHandler, EventMeta
    from plugin.server.application.plugins.dispatch_service import PluginDispatchService

    _store, service = isolated_lazy_env

    # 1. Static @llm_tool plugin source is disqualified before first startup.
    llm_dir = tmp_path / "llm_plugin"
    llm_dir.mkdir()
    (llm_dir / "plugin.toml").write_text("[plugin]\nid = 'llm_plugin'\n", encoding="utf-8")
    (llm_dir / "__init__.py").write_text(
        "class P:\n    @llm_tool(name='search')\n    async def s(self): pass\n",
        encoding="utf-8",
    )
    llm_meta = {
        **_sample_meta("llm_plugin", activation="on_demand", idle_freeze_seconds=10),
        "config_path": str(llm_dir / "plugin.toml"),
    }
    assert service.is_standby_for_meta("llm_plugin", llm_meta) is False
    tel = service.get_plugin_telemetry("llm_plugin", llm_meta)
    assert "llm_tool" in tel["standby_blocked_reasons"]

    # 2. Static @custom_event plugin source is disqualified from standby.
    ce_dir = tmp_path / "ce_plugin"
    ce_dir.mkdir()
    (ce_dir / "plugin.toml").write_text("[plugin]\nid = 'ce_plugin'\n", encoding="utf-8")
    (ce_dir / "__init__.py").write_text(
        "class P:\n    @custom_event(event_type='chat_evt', id='on_msg')\n    async def h(self): pass\n",
        encoding="utf-8",
    )
    ce_meta = {
        **_sample_meta("ce_plugin", activation="on_demand", idle_freeze_seconds=10),
        "config_path": str(ce_dir / "plugin.toml"),
    }
    assert service.is_standby_for_meta("ce_plugin", ce_meta) is False
    assert "custom_event" in service.get_plugin_telemetry("ce_plugin", ce_meta)["standby_blocked_reasons"]

    # 3. Runtime custom-event handler or live LLM tool blocks idle freeze.
    with state.acquire_plugins_write_lock():
        state.plugins["rt_custom"] = _sample_meta("rt_custom", activation="on_demand", idle_freeze_seconds=10)
        state.plugins["rt_llm"] = _sample_meta("rt_llm", activation="on_demand", idle_freeze_seconds=10)
        state.plugins["wake_target"] = _sample_meta("wake_target", activation="on_demand")
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["rt_custom"] = _FakeHost("rt_custom", idle_secs=120.0)
        state.plugin_hosts["rt_llm"] = _FakeHost("rt_llm", idle_secs=120.0)
    with state.acquire_event_handlers_write_lock():
        state.event_handlers["rt_custom:my_custom:ping"] = EventHandler(
            meta=EventMeta(event_type="my_custom", id="ping", name="ping"),
            handler=lambda: None,
        )
    monkeypatch.setattr(
        "plugin.server.messaging.llm_tool_registry.get_plugin_tool_names",
        lambda pid: ["tool_a"] if pid == "rt_llm" else [],
    )
    try:
        sweep = await service.run_sweep_once(now_epoch=2000.0)
        assert "rt_custom" not in sweep["frozen"]
        assert "rt_llm" not in sweep["frozen"]
    finally:
        with state.acquire_event_handlers_write_lock():
            state.event_handlers.pop("rt_custom:my_custom:ping", None)

    # 4. Targeted trigger_custom_event wakes standby plugins when reachable.
    class _CustomHost(_FakeHost):
        async def trigger_custom_event(
            self,
            *,
            event_type: str,
            event_id: str,
            args: dict[str, object],
            timeout: float,
        ) -> object:
            return {"event_type": event_type, "event_id": event_id, "args": args, "timeout": timeout}

    async def _wake_custom_host(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        del restore_state, refresh_registry
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _CustomHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _wake_custom_host,
    )
    res = await PluginDispatchService().trigger_custom_event(
        to_plugin="wake_target",
        event_type="custom_sig",
        event_id="go",
        args={"k": "v"},
        timeout=5.0,
    )
    assert res == {"event_type": "custom_sig", "event_id": "go", "args": {"k": "v"}, "timeout": 5.0}


@pytest.mark.asyncio
async def test_queued_wake_aborts_under_lock_after_concurrent_manual_stop(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock
    from plugin.server.domain.errors import ServerDomainError

    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["stop_race"] = _sample_meta("stop_race", activation="on_demand")

    start_calls = 0

    async def _should_not_start(*_args: Any, **_kwargs: Any) -> dict[str, object]:
        nonlocal start_calls
        start_calls += 1
        return {"success": True}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _should_not_start,
    )

    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    # Deterministically confirm ensure_awake passed its unlocked eligibility
    # check and reached start_standby_plugin before recording the manual stop.
    reached_lock = asyncio.Event()
    orig_start_standby = PluginLifecycleService.start_standby_plugin

    async def _wrapped_start_standby(self: Any, plugin_id: str, **kwargs: Any) -> dict[str, object]:
        reached_lock.set()
        return await orig_start_standby(self, plugin_id, **kwargs)

    monkeypatch.setattr(PluginLifecycleService, "start_standby_plugin", _wrapped_start_standby)

    async with plugin_operation_lock.hold():
        wake_task = asyncio.create_task(service.ensure_awake("stop_race", reason="trigger"))
        await asyncio.wait_for(reached_lock.wait(), timeout=2.0)
        service.mark_manually_stopped("stop_race")

    with pytest.raises(ServerDomainError) as exc_info:
        await wake_task
    assert exc_info.value.code == "PLUGIN_STOPPED"
    assert start_calls == 0
    assert service.is_manually_stopped("stop_race") is True

    # Also verify start_standby_plugin revalidates runtime_auto_start under lock.
    with state.acquire_plugins_write_lock():
        state.plugins["auto_off_race"] = _sample_meta("auto_off_race", activation="on_demand")
    reached_auto_lock = asyncio.Event()

    async def _wrapped_auto_standby(self: Any, plugin_id: str, **kwargs: Any) -> dict[str, object]:
        reached_auto_lock.set()
        return await orig_start_standby(self, plugin_id, **kwargs)

    monkeypatch.setattr(PluginLifecycleService, "start_standby_plugin", _wrapped_auto_standby)
    async with plugin_operation_lock.hold():
        wake_task2 = asyncio.create_task(service.ensure_awake("auto_off_race", reason="trigger"))
        await asyncio.wait_for(reached_auto_lock.wait(), timeout=2.0)
        with state.acquire_plugins_write_lock():
            state.plugins["auto_off_race"]["runtime_auto_start"] = False

    with pytest.raises(ServerDomainError) as exc_info2:
        await wake_task2
    assert exc_info2.value.code == "PLUGIN_NOT_STANDBY"
    assert start_calls == 0

    # Also verify start_standby_plugin rechecks consent denial inside the lock
    # (Codex Security P1: owner denies consent while wake is waiting on lock).
    with state.acquire_plugins_write_lock():
        state.plugins["deny_race"] = _sample_meta("deny_race", activation="on_demand")
    reached_deny_lock = asyncio.Event()
    denied_now = False

    async def _wrapped_deny_standby(self: Any, plugin_id: str, **kwargs: Any) -> dict[str, object]:
        reached_deny_lock.set()
        return await orig_start_standby(self, plugin_id, **kwargs)

    monkeypatch.setattr(PluginLifecycleService, "start_standby_plugin", _wrapped_deny_standby)
    monkeypatch.setattr(
        "plugin.server.application.plugins.consent_service.denied_plugin_ids",
        lambda pids: {"deny_race"} if denied_now else set(),
    )
    async with plugin_operation_lock.hold():
        wake_task3 = asyncio.create_task(service.ensure_awake("deny_race", reason="trigger"))
        await asyncio.wait_for(reached_deny_lock.wait(), timeout=2.0)
        denied_now = True

    with pytest.raises(ServerDomainError) as exc_info3:
        await wake_task3
    assert exc_info3.value.code == "PLUGIN_CONSENT_DENIED"
    assert exc_info3.value.status_code == 403
    assert start_calls == 0


@pytest.mark.asyncio
async def test_idle_freeze_rechecks_updated_threshold_under_lock(
    isolated_lazy_env,
) -> None:
    store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["cfg_race"] = _sample_meta("cfg_race", activation="on_demand", idle_freeze_seconds=10)

    class _MutatingCanFreezeHost(_FakeHost):
        async def can_freeze(self, *, timeout: float = 5.0) -> dict[str, Any]:
            del timeout
            # User disables idle freeze while can_freeze probe is in flight.
            store.set_assignment(
                "cfg_race",
                target_mode="auto",
                activation_mode="on_demand",
                idle_freeze_seconds=0,
            )
            return {"allow": True}

    host = _MutatingCanFreezeHost("cfg_race", idle_secs=60.0)
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["cfg_race"] = host

    res = await service.run_sweep_once(now_epoch=1000.0)
    assert res["frozen"] == []
    assert host.freeze_calls == 0
    assert "cfg_race" in state.plugin_hosts


@pytest.mark.asyncio
async def test_set_assignment_rolls_back_on_start_failure_and_serializes_with_stop(
    isolated_lazy_env,
) -> None:
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock
    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService
    from plugin.server.domain.errors import ServerDomainError

    store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["flip_fail"] = _sample_meta("flip_fail", activation="on_demand")

    attempts = 0

    class _FlakyLifecycle:
        async def start_plugin(self, plugin_id: str, **_kwargs: Any) -> dict[str, object]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ServerDomainError(
                    code="PLUGIN_START_FAILED",
                    message="transient spawn error",
                    status_code=500,
                )
            with state.acquire_plugin_hosts_write_lock():
                state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
            return {"success": True, "plugin_id": plugin_id}

        async def reload_plugin(self, plugin_id: str, **_kwargs: Any) -> dict[str, object]:
            return {"success": True, "plugin_id": plugin_id, "skipped": True}

    scheduler = RuntimeSchedulerService(
        policy_store=store,
        lifecycle_service=_FlakyLifecycle(),  # type: ignore[arg-type]
    )

    # First attempt fails -> override rolls back so plugin stays standby.
    with pytest.raises(ServerDomainError) as exc_info:
        await scheduler.set_assignment(
            "flip_fail",
            target_mode="auto",
            activation_mode="always",
            apply_now=True,
        )
    assert exc_info.value.code == "PLUGIN_START_FAILED"
    assert service.is_standby_sync("flip_fail") is True

    # Retry succeeds and migrates the plugin into running state.
    ok_res = await scheduler.set_assignment(
        "flip_fail",
        target_mode="auto",
        activation_mode="always",
        apply_now=True,
    )
    assert ok_res["migrated"] is True
    assert "flip_fail" in state.plugin_hosts

    # Concurrent stop holding the operation lock prevents set_assignment from
    # resurrecting a manually stopped plugin (synchronized deterministically via Event).
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts.pop("flip_fail", None)
    store.set_assignment("flip_fail", target_mode="auto", activation_mode="on_demand")
    attempts_before = attempts
    lock_wait_entered = asyncio.Event()
    orig_hold = plugin_operation_lock.hold

    class _TrackedHold:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        async def __aenter__(self) -> Any:
            lock_wait_entered.set()
            return await self._inner.__aenter__()

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
            return await self._inner.__aexit__(exc_type, exc, tb)

    def _tracking_hold() -> Any:
        return _TrackedHold(orig_hold())

    async with plugin_operation_lock.hold():
        plugin_operation_lock.hold = _tracking_hold  # type: ignore[method-assign]
        try:
            assign_task = asyncio.create_task(
                scheduler.set_assignment(
                    "flip_fail",
                    target_mode="auto",
                    activation_mode="always",
                    apply_now=True,
                )
            )
            await asyncio.wait_for(lock_wait_entered.wait(), timeout=2.0)
            service.mark_manually_stopped("flip_fail")
        finally:
            plugin_operation_lock.hold = orig_hold  # type: ignore[method-assign]
    race_res = await assign_task
    assert attempts == attempts_before
    assert race_res["migrated"] is False

    # Manually frozen plugin must not be started by explicit activation_mode="always".
    with state.acquire_plugins_write_lock():
        state.plugins["frozen_manual"] = _sample_meta("frozen_manual", activation="always")
    state.mark_plugin_frozen("frozen_manual")
    try:
        frozen_res = await scheduler.set_assignment(
            "frozen_manual",
            target_mode="auto",
            activation_mode="always",
            apply_now=True,
        )
        assert attempts == attempts_before
        assert frozen_res["migrated"] is False
    finally:
        state.unmark_plugin_frozen("frozen_manual")

    # Conditional CAS rollback preserves a concurrent apply_now=False edit.
    with state.acquire_plugins_write_lock():
        state.plugins["cas_plugin"] = _sample_meta("cas_plugin", activation="on_demand")

    class _ConcurrentEditLifecycle:
        async def start_plugin(self, plugin_id: str, **_kwargs: Any) -> dict[str, object]:
            # Concurrent apply_now=False updates idle_freeze_seconds while start is pending.
            store.set_assignment(
                plugin_id,
                target_mode="auto",
                activation_mode="on_demand",
                idle_freeze_seconds=120,
            )
            raise ServerDomainError(
                code="PLUGIN_START_FAILED",
                message="boom",
                status_code=500,
            )

        async def reload_plugin(self, plugin_id: str, **_kwargs: Any) -> dict[str, object]:
            return {"success": True, "plugin_id": plugin_id, "skipped": True}

    cas_scheduler = RuntimeSchedulerService(
        policy_store=store,
        lifecycle_service=_ConcurrentEditLifecycle(),  # type: ignore[arg-type]
    )
    with pytest.raises(ServerDomainError):
        await cas_scheduler.set_assignment(
            "cas_plugin",
            target_mode="auto",
            activation_mode="always",
            apply_now=True,
        )
    after_snap = store.policy_snapshot()
    assert after_snap.user_overrides["cas_plugin"].idle_freeze_seconds == 120
    assert after_snap.user_overrides["cas_plugin"].activation_mode == "on_demand"


@pytest.mark.asyncio
async def test_trigger_handles_aborted_freeze_and_double_freezing_error(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.exceptions import HostFreezingError

    _store, _service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["abort_lazy"] = _sample_meta("abort_lazy", activation="on_demand")

    class _AbortedFreezeHost(_FakeHost):
        def __init__(self, plugin_id: str) -> None:
            super().__init__(plugin_id)
            self.is_freezing = False
            self.calls = 0

        async def trigger(self, entry_id: str, args: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
            del entry_id, args, timeout
            self.calls += 1
            if self.calls == 1:
                raise HostFreezingError("freezing")
            return {"status": "ok", "retried": True}

    aborted_host = _AbortedFreezeHost("abort_lazy")
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["abort_lazy"] = aborted_host
    monkeypatch.setattr(trigger_service, "_enqueue_trigger_event", lambda _ev: None)

    # First call hits HostFreezingError, freeze was already aborted (is_freezing=False)
    # so trigger_plugin falls back to live host and succeeds without waking.
    res = await trigger_service.trigger_plugin(plugin_id="abort_lazy", entry_id="ping", args={})
    assert res.success is True
    assert aborted_host.calls == 2

    # Persistent HostFreezingError on retry returns structured TriggerResult instead of raising.
    class _AlwaysFreezingHost(_FakeHost):
        is_freezing = False

        async def trigger(self, entry_id: str, args: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
            del entry_id, args, timeout
            raise HostFreezingError("still_freezing")

    with state.acquire_plugins_write_lock():
        state.plugins["always_freezing_lazy"] = _sample_meta("always_freezing_lazy", activation="on_demand")
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["always_freezing_lazy"] = _AlwaysFreezingHost("always_freezing_lazy")
    res2 = await trigger_service.trigger_plugin(plugin_id="always_freezing_lazy", entry_id="ping", args={})
    assert res2.success is False


@pytest.mark.asyncio
async def test_run_guard_budget_and_create_run_include_headroom_for_freezing_and_standby_hosts(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.models import RunCreateRequest
    from plugin.runs import manager as runs_manager

    _store, _service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["freeze_budget"] = {
            **_sample_meta("freeze_budget", activation="on_demand"),
            "runtime_timeout": 50.0,
        }

    class _FreezingAliveHost(_FakeHost):
        is_freezing = True

    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["freeze_budget"] = _FreezingAliveHost("freeze_budget")

    timeout, headroom = runs_manager._resolve_run_guard_budget(
        {},
        plugin_id="freeze_budget",
        entry_id="ping",
    )
    assert timeout is not None
    assert headroom == 65.0

    async def _noop_exec(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runs_manager, "_execute_run_guarded", _noop_exec)
    resp = await runs_manager.create_run(
        RunCreateRequest(plugin_id="freeze_budget", entry_id="ping", args={}),
        client_host="127.0.0.1",
    )
    assert resp.wake_headroom_seconds == 65.0


@pytest.mark.asyncio
async def test_internal_reload_stop_does_not_mark_manually_stopped(
    isolated_lazy_env,
) -> None:
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["reload_stop"] = _sample_meta("reload_stop", activation="on_demand")

    res = await PluginLifecycleService().stop_plugin("reload_stop", mark_manual_stop=False)
    assert res["success"] is True
    assert service.is_manually_stopped("reload_stop") is False


@pytest.mark.asyncio
async def test_wake_at_transient_failure_retries_with_backoff_and_scan_truncation_fails_closed(
    isolated_lazy_env,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    _store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["flaky_wake"] = _sample_meta("flaky_wake", activation="on_demand")

    service.schedule_wake(
        "flaky_wake",
        wake_at_epoch=1000.0,
        wake_at_iso=datetime.fromtimestamp(1000.0, tz=timezone.utc).isoformat(),
    )

    clock_now = [1000.0]
    start_attempts = 0

    async def _flaky_start(self_svc: Any, plugin_id: str, *_args: Any, **_kwargs: Any) -> dict[str, object]:
        del self_svc
        nonlocal start_attempts
        start_attempts += 1
        if start_attempts == 1:
            # Failure happens 40s after sweep start; backoff must count from 1040.0 -> 1055.0.
            clock_now[0] = 1040.0
            raise RuntimeError("temporary ipc glitch")
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _flaky_start,
    )
    res = await service.run_sweep_once(clock=lambda: clock_now[0])
    assert res["woken"] == []
    assert start_attempts == 1
    assert service.get_next_wake_at("flaky_wake") == datetime.fromtimestamp(1055.0, tz=timezone.utc).isoformat()

    # Sweeping before backoff expiry (1054.0 < 1055.0) must not retry early.
    clock_now[0] = 1054.0
    res_early = await service.run_sweep_once(clock=lambda: clock_now[0])
    assert res_early["woken"] == []
    assert start_attempts == 1

    # Sweeping at/after backoff expiry (1055.0) retries once and wakes the plugin.
    clock_now[0] = 1055.0
    res_retry = await service.run_sweep_once(clock=lambda: clock_now[0])
    assert res_retry["woken"] == ["flaky_wake"]
    assert start_attempts == 2
    assert service.get_next_wake_at("flaky_wake") is None

    # Truncated source tree (> _PUSH_CAPABILITY_MAX_FILES) must fail closed.
    big_dir = tmp_path / "big_plugin"
    big_dir.mkdir()
    (big_dir / "plugin.toml").write_text("[plugin]\nid = 'big_plugin'\n", encoding="utf-8")
    for idx in range(5):
        (big_dir / f"m{idx}.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(lazy_mod, "_PUSH_CAPABILITY_MAX_FILES", 3)
    big_meta = {
        **_sample_meta("big_plugin", activation="on_demand"),
        "config_path": str(big_dir / "plugin.toml"),
    }
    assert "source_scan_truncated" in lazy_mod.detect_standby_blocking_capabilities("big_plugin", big_meta)
    assert service.is_standby_for_meta("big_plugin", big_meta) is False

    # os.walk subdirectory enumeration error must fail closed via onerror.
    import os

    real_walk = os.walk

    def _walk_with_onerror(top: Any, *args: Any, onerror: Any = None, **kwargs: Any):
        if onerror is not None:
            onerror(PermissionError("denied subdir"))
        return real_walk(top, *args, onerror=onerror, **kwargs)

    monkeypatch.setattr(lazy_mod.os, "walk", _walk_with_onerror)
    unreadable_dir = tmp_path / "unreadable_plugin"
    unreadable_dir.mkdir()
    (unreadable_dir / "plugin.toml").write_text("[plugin]\nid = 'unreadable_plugin'\n", encoding="utf-8")
    unreadable_meta = {
        **_sample_meta("unreadable_plugin", activation="on_demand"),
        "config_path": str(unreadable_dir / "plugin.toml"),
    }
    assert "source_unreadable" in lazy_mod.detect_standby_blocking_capabilities("unreadable_plugin", unreadable_meta)
    assert service.is_standby_for_meta("unreadable_plugin", unreadable_meta) is False

    # Aliased decorator import (e.g. `from plugin.sdk.plugin import llm_tool as expose_tool`)
    # must still be detected statically as push-only.
    alias_dir = tmp_path / "alias_llm_plugin"
    alias_dir.mkdir()
    (alias_dir / "plugin.toml").write_text("[plugin]\nid = 'alias_llm_plugin'\n", encoding="utf-8")
    (alias_dir / "__init__.py").write_text(
        "from plugin.sdk.plugin import llm_tool as expose_tool\n"
        "@expose_tool(name='search')\n"
        "def run():\n"
        "    return {}\n",
        encoding="utf-8",
    )
    alias_meta = {
        **_sample_meta("alias_llm_plugin", activation="on_demand"),
        "config_path": str(alias_dir / "plugin.toml"),
    }
    assert "llm_tool" in lazy_mod.detect_standby_blocking_capabilities("alias_llm_plugin", alias_meta)
    assert service.is_standby_for_meta("alias_llm_plugin", alias_meta) is False

    # Hosted UI surfaces must disqualify a plugin from standby/idle-freeze until
    # hosted UI routes perform lazy wake.
    hosted_ui_meta = {
        **_sample_meta("hosted_ui_plugin", activation="on_demand"),
        "plugin_ui": {
            "enabled": True,
            "panel": [{"id": "main", "mode": "hosted-tsx", "available": True}],
        },
    }
    assert "hosted_ui" in lazy_mod.detect_standby_blocking_capabilities("hosted_ui_plugin", hosted_ui_meta)
    assert service.is_standby_for_meta("hosted_ui_plugin", hosted_ui_meta) is False
    # External-only UI link does not require a live host and remains eligible.
    external_ui_meta = {
        **_sample_meta("external_ui_plugin", activation="on_demand"),
        "plugin_ui": {
            "enabled": True,
            "docs": [{"id": "docs", "mode": "external", "url": "https://example.com"}],
        },
    }
    assert "hosted_ui" not in lazy_mod.detect_standby_blocking_capabilities("external_ui_plugin", external_ui_meta)
    assert service.is_standby_for_meta("external_ui_plugin", external_ui_meta) is True

    # Registry discovery/refresh must treat an entry dependency on an eligible
    # standby provider as satisfiable rather than marking the consumer failed.
    from plugin._types.models import PluginDependency

    with state.acquire_plugins_write_lock():
        state.plugins["refresh_provider"] = {
            **_sample_meta("refresh_provider", activation="on_demand"),
            "version": "1.2.0",
        }
    ok_dep = PluginDependency(entry="refresh_provider:ping", untested=">=1.0.0")
    bad_ver_dep = PluginDependency(entry="refresh_provider:ping", untested=">=2.0.0")
    missing_entry_dep = PluginDependency(entry="refresh_provider:other", untested=">=1.0.0")
    providers_override_dep = PluginDependency(
        providers=["missing_provider"],
        entry="refresh_provider:ping",
        untested=">=1.0.0",
    )
    assert service.is_dependency_satisfiable_by_standby_sync("refresh_consumer", ok_dep) is True
    assert service.is_dependency_satisfiable_by_standby_sync("refresh_consumer", bad_ver_dep) is False
    assert service.is_dependency_satisfiable_by_standby_sync("refresh_consumer", missing_entry_dep) is False
    assert service.is_dependency_satisfiable_by_standby_sync("refresh_consumer", providers_override_dep) is False

    # Canceling a scheduled wake while a due wake attempt is in flight must
    # suppress transient-error retry rescheduling.
    with state.acquire_plugins_write_lock():
        state.plugins["cancel_during_wake"] = _sample_meta("cancel_during_wake", activation="on_demand")
    service.schedule_wake(
        "cancel_during_wake",
        wake_at_epoch=1000.0,
        wake_at_iso=datetime.fromtimestamp(1000.0, tz=timezone.utc).isoformat(),
    )

    async def _fail_and_cancel(*_args: Any, **_kwargs: Any) -> dict[str, object]:
        service.cancel_scheduled_wake("cancel_during_wake")
        raise RuntimeError("transient_after_cancel")

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _fail_and_cancel,
    )
    res_cancel = await service.run_sweep_once(now_epoch=1000.0)
    assert res_cancel["woken"] == []
    assert service.get_next_wake_at("cancel_during_wake") is None


@pytest.mark.asyncio
async def test_explicit_start_plugin_wakes_standby_dependency_provider(
    isolated_lazy_env,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service as lc_mod
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    _store, service = isolated_lazy_env
    consumer_dir = tmp_path / "manual_consumer"
    consumer_dir.mkdir()
    consumer_cfg = consumer_dir / "plugin.toml"
    consumer_cfg.write_text(
        '[plugin]\nid = "manual_consumer"\nname = "Manual Consumer"\nversion = "1.0.0"\n'
        'entry = "plugins.manual_consumer:Consumer"\n'
        '[[plugin.dependency]]\nentry = "standby_provider:ping"\nuntested = ">=0.0.0"\n'
        '[plugin_runtime]\nenabled = true\nauto_start = false\n',
        encoding="utf-8",
    )

    with state.acquire_plugins_write_lock():
        state.plugins["standby_provider"] = _sample_meta("standby_provider", activation="on_demand")
        state.plugins["manual_consumer"] = {
            **_sample_meta("manual_consumer", activation="always", auto_start=False),
            "config_path": str(consumer_cfg),
            "dependencies": [{"entry": "standby_provider:ping"}],
        }

    woken_providers: list[str] = []
    dep_checked_after_wake: list[bool] = []
    real_start_under_lock = PluginLifecycleService._start_plugin_under_lock

    async def _wrapped_start_under_lock(
        self_svc: PluginLifecycleService,
        plugin_id: str,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, object]:
        if plugin_id == "standby_provider":
            assert kwargs["autostart"] is True
            woken_providers.append(plugin_id)
            with state.acquire_plugin_hosts_write_lock():
                state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
            return {"success": True, "plugin_id": plugin_id}
        return await real_start_under_lock(self_svc, plugin_id, *args, **kwargs)

    class _FakeConsumerHost(lc_mod.PluginHostContract):
        def __init__(self, plugin_id: str) -> None:
            self.plugin_id = plugin_id
            self.alive = True

        def is_alive(self) -> bool:
            return self.alive

    monkeypatch.setattr(PluginLifecycleService, "_start_plugin_under_lock", _wrapped_start_under_lock)
    monkeypatch.setattr(lc_mod, "create_plugin_host", lambda **kw: _FakeConsumerHost(kw["plugin_id"]))

    async def _noop_configure(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(lc_mod, "_configure_plugin_host_before_start", _noop_configure)

    def _check_dep(dep: Any, _logger: Any, _pid: str) -> tuple[bool, str]:
        del dep
        with state.acquire_plugin_hosts_read_lock():
            provider_alive = "standby_provider" in state.plugin_hosts
        dep_checked_after_wake.append(provider_alive)
        if not provider_alive:
            return False, "provider not awake"
        return True, ""

    monkeypatch.setattr(lc_mod, "_check_plugin_dependency", _check_dep)
    monkeypatch.setattr(lc_mod, "_read_packaged_isolated_metadata", lambda *_a, **_kw: {"entries": []})

    class _StopAfterDepCheck(RuntimeError):
        pass

    async def _stop_at_host_start(*_args: Any, **_kwargs: Any) -> Any:
        raise _StopAfterDepCheck("reached_host_start")

    monkeypatch.setattr(lc_mod, "_start_host_with_timeout", _stop_at_host_start)

    from plugin.server.domain.errors import ServerDomainError

    with pytest.raises(ServerDomainError) as exc_info:
        await PluginLifecycleService().start_plugin("manual_consumer", refresh_registry=False)

    assert exc_info.value.details.get("error_type") == "_StopAfterDepCheck"
    assert woken_providers == ["standby_provider"]
    assert dep_checked_after_wake == [False, True]
    assert service._wake_counts.get("standby_provider") == 1

    # Already-satisfied alternative dependency (providers = ["running_p", "standby_p"])
    # must NOT wake the unused standby candidate.
    alt_dir = tmp_path / "alt_consumer"
    alt_dir.mkdir()
    alt_cfg = alt_dir / "plugin.toml"
    alt_cfg.write_text(
        '[plugin]\nid = "alt_consumer"\nname = "Alt Consumer"\nversion = "1.0.0"\n'
        'entry = "plugins.alt_consumer:AltConsumer"\n'
        '[[plugin.dependency]]\nproviders = ["running_p", "unused_standby_p"]\nuntested = ">=0.0.0"\n'
        '[plugin_runtime]\nenabled = true\nauto_start = false\n',
        encoding="utf-8",
    )
    with state.acquire_plugins_write_lock():
        state.plugins["running_p"] = _sample_meta("running_p", activation="always")
        state.plugins["unused_standby_p"] = _sample_meta("unused_standby_p", activation="on_demand")
        state.plugins["alt_consumer"] = {
            **_sample_meta("alt_consumer", activation="always", auto_start=False),
            "config_path": str(alt_cfg),
            "dependencies": [{"providers": ["running_p", "unused_standby_p"]}],
        }
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["running_p"] = _FakeHost("running_p")

    woken_alt: list[str] = []

    async def _wrapped_alt_start(
        self_svc: PluginLifecycleService,
        plugin_id: str,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, object]:
        if plugin_id == "unused_standby_p":
            woken_alt.append(plugin_id)
            return {"success": True, "plugin_id": plugin_id}
        return await real_start_under_lock(self_svc, plugin_id, *args, **kwargs)

    monkeypatch.setattr(PluginLifecycleService, "_start_plugin_under_lock", _wrapped_alt_start)
    monkeypatch.setattr(lc_mod, "_check_plugin_dependency", lambda *_a, **_kw: (True, ""))
    with pytest.raises(ServerDomainError) as exc_alt:
        await PluginLifecycleService().start_plugin("alt_consumer", refresh_registry=False)
    assert exc_alt.value.details.get("error_type") == "_StopAfterDepCheck"
    assert woken_alt == []


@pytest.mark.asyncio
async def test_idempotent_create_run_preserves_original_wake_headroom_and_dispatch_refreshes_host(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.models import RunCreateRequest
    from plugin.runs import manager as runs_manager
    from plugin.server.application.plugins import dispatch_service as ds_mod
    from plugin.server.application.plugins.dispatch_service import PluginDispatchService
    from plugin.server.domain.errors import ServerDomainError

    store, _service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["idem_prov"] = {
            **_sample_meta("idem_prov", activation="on_demand"),
            "runtime_timeout": 40.0,
        }
        state.plugins["idem_cons"] = {
            **_sample_meta("idem_cons", activation="on_demand"),
            "runtime_timeout": 50.0,
            "dependencies": [{"entry": "idem_prov:ping"}],
        }

    async def _noop_exec(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runs_manager, "_execute_run_guarded", _noop_exec)
    req = RunCreateRequest(
        plugin_id="idem_cons",
        entry_id="ping",
        args={},
        idempotency_key="idem-wake-headroom-1",
    )
    first = await runs_manager.create_run(req, client_host="127.0.0.1")
    assert first.wake_headroom_seconds == 120.0

    # Updating the run record (queued -> running) must preserve wake_headroom_seconds
    # while keeping it excluded from external model_dump() serialization.
    updated_rec = runs_manager._run_store.update(first.run_id, status="running")
    assert updated_rec is not None
    assert updated_rec.wake_headroom_seconds == 120.0
    assert "wake_headroom_seconds" not in updated_rec.model_dump()

    # Mutate provider to always (apply_now=False); idempotent retry must still return 120.0.
    store.set_assignment("idem_prov", target_mode="auto", activation_mode="always")
    retry = await runs_manager.create_run(req, client_host="127.0.0.1")
    assert retry.run_id == first.run_id
    assert retry.wake_headroom_seconds == 120.0

    # Concurrent wake before dispatch_service checks is_standby_sync -> force refresh succeeds instead of 404.
    with state.acquire_plugins_write_lock():
        state.plugins["race_dispatch"] = _sample_meta("race_dispatch", activation="on_demand")

    class _ReadyDispatchHost(_FakeHost):
        def health_check(self) -> Any:
            return type("H", (), {"alive": True})()

        async def trigger_custom_event(self, **_kw: Any) -> dict[str, Any]:
            return {"ok": True, "source": "refreshed"}

    ready_host = _ReadyDispatchHost("race_dispatch")
    resolve_calls = 0

    def _resolve_race(plugin_id: str, *, force_refresh: bool = False) -> Any:
        nonlocal resolve_calls
        resolve_calls += 1
        if not force_refresh:
            # First cached read misses; meanwhile another request finishes waking the host.
            with state.acquire_plugin_hosts_write_lock():
                state.plugin_hosts[plugin_id] = ready_host
            raise ServerDomainError(code="PLUGIN_NOT_FOUND", message="missing", status_code=404)
        return ready_host

    monkeypatch.setattr(ds_mod, "_resolve_host", _resolve_race)
    res = await PluginDispatchService().trigger_custom_event(
        to_plugin="race_dispatch",
        event_type="plugin_entry",
        event_id="ping",
        args={},
        timeout=5.0,
    )
    assert res == {"ok": True, "source": "refreshed"}
    assert resolve_calls == 2


@pytest.mark.asyncio
async def test_parse_wake_at_overflow_full_confirm_budget_and_stale_alarm_generation(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.runtime.lazy_activation_service import parse_wake_at_iso

    _store, service = isolated_lazy_env
    # Out-of-range UTC conversion must return None instead of raising OverflowError.
    assert parse_wake_at_iso("0001-01-01T00:00:00+01:00") is None

    # Confirm probe must use full can_freeze_timeout (not clamped to 2s) and abort_freeze on error.
    service._can_freeze_timeout = 4.0
    observed_timeouts: list[float] = []

    class _HostCheckingConfirm(_FakeHost):
        def __init__(self, pid: str) -> None:
            super().__init__(pid)
            self._freeze_pending = False
            self.aborted = False

        def idle_seconds(self, _now: float | None = None) -> float:
            return 999.0

        def try_begin_freeze(self) -> bool:
            self._freeze_pending = True
            return True

        def abort_freeze(self) -> None:
            self._freeze_pending = False
            self.aborted = True

        async def can_freeze(self, timeout: float = 5.0) -> dict[str, Any]:
            observed_timeouts.append(timeout)
            return {"allow": True, "wake_at": "0001-01-01T00:00:00+01:00"}

        async def freeze(self, timeout: float = 10.0) -> dict[str, Any]:
            del timeout
            return {"success": True}

    host = _HostCheckingConfirm("confirm_full")
    with state.acquire_plugins_write_lock():
        state.plugins["confirm_full"] = _sample_meta("confirm_full", activation="on_demand", idle_freeze_seconds=30)
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts["confirm_full"] = host

    sweep_res = await service.run_sweep_once(now_epoch=2000.0, now_monotonic=2000.0)
    assert sweep_res["frozen"] == ["confirm_full"]
    assert observed_timeouts == [4.0, 4.0]

    # Stale due alarm whose stop_generation changed during an earlier due wake must be skipped.
    with state.acquire_plugins_write_lock():
        state.plugins["alarm_a"] = _sample_meta("alarm_a", activation="on_demand")
        state.plugins["alarm_b"] = _sample_meta("alarm_b", activation="on_demand")
    service.schedule_wake("alarm_a", 1000.0, datetime.fromtimestamp(1000.0, tz=timezone.utc).isoformat())
    service.schedule_wake("alarm_b", 1000.0, datetime.fromtimestamp(1000.0, tz=timezone.utc).isoformat())

    woken_calls: list[str] = []

    async def _wake_stub(plugin_id: str, **_kwargs: Any) -> dict[str, object]:
        woken_calls.append(plugin_id)
        if plugin_id == "alarm_a":
            # User stops and restarts alarm_b while alarm_a is waking (generation advances).
            service.mark_manually_stopped("alarm_b")
            service.clear_manually_stopped("alarm_b")
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(service, "ensure_awake", _wake_stub)
    res_stale = await service.run_sweep_once(now_epoch=1001.0)
    assert res_stale["woken"] == ["alarm_a"]
    assert woken_calls == ["alarm_a"]


@pytest.mark.asyncio
async def test_scheduler_rollback_restores_atomically_replaced_override_and_cross_loop_coalesce(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService

    store, service = isolated_lazy_env
    with state.acquire_plugins_write_lock():
        state.plugins["rb_race"] = _sample_meta("rb_race", activation="on_demand")

    # Simulate Request B saving idle_freeze_seconds=120 AFTER Request A's initial read and BEFORE A's write.
    real_aset_with_prev = store.aset_assignment_with_previous
    injected_b = False

    async def _interleaved_aset(*args: Any, **kwargs: Any):
        nonlocal injected_b
        if not injected_b:
            injected_b = True
            store.set_assignment("rb_race", target_mode="auto", activation_mode="on_demand", idle_freeze_seconds=120)
        return await real_aset_with_prev(*args, **kwargs)

    async def _fail_start(*_args: Any, **_kwargs: Any) -> dict[str, object]:
        raise RuntimeError("boom_start")

    monkeypatch.setattr(store, "aset_assignment_with_previous", _interleaved_aset)
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService.start_plugin",
        _fail_start,
    )

    scheduler = RuntimeSchedulerService(policy_store=store)
    with pytest.raises(RuntimeError, match="boom_start"):
        await scheduler.set_assignment(
            "rb_race",
            target_mode="auto",
            activation_mode="always",
            apply_now=True,
        )

    # Rollback must restore B's override (idle_freeze_seconds=120), not None from before B!
    restored = store.policy_snapshot().user_overrides.get("rb_race")
    assert restored is not None
    assert restored.activation_mode == "on_demand"
    assert restored.idle_freeze_seconds == 120

    # Rollback must degrade a concurrently deleted shared pool to auto (clearing
    # lock_assignment too, matching delete_pool semantics) in raw persisted state.
    store.create_pool(pool_id="temp_shared_pool", description="Temp")
    prev_shared = store.set_assignment(
        "rb_deleted_pool",
        target_mode="shared",
        pool_id="temp_shared_pool",
        lock_assignment=True,
        activation_mode="on_demand",
    )
    saved_new, _ = store.set_assignment_with_previous(
        "rb_deleted_pool",
        target_mode="dedicated",
        activation_mode="always",
    )
    store.delete_pool("temp_shared_pool")
    assert store.rollback_assignment_if_unchanged(
        "rb_deleted_pool",
        expected_current=saved_new,
        restore_previous=prev_shared,
    ) is True
    raw_doc = store.host_state_store.snapshot()
    raw_ov = raw_doc["runtime_policy"]["user_overrides"]["rb_deleted_pool"]
    assert raw_ov["target_mode"] == "auto"
    assert raw_ov["pool_id"] is None
    assert raw_ov["lock_assignment"] is False
    assert raw_ov["activation_mode"] == "on_demand"
    degraded = store.policy_snapshot().user_overrides.get("rb_deleted_pool")
    assert degraded is not None
    assert degraded.target_mode == "auto"
    assert degraded.pool_id is None
    assert degraded.lock_assignment is False
    assert degraded.activation_mode == "on_demand"

    # Cross-loop ensure_awake must coalesce onto one in-flight wake without dropping it.
    with state.acquire_plugins_write_lock():
        state.plugins["xloop_lazy"] = _sample_meta("xloop_lazy", activation="on_demand")

    wake_started = threading.Event()
    bridge_submitted = threading.Event()
    release_wake = threading.Event()
    start_count = 0

    real_run_coro_threadsafe = asyncio.run_coroutine_threadsafe

    def _signaling_run_coro_threadsafe(coro: Any, loop: Any):
        fut = real_run_coro_threadsafe(coro, loop)
        bridge_submitted.set()
        return fut

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", _signaling_run_coro_threadsafe)

    async def _slow_standby_start(self_svc: Any, plugin_id: str, **_kw: Any) -> dict[str, object]:
        del self_svc
        nonlocal start_count
        start_count += 1
        wake_started.set()
        released = await asyncio.to_thread(release_wake.wait, 5.0)
        if not released:
            raise AssertionError("timed out waiting for release_wake before completing standby start")
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _FakeHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService.start_standby_plugin",
        _slow_standby_start,
    )

    primary_task = asyncio.create_task(service.ensure_awake("xloop_lazy", reason="sweep"))
    assert await asyncio.to_thread(wake_started.wait, 5.0)

    other_loop_result: list[dict[str, object]] = []
    other_loop_error: list[BaseException] = []

    def _run_second_loop() -> None:
        loop2 = asyncio.new_event_loop()
        asyncio.set_event_loop(loop2)
        try:
            async def _call() -> dict[str, object]:
                return await service.ensure_awake("xloop_lazy", reason="http_trigger")

            other_loop_result.append(loop2.run_until_complete(_call()))
        except BaseException as exc:
            other_loop_error.append(exc)
        finally:
            loop2.close()

    t2 = threading.Thread(target=_run_second_loop, daemon=True)
    t2.start()
    try:
        assert await asyncio.to_thread(bridge_submitted.wait, 5.0), "cross-loop bridge did not attach in time"
    finally:
        release_wake.set()
    res1 = await primary_task
    await asyncio.to_thread(t2.join, 5.0)
    assert not other_loop_error, other_loop_error
    assert res1["success"] is True
    assert other_loop_result == [res1]
    assert start_count == 1


def _put_in_standby(service: LazyActivationService, plugin_id: str, tmp_path: Path, **kwargs: Any) -> Path:
    """Register an on-demand plugin with real source and reconcile it into standby."""
    plugin_dir = tmp_path / plugin_id
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text(f"[plugin]\nid = '{plugin_id}'\n", encoding="utf-8")
    (plugin_dir / "__init__.py").write_text("class P:\n    pass\n", encoding="utf-8")
    state.runtime_registry.register_plugin_meta(
        plugin_id,
        _sample_meta(plugin_id, config_path=str(plugin_dir / "plugin.toml"), **kwargs),
    )
    service.reconcile_standby_states_sync((plugin_id,))
    assert state.runtime_registry.get_lifecycle_state(plugin_id) is PluginLifecycleState.STANDBY
    return plugin_dir


def _change_meta(service: LazyActivationService, plugin_id: str, /, **changes: Any) -> None:
    """Publish new metadata and reconcile, as a registry refresh does."""
    state.runtime_registry.update_plugin_meta(plugin_id, lambda meta: {**(meta or {}), **changes})
    service.reconcile_standby_states_sync((plugin_id,))


def _gain_llm_tool(service: LazyActivationService, plugin_id: str, plugin_dir: Path) -> None:
    (plugin_dir / "__init__.py").write_text(
        "class P:\n    @llm_tool(name='search')\n    async def s(self): pass\n", encoding="utf-8"
    )
    service.reconcile_standby_states_sync((plugin_id,))


@pytest.fixture
def recorded_starts(isolated_lazy_env, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Replace the host start with one that attaches a fake host and records its arguments."""
    del isolated_lazy_env
    starts: list[tuple[str, dict[str, Any]]] = []

    async def _start(_self: Any, plugin_id: str, restore_state: bool = False, **kwargs: Any) -> dict[str, object]:
        starts.append((plugin_id, {"restore_state": restore_state, **kwargs}))
        state.runtime_registry.attach_host(plugin_id, _FakeHost(plugin_id))
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _start,
    )
    return starts


async def _until_queued_for_the_operation_lock(waiters: int) -> None:
    """Wait until ``waiters`` operations stand in line for the lock the test holds."""
    from plugin.server.application.plugins import operation_lock

    async with asyncio.timeout(10):
        while len(operation_lock._PROCESS_LOCK._waiters) < waiters:
            await asyncio.sleep(0.01)


_LOST_STANDBY = {
    "llm_tool": _gain_llm_tool,
    "custom_event": lambda service, pid, _pdir: _change_meta(service, pid, has_custom_events=True),
    "local_service": lambda service, pid, _pdir: _change_meta(service, pid, service={"enabled": True}),
    "always_active": lambda service, pid, _pdir: _change_meta(service, pid, runtime_activation="always"),
    "no_entry_preview": lambda service, pid, _pdir: _change_meta(service, pid, entries_preview=[]),
    "tsx_panel": lambda service, pid, _pdir: _change_meta(
        service, pid, plugin_ui={"enabled": True, "panel": [{"id": "main", "mode": "hosted-tsx", "available": True}]}
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("lose_standby", _LOST_STANDBY.values(), ids=_LOST_STANDBY)
async def test_plugin_that_outgrows_standby_is_started(
    isolated_lazy_env, recorded_starts, tmp_path: Path, lose_standby: Any
) -> None:
    """Nothing else starts it: startup autostart has passed and its wake paths no longer apply."""
    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "outgrown", tmp_path)
    assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []

    lose_standby(service, "outgrown", plugin_dir)

    assert (await service.run_sweep_once(now_epoch=1010.0))["woken"] == ["outgrown"]
    assert [pid for pid, _kwargs in recorded_starts] == ["outgrown"]
    # The same gate as a batch start: the stored switches are read again.
    assert recorded_starts[0][1]["autostart"] is True
    assert (await service.run_sweep_once(now_epoch=1020.0))["woken"] == []
    assert len(recorded_starts) == 1


@pytest.mark.asyncio
async def test_entry_call_wakes_a_plugin_that_outgrew_standby(
    isolated_lazy_env, recorded_starts, tmp_path: Path
) -> None:
    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "outgrown", tmp_path)
    _gain_llm_tool(service, "outgrown", plugin_dir)

    rows = {row["id"]: row for row in query_service._build_plugin_list_sync()}
    assert rows["outgrown"]["status"] == "standby"
    result = await trigger_service.trigger_plugin(plugin_id="outgrown", entry_id="ping", args={})

    assert result.success is True
    assert [pid for pid, _kwargs in recorded_starts] == ["outgrown"]


@pytest.mark.asyncio
async def test_idle_frozen_plugin_that_outgrows_standby_is_started(
    isolated_lazy_env, recorded_starts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store, service = isolated_lazy_env
    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.clear_plugin_llm_tools",
        AsyncMock(return_value={"ok": True}),
    )
    plugin_dir = _put_in_standby(service, "napping", tmp_path, idle_freeze_seconds=30)
    wake_at = datetime.fromtimestamp(5000.0, tz=timezone.utc).isoformat()
    state.runtime_registry.attach_host(
        "napping", _FakeHost("napping", idle_secs=60.0, can_freeze_reply={"allow": True, "wake_at": wake_at})
    )
    assert (await service.run_sweep_once(now_epoch=1000.0))["frozen"] == ["napping"]
    assert service.get_next_wake_at("napping") == wake_at

    _gain_llm_tool(service, "napping", plugin_dir)

    # Long before wake_at: a running plugin keeps its own schedule.
    assert (await service.run_sweep_once(now_epoch=1010.0))["woken"] == ["napping"]
    assert recorded_starts[0][1]["restore_state"] is True
    assert service.get_next_wake_at("napping") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "block",
    [
        pytest.param(
            lambda service, pid, _mp: state.runtime_registry.begin_stop(pid, manual=True), id="stopped_by_user"
        ),
        pytest.param(
            lambda _service, pid, mp: mp.setattr(
                "plugin.server.application.runtime.lazy_activation_service.get_autostart_pending_snapshot_status",
                lambda: (frozenset({pid}), True),
            ),
            id="not_approved",
        ),
        pytest.param(
            lambda _service, _pid, mp: mp.setattr(
                "plugin.server.application.plugins.consent_service.denied_plugin_ids", set
            ),
            id="consent_denied",
        ),
        pytest.param(lambda service, pid, _mp: _change_meta(service, pid, source="project"), id="workbench_project"),
        pytest.param(
            lambda service, pid, _mp: _change_meta(service, pid, runtime_auto_start=False), id="autostart_off"
        ),
        pytest.param(lambda service, pid, _mp: _change_meta(service, pid, runtime_enabled=False), id="disabled"),
        pytest.param(lambda service, pid, _mp: _change_meta(service, pid, runtime_load_state="failed"), id="broken"),
        pytest.param(
            lambda service, pid, _mp: _change_meta(service, pid, runtime_source_missing=True), id="source_missing"
        ),
        pytest.param(lambda _service, pid, _mp: state.mark_plugin_frozen(pid), id="frozen_by_user"),
    ],
)
async def test_plugin_that_may_not_autostart_stays_down_after_losing_standby(
    isolated_lazy_env, recorded_starts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, block: Any
) -> None:
    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "held_back", tmp_path)
    block(service, "held_back", monkeypatch)
    _gain_llm_tool(service, "held_back", plugin_dir)

    assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
    assert service.is_standby_sync("held_back") is False
    assert recorded_starts == []


@pytest.mark.asyncio
async def test_plugin_that_never_stood_by_is_not_started(
    isolated_lazy_env, recorded_starts, tmp_path: Path
) -> None:
    """Not running is not enough: an ordinary plugin that failed or was just installed stays as it is."""
    _store, service = isolated_lazy_env
    state.runtime_registry.register_plugin_meta("ordinary", _sample_meta("ordinary", activation="always"))
    # Auto-start turned off ended its standby, so turning it on again is only a preference.
    plugin_dir = _put_in_standby(service, "toggled", tmp_path)
    _change_meta(service, "toggled", runtime_auto_start=False)
    _gain_llm_tool(service, "toggled", plugin_dir)
    _change_meta(service, "toggled", runtime_auto_start=True)

    assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
    assert recorded_starts == []


@pytest.mark.asyncio
async def test_stopping_a_plugin_that_outgrew_standby_keeps_it_down(
    isolated_lazy_env, recorded_starts, tmp_path: Path
) -> None:
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "outgrown", tmp_path)
    _gain_llm_tool(service, "outgrown", plugin_dir)

    assert (await PluginLifecycleService().stop_plugin("outgrown"))["was_standby"] is True
    assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
    assert recorded_starts == []


@pytest.mark.asyncio
async def test_failed_start_after_losing_standby_is_not_retried(
    isolated_lazy_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like autostart at launch: one attempt, then the plugin is simply not running."""
    from plugin.server.domain.errors import ServerDomainError

    _store, service = isolated_lazy_env
    attempts: list[str] = []

    async def _refuse(_self: Any, plugin_id: str, *_args: Any, **_kwargs: Any) -> dict[str, object]:
        attempts.append(plugin_id)
        raise ServerDomainError(code="PLUGIN_PYTHON_DEPENDENCIES_PENDING", message="deps", status_code=400)

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _refuse,
    )
    plugin_dir = _put_in_standby(service, "needs_deps", tmp_path)
    _gain_llm_tool(service, "needs_deps", plugin_dir)

    for now in (1000.0, 1010.0):
        assert (await service.run_sweep_once(now_epoch=now))["woken"] == []
    assert attempts == ["needs_deps"]
    assert service.is_standby_sync("needs_deps") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("asked_by", ["sweep", "entry_call"])
async def test_unreadable_approvals_only_postpone_the_start(
    isolated_lazy_env, recorded_starts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked_by: str
) -> None:
    """Without the approvals nothing may start, but the plugin must stay marked asleep to be started later."""
    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "outgrown", tmp_path)
    _gain_llm_tool(service, "outgrown", plugin_dir)

    module = "plugin.server.application.runtime.lazy_activation_service"
    with monkeypatch.context() as patched:
        patched.setattr(f"{module}.get_autostart_pending_snapshot_status", lambda: (frozenset(), False))
        patched.setattr(f"{module}.is_autostart_approved", lambda _pid: False)
        if asked_by == "sweep":
            assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
        else:
            assert service.is_standby_sync("outgrown") is False
        assert recorded_starts == []

    assert (await service.run_sweep_once(now_epoch=1010.0))["woken"] == ["outgrown"]


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_before", ["approval_check", "switch_check"])
async def test_host_state_lost_just_before_the_start_does_not_use_up_the_attempt(
    isolated_lazy_env, recorded_starts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost_before: str
) -> None:
    """The start was refused, not tried: the plugin is started once the state can be read again.

    Approvals and the enabled / auto-start switches are read from the same file.
    """
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService
    from plugin.server.domain.errors import ServerDomainError

    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "outgrown", tmp_path)
    _gain_llm_tool(service, "outgrown", plugin_dir)
    readable = True
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service.get_autostart_pending_snapshot_status",
        lambda: (frozenset(), readable),
    )
    real_start = PluginLifecycleService.start_standby_plugin

    async def _lost_before_approval_check(self: Any, *args: Any, **kwargs: Any) -> dict[str, object]:
        nonlocal readable
        readable = False
        return await real_start(self, *args, **kwargs)

    async def _lost_before_switch_check(_self: Any, *_args: Any, **_kwargs: Any) -> dict[str, object]:
        nonlocal readable
        readable = False
        raise ServerDomainError(code="PLUGIN_DISABLED", message="Cannot confirm startup is enabled", status_code=400)

    with monkeypatch.context() as patched:
        if lost_before == "approval_check":
            patched.setattr(PluginLifecycleService, "start_standby_plugin", _lost_before_approval_check)
        else:
            patched.setattr(PluginLifecycleService, "_start_plugin_under_lock", _lost_before_switch_check)
        assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
    assert recorded_starts == []

    readable = True
    assert (await service.run_sweep_once(now_epoch=1010.0))["woken"] == ["outgrown"]


@pytest.mark.parametrize("asked_by", ["reconcile", "entry_call"])
def test_withdrawn_approval_ends_standby(
    isolated_lazy_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked_by: str
) -> None:
    _store, service = isolated_lazy_env
    _put_in_standby(service, "withdrawn", tmp_path)
    monkeypatch.setattr(
        "plugin.server.application.runtime.lazy_activation_service.get_autostart_pending_snapshot_status",
        lambda: (frozenset({"withdrawn"}), True),
    )
    if asked_by == "reconcile":
        service.reconcile_standby_states_sync()
    else:
        assert service.is_standby_sync("withdrawn") is False
    assert state.runtime_registry.get_lifecycle_state("withdrawn") is PluginLifecycleState.REGISTERED


@pytest.mark.asyncio
async def test_unreadable_policy_is_no_reason_to_start_a_sleeping_plugin(
    isolated_lazy_env, recorded_starts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manifest alone says "always" here; only the user's stored choice says on demand."""
    store, service = isolated_lazy_env
    store.set_assignment("chosen", target_mode="auto", activation_mode="on_demand")
    _put_in_standby(service, "chosen", tmp_path, activation="always")

    def _unreadable(**_kwargs: Any) -> Any:
        raise OSError("policy store busy")

    with monkeypatch.context() as patched:
        patched.setattr(store, "policy_snapshot", _unreadable)
        assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
    assert (await service.run_sweep_once(now_epoch=1010.0))["woken"] == []
    assert recorded_starts == []
    assert service.is_standby_sync("chosen") is True


@pytest.mark.asyncio
async def test_unreadable_source_is_no_reason_to_start_a_sleeping_plugin(
    isolated_lazy_env, recorded_starts, tmp_path: Path
) -> None:
    """It shows no new capability. One that is known counts, whatever else cannot be read."""
    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "half_written", tmp_path)
    (plugin_dir / "extra.py").write_text("def broken(:\n", encoding="utf-8")
    assert (await service.run_sweep_once(now_epoch=1000.0))["woken"] == []
    assert service.is_standby_sync("half_written") is True

    _gain_llm_tool(service, "half_written", plugin_dir)
    assert (await service.run_sweep_once(now_epoch=1010.0))["woken"] == ["half_written"]
    assert [pid for pid, _kwargs in recorded_starts] == ["half_written"]


@pytest.mark.asyncio
async def test_stopping_the_service_does_not_wait_for_a_start_under_way(
    isolated_lazy_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Server shutdown stops this service first and has one budget for everything after it."""
    _store, service = isolated_lazy_env
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _slow_start(_self: Any, plugin_id: str, *_args: Any, **_kwargs: Any) -> dict[str, object]:
        entered.set()
        await release.wait()
        finished.set()
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _slow_start,
    )
    plugin_dir = _put_in_standby(service, "outgrown", tmp_path)
    _gain_llm_tool(service, "outgrown", plugin_dir)
    service._sweep_task = asyncio.create_task(service.run_sweep_once(now_epoch=1000.0))
    await asyncio.wait_for(entered.wait(), 10)
    stopping = asyncio.create_task(service.stop())
    # Not wait_for: cancelling a stop that is draining the start would hang here.
    await asyncio.wait({stopping}, timeout=2)
    stopped_first = stopping.done()
    release.set()
    await stopping
    # The start itself is not cut off half-way.
    await asyncio.wait_for(finished.wait(), 10)
    assert stopped_first


@pytest.mark.asyncio
async def test_start_after_losing_standby_rechecks_under_the_operation_lock(
    isolated_lazy_env, recorded_starts, tmp_path: Path
) -> None:
    """An upgrade that rolls back while the sweep waits leaves the old version in standby."""
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock

    _store, service = isolated_lazy_env
    plugin_dir = _put_in_standby(service, "upgrading", tmp_path)
    async with plugin_operation_lock.hold():
        _gain_llm_tool(service, "upgrading", plugin_dir)
        sweep = asyncio.create_task(service.run_sweep_once(now_epoch=1000.0))
        await _until_queued_for_the_operation_lock(1)
        (plugin_dir / "__init__.py").write_text("class Restored:\n    pass\n", encoding="utf-8")

    assert (await sweep)["woken"] == []
    assert recorded_starts == []
    assert service.is_standby_sync("upgrading") is True


@pytest.mark.asyncio
async def test_nothing_gets_between_the_recheck_and_the_start(
    isolated_lazy_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user who makes the plugin on demand again is answered before or after the start, not in between."""
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock

    _store, service = isolated_lazy_env
    order: list[str] = []

    async def _start(_self: Any, plugin_id: str, *_args: Any, **_kwargs: Any) -> dict[str, object]:
        order.append("start")
        state.runtime_registry.attach_host(plugin_id, _FakeHost(plugin_id))
        return {"success": True, "plugin_id": plugin_id}

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _start,
    )
    _put_in_standby(service, "switched", tmp_path)
    _change_meta(service, "switched", runtime_activation="always")

    async def _make_on_demand_again() -> None:
        async with plugin_operation_lock.hold():
            order.append("on demand")
            _change_meta(service, "switched", runtime_activation="on_demand")

    async with plugin_operation_lock.hold():
        sweep = asyncio.create_task(service.run_sweep_once(now_epoch=1000.0))
        await _until_queued_for_the_operation_lock(1)
        change = asyncio.create_task(_make_on_demand_again())
        await _until_queued_for_the_operation_lock(2)
    await asyncio.gather(sweep, change)

    assert order == ["start", "on demand"]


@pytest.mark.asyncio
async def test_unknown_schema_rejects_standby_and_trigger_wakes_before_redacting(
    isolated_lazy_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin._types.events import EventHandler, EventMeta
    from plugin.core.packaged_metadata import PLACEHOLDER_INPUT_SCHEMA
    from plugin.server.application.runtime import lazy_activation_service as lazy_mod

    _store, service = isolated_lazy_env

    # 1. Entry preview with PLACEHOLDER_INPUT_SCHEMA (no ``properties``) must be
    # disqualified from standby and start eagerly during autostart discovery.
    placeholder_meta = _sample_meta("placeholder_lazy", activation="on_demand")
    placeholder_meta["entries_preview"][0]["input_schema"] = dict(PLACEHOLDER_INPUT_SCHEMA)
    mixed_meta = _sample_meta("mixed_lazy", activation="on_demand")
    mixed_meta["entries_preview"].append(
        {
            "id": "second",
            "name": "Second",
            "event_key": "mixed_lazy.second",
            "input_schema": dict(PLACEHOLDER_INPUT_SCHEMA),
        }
    )
    missing_schema_meta = _sample_meta("missing_schema_lazy", activation="on_demand")
    missing_schema_meta["entries_preview"][0].pop("input_schema", None)
    concrete_empty_meta = _sample_meta("concrete_empty_lazy", activation="on_demand")

    for pid, meta in (
        ("placeholder_lazy", placeholder_meta),
        ("mixed_lazy", mixed_meta),
        ("missing_schema_lazy", missing_schema_meta),
    ):
        assert "unknown_input_schema" in lazy_mod.detect_standby_blocking_capabilities(pid, meta)
        assert service.is_standby_for_meta(pid, meta) is False
        tel = service.get_plugin_telemetry(pid, meta)
        assert tel["standby"] is False
        assert "unknown_input_schema" in tel["standby_blocked_reasons"]

    assert "unknown_input_schema" not in lazy_mod.detect_standby_blocking_capabilities(
        "concrete_empty_lazy", concrete_empty_meta
    )
    assert service.is_standby_for_meta("concrete_empty_lazy", concrete_empty_meta) is True

    with state.acquire_plugins_write_lock():
        state.plugins["placeholder_lazy"] = placeholder_meta
        state.plugins["concrete_empty_lazy"] = concrete_empty_meta
    autostart_ids = set(registry_service._get_autostart_plugin_ids_sync())
    assert "placeholder_lazy" in autostart_ids
    assert "concrete_empty_lazy" not in autostart_ids

    # 2. Standby wake in trigger_plugin() must happen BEFORE redacting and recording
    # the trigger event so live ``writeOnly`` / ``x-sensitive`` schemas are applied
    # even when pre-wake metadata lacked those markers.
    stale_meta = _sample_meta("wake_redact_lazy", activation="on_demand")
    stale_meta["entries_preview"][0]["input_schema"] = {
        "type": "object",
        "properties": {
            "opaque_payload": {"type": "string"},
            "custom_note": {"type": "string"},
            "visible_label": {"type": "string"},
        },
    }
    with state.acquire_plugins_write_lock():
        state.plugins["wake_redact_lazy"] = stale_meta
    state.invalidate_snapshot_cache()

    order: list[str] = []
    recorded_events: list[dict[str, object]] = []
    received_by_host: list[dict[str, object]] = []

    class _CapturingHost(_FakeHost):
        async def trigger(
            self,
            entry_id: str,
            args: dict[str, Any],
            timeout: float | None = None,
        ) -> dict[str, Any]:
            del timeout
            order.append("execute")
            received_by_host.append(dict(args))
            return {"success": True, "data": {"entry_id": entry_id}}

    async def _wake_and_install_live_schema(
        _self: Any,
        plugin_id: str,
        restore_state: bool = False,
        *,
        refresh_registry: bool = True,
        **_kwargs: Any,
    ) -> dict[str, object]:
        del restore_state, refresh_registry
        order.append("wake")
        live_schema = {
            "type": "object",
            "properties": {
                "opaque_payload": {"type": "string", "writeOnly": True},
                "custom_note": {"type": "string", "x-sensitive": True},
                "visible_label": {"type": "string"},
            },
        }
        with state.acquire_event_handlers_write_lock():
            state.event_handlers[f"{plugin_id}.ping"] = EventHandler(
                meta=EventMeta(
                    event_type="plugin_entry",
                    id="ping",
                    name="Ping",
                    input_schema=live_schema,
                ),
                handler=lambda **_kw: None,
            )
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[plugin_id] = _CapturingHost(plugin_id)
        return {"success": True, "plugin_id": plugin_id}

    orig_enqueue = trigger_service._enqueue_trigger_event

    def _spy_enqueue(event: dict[str, object]) -> None:
        order.append("record")
        recorded_events.append(dict(event))
        orig_enqueue(event)

    monkeypatch.setattr(
        "plugin.server.application.plugins.lifecycle_service.PluginLifecycleService._start_plugin_under_lock",
        _wake_and_install_live_schema,
    )
    monkeypatch.setattr(trigger_service, "_enqueue_trigger_event", _spy_enqueue)

    raw_args: dict[str, object] = {
        "opaque_payload": "non-heuristic-writeonly-secret",
        "custom_note": "non-heuristic-xsensitive-secret",
        "visible_label": "ok-to-show",
    }
    res = await trigger_service.trigger_plugin(
        plugin_id="wake_redact_lazy",
        entry_id="ping",
        args=raw_args,
    )
    assert res.success is True
    assert order == ["wake", "record", "execute"]
    assert received_by_host == [raw_args]
    assert len(recorded_events) == 1
    assert recorded_events[0]["args"] == {
        "opaque_payload": "<redacted>",
        "custom_note": "<redacted>",
        "visible_label": "ok-to-show",
    }
    assert res.args == recorded_events[0]["args"]
    with state._bus_store_lock:
        bus_events = list(state._event_store)
    assert len(bus_events) == 1
    assert bus_events[0]["args"] == recorded_events[0]["args"]

    # 3. Even when a plugin with PLACEHOLDER_INPUT_SCHEMA cannot be woken (stopped or
    # wake failure), trigger_plugin() must fail closed and redact all arguments before
    # writing any event record or returning TriggerResult.args.
    recorded_events.clear()
    fail_res = await trigger_service.trigger_plugin(
        plugin_id="placeholder_lazy",
        entry_id="ping",
        args={
            "opaque_payload": "must-not-leak-on-stopped-placeholder",
            "visible_label": "also-redacted-when-unknown",
        },
    )
    assert fail_res.success is False
    assert len(recorded_events) == 1
    assert recorded_events[0]["args"] == {
        "opaque_payload": "<redacted>",
        "visible_label": "<redacted>",
    }
    assert fail_res.args == recorded_events[0]["args"]
    with state._bus_store_lock:
        bus_events_after = list(state._event_store)
    assert len(bus_events_after) == 2
    assert bus_events_after[-1]["args"] == recorded_events[0]["args"]





