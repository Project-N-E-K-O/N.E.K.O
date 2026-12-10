from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from plugin.server.application.plugins import hot_reload_service as module
from plugin.server.application.plugins.operation_lock import plugin_operation_lock
from plugin.server.domain.errors import ServerDomainError


pytestmark = pytest.mark.plugin_unit


class _FakeLifecycleService:
    def __init__(self, use_real_lock: bool = False) -> None:
        self.reload_calls: list[str] = []
        self.reload_kwargs: list[dict[str, object]] = []
        self._use_real_lock = use_real_lock

    async def reload_plugin(
        self, plugin_id: str, *, only_if_running: bool = False, skip_in_development: bool = False
    ) -> dict[str, object]:
        self.reload_kwargs.append(
            {"only_if_running": only_if_running, "skip_in_development": skip_in_development}
        )
        if self._use_real_lock:
            # Simulate real reload_plugin, decorated with @serialized_plugin_operation and acquiring
            # the operation lock internally. Without this, the watcher's bounded_operation_wait budget
            # cannot take effect and busy is never raised.
            async with plugin_operation_lock.hold():
                self.reload_calls.append(plugin_id)
        else:
            self.reload_calls.append(plugin_id)
        return {"success": True, "plugin_id": plugin_id}


def _write_plugin_source(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                'id = "demo"',
                'name = "Demo"',
                'version = "0.1.0"',
                'type = "plugin"',
                'entry = "demo:DemoPlugin"',
            ]
        ),
        encoding="utf-8",
    )
    (root / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")


def _make_service(
    tmp_path: Path,
    lifecycle: _FakeLifecycleService,
    monkeypatch: pytest.MonkeyPatch,
    *,
    running: bool = True,
) -> module.PluginHotReloadService:
    source_dir = tmp_path / "demo"
    _write_plugin_source(source_dir)
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD", True)
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD_INTERVAL", 0.05)
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD_DEBOUNCE", 0.1)
    monkeypatch.setattr(module, "plugin_is_running_sync", lambda plugin_id: running)
    monkeypatch.setattr(module, "_project_lease_busy_sync", lambda plugin_id: False)
    service = module.PluginHotReloadService(lifecycle_service=lifecycle)
    monkeypatch.setattr(
        service,
        "_collect_targets_sync",
        lambda: [
            module._WatchTarget(plugin_id="demo", root=source_dir)
        ],
    )
    return service


async def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


async def _stop(service: module.PluginHotReloadService) -> None:
    await service.stop(timeout=1.0)


async def test_start_is_noop_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD", False)
    service = module.PluginHotReloadService(lifecycle_service=_FakeLifecycleService())
    assert service.start() is False
    assert service.is_running is False
    await _stop(service)


async def test_change_triggers_reload_after_debounce(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _FakeLifecycleService()
    service = _make_service(tmp_path, lifecycle, monkeypatch)
    source_dir = tmp_path / "demo"

    assert service.start() is True
    try:
        # Establish the baseline: the first scan records signatures without triggering reload.
        assert await _wait_for(lambda: bool(service._signatures))
        assert lifecycle.reload_calls == []

        (source_dir / "__init__.py").write_text(
            "VALUE = 2  # changed\n", encoding="utf-8"
        )
        assert await _wait_for(lambda: lifecycle.reload_calls == ["demo"])
        # The watcher must pass only_if_running=True, required by the locked recheck.
        assert lifecycle.reload_kwargs == [{"only_if_running": True, "skip_in_development": True}]
    finally:
        await _stop(service)
    assert not service.is_running


async def test_first_scan_does_not_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _FakeLifecycleService()
    service = _make_service(tmp_path, lifecycle, monkeypatch)
    assert service.start() is True
    try:
        await asyncio.sleep(0.4)
        assert lifecycle.reload_calls == []
    finally:
        await _stop(service)


async def test_syntax_error_blocks_reload_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _FakeLifecycleService()
    service = _make_service(tmp_path, lifecycle, monkeypatch)
    source_dir = tmp_path / "demo"

    assert service.start() is True
    try:
        assert await _wait_for(lambda: bool(service._signatures))
        (source_dir / "__init__.py").write_text(
            "def broken(:\n    pass\n", encoding="utf-8"
        )
        await asyncio.sleep(0.5)
        assert lifecycle.reload_calls == []

        (source_dir / "__init__.py").write_text(
            "VALUE = 3  # fixed\n", encoding="utf-8"
        )
        assert await _wait_for(lambda: lifecycle.reload_calls == ["demo"])
    finally:
        await _stop(service)


async def test_broken_manifest_blocks_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _FakeLifecycleService()
    service = _make_service(tmp_path, lifecycle, monkeypatch)
    source_dir = tmp_path / "demo"

    assert service.start() is True
    try:
        assert await _wait_for(lambda: bool(service._signatures))
        (source_dir / "plugin.toml").write_text(
            "[plugin\nbroken toml", encoding="utf-8"
        )
        await asyncio.sleep(0.5)
        assert lifecycle.reload_calls == []
    finally:
        await _stop(service)


async def test_stopped_plugin_is_not_started_by_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _FakeLifecycleService()
    service = _make_service(tmp_path, lifecycle, monkeypatch, running=False)
    source_dir = tmp_path / "demo"

    assert service.start() is True
    try:
        assert await _wait_for(lambda: bool(service._signatures))
        (source_dir / "__init__.py").write_text(
            "VALUE = 4  # changed\n", encoding="utf-8"
        )
        await asyncio.sleep(0.5)
        assert lifecycle.reload_calls == []
    finally:
        await _stop(service)


async def test_reload_only_if_running_leaves_a_stopped_plugin_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Locked recheck (review #3): if the user stops a plugin after the watcher's unlocked
    check but before lock acquisition, reload_plugin(only_if_running=True) must not restart it or persist
    autostart intent, exactly as the trilingual documentation promises."""
    from plugin.server.application.plugins import lifecycle_service as lifecycle_module
    from plugin.server.application.plugins.lifecycle_service import (
        PluginLifecycleService,
    )

    started: list[dict[str, object]] = []

    async def fake_start(
        self: object,
        plugin_id: str,
        *args: object,
        **kwargs: object,
    ) -> dict[str, object]:
        started.append({"plugin_id": plugin_id, "kwargs": kwargs})
        return {"success": True}

    monkeypatch.setattr(
        lifecycle_module, "_plugin_is_running_sync", lambda plugin_id: False
    )
    monkeypatch.setattr(PluginLifecycleService, "start_plugin", fake_start)
    service = PluginLifecycleService()

    result = await service.reload_plugin(
        "hot-reload-stopped-probe", only_if_running=True
    )
    assert started == []
    assert result["skipped"] is True

    # Manual buttons retain default behavior: reload starts stopped plugins with user intent,
    # clearing pending approval (see test_plugin_install_autostart_gate).
    result = await service.reload_plugin("hot-reload-stopped-probe")
    assert started == [
        {
            "plugin_id": "hot-reload-stopped-probe",
            "kwargs": {"persist_user_intent": True},
        }
    ]


async def test_start_and_host_registration_are_rejected_while_shutting_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shutdown latch (review #2): once set, start_plugin fails fast; a registration-critical-section
    recheck closes the window where the latch is set after entry checks, preventing asyncio.shield-protected
    in-flight reloads from registering orphan hosts nobody stops."""
    from plugin.core.state import state
    from plugin.server.application.plugins import lifecycle_service as lifecycle_module
    from plugin.server.application.plugins.lifecycle_service import (
        PluginLifecycleService,
    )

    monkeypatch.setattr(lifecycle_module, "_operations_shutting_down", True)

    with pytest.raises(ServerDomainError) as error:
        await PluginLifecycleService().start_plugin("hot-reload-latch-probe")
    assert error.value.code == "PLUGIN_OPERATION_SHUTTING_DOWN"

    with pytest.raises(ServerDomainError) as error:
        await asyncio.to_thread(
            lifecycle_module._register_or_replace_host_sync,
            "hot-reload-latch-probe",
            object(),
        )
    assert error.value.code == "PLUGIN_OPERATION_SHUTTING_DOWN"
    assert "hot-reload-latch-probe" not in state.plugin_hosts


async def test_busy_reload_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real-lock case: while a user operation holds the lock, the watcher receives busy within its debounce budget
    and defers, then retries automatically on later ticks after release (following the operation-lock tests'
    bounded_operation_wait pattern but exercising the full watcher loop)."""
    lifecycle = _FakeLifecycleService(use_real_lock=True)
    service = _make_service(tmp_path, lifecycle, monkeypatch)
    source_dir = tmp_path / "demo"

    # The main test task holds the lock first to simulate another ongoing plugin operation.
    release = asyncio.Event()
    entered = asyncio.Event()

    async def hold_lock() -> None:
        async with plugin_operation_lock.hold():
            entered.set()
            await release.wait()

    holder = asyncio.create_task(hold_lock())
    await asyncio.wait_for(entered.wait(), 3)
    try:
        assert service.start() is True
        assert await _wait_for(lambda: bool(service._signatures))
        (source_dir / "__init__.py").write_text(
            "VALUE = 5  # changed\n", encoding="utf-8"
        )
        # The debounce deadline first expires, starting the first attempt; pending then moves into the future, proving
        # PluginOperationBusy was actually reached. The old unbounded-lock implementation leaves
        # the deadline in the past.
        assert await _wait_for(
            lambda: service._pending.get("demo", float("inf")) <= time.monotonic()
        )
        assert await _wait_for(
            lambda: service._pending.get("demo", 0.0) > time.monotonic()
        )
        assert lifecycle.reload_calls == []
        assert service.is_running

        release.set()
        await asyncio.wait_for(holder, 3)
        # The watcher retries the deferred round successfully without another external trigger.
        assert await _wait_for(lambda: lifecycle.reload_calls == ["demo"])
    finally:
        release.set()
        try:
            await asyncio.wait_for(holder, 1)
        except asyncio.TimeoutError:  # pragma: no cover - Already-completed fast path.
            pass
        await _stop(service)


async def test_stop_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path, _FakeLifecycleService(), monkeypatch)
    await _stop(service)  # Stopping before startup is allowed.
    assert service.start() is True
    await _stop(service)
    await _stop(service)
    assert not service.is_running


async def test_restart_drain_has_deadline_and_retains_old_task() -> None:
    service = module.PluginHotReloadService(_FakeLifecycleService())
    service._stop_event = asyncio.Event()
    service._stop_event.set()
    release = asyncio.Event()
    task = asyncio.create_task(release.wait())
    service._task = task
    try:
        with pytest.raises(RuntimeError, match="retry server startup"):
            await asyncio.wait_for(service.wait_for_stopped(timeout=0.01), 0.5)
        assert service._task is task
        assert not task.done()
        release.set()
        await service.wait_for_stopped(timeout=0.5)
        assert task.done()
    finally:
        release.set()
        await task


async def test_restart_drain_allows_reload_longer_than_shutdown_wait(monkeypatch) -> None:
    service = module.PluginHotReloadService(_FakeLifecycleService())
    service._stop_event = asyncio.Event()
    service._stop_event.set()
    release = asyncio.Event()
    old_task = asyncio.create_task(release.wait())
    service._task = old_task
    deadlines = []
    original_wait = asyncio.wait

    async def observe_wait(tasks, *, timeout, **kwargs):
        deadlines.append(timeout)
        # Scale the normal stop budget down for a fast behavioral test.
        await asyncio.sleep(0.03)
        release.set()
        return await original_wait(tasks, timeout=timeout, **kwargs)

    monkeypatch.setattr(module, "_STOP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(module.asyncio, "wait", observe_wait)
    try:
        await service.wait_for_stopped()
        assert old_task.done()
        # Waited in recheck slices against the restart budget, not the shutdown one.
        assert deadlines == [module._DRAIN_RECHECK_SECONDS]
        budget = service._restart_drain_budget(None)
        assert budget == module._RESTART_DRAIN_SECONDS
        assert budget > module.PLUGIN_STARTUP_TIMEOUT
        assert budget > module._STOP_TIMEOUT_SECONDS
    finally:
        release.set()
        await old_task


async def test_stop_timeout_keeps_task_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()

    class _HangingLifecycle:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def reload_plugin(
            self, plugin_id: str, *, only_if_running: bool = False, skip_in_development: bool = False
        ) -> dict[str, object]:
            # Simulate an in-flight reload shielded from cancellation by the operation lock: cancel
            # cannot stop it; it swallows cancellation and keeps waiting until release is set.
            self.started.set()
            while not release.is_set():
                try:
                    await asyncio.shield(release.wait())
                except asyncio.CancelledError:
                    continue
            return {"success": True, "plugin_id": plugin_id}

    hang = _HangingLifecycle()
    service = _make_service(tmp_path, hang, monkeypatch)
    source_dir = tmp_path / "demo"
    assert service.start() is True
    try:
        assert await _wait_for(lambda: bool(service._signatures))
        (source_dir / "__init__.py").write_text("VALUE = 2\n", encoding="utf-8")
        assert await _wait_for(lambda: hang.started.is_set())

        # If timeout cannot stop it, retain the task reference; otherwise start() misses the live
        # watcher and creates another, letting both write _signatures concurrently.
        await service.stop(timeout=0.01)
        assert service.is_running is True

        old_task = service._task
        # Restart is deferred until the old generation exits.
        assert service.start() is True
        assert service._task is old_task
        assert service.is_running is True
        release.set()
        assert await _wait_for(lambda: service._task is not None and service._task is not old_task)
        assert service.is_running
    finally:
        release.set()
        await _stop(service)
    assert not service.is_running


async def test_failed_event_carries_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FailingLifecycle:
        async def reload_plugin(
            self, plugin_id: str, *, only_if_running: bool = False, skip_in_development: bool = False
        ) -> dict[str, object]:
            raise ServerDomainError(
                code="PLUGIN_START_FAILED", message="boom", status_code=500
            )

    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        module, "emit_lifecycle_event", lambda payload: events.append(payload)
    )
    service = _make_service(tmp_path, _FailingLifecycle(), monkeypatch)
    source_dir = tmp_path / "demo"
    assert service.start() is True
    try:
        assert await _wait_for(lambda: bool(service._signatures))
        (source_dir / "__init__.py").write_text("VALUE = 2\n", encoding="utf-8")
        assert await _wait_for(
            lambda: any(e["type"] == "plugin_hot_reload_failed" for e in events)
        )
    finally:
        await _stop(service)
    failed = next(e for e in events if e["type"] == "plugin_hot_reload_failed")
    # reason lets the frontend distinguish failure types without matching log timestamps.
    assert failed["reason"] == "PLUGIN_START_FAILED"


async def test_restart_rebaselines_without_spurious_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _FakeLifecycleService()
    service = _make_service(tmp_path, lifecycle, monkeypatch)
    source_dir = tmp_path / "demo"

    assert service.start() is True
    assert await _wait_for(lambda: bool(service._signatures))
    await _stop(service)

    # Changes while stopped: restarting establishes a baseline only, without reload.
    (source_dir / "__init__.py").write_text(
        "VALUE = 6  # changed while down\n", encoding="utf-8"
    )
    assert service.start() is True
    try:
        await asyncio.sleep(0.4)
        assert lifecycle.reload_calls == []
        assert await _wait_for(lambda: bool(service._signatures))
    finally:
        await _stop(service)


def test_signature_tracks_python_and_manifest_only(tmp_path: Path) -> None:
    source_dir = tmp_path / "demo"
    _write_plugin_source(source_dir)
    (source_dir / "asset.png").write_bytes(b"png")
    cache_dir = source_dir / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "demo.cpython-311.pyc").write_bytes(b"pyc")

    signature = module._signature_sync(source_dir)
    assert set(signature.keys()) == {"plugin.toml", "__init__.py"}


def test_signature_ignores_dependency_sync_work_dirs(tmp_path: Path) -> None:
    # A running `neko-plugin sync` must not trigger reloads of the plugin.
    source_dir = tmp_path / "demo"
    _write_plugin_source(source_dir)
    for name in (".vendor.staging-0a1b2c3d", ".vendor.backup-0a1b2c3d"):
        (source_dir / name / "pkg").mkdir(parents=True)
        (source_dir / name / "pkg" / "mod.py").write_text("x = 1", encoding="utf-8")
    # A plugin's own look-alike directory is still source.
    (source_dir / ".vendor.staging-assets").mkdir()
    (source_dir / ".vendor.staging-assets" / "own.py").write_text("x = 1", encoding="utf-8")

    signature = module._signature_sync(source_dir)
    assert set(signature.keys()) == {"plugin.toml", "__init__.py", ".vendor.staging-assets/own.py"}


def test_preflight_compile_sync(tmp_path: Path) -> None:
    source_dir = tmp_path / "good"
    _write_plugin_source(source_dir)
    assert module._preflight_compile_sync(source_dir) is None

    broken = tmp_path / "broken"
    _write_plugin_source(broken)
    (broken / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    error = module._preflight_compile_sync(broken)
    assert error is not None and "bad.py" in error

    bad_manifest = tmp_path / "bad_manifest"
    _write_plugin_source(bad_manifest)
    (bad_manifest / "plugin.toml").write_text("[plugin\n", encoding="utf-8")
    error = module._preflight_compile_sync(bad_manifest)
    assert error is not None and "plugin.toml" in error


@pytest.mark.parametrize("entry", ["missing_colon", "plugins.other:DemoPlugin"])
def test_invalid_entry_is_rejected_before_stopping(tmp_path: Path, entry: str) -> None:
    source = tmp_path / "demo"
    _write_plugin_source(source)
    manifest = source / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("demo:DemoPlugin", entry))
    assert module._preflight_compile_sync(source) is not None


def test_registered_metadata_locates_running_sources(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "different-directory"
    _write_plugin_source(source)
    monkeypatch.setattr(module.state, "plugins", {
        "demo_1": {"config_path": str(source / "plugin.toml")},
        "stopped": {"config_path": str(source / "plugin.toml")},
    })
    monkeypatch.setattr(module, "plugin_is_running_sync", lambda pid: pid == "demo_1")
    service = module.PluginHotReloadService(_FakeLifecycleService())
    targets = service._collect_targets_sync()
    assert [(t.plugin_id, t.root) for t in targets] == [("demo_1", source)]


async def test_locked_skip_emits_skipped_event(tmp_path: Path, monkeypatch) -> None:
    class SkippingLifecycle:
        async def reload_plugin(self, *args, **kwargs):
            return {"success": True, "skipped": True}

    events = []
    monkeypatch.setattr(module, "emit_lifecycle_event", events.append)
    service = _make_service(tmp_path, SkippingLifecycle(), monkeypatch)
    await service._reload_target(module._WatchTarget("demo", tmp_path / "demo"))
    assert events[-1]["type"] == "plugin_hot_reload_skipped"
    assert events[-1]["reason"] == "not_running"
    assert "demo" not in service._pending


async def test_zero_debounce_busy_retry_has_backoff(tmp_path: Path, monkeypatch) -> None:
    from plugin.server.application.plugins.operation_lock import PluginOperationBusy

    class BusyLifecycle:
        async def reload_plugin(self, *args, **kwargs):
            raise PluginOperationBusy("busy")

    service = _make_service(tmp_path, BusyLifecycle(), monkeypatch)
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD_DEBOUNCE", 0)
    before = time.monotonic()
    await service._reload_target(module._WatchTarget("demo", tmp_path / "demo"))
    assert service._pending["demo"] >= before + module._BUSY_RETRY_SECONDS


async def test_project_lease_busy_defers_and_retries_after_release(tmp_path: Path, monkeypatch) -> None:
    # A build or dependency sync holding the project's lease rejects the
    # reload with a 409 domain error; the watcher's signature has already
    # moved on, so the reload must stay pending and run once it is released.
    leased = {"value": True}
    reloads = []

    class LeasedLifecycle:
        async def reload_plugin(self, plugin_id, **kwargs):
            reloads.append(plugin_id)
            if leased["value"]:
                raise ServerDomainError(
                    code="PLUGIN_OPERATION_BUSY", message="project busy", status_code=409
                )
            return {"success": True}

    events = []
    monkeypatch.setattr(module, "emit_lifecycle_event", events.append)
    service = _make_service(tmp_path, LeasedLifecycle(), monkeypatch)
    target = module._WatchTarget("demo", tmp_path / "demo")
    service._pending["demo"] = 0.0
    before = time.monotonic()
    await service._reload_target(target)
    assert service._pending["demo"] >= before + module._BUSY_RETRY_SECONDS
    assert all(event["type"] != "plugin_hot_reload_failed" for event in events)

    leased["value"] = False
    await service._reload_target(target)
    assert reloads == ["demo", "demo"]
    assert "demo" not in service._pending
    assert all(event["type"] != "plugin_hot_reload_failed" for event in events)


async def test_held_project_lease_defers_before_preflight(tmp_path: Path, monkeypatch) -> None:
    # While a long build or dependency task holds the lease, each retry must
    # not recompile the source, log "triggered" or emit an event.
    class UnreachedLifecycle:
        async def reload_plugin(self, *args, **kwargs):
            pytest.fail("reload_plugin must not run while the lease is held")

    events = []
    monkeypatch.setattr(module, "emit_lifecycle_event", events.append)
    service = _make_service(tmp_path, UnreachedLifecycle(), monkeypatch)
    monkeypatch.setattr(module, "_project_lease_busy_sync", lambda plugin_id: True)
    monkeypatch.setattr(
        module, "_preflight_compile_sync", lambda root: pytest.fail("preflight must not run")
    )
    service._pending["demo"] = 0.0
    before = time.monotonic()
    await service._reload_target(module._WatchTarget("demo", tmp_path / "demo"))
    assert service._pending["demo"] >= before + module._BUSY_RETRY_SECONDS
    assert events == []


def test_lease_probe_reports_only_a_busy_project(monkeypatch) -> None:
    from plugin.server.application import plugin_project_commands as commands

    def raising(code):
        def check(plugin_id):
            raise ServerDomainError(code=code, message="x", status_code=409)
        return check

    monkeypatch.setattr(commands, "require_plugin_project_available", raising("PLUGIN_OPERATION_BUSY"))
    assert module._project_lease_busy_sync("demo") is True
    monkeypatch.setattr(commands, "require_plugin_project_available", raising("PROJECT_STORE_UNREADABLE"))
    assert module._project_lease_busy_sync("demo") is False
    monkeypatch.setattr(commands, "require_plugin_project_available", lambda plugin_id: None)
    assert module._project_lease_busy_sync("demo") is False

    def unreadable_lease(plugin_id):
        raise PermissionError("lease file")

    monkeypatch.setattr(commands, "require_plugin_project_available", unreadable_lease)
    assert module._project_lease_busy_sync("demo") is False


async def test_other_domain_errors_still_fail_the_hot_reload(tmp_path: Path, monkeypatch) -> None:
    class FailingLifecycle:
        async def reload_plugin(self, *args, **kwargs):
            raise ServerDomainError(code="PLUGIN_START_FAILED", message="bad", status_code=500)

    events = []
    monkeypatch.setattr(module, "emit_lifecycle_event", events.append)
    service = _make_service(tmp_path, FailingLifecycle(), monkeypatch)
    service._pending["demo"] = 0.0
    await service._reload_target(module._WatchTarget("demo", tmp_path / "demo"))
    assert "demo" not in service._pending
    assert events[-1]["type"] == "plugin_hot_reload_failed"
    assert events[-1]["reason"] == "PLUGIN_START_FAILED"


async def test_runtime_failure_recovers_without_persisting_intent(tmp_path: Path, monkeypatch) -> None:
    from plugin.server.application.plugins import lifecycle_service as lifecycle

    monkeypatch.setattr(lifecycle, "_hot_reload_failed", set())
    monkeypatch.setattr(lifecycle, "_operations_shutting_down", False)
    running = {"value": True}
    starts = []

    async def stop(self, pid, **kwargs):
        running["value"] = False
        return {"success": True}

    async def start(self, pid, **kwargs):
        starts.append(kwargs)
        if len(starts) == 1:
            raise ServerDomainError(code="PLUGIN_START_FAILED", message="bad import", status_code=500)
        running["value"] = True
        return {"success": True}

    monkeypatch.setattr(lifecycle, "_plugin_is_running_sync", lambda pid: running["value"])
    monkeypatch.setattr(lifecycle.PluginLifecycleService, "stop_plugin", stop)
    monkeypatch.setattr(lifecycle.PluginLifecycleService, "start_plugin", start)
    service = _make_service(tmp_path, lifecycle.PluginLifecycleService(), monkeypatch)
    monkeypatch.setattr(module, "plugin_is_running_sync", lambda pid: running["value"])
    service.start()
    try:
        assert await _wait_for(lambda: bool(service._signatures))
        (tmp_path / "demo" / "__init__.py").write_text("import reqests\n")
        assert await _wait_for(lambda: lifecycle.plugin_needs_hot_reload_recovery("demo"))
        assert not running["value"]
        await asyncio.sleep(0.2)
        assert len(starts) == 1  # No retry until another source edit.
        (tmp_path / "demo" / "__init__.py").write_text("VALUE = 123\n")
        assert await _wait_for(lambda: running["value"])
        assert starts == [{"persist_user_intent": False}] * 2
        assert not lifecycle.plugin_needs_hot_reload_recovery("demo")
    finally:
        await _stop(service)


async def test_manual_stop_revokes_recovery_even_without_host(monkeypatch) -> None:
    from plugin.server.application.plugins import lifecycle_service as lifecycle

    monkeypatch.setattr(lifecycle, "_hot_reload_failed", {"demo"})
    monkeypatch.setattr(lifecycle, "_get_plugin_host_sync", lambda pid: None)
    monkeypatch.setattr(lifecycle, "_plugin_is_running_sync", lambda pid: False)
    service = lifecycle.PluginLifecycleService()
    with pytest.raises(ServerDomainError):
        await service.stop_plugin("demo")
    assert not lifecycle.plugin_needs_hot_reload_recovery("demo")
    assert (await service.reload_plugin("demo", only_if_running=True))["skipped"]


def test_preflight_skips_non_plugin_directories_and_reports_compile_errors(tmp_path: Path) -> None:
    source = tmp_path / "demo"
    _write_plugin_source(source)
    for excluded in ("node_modules", "vendor"):
        (source / excluded).mkdir()
        (source / excluded / "tool.py").write_text("print 'py2'\n", encoding="utf-8")
    assert module._preflight_compile_sync(source) is None

    (source / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    error = module._preflight_compile_sync(source)
    assert error is not None and "bad.py" in error
    # A source error is not a manifest error.
    assert not error.startswith("plugin.toml")


def test_preflight_contains_unexpected_validation_errors(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "demo"
    _write_plugin_source(source)

    def explode(*_args):
        raise RuntimeError("validator bug")

    monkeypatch.setattr(module, "preflight_source", explode)
    assert module._preflight_compile_sync(source) == "RuntimeError: validator bug"


async def test_tick_drops_due_entry_when_reload_attempt_raises(tmp_path: Path, monkeypatch) -> None:
    service = _make_service(tmp_path, _FakeLifecycleService(), monkeypatch)
    other_root = tmp_path / "other"
    _write_plugin_source(other_root)
    targets = [
        module._WatchTarget("demo", tmp_path / "demo"),
        module._WatchTarget("other", other_root),
    ]
    monkeypatch.setattr(service, "_collect_targets_sync", lambda: targets)
    attempted = []

    async def reload_target(target):
        attempted.append(target.plugin_id)
        if target.plugin_id == "demo":
            raise RuntimeError("unexpected")
        service._pending.pop(target.plugin_id, None)

    monkeypatch.setattr(service, "_reload_target", reload_target)
    await service._tick(asyncio.Event())  # baseline
    service._pending = {"demo": 0.0, "other": 0.0}
    await service._tick(asyncio.Event())
    assert attempted == ["demo", "other"]
    # Kept pending, the failed entry would be retried at the 50 ms minimum tick.
    assert service._pending == {}
    assert service._next_sleep_seconds() == module.PLUGIN_HOT_RELOAD_INTERVAL


async def test_start_plugin_records_granted_timeout_only_while_starting(tmp_path: Path, monkeypatch) -> None:
    from plugin.server.application.plugins import lifecycle_service as lifecycle

    source = tmp_path / "demo"
    _write_plugin_source(source)
    manifest = source / "plugin.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n[plugin_runtime]\ntimeout = 120\n", encoding="utf-8")
    monkeypatch.setattr(lifecycle, "_active_startup_timeouts", {})
    monkeypatch.setattr(lifecycle, "_operations_shutting_down", False)
    monkeypatch.setattr(lifecycle, "_get_plugin_host_sync", lambda pid: None)
    monkeypatch.setattr(lifecycle, "_get_plugin_meta_sync", lambda pid: {"config_path": str(manifest)})
    monkeypatch.setattr(lifecycle, "_registered_load_failure_error", lambda pid, meta: None)
    monkeypatch.setattr(
        lifecycle,
        "resolve_plugin_config_from_path",
        lambda pid, **kwargs: {"effective_config": kwargs["base_config"]},
    )
    seen = []

    def stop_after_recording(pid):
        seen.append(lifecycle.active_startup_timeout("demo"))
        raise RuntimeError("stop here")

    monkeypatch.setattr(lifecycle, "get_runtime_override", stop_after_recording)
    with pytest.raises(ServerDomainError):
        await lifecycle.PluginLifecycleService().start_plugin("demo", refresh_registry=False)
    # The value the drain budget reads is the one start_plugin granted, and it
    # does not outlive the start attempt.
    assert seen == [120.0]
    assert lifecycle.active_startup_timeout("demo") is None


async def test_cancelled_recovery_start_keeps_recovery_permission(monkeypatch) -> None:
    from plugin.server.application.plugins import lifecycle_service as lifecycle

    monkeypatch.setattr(lifecycle, "_hot_reload_failed", {"demo"})
    monkeypatch.setattr(lifecycle, "_operations_shutting_down", False)
    monkeypatch.setattr(lifecycle, "_plugin_is_running_sync", lambda pid: False)

    async def start(self, pid, **kwargs):
        lifecycle._hot_reload_failed.discard(pid)  # as the real start_plugin does on entry
        raise asyncio.CancelledError

    monkeypatch.setattr(lifecycle.PluginLifecycleService, "start_plugin", start)
    with pytest.raises(asyncio.CancelledError):
        await lifecycle.PluginLifecycleService().reload_plugin("demo", only_if_running=True)
    assert lifecycle.plugin_needs_hot_reload_recovery("demo")


def test_restart_drain_uses_default_until_start_records_a_timeout() -> None:
    """Before start_plugin records its timeout, the default budget applies (the
    steps before the record take seconds); afterwards the granted value extends
    it, never below the default."""
    budget = module.PluginHotReloadService._restart_drain_budget
    overhead = module._RESTART_DRAIN_OVERHEAD_SECONDS
    assert budget(None) == module._RESTART_DRAIN_SECONDS
    assert budget(250.0) == overhead + 250.0
    assert budget(1.0) == module._RESTART_DRAIN_SECONDS


async def test_reload_target_exposes_the_inflight_plugin_to_the_drain(tmp_path: Path, monkeypatch) -> None:
    seen = []

    class _ObservingLifecycle:
        async def reload_plugin(self, plugin_id, *, only_if_running=False, skip_in_development=False):
            seen.append(service._inflight_target.plugin_id)
            return {"success": True, "plugin_id": plugin_id}

    service = _make_service(tmp_path, _ObservingLifecycle(), monkeypatch)
    await service._reload_target(module._WatchTarget("demo", tmp_path / "demo"))
    assert seen == ["demo"]
    assert service._inflight_target is None


async def test_restart_drain_follows_the_recorded_timeout_while_waiting(tmp_path: Path, monkeypatch) -> None:
    """The budget is re-derived during the drain: a timeout start_plugin records
    mid-drain extends the default deadline, and a reload that outlives the
    recorded one still fails startup at that deadline."""
    granted: dict[str, float] = {}
    monkeypatch.setattr(module, "active_startup_timeout", granted.get)
    monkeypatch.setattr(module, "_RESTART_DRAIN_SECONDS", 0.15)
    monkeypatch.setattr(module, "_RESTART_DRAIN_OVERHEAD_SECONDS", 0.0)
    monkeypatch.setattr(module, "_DRAIN_RECHECK_SECONDS", 0.02)
    release = asyncio.Event()
    task = asyncio.create_task(release.wait())
    service = module.PluginHotReloadService(_FakeLifecycleService())
    service._stop_event = asyncio.Event()
    service._stop_event.set()
    service._task = task
    service._inflight_target = module._WatchTarget("demo", tmp_path / "demo")
    asyncio.get_running_loop().call_later(0.05, lambda: granted.update(demo=0.4))
    try:
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="retry server startup"):
            await asyncio.wait_for(service.wait_for_stopped(), 3)
        # Past the 0.15s default (extended by the record), bounded by the 0.4s one.
        assert 0.35 <= time.monotonic() - started < 1.0
    finally:
        release.set()
        assert await task  # the helper task exits cleanly


async def test_restart_drain_keeps_the_largest_recorded_timeout(tmp_path: Path, monkeypatch) -> None:
    """start_plugin drops its record when the start ends, just before the reload
    finishes; the drain must not fall back to the default under it."""
    granted: dict[str, float] = {}
    monkeypatch.setattr(module, "active_startup_timeout", granted.get)
    monkeypatch.setattr(module, "_RESTART_DRAIN_SECONDS", 0.1)
    monkeypatch.setattr(module, "_RESTART_DRAIN_OVERHEAD_SECONDS", 0.0)
    monkeypatch.setattr(module, "_DRAIN_RECHECK_SECONDS", 0.02)
    release = asyncio.Event()
    task = asyncio.create_task(release.wait())
    service = module.PluginHotReloadService(_FakeLifecycleService())
    service._stop_event = asyncio.Event()
    service._stop_event.set()
    service._task = task
    service._inflight_target = module._WatchTarget("demo", tmp_path / "demo")
    granted["demo"] = 2.0
    loop = asyncio.get_running_loop()
    loop.call_later(0.05, granted.clear)  # start ended, reload still finishing
    loop.call_later(0.3, release.set)  # past the 0.1s default, within 2.0s
    try:
        await asyncio.wait_for(service.wait_for_stopped(), 3)
        assert task.done()
    finally:
        release.set()
        assert await task  # the helper task exits cleanly


@pytest.mark.asyncio
async def test_hot_reload_switches_watched_root_on_generation_upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    user_exec_root = tmp_path / "exec"
    gen1_dir = user_exec_root / ".g" / "aaaaaaaa" / "demo"
    gen2_dir = user_exec_root / ".g" / "bbbbbbbb" / "demo"
    _write_plugin_source(gen1_dir)
    _write_plugin_source(gen2_dir)

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    gen1_key = make_install_key("user", ".g/aaaaaaaa/demo")
    gen2_key = make_install_key("user", ".g/bbbbbbbb/demo")

    def _seed_gen1(doc: dict) -> None:
        doc.setdefault("installs", {})[gen1_key] = {
            "root_id": "user",
            "rel_code_path": ".g/aaaaaaaa/demo",
            "plugin_id": "demo",
            "channel": "market",
            "reason": "user_requested",
            "vendor_key": None,
            "removed": False,
        }

    store.mutate(_seed_gen1)
    monkeypatch.setattr(
        "plugin.server.application.plugins.code_catalog.get_host_state_store",
        lambda: store,
    )
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(user_exec_root))
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD", True)
    monkeypatch.setattr(module, "PLUGIN_HOT_RELOAD_DEBOUNCE", 0.0)
    monkeypatch.setattr(module, "plugin_is_running_sync", lambda pid: pid == "demo")
    monkeypatch.setattr(module, "_project_lease_busy_sync", lambda pid: False)
    monkeypatch.setattr(
        module.state,
        "plugins",
        {"demo": {"config_path": str((gen1_dir / "plugin.toml").resolve())}},
    )

    lifecycle = _FakeLifecycleService()
    service = module.PluginHotReloadService(lifecycle_service=lifecycle)
    stop_event = asyncio.Event()

    # Baseline on gen1
    await service._tick(stop_event)
    assert list(service._signatures.keys()) == [("demo", gen1_dir.resolve())]
    assert lifecycle.reload_calls == []

    # Upgrade to gen2: watcher switches key to (demo, gen2) cleanly without spurious reload.
    def _switch_gen2(doc: dict) -> None:
        doc["installs"][gen1_key]["removed"] = True
        doc["installs"][gen1_key]["removed_at"] = "2026-01-01T00:00:00Z"
        doc["installs"][gen2_key] = {
            "root_id": "user",
            "rel_code_path": ".g/bbbbbbbb/demo",
            "plugin_id": "demo",
            "channel": "market",
            "reason": "user_requested",
            "vendor_key": None,
            "removed": False,
        }

    store.mutate(_switch_gen2)
    await service._tick(stop_event)
    assert list(service._signatures.keys()) == [("demo", gen2_dir.resolve())]
    assert lifecycle.reload_calls == []

    # Editing stale gen1 does not trigger reload, while editing active gen2 does.
    (gen1_dir / "__init__.py").write_text("VALUE = 999\n", encoding="utf-8")
    await service._tick(stop_event)
    assert lifecycle.reload_calls == []

    (gen2_dir / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
    await service._tick(stop_event)
    await service._tick(stop_event)
    assert lifecycle.reload_calls == ["demo"]
