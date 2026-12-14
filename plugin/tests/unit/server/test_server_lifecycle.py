from __future__ import annotations

import asyncio
import copy
import threading

import pytest

from plugin.server import lifecycle as module
from plugin.server.application.plugins.operation_lock import plugin_operation_lock


pytestmark = pytest.mark.plugin_unit


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_first", [False, True])
async def test_detail_reads_reprobe_retained_service_without_starting_plane(monkeypatch, cancel_first):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from plugin.server.application.conversations import ConversationService
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.messaging.handlers import conversations as handlers

    service = module.ServerLifecycleService()
    retained = ConversationService(lambda _: None)
    retained.accept_fact("reply.closed", {"reply_id": "r", "character": "YUI", "text": "kept", "close_reason": "completed"})
    service._conversation_service = retained
    monkeypatch.setattr(module, "_service", service)
    monkeypatch.setattr(service, "ensure_delivery_path_started", AsyncMock(side_effect=AssertionError("reads must not start delivery")))
    entered, release = asyncio.Event(), asyncio.Event()
    probes = []
    alive = True

    async def health_check_async(**_):
        probes.append(True)
        entered.set()
        await release.wait()
        await asyncio.sleep(0)
        return True

    service._message_plane_runner = SimpleNamespace(is_alive=lambda: alive, health_check_async=health_check_async)
    if cancel_first:
        first = asyncio.create_task(handlers.handle_conversation_reply_get(None, {"reply_id": "r"}))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
    release.set()
    results = await asyncio.gather(
        handlers.handle_conversation_reply_get(None, {"reply_id": "r"}),
        handlers.handle_conversation_interaction_get(None, {"input_id": "missing"}),
        handlers.handle_conversation_reply_get(None, {"reply_id": "r"}),
    )
    assert len(probes) == 1 + int(cancel_first)
    assert results[0]["text"] == results[2]["text"] == "kept" and results[1] is None
    assert service.conversation_service() is retained
    assert service._delivery_path_started is False
    alive = False
    with pytest.raises(ServerDomainError) as not_ready:
        await handlers.handle_conversation_reply_get(None, {"reply_id": "r"})
    assert not_ready.value.code == "CONVERSATIONS_NOT_READY"
    assert len(probes) == 1 + int(cancel_first)
    alive = True
    assert (await handlers.handle_conversation_reply_get(None, {"reply_id": "r"}))["text"] == "kept"
    assert len(probes) == 2 + int(cancel_first)


@pytest.mark.asyncio
@pytest.mark.parametrize("handler_name,key", [
    ("handle_conversation_reply_get", "reply_id"),
    ("handle_conversation_interaction_get", "input_id"),
])
@pytest.mark.parametrize("identity", [None, "", " ", "bad\n", "x" * 257],
                         ids=["missing", "empty", "whitespace", "control-character", "too-long"])
async def test_invalid_detail_identity_does_not_probe_readiness(monkeypatch, handler_name, key, identity):
    from unittest.mock import AsyncMock
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.messaging.handlers import conversations as handlers

    lookup = AsyncMock(side_effect=AssertionError("invalid IDs must not probe readiness"))
    monkeypatch.setattr(handlers, "_service", lookup)
    with pytest.raises(ServerDomainError) as invalid:
        await getattr(handlers, handler_name)(None, {} if identity is None else {key: identity})
    assert invalid.value.code == "INVALID_ARGUMENT"
    lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_shutdown_hides_details_before_stopping_fact_dispatch(monkeypatch):
    from unittest.mock import Mock
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.messaging.handlers import conversations as handlers

    service = module.ServerLifecycleService()
    retained = Mock()
    service._conversation_service = retained
    service._conversation_service_ready = True
    monkeypatch.setattr(module, "_service", service)
    entered, release = asyncio.Event(), asyncio.Event()

    async def shutdown_internal():
        entered.set()
        await release.wait()
        return module._ShutdownResult(had_errors=False)

    monkeypatch.setattr(service, "_shutdown_internal", shutdown_internal)
    task = asyncio.create_task(service.shutdown())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        with pytest.raises(ServerDomainError) as not_ready:
            await handlers.handle_conversation_reply_get(None, {"reply_id": "r"})
        assert not_ready.value.code == "CONVERSATIONS_NOT_READY"
    finally:
        release.set()
        await task
    retained.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("invalidation failed"), asyncio.CancelledError()])
async def test_retire_stops_plane_and_bridges_when_invalidation_fails(monkeypatch, failure):
    from unittest.mock import AsyncMock, Mock

    service = module.ServerLifecycleService()
    runner, conversations = Mock(), Mock()
    service._message_plane_runner = runner
    service._conversation_service = conversations
    stopped = []
    monkeypatch.setattr(module.bus_subscription_manager, "invalidate_conversations", AsyncMock(side_effect=failure))
    monkeypatch.setattr(module.bus_subscription_manager, "set_conversation_observers", Mock())
    monkeypatch.setattr(module, "stop_bridge", lambda: stopped.append("message"))
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: stopped.append("proactive"))

    async def on_loop(operation):
        return await operation

    monkeypatch.setattr(module, "_on_subscription_loop", on_loop)
    with pytest.raises(type(failure)):
        await service._retire_message_plane()
    runner.stop.assert_called_once()
    conversations.close.assert_called_once()
    assert stopped == ["message", "proactive"]
    assert service._message_plane_runner is None and service.conversation_service() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", ["build", "start"])
async def test_plane_start_failure_retires_conversation_service(monkeypatch, failure_at):
    from unittest.mock import AsyncMock, Mock

    service = module.ServerLifecycleService()
    conversations = Mock()
    service._conversation_service = conversations
    runner = Mock()
    runner.start.side_effect = RuntimeError("start failed")

    def build(**_):
        if failure_at == "build":
            raise RuntimeError("build failed")
        return runner

    async def on_loop(operation):
        return await operation

    monkeypatch.setattr(module, "build_message_plane_runner", build)
    monkeypatch.setattr(module.bus_subscription_manager, "invalidate_conversations", AsyncMock())
    monkeypatch.setattr(module.bus_subscription_manager, "set_conversation_observers", Mock())
    monkeypatch.setattr(module, "_on_subscription_loop", on_loop)
    monkeypatch.setattr(module, "stop_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: None)
    with pytest.raises(RuntimeError):
        await service._start_message_plane()
    assert service.conversation_service() is None and service._message_plane_runner is None
    conversations.close.assert_called_once()


@pytest.mark.asyncio
async def test_shutdown_timeout_closes_conversation_service(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    service = module.ServerLifecycleService()
    conversations = Mock()
    service._conversation_service = conversations
    monkeypatch.setattr(service, "_shutdown_internal", AsyncMock(side_effect=asyncio.TimeoutError()))
    monkeypatch.setattr(module.state, "close_plugin_resources", lambda: None)
    monkeypatch.setattr(module.bus_subscription_manager, "set_conversation_observers", Mock())
    await service.shutdown()
    conversations.close.assert_called_once()
    assert service.conversation_service() is None


@pytest.mark.asyncio
async def test_shutdown_reserves_host_budget_and_keeps_registration_gate_closed(monkeypatch):
    from plugin.server.application.plugins import lifecycle_service

    service = module.ServerLifecycleService()
    timeouts = []
    hosts_stopped = []

    class Watcher:
        is_running = True

        async def stop(self, timeout):
            timeouts.append(timeout)
            assert lifecycle_service._operations_shutting_down

    async def noop(*args, **kwargs):
        return None

    async def stop_hosts():
        hosts_stopped.append(True)
        return False

    monkeypatch.setattr(lifecycle_service, "_operations_shutting_down", False)
    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    monkeypatch.setattr(service, "_hot_reload_service", Watcher())
    monkeypatch.setattr(service, "_shutdown_hosts", stop_hosts)
    monkeypatch.setattr(module, "stop_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: None)
    monkeypatch.setattr(module.metrics_collector, "stop", noop)
    monkeypatch.setattr(module.status_manager, "shutdown_status_consumer", noop)
    monkeypatch.setattr(module.bus_subscription_manager, "stop", noop)
    monkeypatch.setattr(module.plugin_router, "stop", noop)
    monkeypatch.setattr(module.state, "close_plugin_resources", lambda: None)
    for name in ("plugin_hosts", "plugins", "event_handlers"):
        monkeypatch.setattr(module.state, name, {})
    monkeypatch.setattr(module, "emit_lifecycle_event", lambda payload: None)
    result = await service._shutdown_internal()
    assert not result.had_errors
    assert timeouts == [0.05]
    assert hosts_stopped == [True]
    assert lifecycle_service._operations_shutting_down
    assert not lifecycle_service._hot_reload_failed


@pytest.mark.asyncio
async def test_restart_drains_old_reload_before_reopening_host_gate(monkeypatch):
    from plugin.server.application.plugins import hot_reload_service as hot_reload
    from plugin.server.application.plugins import lifecycle_service

    release = asyncio.Event()
    entered = asyncio.Event()
    rejected = []

    async def old_reload():
        entered.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue
        try:
            lifecycle_service._register_or_replace_host_sync("old-generation", object())
        except Exception as exc:
            rejected.append(exc)

    watcher = hot_reload.PluginHotReloadService()
    watcher._stop_event = asyncio.Event()
    watcher._task = asyncio.create_task(old_reload())
    await entered.wait()
    monkeypatch.setattr(lifecycle_service, "_operations_shutting_down", True)
    await watcher.stop(timeout=0.01)
    service = module.ServerLifecycleService()
    monkeypatch.setattr(service, "_hot_reload_service", watcher)
    monkeypatch.setattr(module, "emit_lifecycle_event", lambda payload: None)

    class StartupReached(Exception):
        pass

    def reached_new_generation():
        assert not lifecycle_service._operations_shutting_down
        raise StartupReached

    monkeypatch.setattr(service, "_clear_runtime_state", reached_new_generation)
    startup = asyncio.create_task(service.startup())
    try:
        await asyncio.sleep(0.02)
        assert not startup.done()
        assert lifecycle_service._operations_shutting_down
        release.set()
        with pytest.raises(StartupReached):
            await startup
        assert len(rejected) == 1
        assert rejected[0].code == "PLUGIN_OPERATION_SHUTTING_DOWN"
        assert "old-generation" not in module.state.plugin_hosts
    finally:
        release.set()
        await watcher.stop(timeout=1)
        if not startup.done():
            startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)

# Stands in for the runner the real ``_start_message_plane`` assigns. Stubs
# must set it: ``_start_delivery_path_locked`` decides whether to bind the
# bridges by asking whether a runner exists, so a stub that reports success
# while leaving none describes a state production never reaches -- and would
# quietly exercise the retirement path instead of the one under test.
_PLANE_STUB = object()


@pytest.fixture(autouse=True)
def _assume_bridges_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """The module-global bridges are never started in these tests.

    ``ensure_delivery_path_started`` revalidates a latched path against thread
    liveness, so without this default every test that latches would consult the
    real (never started) bridges, unlatch, and end up exercising the retirement
    path instead of whatever it is actually about. Tests whose subject IS bridge
    liveness set their own value afterwards and win.
    """
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: True)
    monkeypatch.setattr(module, "message_bridge_is_alive", lambda: True)


@pytest.mark.asyncio
async def test_ensure_plugin_messaging_started_initializes_router_and_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _State:
        @property
        def plugin_response_map(self) -> dict[str, object]:
            calls.append("response_map")
            return {}

    async def _start_router() -> None:
        calls.append("router_start")

    async def _start_delivery_path() -> bool:
        calls.append("delivery_path")
        return True

    monkeypatch.setattr(module, "state", _State())
    monkeypatch.setattr(module.plugin_router, "start", _start_router)
    monkeypatch.setattr(module._service, "ensure_delivery_path_started", _start_delivery_path)

    ensure = getattr(module, "ensure_plugin_messaging_started", None)
    assert callable(ensure)

    # The result is the contract: the caller starts the plugin either way but has
    # to be able to say it is doing so over a dead path.
    assert await ensure() is True

    # The delivery path is not optional here. This entry point is what
    # ``POST /plugin/{id}/start`` calls, and a plugin started through it pushes
    # messages immediately -- the router carries entry triggers and @llm_tool
    # calls, NOT push_message. Starting only the router produced a plugin whose
    # tool calls worked while every alert, including the character's own death,
    # went nowhere with nothing logged above DEBUG (2026-09-10).
    assert calls == ["router_start", "delivery_path"]


@pytest.mark.asyncio
async def test_ensure_plugin_messaging_started_starts_router_when_response_map_init_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _State:
        @property
        def plugin_response_map(self) -> dict[str, object]:
            calls.append("response_map")
            raise RuntimeError("response map unavailable")

    async def _start_router() -> None:
        calls.append("router_start")

    warnings: list[tuple[str, str, str]] = []

    class _Logger:
        def warning(self, message: str, err_type: str, err: str) -> None:
            warnings.append((message, err_type, err))

        def debug(self, *_args: object, **_kwargs: object) -> None:
            return None

    async def _start_delivery_path() -> bool:
        calls.append("delivery_path")
        return False

    monkeypatch.setattr(module, "state", _State())
    monkeypatch.setattr(module.plugin_router, "start", _start_router)
    monkeypatch.setattr(module._service, "ensure_delivery_path_started", _start_delivery_path)
    monkeypatch.setattr(module, "logger", _Logger())

    # A dead delivery path is reported, not swallowed -- the caller decides what
    # to do about it and has to be able to name the plugin in its warning.
    assert await module.ensure_plugin_messaging_started() is False

    # A response-map failure must not cost the delivery path either.
    assert calls == ["router_start", "delivery_path"]
    assert warnings == []


@pytest.mark.asyncio
async def test_startup_reconciles_existing_install_source_after_migration_before_registry_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_backup = copy.deepcopy(module.state.plugins)
    hosts_backup = dict(module.state.plugin_hosts)
    handlers_backup = dict(module.state.event_handlers)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    calls: list[tuple[str, str]] = []

    async def _noop_async(*args, **kwargs):
        return None

    try:
        service = module.ServerLifecycleService()

        monkeypatch.setattr(module.ServerLifecycleService, "_clear_runtime_state", staticmethod(lambda: None))
        monkeypatch.setattr(module, "emit_lifecycle_event", lambda event: None)
        async def _plane_ok(*args, **kwargs) -> bool:
            # ``_start_message_plane`` reports usability now; a ``None`` stub
            # would read as "the plane failed" and quietly change what this
            # test's startup() exercises.
            return True

        monkeypatch.setattr(module.plugin_router, "start", _noop_async)
        monkeypatch.setattr(service, "_start_message_plane", _plane_ok)
        monkeypatch.setattr(module.bus_subscription_manager, "start", _noop_async)
        monkeypatch.setattr(module.status_manager, "start_status_consumer", _noop_async)
        monkeypatch.setattr(module.metrics_collector, "start", _noop_async)
        monkeypatch.setattr(module, "start_bridge", lambda: None)
        monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)

        async def _migrate_layout():
            calls.append(("layout", "migrate"))
            return type(
                "MigrationResult",
                (),
                {"migrated": (), "blocked": ()},
            )()

        monkeypatch.setattr(module, "migrate_legacy_plugin_layout", _migrate_layout)

        install_source_manager = object()

        class _StartupReconciler:
            def __init__(self, manager: object, *, prune_uninstalled_grants: bool = False) -> None:
                assert manager is install_source_manager
                # The replay after the layout migration is the final reconcile.
                assert prune_uninstalled_grants is True

            async def run(self) -> None:
                calls.append(("install_source", "reconcile"))

        class _GarbageCollector:
            def run(self) -> object:
                calls.append(("gc", "run"))
                return type("Report", (), {"total_deleted": 0, "pending_gc_failed": ()})()

        monkeypatch.setattr(module, "PluginGarbageCollector", _GarbageCollector)
        monkeypatch.setattr(module, "get_install_source_manager", lambda: install_source_manager)
        monkeypatch.setattr(module, "StartupReconciler", _StartupReconciler)

        async def _refresh_registry() -> dict[str, object]:
            calls.append(("registry", "refresh"))
            with module.state.acquire_plugins_write_lock():
                module.state.plugins.clear()
                module.state.plugins.update(
                    {
                        "auto_plugin": {
                            "id": "auto_plugin",
                            "type": "plugin",
                            "runtime_enabled": True,
                            "runtime_auto_start": True,
                        },
                        "manual_plugin": {
                            "id": "manual_plugin",
                            "type": "plugin",
                            "runtime_enabled": True,
                            "runtime_auto_start": False,
                        },
                        "failed_plugin": {
                            "id": "failed_plugin",
                            "type": "plugin",
                            "runtime_enabled": True,
                            "runtime_auto_start": True,
                            "runtime_load_state": "failed",
                        },
                    }
                )
            return {"success": True, "added": ["auto_plugin"], "updated": [], "removed": [], "failed": []}

        async def _start_plugin(
            plugin_id: str, restore_state: bool = False, *,
            refresh_registry: bool = True, persist_user_intent: bool = False,
            start_deadline: float | None = None, autostart: bool = False,
        ) -> dict[str, object]:
            assert restore_state is False
            assert persist_user_intent is False
            assert autostart is True
            assert start_deadline is None
            calls.append(("start", f"{plugin_id}:{refresh_registry}"))
            return {"success": True, "plugin_id": plugin_id}

        monkeypatch.setattr(service._plugin_registry_service, "refresh_registry", _refresh_registry)
        # Capture the shared implementation: waves call it directly, while
        # serial starts reach it through the public per-plugin lock. Autostart
        # must not persist manual user intent in either path.
        monkeypatch.setattr(service._plugin_lifecycle_service, "_start_plugin_under_lock", _start_plugin)

        await service.startup()

        assert calls == [
            ("layout", "migrate"),
            ("gc", "run"),
            ("install_source", "reconcile"),
            ("registry", "refresh"),
            ("start", "auto_plugin:False"),
        ]
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()
            module.state.plugin_hosts.update(hosts_backup)
        with module.state.acquire_event_handlers_write_lock():
            module.state.event_handlers.clear()
            module.state.event_handlers.update(handlers_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_layout_migration_and_reconcile_share_plugin_operation_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = module.ServerLifecycleService()
    migration_started = asyncio.Event()

    async def migrate_layout():
        migration_started.set()
        return type("MigrationResult", (), {"migrated": (), "blocked": ()})()

    monkeypatch.setattr(module, "migrate_legacy_plugin_layout", migrate_layout)
    monkeypatch.setattr(module, "get_install_source_manager", lambda: None)

    async with plugin_operation_lock.hold():
        task = asyncio.create_task(
            service._migrate_layout_and_reconcile_install_sources()
        )
        await asyncio.sleep(0)
        assert not migration_started.is_set()

    await task
    assert migration_started.is_set()


@pytest.mark.asyncio
async def test_ensure_delivery_path_started_is_idempotent_under_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both entry points call this; it must bring the plane up exactly once.

    The startup lifecycle and ``POST /plugin/{id}/start`` can race -- that race
    is the normal case, not an edge one, because the manual start is what a user
    clicks while the server is still coming up.
    """
    service = module.ServerLifecycleService()
    started: list[str] = []

    async def _start_plane() -> bool:
        started.append("plane")
        await asyncio.sleep(0)  # a real await, so a second caller can interleave
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _start_plane)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: started.append("ingest_ep"))
    monkeypatch.setattr(module, "start_bridge", lambda: started.append("bridge"))
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: started.append("proactive"))
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _timeout: True)

    await asyncio.gather(
        service.ensure_delivery_path_started(),
        service.ensure_delivery_path_started(),
    )
    await service.ensure_delivery_path_started()

    assert started == ["plane", "ingest_ep", "bridge", "proactive"]

    # A shutdown re-arms it: a restart in the same process must get a live plane
    # back, so the latch cannot survive teardown.
    service._delivery_path_started = False
    await service.ensure_delivery_path_started()
    assert started.count("plane") == 2


@pytest.mark.asyncio
async def test_a_failed_delivery_path_is_not_latched_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed attempt must stay retryable, or the recovery entry point is dead.

    Every step swallows its own failure so one broken component cannot abort
    server startup. Latching that outcome would mean a later manual plugin start
    skips the retry and the plugin stays mute until the process restarts --
    which is precisely the failure this whole mechanism exists to end.
    """
    service = module.ServerLifecycleService()
    attempts: list[str] = []
    fail = True

    async def _start_plane() -> bool:
        attempts.append("plane")
        if fail:
            raise RuntimeError("port busy")
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _start_plane)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is False
    assert attempts == ["plane"]

    # Second caller retries rather than short-circuiting on a failed latch.
    await service.ensure_delivery_path_started()
    assert attempts == ["plane", "plane"]

    # Once it succeeds it latches and stops retrying.
    fail = False
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is True
    assert attempts == ["plane", "plane", "plane"]
    await service.ensure_delivery_path_started()
    assert attempts == ["plane", "plane", "plane"]


@pytest.mark.asyncio
async def test_a_failed_bridge_also_leaves_the_path_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not just the plane: a bridge that failed to start is equally undelivered."""
    service = module.ServerLifecycleService()

    async def _noop() -> bool:
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _noop)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    def _boom() -> None:
        raise OSError("no socket")

    monkeypatch.setattr(module, "start_proactive_bridge", _boom)
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is False

    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is True


@pytest.mark.asyncio
async def test_partial_retry_reuses_the_running_plane_instead_of_building_a_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A retry after a partial failure must not stand up a second plane.

    When the plane started but a later step failed, the path stays unlatched and
    a later start retries the whole sequence. Rebuilding the runner there would
    strand the first one's threads and sockets -- and the first still holds the
    configured ports, so the replacement's fallback picks different ones and the
    bridge gets refreshed onto a plane that is not the one running.
    """
    service = module.ServerLifecycleService()
    built: list[object] = []

    class _Runner:
        def start(self) -> None:
            return None

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return True

    def _build(*, auth_token: str, on_record_accepted=None) -> object:
        runner = _Runner()
        built.append(runner)
        return runner

    monkeypatch.setattr(module, "build_message_plane_runner", _build)
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    def _bridge_boom() -> None:
        raise OSError("no socket")

    monkeypatch.setattr(module, "start_proactive_bridge", _bridge_boom)
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is False
    assert len(built) == 1
    first = service._message_plane_runner
    assert first is built[0]

    # Retry: the failed bridge re-runs, the healthy plane is reused as-is.
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is True
    assert len(built) == 1, "a second MessagePlaneRunner was built on retry"
    assert service._message_plane_runner is first


@pytest.mark.asyncio
async def test_reuse_reprobes_health_and_refuses_an_unhealthy_plane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-null runner only means ``start()`` did not raise.

    The fresh-start path deliberately treats a false probe as non-fatal ("it may
    still be starting") and keeps the runner assigned. Reusing that unverified
    runner would let the bridges come up against a plane that never arrived and
    latch the path as ready -- push_message answering submitted=True with
    nothing behind it, the exact failure this PR exists to end.
    """
    service = module.ServerLifecycleService()
    built: list[object] = []
    healthy = False

    class _Runner:
        def start(self) -> None:
            return None

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return healthy

    def _build(*, auth_token: str, on_record_accepted=None) -> object:
        runner = _Runner()
        built.append(runner)
        return runner

    bridges: list[str] = []

    monkeypatch.setattr(module, "build_message_plane_runner", _build)
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: bridges.append("plane_bridge"))
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: bridges.append("proactive"))
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    # Fresh start with a false probe: the runner is kept and the bridges still
    # come up, but the path is NOT latched. Latching here would be permanent --
    # nothing re-probes a path already marked started, so a plane that never
    # arrived would answer submitted=True for the life of the process.
    assert await service.ensure_delivery_path_started() is False

    # Both bridges started anyway. This is the factual basis for the wording of
    # the "not verified" warning: their sockets reattach on their own once the
    # plane binds, so a merely-slow plane heals with no further entry. An early
    # return on a failed probe would make that warning a lie.
    assert bridges == ["plane_bridge", "proactive"]
    assert service._delivery_path_started is False, "an unverified plane was latched"
    assert service._message_plane_runner is not None, "the runner was discarded"
    assert len(built) == 1
    assert service.conversation_service() is None
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.messaging.handlers import conversations as handlers

    monkeypatch.setattr(module, "_service", service)
    for handler, request in (
        (handlers.handle_conversation_reply_get, {"reply_id": "missing"}),
        (handlers.handle_conversation_interaction_get, {"input_id": "missing"}),
    ):
        with pytest.raises(ServerDomainError) as not_ready:
            await handler(None, request)
        assert not_ready.value.code == "CONVERSATIONS_NOT_READY"

    # Still unhealthy on the next entry: reuse branch re-probes, still refuses,
    # and does not rebuild (rebuilding would hand its ports to a second runner).
    assert await service.ensure_delivery_path_started() is False
    assert service._delivery_path_started is False
    assert len(built) == 1, "the unhealthy plane was rebuilt, splitting its ports"
    assert service.conversation_service() is None

    # It comes up late: the next retry re-probes, sees it, and latches.
    healthy = True
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is True
    assert len(built) == 1
    conversations = service.conversation_service()
    assert conversations is not None
    healthy = False
    assert await service._check_message_plane_health() is False
    assert service.conversation_service() is None
    healthy = True
    assert await service._check_message_plane_health() is True
    assert service.conversation_service() is conversations


@pytest.mark.asyncio
async def test_a_plane_that_failed_to_start_is_rebuilt_on_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reuse above must not mask a plane that never came up."""
    service = module.ServerLifecycleService()
    built: list[object] = []
    fail = True

    class _Runner:
        def start(self) -> None:
            if fail:
                raise OSError("port busy")

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return True

    def _build(*, auth_token: str, on_record_accepted=None) -> object:
        runner = _Runner()
        built.append(runner)
        return runner

    monkeypatch.setattr(module, "build_message_plane_runner", _build)
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is False
    assert service._message_plane_runner is None

    fail = False
    await service.ensure_delivery_path_started()
    assert service._delivery_path_started is True
    assert len(built) == 2


@pytest.mark.asyncio
async def test_startup_starts_the_delivery_path_on_itself_not_the_singleton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``startup()`` must not reach the module singleton's delivery path.

    It used to call ``ensure_plugin_messaging_started()``, which starts the path
    on ``_service``, and then start it again on ``self``. In production those are
    the same object and the second call latches out. On any other instance it
    builds TWO message planes: the first holds the configured ports, the second
    falls back to different ones, and the caller's ``shutdown()`` owns neither.
    """
    service = module.ServerLifecycleService()
    assert service is not module._service

    touched: list[str] = []

    async def _singleton_path() -> bool:
        touched.append("singleton")
        return True

    async def _own_path() -> bool:
        touched.append("self")
        return True

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(module._service, "ensure_delivery_path_started", _singleton_path)
    monkeypatch.setattr(service, "ensure_delivery_path_started", _own_path)
    monkeypatch.setattr(module.ServerLifecycleService, "_clear_runtime_state", staticmethod(lambda: None))
    monkeypatch.setattr(module, "emit_lifecycle_event", lambda event: None)
    monkeypatch.setattr(module.plugin_router, "start", _noop)
    monkeypatch.setattr(module, "migrate_legacy_plugin_layout", _noop)
    monkeypatch.setattr(module.bus_subscription_manager, "start", _noop)
    monkeypatch.setattr(module.status_manager, "start_status_consumer", _noop)
    monkeypatch.setattr(module.metrics_collector, "start", _noop)
    monkeypatch.setattr(service, "_migrate_layout_and_reconcile_install_sources", _noop)
    monkeypatch.setattr(service, "_refresh_registry_and_start_autostart_plugins", _noop)

    await service.startup()

    assert touched == ["self"], "startup() started the delivery path on the singleton"


@pytest.mark.asyncio
async def test_failure_report_names_the_stage_that_did_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two failure kinds have opposite prognoses, so they cannot share wording.

    A plane that failed its probe self-heals: both bridges are up either way and
    their sockets reattach once it binds. A bridge that raised is simply not
    running and nothing reattaches it. Collapsing both into one bool forced a
    single sentence that was false about whichever case it was not -- first
    calling a slow plane a delivery outage, then calling a dead bridge a slow
    plane. The stage list is what lets the caller say the true one.
    """
    service = module.ServerLifecycleService()

    async def _plane_ok() -> bool:
        service._message_plane_runner = _PLANE_STUB
        return True

    async def _plane_unhealthy() -> bool:
        service._message_plane_runner = _PLANE_STUB
        return False

    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    # Everything up.
    monkeypatch.setattr(service, "_start_message_plane", _plane_ok)
    assert await service._start_delivery_path_locked() == []

    # Plane only -- the self-healing case.
    monkeypatch.setattr(service, "_start_message_plane", _plane_unhealthy)
    assert await service._start_delivery_path_locked() == ["message_plane"]

    # A bridge that raised is named, and is NOT reported as the plane case.
    monkeypatch.setattr(service, "_start_message_plane", _plane_ok)

    def _boom() -> None:
        raise OSError("no socket")

    monkeypatch.setattr(module, "start_proactive_bridge", _boom)
    failed = await service._start_delivery_path_locked()
    assert failed == ["proactive_bridge"]
    assert failed != ["message_plane"], "a dead bridge would be described as a slow plane"

    # Both, in the order they are attempted.
    monkeypatch.setattr(service, "_start_message_plane", _plane_unhealthy)
    assert await service._start_delivery_path_locked() == [
        "message_plane",
        "proactive_bridge",
    ]


def test_delivery_path_lock_hands_off_across_event_loops() -> None:
    """The two callers really do run on different loops in different threads.

    ``startup()`` is awaited from the agent's loop; ``POST /plugin/{id}/start``
    runs on the embedded plugin server's own loop in the ``plugin-server``
    thread. An ``asyncio.Lock`` binds its waiter future to whichever loop first
    contends, and a release from the other loop does not wake it -- so the very
    race the lock exists for is the one that would break it.

    Deliberately NOT an asyncio test: a single-loop test cannot tell the two lock
    types apart, which is why nothing caught this before review did.
    """
    service = module.ServerLifecycleService()
    lock = service._delivery_path_lock

    b_may_start = threading.Event()
    b_acquired = threading.Event()
    b_error: list[BaseException] = []

    def _run_b() -> None:
        async def _main() -> None:
            b_may_start.wait(5)
            async with module._held(lock):
                b_acquired.set()

        try:
            asyncio.run(_main())
        except BaseException as exc:  # noqa: BLE001 - surfaced via the list below
            b_error.append(exc)

    thread_b = threading.Thread(target=_run_b, name="lock-loop-b", daemon=True)

    async def _run_a() -> None:
        async with module._held(lock):
            thread_b.start()
            b_may_start.set()
            await asyncio.sleep(0.15)
            assert not b_acquired.is_set(), "the other loop got in while it was held"
        # Released from loop A. Loop B must be woken on ITS own loop.
        await asyncio.to_thread(b_acquired.wait, 5)

    asyncio.run(_run_a())
    thread_b.join(timeout=5)

    assert not b_error, f"cross-loop acquire raised: {b_error!r}"
    assert b_acquired.is_set(), "the waiter on the other loop was never woken"


@pytest.mark.asyncio
async def test_a_half_dead_plane_is_not_healthy_even_when_its_probe_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A passing RPC probe is not proof the plane can take records.

    ``PythonMessagePlaneRunner.health_check`` reaches the RPC endpoint only. If
    the ingest thread exits while RPC keeps serving, the probe answers healthy,
    the delivery path latches as ready, and nothing re-probes it -- the plane
    accepts nothing and ``push_message`` keeps reporting success. Liveness has to
    be part of the answer, not a fallback consulted only after a failed probe.
    """
    service = module.ServerLifecycleService()
    ingest_alive = True

    class _Runner:
        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def is_alive(self) -> bool:
            # Stands in for "RPC thread up, ingest thread gone".
            return ingest_alive

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return True  # the RPC endpoint answers either way

    monkeypatch.setattr(module, "build_message_plane_runner", lambda *, auth_token, on_record_accepted=None: _Runner())
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: True)

    assert await service.ensure_delivery_path_started() is True

    service._delivery_path_started = False
    ingest_alive = False
    assert await service.ensure_delivery_path_started() is False, (
        "a plane whose ingest thread is gone was reported healthy"
    )


def test_runner_liveness_requires_both_serving_threads() -> None:
    """``is_alive`` is ALL, not ANY -- the two threads do different jobs.

    An ``any`` answer would agree with the RPC-only health probe about a plane
    that can no longer ingest, which is precisely the combination that latches a
    dead delivery path.
    """
    from plugin.message_plane.runner import PythonMessagePlaneRunner

    class _Thread:
        def __init__(self, alive: bool) -> None:
            self._alive = alive

        def is_alive(self) -> bool:
            return self._alive

    runner = PythonMessagePlaneRunner.__new__(PythonMessagePlaneRunner)

    for rpc, ingest, expected in (
        (True, True, True),
        (True, False, False),
        (False, True, False),
        (False, False, False),
    ):
        runner._thread = _Thread(rpc)
        runner._ingest_thread = _Thread(ingest)
        assert runner.is_alive() is expected, f"rpc={rpc} ingest={ingest}"

    runner._thread = None
    runner._ingest_thread = _Thread(True)
    assert runner.is_alive() is False


@pytest.mark.asyncio
async def test_an_unhealthy_plane_is_eventually_retired_and_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keeping an unhealthy runner must not mean keeping it forever.

    Reuse-without-rebuild exists so a retry does not hand the runner's ports to a
    second one. Applied unconditionally it strands the path: nothing else stops
    the runner, so one whose threads died -- or one that simply never answers --
    fails every future probe and no manual plugin start can recover delivery
    short of a full lifecycle shutdown.
    """
    service = module.ServerLifecycleService()
    built: list[object] = []
    stopped: list[object] = []
    healthy = False
    alive = True

    class _Runner:
        def start(self) -> None:
            return None

        def stop(self) -> None:
            stopped.append(self)

        def is_alive(self) -> bool:
            return alive

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return healthy

    def _build(*, auth_token: str, on_record_accepted=None) -> object:
        runner = _Runner()
        built.append(runner)
        return runner

    monkeypatch.setattr(module, "build_message_plane_runner", _build)
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: True)

    # Alive but unhealthy: kept for a bounded number of probes...
    for expected in range(1, module._MAX_PLANE_PROBE_FAILURES):
        assert await service._start_delivery_path_locked() == ["message_plane"]
        assert service._plane_probe_failures == expected
        assert stopped == [], "retired before its bounded chances were used"
        assert len(built) == 1

    # ...then retired, so the next entry rebuilds instead of probing a wedge.
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert stopped == [built[0]]
    assert service._message_plane_runner is None
    healthy = True
    assert await service._start_delivery_path_locked() == []
    assert len(built) == 2

    # Threads gone: retired on the first probe, no need to burn the budget.
    healthy = False
    alive = False
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert stopped == [built[0], built[1]]
    assert service._message_plane_runner is None


@pytest.mark.asyncio
async def test_a_latched_path_is_revalidated_not_trusted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A latch that is never re-read becomes the last lie in this file.

    Once ``_delivery_path_started`` is set, the fast path returns True without
    reaching ``_start_message_plane`` -- where the liveness check lives. A thread
    that dies AFTER the probe that latched it is therefore never noticed: manual
    plugin starts keep answering "path is fine" and nothing retires the corpse.
    """
    service = module.ServerLifecycleService()
    built: list[object] = []
    stopped: list[str] = []
    plane_alive = True

    class _Runner:
        def start(self) -> None:
            return None

        def stop(self) -> None:
            stopped.append("runner")

        def is_alive(self) -> bool:
            return plane_alive

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return plane_alive

    def _build(*, auth_token: str, on_record_accepted=None) -> object:
        runner = _Runner()
        built.append(runner)
        return runner

    monkeypatch.setattr(module, "build_message_plane_runner", _build)
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_bridge", lambda: stopped.append("plane_bridge"))
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: stopped.append("proactive"))
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    assert await service.ensure_delivery_path_started() is True
    assert len(built) == 1

    # Latched and healthy: the fast path stays fast, nothing is rebuilt.
    assert await service.ensure_delivery_path_started() is True
    assert len(built) == 1
    assert stopped == []

    # A serving thread dies afterwards. The very next entry must notice and
    # recover in ONE call -- retiring on the spot rather than spending one entry
    # to notice and another to rebuild.
    plane_alive = False
    assert await service.ensure_delivery_path_started() is False
    # Same call, not the next one: this entry must both notice and rebuild, or
    # recovery degrades into "two plugin starts before messages flow again".
    assert len(built) == 2
    assert stopped == ["runner", "plane_bridge", "proactive"]
    assert service._delivery_path_started is False

    plane_alive = True
    assert await service.ensure_delivery_path_started() is True
    assert len(built) == 2


@pytest.mark.asyncio
async def test_a_latched_path_notices_a_dead_proactive_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same revalidation, other component: a dead bridge is a dead path too."""
    service = module.ServerLifecycleService()
    bridge_alive = True

    async def _plane_ok() -> bool:
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _plane_ok)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: None)
    # Driven by one flag, because the real pair is not independent: a bridge with
    # no live thread makes ``wait_until_subscribed`` return the un-set event
    # immediately. Stubbing "not alive" alongside "subscribed" would describe a
    # state production cannot reach, and the rebuild would look successful.
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: bridge_alive)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: bridge_alive)

    assert await service.ensure_delivery_path_started() is True
    assert await service.ensure_delivery_path_started() is True

    bridge_alive = False
    assert await service.ensure_delivery_path_started() is False
    assert service._delivery_path_started is False


@pytest.mark.asyncio
async def test_retiring_the_plane_also_retires_both_bridges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rebuilt plane can land on different ports; live bridges cannot follow.

    Each bridge connects its socket once, inside its own thread, and neither ever
    reconnects -- the plane bridge PUSHes to the ingest endpoint it read at
    connect time (and swallows send failures), and ``ProactiveBridge`` reads the
    PUB endpoint once at thread start. Both ``start()`` calls return early on a
    live thread, so leaving them up across a rebuild strands them on an endpoint
    nobody serves while the next probe latches the path as ready.
    """
    service = module.ServerLifecycleService()
    stops: list[str] = []

    class _Runner:
        def start(self) -> None:
            return None

        def stop(self) -> None:
            stops.append("runner")

        def is_alive(self) -> bool:
            return False  # threads gone -> retire on the first probe

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return False

    monkeypatch.setattr(module, "build_message_plane_runner", lambda *, auth_token, on_record_accepted=None: _Runner())
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_bridge", lambda: stops.append("plane_bridge"))
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: stops.append("proactive"))
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: True)

    # First entry takes the fresh-build branch: the probe fails, but a runner
    # that was just created keeps its cycle (it may still be coming up), so
    # nothing is retired yet.
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert stops == []
    assert service._message_plane_runner is not None

    # Second entry takes the reuse branch, re-probes, sees the threads are gone,
    # and retires the plane -- taking both bridges with it.
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert stops == ["runner", "plane_bridge", "proactive"]
    assert service._message_plane_runner is None


def test_plane_bridge_stop_lets_a_following_start_take_effect() -> None:
    """``stop()`` must clear the thread, or the retirement start-over is a no-op.

    ``start()`` returns early while a thread is alive. If ``stop()`` only set the
    flag, the ``start()`` right after would see the still-draining thread, do
    nothing, and leave the bridge stopped for good -- the retirement path would
    turn a repointing into an outage.
    """
    from plugin.server.messaging import plane_bridge

    bridge = plane_bridge._Bridge()
    if not bridge._enabled:
        pytest.skip("message plane bridge disabled by configuration")

    bridge.start()
    first = bridge._thread
    assert first is not None and first.is_alive()

    bridge.stop()
    assert bridge._thread is None, "stop() left the thread in place"
    # stop() already joined; this only absorbs the scheduling slack between the
    # thread returning and the OS marking it dead, which CI can stretch.
    first.join(timeout=5.0)
    assert not first.is_alive(), "stop() returned before the thread exited"

    bridge.start()
    try:
        second = bridge._thread
        assert second is not None and second.is_alive()
        assert second is not first, "start() reused the stopped thread"
    finally:
        bridge.stop()


def _touches_self_stop(func: object) -> bool:
    """Whether a ``_run`` method reaches for ``self._stop`` in code.

    A string match would trip on the comment that warns against exactly this,
    so the check is on the parsed tree: it looks for the attribute access
    itself, wherever in the body it appears.
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    return any(
        isinstance(node, ast.Attribute)
        and node.attr == "_stop"
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        for node in ast.walk(tree)
    )


def test_plane_bridge_start_does_not_recall_the_retired_thread() -> None:
    """``start()`` must hand out a fresh stop event, not clear the shared one.

    ``stop()`` joins with a bounded timeout, so a slow thread can still be
    draining when ``start()`` runs. Clearing the event that thread is watching
    puts it back into its send loop -- PUSHing to the endpoint it was retired
    from, competing with the new thread for the same queue, and swallowing the
    send failures. That is silent message loss, which is what the retirement
    path exists to prevent.
    """
    from plugin.server.messaging import plane_bridge

    bridge = plane_bridge._Bridge()
    if not bridge._enabled:
        pytest.skip("message plane bridge disabled by configuration")

    bridge.start()
    first_stop = bridge._stop
    bridge.stop()
    assert first_stop.is_set()

    bridge.start()
    try:
        assert bridge._stop is not first_stop, "start() reused the retired thread's event"
        assert first_stop.is_set(), "start() recalled the retired thread"
    finally:
        bridge.stop()

    # The event only helps if the thread actually watches the one it was given.
    assert not _touches_self_stop(plane_bridge._Bridge._run)


def test_proactive_bridge_start_does_not_recall_the_retired_thread(monkeypatch) -> None:
    """Same hazard on the SUB side, with the same fix.

    A recalled proactive thread stays subscribed to the PUB endpoint of the
    plane that was just retired, and looks perfectly healthy while every
    proactive message it picks up goes to a socket nobody reads.
    """
    from plugin.server.messaging import proactive_bridge as pb

    if pb.zmq is None:
        pytest.skip("pyzmq not available")

    bridge = pb.ProactiveBridge()
    # This tests event ownership only; never connect to a running local server.
    monkeypatch.setattr(bridge, "_run", lambda stop, subscribed, finished: stop.wait(3))
    bridge.start()
    first_stop = bridge._stop
    assert bridge._thread is not None
    bridge.stop()
    assert first_stop.is_set()

    bridge.start()
    try:
        assert bridge._stop is not first_stop, "start() reused the retired thread's event"
        assert first_stop.is_set(), "start() recalled the retired thread"
    finally:
        bridge.stop()

    assert not _touches_self_stop(pb.ProactiveBridge._run)


@pytest.mark.asyncio
async def test_a_dead_message_bridge_unlatches_the_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sender thread counts toward liveness, exactly like the other two.

    It is the quietest of the three when it dies: ``_run`` returns if
    ``connect()`` fails during socket setup, long after ``start_bridge()``
    returned, and ``enqueue_delta`` keeps taking records afterwards. So
    ``publish_record`` answers True the whole time and the only visible symptom
    is silence -- until 4096 queue slots fill, which on a quiet plugin can be
    never. If the latch revalidation skipped it, every later manual plugin start
    would confirm a path over which nothing can travel.
    """
    service = module.ServerLifecycleService()
    built: list[object] = []
    stopped: list[str] = []
    bridge_alive = True

    class _Runner:
        def start(self) -> None:
            return None

        def stop(self) -> None:
            stopped.append("runner")

        def is_alive(self) -> bool:
            return True

        async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
            return True

    def _build(*, auth_token: str, on_record_accepted=None) -> object:
        runner = _Runner()
        built.append(runner)
        return runner

    monkeypatch.setattr(module, "build_message_plane_runner", _build)
    monkeypatch.setattr(module, "ingest_auth_token", lambda: "token")
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "stop_bridge", lambda: stopped.append("plane_bridge"))
    monkeypatch.setattr(module, "stop_proactive_bridge", lambda: stopped.append("proactive"))
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)
    monkeypatch.setattr(module, "message_bridge_is_alive", lambda: bridge_alive)

    assert await service.ensure_delivery_path_started() is True
    assert len(built) == 1

    # The sender thread leaves. The next entry must retire the whole path --
    # the plane and the proactive bridge are healthy, but repointing the sender
    # means letting its thread die and starting a new one, and that only happens
    # through a rebuild.
    bridge_alive = False
    assert await service.ensure_delivery_path_started() is False
    assert stopped == ["runner", "plane_bridge", "proactive"]
    assert len(built) == 2
    assert service._delivery_path_started is False


@pytest.mark.asyncio
async def test_a_message_bridge_that_died_during_setup_is_a_failed_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``start_bridge()`` returning is not the same as the bridge running.

    The sender waits for the ingest port and then connects, and it just returns
    when that connect fails -- nothing propagates back to the caller. Reporting
    the stage keeps the failure on THIS entry: the path is not latched, so the
    next plugin start retries instead of trusting it.
    """
    service = module.ServerLifecycleService()

    async def _start_plane() -> bool:
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _start_plane)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)
    monkeypatch.setattr(module, "message_bridge_is_alive", lambda: False)

    assert await service._start_delivery_path_locked() == ["message_bridge"]


def test_a_disabled_message_bridge_reports_alive() -> None:
    """Configuration turning the bridge off is not a failure to recover from.

    There is no thread to lose, and the callers of this use a False to tear the
    delivery path down and rebuild it -- which here would just rebuild the same
    nothing, on every single plugin start.
    """
    from plugin.server.messaging import plane_bridge

    bridge = plane_bridge._Bridge()
    bridge._enabled = False
    assert bridge._thread is None
    assert bridge.is_alive() is True


@pytest.mark.asyncio
async def test_a_raising_plane_start_does_not_start_the_bridges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plane that raised leaves nothing for the bridges to attach to.

    ``ProactiveBridge._run`` reads the PUB endpoint once at thread start and
    ``start()`` reuses a live thread, so a bridge started during a failed attempt
    is pinned to that attempt's endpoint. If the retry's
    ``build_message_plane_runner`` falls back to a different port, the bridge
    stays subscribed to a plane that is not the one running -- and it looks
    perfectly healthy while every proactive message goes nowhere.

    A probe that merely returned False is different: a real runner is assigned at
    the endpoint the bridges are about to read, so that path still starts them.
    """
    service = module.ServerLifecycleService()
    started: list[str] = []

    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: started.append("ingest_ep"))
    monkeypatch.setattr(module, "start_bridge", lambda: started.append("plane_bridge"))
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: started.append("proactive"))
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: True)

    async def _raises() -> bool:
        raise OSError("port busy")

    monkeypatch.setattr(service, "_start_message_plane", _raises)
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert started == [], "bridges were pinned to a failed attempt's endpoint"

    # A ZMQ bind failure must take the same degraded path. ZMQError derives from
    # ZMQBaseError(Exception) and is NOT an OSError, so the enumerated tuple this
    # block used to carry let it escape -- and through the newly shared
    # manual-start entry that surfaced as a 500 from the route instead of a
    # degraded start where the router's tools stay usable.
    import zmq

    async def _zmq_raises() -> bool:
        raise zmq.ZMQError(98, "Address already in use")

    monkeypatch.setattr(service, "_start_message_plane", _zmq_raises)
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert started == []

    # The probe-false path keeps its existing behaviour: it leaves a real runner
    # assigned at the endpoint the bridges are about to read, so they still start.
    # The stub has to assign one the way the real method does -- the guard asks
    # "is there a runner", and a stub that skips that would fake a retirement.
    sentinel = object()

    async def _unhealthy() -> bool:
        service._message_plane_runner = sentinel  # type: ignore[assignment]
        return False

    monkeypatch.setattr(service, "_start_message_plane", _unhealthy)
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert started == ["ingest_ep", "plane_bridge", "proactive"]

    # And a retirement (runner gone, no throw) must take the same early exit as
    # the throw: this is the case the first version of the guard missed.
    started.clear()
    service._message_plane_runner = None

    async def _retired() -> bool:
        service._message_plane_runner = None
        return False

    monkeypatch.setattr(service, "_start_message_plane", _retired)
    assert await service._start_delivery_path_locked() == ["message_plane"]
    assert started == [], "bridges were bound to a retired runner's endpoint"


@pytest.mark.asyncio
async def test_a_dead_proactive_bridge_is_a_failure_but_a_slow_one_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``wait_for_proactive_subscriber`` returns False for both; they differ.

    A live thread whose SUB has not attached yet heals on its own, so treating it
    as a failure would tear down a working plane. A thread that exited during
    socket setup returns False just as fast and never recovers -- and reporting
    THAT as success latched the path, so nothing ever restarted the bridge and
    every proactive message stayed undeliverable until a full shutdown.
    """
    service = module.ServerLifecycleService()

    async def _plane_ok() -> bool:
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _plane_ok)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: False)

    # Alive but slow: not a failure.
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: True)
    assert await service._start_delivery_path_locked() == []

    # Dead thread: a failure, and named so the warning tells the truth.
    monkeypatch.setattr(module, "proactive_bridge_is_alive", lambda: False)
    assert await service._start_delivery_path_locked() == ["proactive_bridge"]

    # Not double-counted when start_proactive_bridge already raised.
    def _boom() -> None:
        raise OSError("no socket")

    monkeypatch.setattr(module, "start_proactive_bridge", _boom)
    assert await service._start_delivery_path_locked() == ["proactive_bridge"]


@pytest.mark.asyncio
async def test_shutdown_itself_closes_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The producer side of the gate contract.

    The consumer-side test below sets ``_delivery_path_shutting_down`` by hand,
    so on its own it would stay green if someone deleted the two lines in
    ``shutdown()`` that close the gate -- and the race this PR closes would be
    back with a passing test attached. This pins the lines themselves.
    """
    service = module.ServerLifecycleService()
    service._delivery_path_started = True

    async def _noop_internal() -> object:
        return module._ShutdownResult(had_errors=False)

    monkeypatch.setattr(service, "_shutdown_internal", _noop_internal)

    await service.shutdown()

    assert service._delivery_path_shutting_down is True
    assert service._delivery_path_started is False


@pytest.mark.asyncio
async def test_shutdown_closes_the_gate_so_a_late_start_cannot_orphan_a_plane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manual plugin start racing teardown must not stand a new plane up.

    ``shutdown`` clears the latch, so without a gate the very next
    ``ensure_delivery_path_started`` would take the lock, see a cleared flag, and
    build a plane that ``_shutdown_internal`` has already walked past -- orphan
    threads and sockets, and a ``True`` flag describing a plane nobody owns.
    """
    service = module.ServerLifecycleService()
    starts: list[str] = []

    async def _start_plane() -> bool:
        starts.append("plane")
        service._message_plane_runner = _PLANE_STUB
        return True

    monkeypatch.setattr(service, "_start_message_plane", _start_plane)
    monkeypatch.setattr(module, "refresh_ingest_endpoint", lambda: None)
    monkeypatch.setattr(module, "start_bridge", lambda: None)
    monkeypatch.setattr(module, "start_proactive_bridge", lambda: None)
    monkeypatch.setattr(module, "wait_for_proactive_subscriber", lambda _t: True)

    # Simulate what shutdown() does to the gate, without driving real teardown.
    async with module._held(service._delivery_path_lock):
        service._delivery_path_shutting_down = True
        service._delivery_path_started = False

    await service.ensure_delivery_path_started()
    assert starts == []
    assert service._delivery_path_started is False

    # startup() reopens it: the same service instance is reused across a restart
    # in the same process, and a gate latched closed would mute the new run.
    async with module._held(service._delivery_path_lock):
        service._delivery_path_shutting_down = False
    await service.ensure_delivery_path_started()
    assert starts == ["plane"]
    assert service._delivery_path_started is True


def test_clear_static_ui_config_sync_pops_cached_ui_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from plugin.server.application.plugins import lifecycle_service

    plugins_map = {"demo": {"id": "demo", "static_ui_config": {"panel": "stale"}}}
    monkeypatch.setattr(lifecycle_service.state, "plugins", plugins_map)

    lifecycle_service._clear_static_ui_config_sync("demo")
    assert "static_ui_config" not in plugins_map["demo"]
    # Idempotent when absent or unknown plugin_id
    lifecycle_service._clear_static_ui_config_sync("demo")
    lifecycle_service._clear_static_ui_config_sync("missing")


@pytest.mark.asyncio
async def test_lifecycle_startup_reclaims_untracked_generations_when_host_state_missing_and_legacy_imported(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from plugin.server.application.plugins import permission_push as push_mod
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.gc import (
        GarbageCollectReport,
        reclaim_untracked_generations_sync,
    )
    from plugin.server.application.plugins.layout_migration import LayoutMigrationResult
    from plugin.server.infrastructure import host_state_store as hss_mod
    from plugin.server.infrastructure import legacy_host_state_import as import_mod
    from plugin.server.infrastructure import permission_switch as switch_mod

    exec_root = tmp_path / "exec"
    store = hss_mod.HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
        project_records_provider=list,
    )
    rel_gen, gen_dir = catalog.allocate_generation_dir("lost_state_plugin")
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "plugin.toml").write_text(
        '[plugin]\nid = "lost_state_plugin"\nname = "lost_state_plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    assert not store.path.exists()

    svc = module.ServerLifecycleService()
    reclaimed_calls: list[tuple[str, ...]] = []
    gc_calls: list[str] = []

    def _fake_import(target_store: hss_mod.HostStateStore):
        target_store.mutate(lambda _d: None)
        return SimpleNamespace(status="imported")

    class _FakeGC:
        def run(self):
            gc_calls.append("run")
            return GarbageCollectReport()

    async def _noop_async(*_a, **_kw):
        return None

    async def _empty_migrate():
        return LayoutMigrationResult()

    def _run_reclaim():
        res = reclaim_untracked_generations_sync(user_exec_root=exec_root, host_state_store=store)
        reclaimed_calls.append(res)
        return res

    monkeypatch.setattr(hss_mod, "get_host_state_store", lambda: store)
    monkeypatch.setattr(import_mod, "ensure_imported_or_load", _fake_import)
    monkeypatch.setattr(switch_mod.switch_store, "load", lambda: None)
    monkeypatch.setattr(push_mod.permission_push_service, "start", lambda: None)
    monkeypatch.setattr(svc._hot_reload_service, "wait_for_stopped", _noop_async)
    monkeypatch.setattr(svc._hot_reload_service, "start", lambda: False)
    monkeypatch.setattr(module, "emit_lifecycle_event", lambda _e: None)
    monkeypatch.setattr(svc, "_clear_runtime_state", lambda: None)
    monkeypatch.setattr(module, "migrate_legacy_plugin_layout", _empty_migrate)
    monkeypatch.setattr(module, "reclaim_untracked_generations_sync", _run_reclaim)
    monkeypatch.setattr(module, "PluginGarbageCollector", _FakeGC)
    monkeypatch.setattr(module, "get_install_source_manager", lambda: None)
    monkeypatch.setattr(module, "_ensure_plugin_router_started", _noop_async)
    monkeypatch.setattr(svc, "ensure_delivery_path_started", _noop_async)
    monkeypatch.setattr(svc, "_refresh_registry_and_start_autostart_plugins", _noop_async)
    monkeypatch.setattr(module.status_manager, "start_status_consumer", _noop_async)
    monkeypatch.setattr(module.metrics_collector, "start", _noop_async)

    await svc.startup()

    assert svc._host_state_ready is True
    assert svc._host_state_no_legacy_files is True
    assert reclaimed_calls == [(rel_gen,)]
    assert gc_calls == ["run"]
    assert store.get_install_record("lost_state_plugin")["rel_code_path"] == rel_gen


@pytest.mark.asyncio
async def test_startup_reclaims_untracked_generations_when_embedded_http_initialized_store_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import permission_push as push_mod
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.gc import (
        GarbageCollectReport,
        reclaim_untracked_generations_sync,
    )
    from plugin.server.application.plugins.layout_migration import LayoutMigrationResult
    from plugin.server.infrastructure import host_state_store as hss_mod
    from plugin.server.infrastructure import legacy_host_state_import as import_mod
    from plugin.server.infrastructure import permission_switch as switch_mod

    data_root = tmp_path / "data"
    config_dir = data_root / "config"
    config_dir.mkdir(parents=True)
    # Create one legacy file so embedded pre-init writes plugin_host_state.json on disk.
    (config_dir / import_mod.LEGACY_PERMISSION_SWITCH_FILENAME).write_text(
        '{"schema_version": 1, "checks_disabled": false}',
        encoding="utf-8",
    )

    exec_root = tmp_path / "exec"
    store = hss_mod.HostStateStore(path=data_root / hss_mod.HOST_STATE_FILENAME)
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
        project_records_provider=list,
    )
    rel_gen, gen_dir = catalog.allocate_generation_dir("embedded_lost_plugin")
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "plugin.toml").write_text(
        '[plugin]\nid = "embedded_lost_plugin"\nname = "embedded_lost_plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    # Embedded http_app initializes host state before ServerLifecycleService.startup().
    pre_init = import_mod.ensure_imported_or_load(
        store,
        data_root=data_root,
        config_dir=config_dir,
        user_exec_root=exec_root,
    )
    assert pre_init.status == "imported"
    assert store.path.exists()

    svc = module.ServerLifecycleService()
    reclaimed_calls: list[tuple[str, ...]] = []

    class _FakeGC:
        def run(self):
            return GarbageCollectReport()

    async def _noop_async(*_a, **_kw):
        return None

    async def _empty_migrate():
        return LayoutMigrationResult()

    def _run_reclaim():
        res = reclaim_untracked_generations_sync(user_exec_root=exec_root, host_state_store=store)
        reclaimed_calls.append(res)
        return res

    monkeypatch.setattr(hss_mod, "get_host_state_store", lambda: store)
    monkeypatch.setattr(switch_mod.switch_store, "load", lambda: None)
    monkeypatch.setattr(push_mod.permission_push_service, "start", lambda: None)
    monkeypatch.setattr(svc._hot_reload_service, "wait_for_stopped", _noop_async)
    monkeypatch.setattr(svc._hot_reload_service, "start", lambda: False)
    monkeypatch.setattr(module, "emit_lifecycle_event", lambda _e: None)
    monkeypatch.setattr(svc, "_clear_runtime_state", lambda: None)
    monkeypatch.setattr(module, "migrate_legacy_plugin_layout", _empty_migrate)
    monkeypatch.setattr(module, "reclaim_untracked_generations_sync", _run_reclaim)
    monkeypatch.setattr(module, "PluginGarbageCollector", _FakeGC)
    monkeypatch.setattr(module, "get_install_source_manager", lambda: None)
    monkeypatch.setattr(module, "_ensure_plugin_router_started", _noop_async)
    monkeypatch.setattr(svc, "ensure_delivery_path_started", _noop_async)
    monkeypatch.setattr(svc, "_refresh_registry_and_start_autostart_plugins", _noop_async)
    monkeypatch.setattr(module.status_manager, "start_status_consumer", _noop_async)
    monkeypatch.setattr(module.metrics_collector, "start", _noop_async)

    await svc.startup()

    assert svc._host_state_ready is True
    assert svc._host_state_no_legacy_files is False
    assert reclaimed_calls == [(rel_gen,)]
    assert store.get_install_record("embedded_lost_plugin")["rel_code_path"] == rel_gen

    # A second startup in the same process must not re-run reclaim once consumed.
    await svc.startup()
    assert reclaimed_calls == [(rel_gen,)]


@pytest.mark.asyncio
async def test_startup_reclaims_untracked_generations_before_legacy_layout_migration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import permission_push as push_mod
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.gc import (
        GarbageCollectReport,
        reclaim_untracked_generations_sync,
    )
    from plugin.server.application.plugins.layout_migration import LayoutMigrationResult
    from plugin.server.infrastructure import host_state_store as hss_mod
    from plugin.server.infrastructure import permission_switch as switch_mod

    exec_root = tmp_path / "exec"
    store = hss_mod.HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
        project_records_provider=list,
    )
    rel_gen, gen_dir = catalog.allocate_generation_dir("demo")
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nname = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    svc = module.ServerLifecycleService()
    events: list[str] = []

    async def _noop_async(*_a, **_kw):
        return None

    def _run_reclaim():
        events.append("reclaim")
        return reclaim_untracked_generations_sync(user_exec_root=exec_root, host_state_store=store)

    async def _migrate_layout():
        # By the time layout migration runs, reclaim must already have registered
        # the existing .g/ generation in HostStateStore.
        assert store.get_install_record("demo") is not None
        assert store.get_install_record("demo")["rel_code_path"] == rel_gen
        events.append("migrate")
        return LayoutMigrationResult()

    class _FakeGC:
        def run(self):
            events.append("gc")
            return GarbageCollectReport()

    monkeypatch.setattr(hss_mod, "get_host_state_store", lambda: store)
    monkeypatch.setattr(switch_mod.switch_store, "load", lambda: None)
    monkeypatch.setattr(push_mod.permission_push_service, "start", lambda: None)
    monkeypatch.setattr(svc._hot_reload_service, "wait_for_stopped", _noop_async)
    monkeypatch.setattr(svc._hot_reload_service, "start", lambda: False)
    monkeypatch.setattr(module, "emit_lifecycle_event", lambda _e: None)
    monkeypatch.setattr(svc, "_clear_runtime_state", lambda: None)
    monkeypatch.setattr(module, "reclaim_untracked_generations_sync", _run_reclaim)
    monkeypatch.setattr(module, "migrate_legacy_plugin_layout", _migrate_layout)
    monkeypatch.setattr(module, "PluginGarbageCollector", _FakeGC)
    monkeypatch.setattr(module, "get_install_source_manager", lambda: None)
    monkeypatch.setattr(module, "_ensure_plugin_router_started", _noop_async)
    monkeypatch.setattr(svc, "ensure_delivery_path_started", _noop_async)
    monkeypatch.setattr(svc, "_refresh_registry_and_start_autostart_plugins", _noop_async)
    monkeypatch.setattr(module.status_manager, "start_status_consumer", _noop_async)
    monkeypatch.setattr(module.metrics_collector, "start", _noop_async)

    await svc.startup()

    assert events == ["reclaim", "migrate", "gc"]
