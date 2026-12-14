"""Server lifecycle orchestration."""
from __future__ import annotations

import atexit
import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Coroutine, Protocol, TYPE_CHECKING, runtime_checkable

if TYPE_CHECKING:
    from plugin.server.application.conversations import ConversationService

from plugin.core.state import state
from plugin.core.status import status_manager
from plugin.logging_config import get_logger
from plugin.utils.time_utils import now_iso
from plugin.server.application.install_source import StartupReconciler, get_install_source_manager
from plugin.server.application.plugins import PluginLifecycleService, PluginRegistryService
from plugin.server.application.plugins.capability_analysis_service import (
    schedule_analysis_many,
)
from plugin.server.application.plugins.gc import (
    PluginGarbageCollector,
    reclaim_untracked_generations_sync,
)
from plugin.server.application.plugins.hot_reload_service import hot_reload_service
from plugin.server.application.plugins.layout_migration import migrate_legacy_plugin_layout
from plugin.server.application.plugins.operation_lock import (
    _CrossLoopLock,
    serialized_plugin_operation,
)
from plugin.server.messaging.bus_subscriptions import bus_subscription_manager
from plugin.server.messaging.lifecycle_events import emit_lifecycle_event
from plugin.server.messaging.plane_bridge import (
    ingest_auth_token,
    message_bridge_is_alive,
    refresh_ingest_endpoint,
    start_bridge,
    stop_bridge,
)
from plugin.server.messaging.proactive_bridge import (
    proactive_bridge_is_alive,
    start_proactive_bridge,
    stop_proactive_bridge,
    wait_for_proactive_subscriber,
)
from plugin.server.messaging.plane_runner import MessagePlaneRunner, build_message_plane_runner
from plugin.server.monitoring.metrics import metrics_collector
from plugin.server.messaging.request_router import plugin_router
from plugin.settings import PLUGIN_SHUTDOWN_TIMEOUT, PLUGIN_SHUTDOWN_TOTAL_TIMEOUT
logger = get_logger("server.lifecycle")


# Maximum wait for the ProactiveBridge SUB to connect. The bridge now connects and subscribes immediately on startup; normally
# it is ready within microseconds. This timeout is only a safety net, short enough not to make the app appear frozen if startup fails.
_PROACTIVE_SUBSCRIBER_WAIT_SECONDS = 3.0


# How many consecutive failed health probes a nominally-alive runner gets before
# it is retired and rebuilt. Small on purpose: each probe is a 1s bound and only
# runs when something calls in, so three is a real chance to finish starting
# without leaving a wedged plane in place indefinitely.
_MAX_PLANE_PROBE_FAILURES = 3


@asynccontextmanager
async def _held(lock: _CrossLoopLock) -> AsyncIterator[None]:
    """``async with`` for ``_CrossLoopLock``, which exposes acquire/release only.

    Waiting inherits any ``bounded_operation_wait`` budget in force, so a plugin
    start that cannot get the lock in time raises ``PluginOperationBusy`` and the
    route answers 409 instead of hanging. ``startup()`` runs outside any budget
    and therefore waits.
    """
    await lock.acquire()
    try:
        yield
    finally:
        lock.release()


async def _on_subscription_loop(operation: Coroutine[Any, Any, None]) -> None:
    """Keep the existing subscription manager on the loop that started it."""
    task = getattr(bus_subscription_manager, "_task", None)
    owner = task.get_loop() if isinstance(task, asyncio.Task) else None
    if owner is not None and owner is not asyncio.get_running_loop() and owner.is_running():
        try:
            future = asyncio.run_coroutine_threadsafe(operation, owner)
        except RuntimeError:
            operation.close()
            raise
        await asyncio.wrap_future(future)
    else:
        await operation


@runtime_checkable
class _PluginHostContract(Protocol):
    async def start(self) -> None: ...

    async def shutdown(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None: ...


@dataclass(slots=True)
class _ShutdownResult:
    had_errors: bool


class ServerLifecycleService:
    def __init__(self) -> None:
        self._message_plane_runner: MessagePlaneRunner | None = None
        self._conversation_service: ConversationService | None = None
        self._conversation_service_ready = False
        self._plugin_registry_service = PluginRegistryService()
        self._plugin_lifecycle_service = PluginLifecycleService()
        # Guards ``ensure_delivery_path_started`` so the startup lifecycle and a
        # concurrent manual plugin start cannot both bring the plane up.
        #
        # Cross-loop, not ``asyncio.Lock``: the two callers genuinely run on
        # different loops in different threads. ``startup()`` is awaited from the
        # agent's loop (app/agent_server/plugin_host.py
        # ``_ensure_plugin_lifecycle_started``), while ``POST /plugin/{id}/start``
        # runs on the embedded plugin server's own loop in the ``plugin-server``
        # thread. An ``asyncio.Lock`` binds its waiter futures to whichever loop
        # first contends on it; the other loop then raises "attached to a
        # different loop", and a release from the wrong loop does not wake the
        # waiter -- so the exact race this lock exists for is the one that would
        # break it. ``_CrossLoopLock`` keeps its state under a ``threading.Lock``
        # and schedules each wake onto that waiter's own loop.
        self._delivery_path_lock = _CrossLoopLock()
        self._delivery_path_started = False
        # Closed by ``shutdown`` under the same lock. Without it, a manual plugin
        # start could win the lock after shutdown reset the flag and stand a fresh
        # plane up that teardown has already walked past -- orphan threads and
        # sockets, plus a ``True`` flag describing a plane nobody owns.
        self._delivery_path_shutting_down = False
        # Consecutive failed health probes against the CURRENT runner. Reset on a
        # healthy probe and whenever the runner is replaced.
        self._plane_probe_failures = 0
        # Plugin source hot-reload watcher (no-op unless NEKO_PLUGIN_HOT_RELOAD
        # is enabled). Must stop before the hosts below: a reload firing
        # mid-teardown would race the shutdown it is being torn down by.
        self._hot_reload_service = hot_reload_service
        self._hot_reload_started = False
        # True between a completed ``startup`` and the next ``shutdown``. An
        # embedded server answers HTTP before then (agent_server starts the
        # lifecycle only when user plugins are switched on), with an empty registry.
        self._running = False
        self._host_state_ready = True
        self._host_state_no_legacy_files = False

    @property
    def running(self) -> bool:
        return self._running

    def _read_conversation_message(self, message_id: str) -> dict | None:
        reader = getattr(self._message_plane_runner, "get_conversation_message", None)
        return reader(message_id) if callable(reader) else None

    def _update_conversation_message(self, message_id: str, fields: dict) -> dict | None:
        update = getattr(self._message_plane_runner, "update_conversation_message", None)
        return update(message_id, fields) if callable(update) else None

    def _accept_conversation_record(self, event: dict) -> None:
        bus_subscription_manager.accept_conversation_record(event)

    def conversation_service(self, *, require_ready: bool = True) -> ConversationService | None:
        """Gate reads on health while preserving retained fact ingress."""
        if require_ready and (self._delivery_path_shutting_down or not self._conversation_service_ready):
            return None
        if require_ready and not self._message_plane_runner_is_alive():
            self._conversation_service_ready = False
            return None
        return self._conversation_service

    async def probe_conversation_service(self) -> ConversationService | None:
        """Recheck an existing plane for a cold read without starting resources."""
        async with _held(self._delivery_path_lock):
            if (
                not self._delivery_path_shutting_down
                and self._conversation_service is not None
                and self._message_plane_runner is not None
                and self.conversation_service() is None
            ):
                await self._check_message_plane_health()
        return self.conversation_service()

    @staticmethod
    def _get_plugin_hosts_snapshot() -> dict[str, object]:
        with state.acquire_plugin_hosts_read_lock():
            return dict(state.plugin_hosts)

    @staticmethod
    def _clear_runtime_state() -> None:
        with state.acquire_plugin_hosts_write_lock():
            stale_hosts = list(state.plugin_hosts.items())
            for plugin_id, host in stale_hosts:
                process_obj = getattr(host, "process", None)
                if process_obj is None:
                    continue
                try:
                    is_alive = bool(process_obj.is_alive())
                except (AttributeError, RuntimeError, OSError, TypeError, ValueError):
                    is_alive = False
                if not is_alive:
                    continue
                try:
                    process_obj.terminate()
                    process_obj.join(timeout=1.0)
                except (AttributeError, RuntimeError, OSError, TypeError, ValueError) as exc:
                    logger.warning(
                        "failed to terminate stale plugin process: plugin_id={}, err_type={}, err={}",
                        plugin_id,
                        type(exc).__name__,
                        str(exc),
                    )
                    continue
                try:
                    still_alive = bool(process_obj.is_alive())
                except (AttributeError, RuntimeError, OSError, TypeError, ValueError):
                    still_alive = False
                if still_alive:
                    try:
                        process_obj.kill()
                        process_obj.join(timeout=0.5)
                    except (AttributeError, RuntimeError, OSError, TypeError, ValueError) as exc:
                        logger.warning(
                            "failed to kill stale plugin process: plugin_id={}, err_type={}, err={}",
                            plugin_id,
                            type(exc).__name__,
                            str(exc),
                        )
                    else:
                        logger.debug("killed stale plugin process after terminate timeout: plugin_id={}", plugin_id)
                else:
                    logger.debug("cleaned stale plugin process: plugin_id={}", plugin_id)
            state.plugin_hosts.clear()

        with state.acquire_plugins_write_lock():
            state.plugins.clear()

        with state.acquire_event_handlers_write_lock():
            state.event_handlers.clear()

    def _delivery_path_threads_alive(self) -> bool:
        """Whether the components a latched path promises are still running.

        Cheap by construction: all three are thread checks, so this can sit on
        the per-plugin-start fast path. A bridge that never started cannot reach
        here -- the path would not have latched in the first place, because
        ``_start_delivery_path_locked`` reports it as a failed stage.

        The message bridge belongs here for the same reason the other two do,
        and it is the quietest of the three when it dies: its sender thread
        returns if ``connect()`` fails during socket setup, well after
        ``start_bridge()`` returned, and its queue keeps accepting records
        afterwards. Leaving it out would let this answer True for a path over
        which no plugin message can travel.
        """
        return (
            self._message_plane_runner_is_alive()
            and message_bridge_is_alive()
            and proactive_bridge_is_alive()
        )

    def _message_plane_runner_is_alive(self) -> bool:
        """Whether the runner's own threads are up. Unknown counts as alive."""
        runner = self._message_plane_runner
        if runner is None:
            return False
        probe = getattr(runner, "is_alive", None)
        if not callable(probe):
            # An implementation with no thread state to report. Treat it as
            # coming up so the bounded probe counter, not this, decides.
            return True
        try:
            return bool(probe())
        except Exception as exc:
            logger.warning(
                "message_plane liveness check failed: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            return True

    def _close_conversation_service(self) -> None:
        self._conversation_service_ready = False
        service = self._conversation_service
        self._conversation_service = None
        bus_subscription_manager.set_conversation_observers()
        if service is not None:
            service.close()

    async def _retire_message_plane(self) -> None:
        """Tear the plane AND both bridges down so a later entry rebuilds them all.

        The bridges have to go too. Each connects its socket once, inside its own
        thread: the plane bridge PUSHes to the ingest endpoint it read at connect
        time and swallows send failures, and ``ProactiveBridge`` reads the PUB
        endpoint once at thread start. Neither ever reconnects, and both
        ``start()`` calls return early on a live thread. So a rebuild that lands
        on fallback ports -- likely, since the retired plane may not have released
        its own yet -- would leave two healthy-looking threads talking to an
        endpoint nobody serves, and the next probe would latch the path as ready
        on top of that. ``refresh_ingest_endpoint()`` does not save the plane
        bridge either: it updates the field a running thread has already read.

        Runs off the event loop: each stop joins its thread.
        """
        runner = self._message_plane_runner
        self._message_plane_runner = None
        self._plane_probe_failures = 0

        def _teardown() -> None:
            for what, stop in (
                ("message_plane runner", getattr(runner, "stop", None)),
                ("message bridge", stop_bridge),
                ("proactive bridge", stop_proactive_bridge),
            ):
                if stop is None:
                    continue
                try:
                    stop()
                except Exception as exc:
                    # All of it is being discarded; a failed stop must not abort
                    # the retry that is trying to recover delivery.
                    logger.warning(
                        "failed to stop the retired {}: err_type={}, err={}",
                        what,
                        type(exc).__name__,
                        str(exc),
                    )

        try:
            await _on_subscription_loop(
                bus_subscription_manager.invalidate_conversations("message_plane_reset")
            )
        finally:
            try:
                self._close_conversation_service()
            finally:
                await asyncio.to_thread(_teardown)

    async def _check_message_plane_health(self) -> bool:
        """Probe the current runner. Never raises; a failed probe is ``False``.

        Liveness is part of "healthy", not a fallback consulted after a failed
        probe. ``PythonMessagePlaneRunner.health_check`` reaches the RPC endpoint
        only, so an ingest thread that exited while RPC kept serving answers
        healthy: the plane accepts no records, yet the delivery path latches as
        ready and nothing ever re-probes it. Checked first because it is cheap
        and skips the 1s probe when the threads are already gone.
        """
        runner = self._message_plane_runner
        if runner is None:
            self._conversation_service_ready = False
            return False
        if not self._message_plane_runner_is_alive():
            self._conversation_service_ready = False
            logger.warning(
                "message_plane threads are not all running; treating it as "
                "unhealthy even if its RPC endpoint still answers"
            )
            return False
        try:
            health_check_async = getattr(runner, "health_check_async", None)
            if health_check_async is not None and asyncio.iscoroutinefunction(health_check_async):
                healthy = bool(await health_check_async(timeout_s=1.0))
            else:
                # Sync probes stay off the shared event loop.
                healthy = bool(await asyncio.to_thread(runner.health_check, timeout_s=1.0))
        except (RuntimeError, ValueError, TypeError, OSError, AttributeError) as exc:
            logger.warning(
                "message_plane health check failed: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            healthy = False
        self._conversation_service_ready = healthy
        return healthy

    async def _start_message_plane(self) -> bool:
        """Start the plane, or verify the one already standing. Returns usability."""
        if self._message_plane_runner is not None:
            # An earlier attempt in this run already stood the plane up and only
            # a later step (endpoint refresh, or a bridge) failed. Building a
            # second runner would strand the first one's threads and sockets --
            # and worse, the first still holds the configured ports, so the
            # replacement's port fallback picks DIFFERENT ones and the bridge
            # ends up refreshed onto a plane that is not the one running. Both
            # bridges guard on their own thread being alive, so reusing here
            # makes a retry re-run exactly the parts that failed and nothing else.
            #
            # Re-probed, not assumed: a non-null runner only means ``start()``
            # did not raise. The first attempt's probe may have failed or come
            # back false, and that path deliberately leaves the runner assigned
            # ("it may still be starting"). Reusing it unverified would let the
            # bridges come up against a plane that never arrived and latch the
            # whole path as ready -- push_message would keep answering
            # submitted=True with nothing behind it, which is the exact failure
            # this branch exists to prevent.
            if not await self._check_message_plane_health():
                self._plane_probe_failures += 1
                alive = self._message_plane_runner_is_alive()
                # Keeping an unhealthy runner instead of rebuilding avoids handing
                # its ports to a second one -- but kept unconditionally it is kept
                # FOREVER: nothing else stops it, so a runner whose threads died,
                # or one that simply never answers, would fail every future probe
                # and no manual plugin start could ever recover delivery short of
                # a full lifecycle shutdown. Retire it when its threads are gone,
                # or after a bounded number of failed probes when it is nominally
                # alive but never becomes usable -- by then its ports are the
                # lesser problem.
                if not alive or self._plane_probe_failures >= _MAX_PLANE_PROBE_FAILURES:
                    logger.warning(
                        "retiring the message_plane runner after {} failed "
                        "probe(s) (threads_alive={}); the next entry rebuilds it",
                        self._plane_probe_failures,
                        alive,
                    )
                    await self._retire_message_plane()
                else:
                    logger.warning(
                        "message_plane is still not healthy (probe {} of {}); "
                        "keeping it for the next retry rather than rebuilding, so "
                        "its ports are not handed to a second runner",
                        self._plane_probe_failures,
                        _MAX_PLANE_PROBE_FAILURES,
                    )
                return False
            self._plane_probe_failures = 0
            logger.debug("message_plane already running; reusing it for this retry")
            return True
        # Same process mints the credential and starts the plane that must
        # accept it; start_bridge() below is the only writer.
        if self._conversation_service is None:
            from plugin.server.application.conversations import ConversationService

            self._conversation_service = ConversationService(
                self._read_conversation_message,
                update_message=self._update_conversation_message,
            )
            bus_subscription_manager.set_conversation_observers(
                on_record=self._conversation_service.accept_message,
                on_fact=self._conversation_service.accept_fact,
            )
        try:
            self._message_plane_runner = build_message_plane_runner(
                auth_token=ingest_auth_token(),
                on_record_accepted=self._accept_conversation_record,
            )
            self._plane_probe_failures = 0
            self._message_plane_runner.start()
        except Exception:
            await self._retire_message_plane()
            raise
        if not await self._check_message_plane_health():
            # Counts toward the same budget the reuse branch spends: this is
            # failure #1 against this runner, not a free one.
            self._plane_probe_failures += 1
            # Symmetric with the reuse branch, and for the same reason. Latching
            # here would be permanent: nothing re-probes a path already marked
            # started, so a plane that never arrived would keep answering
            # ``submitted=True`` for the life of the process.
            #
            # Reporting failure costs nothing the old tolerance was buying. The
            # runner stays assigned and both bridges still come up -- the next
            # entry takes the reuse branch above, re-probes, and latches as soon
            # as the plane is actually there. A plane that was merely slow (the
            # probe is a 1s bound) recovers on its own; one that never arrives
            # keeps saying so.
            logger.warning(
                "message_plane health check returned false; it may still be "
                "starting, so the path is left unlatched for the next entry to "
                "re-probe rather than marked ready"
            )
            return False
        return True

    async def _refresh_registry_and_start_autostart_plugins(self) -> None:
        try:
            refresh_result = await self._plugin_registry_service.refresh_registry()
            logger.info(
                "plugin registry refresh completed: added={}, updated={}, removed={}, failed={}",
                len(refresh_result.get("added", [])),
                len(refresh_result.get("updated", [])),
                len(refresh_result.get("removed", [])),
                len(refresh_result.get("failed", [])),
            )
            # Split into two groups: "safe to start concurrently" and "must start in order." Dependency checks (core/dependency.py's
            # _find_plugins_by_entry) read state.event_handlers — the dependency must already have started and registered its handler,
            # so a plugin declaring a dependency cannot start at the same time as its provider.
            # Each group preserves its existing topological order; see
            # registry_service._get_autostart_plugin_groups_sync。
            independent_ids, ordered_ids = (
                await self._plugin_registry_service.list_autostart_plugin_groups()
            )
        except Exception as exc:
            logger.error(
                "plugin registry refresh failed at startup: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            return

        # Queue capability analysis for every registered plugin in one thread
        # hop before autostart begins.
        with state.acquire_plugins_read_lock():
            analysis_ids = list(state.plugins)
        await asyncio.to_thread(schedule_analysis_many, analysis_ids)

        if not independent_ids and not ordered_ids:
            logger.warning("no autostart plugins discovered at startup; plugins may need manual start")
            return

        # Independent plugins start in bounded concurrent waves. Each wave
        # releases the operation lock after its starts finish, so queued
        # management requests can run before the next wave. Dependents retain
        # serial starts. Setting concurrency to 1 restores per-plugin locking.
        result = await self._plugin_lifecycle_service.start_plugins_batch(
            independent_ids,
            ordered_ids,
        )
        logger.debug(
            "autostart batch finished: started={}, failed={}, independent={}, ordered={}",
            len(result.get("started") or []),
            len(result.get("failed") or []),
            len(independent_ids),
            len(ordered_ids),
        )

    @serialized_plugin_operation
    async def _migrate_layout_and_reconcile_install_sources(self) -> None:
        """Run startup layout mutations under the shared plugin operation lock."""

        # Recover untracked .g/<8hex>/<plugin_id> generations BEFORE
        # migrate_legacy_plugin_layout() runs so existing .g/ generations on disk
        # are registered in HostStateStore before flat legacy directories can
        # collide with or overwrite them.
        if self._host_state_ready:
            from plugin.server.infrastructure.host_state_store import get_host_state_store

            try:
                store = get_host_state_store()
            except Exception:
                store = None
            pending_reclaim = (
                store.consume_untracked_generation_reclaim_pending()
                if store is not None
                else False
            )
            if self._host_state_no_legacy_files or pending_reclaim:
                try:
                    reclaimed = await asyncio.to_thread(reclaim_untracked_generations_sync)
                    if reclaimed:
                        logger.warning(
                            "reclaimed untracked .g generations after host state reset: {}",
                            list(reclaimed),
                        )
                except Exception as exc:
                    logger.warning(
                        "startup untracked generation reclaim failed: err_type={}, err={}",
                        type(exc).__name__,
                        str(exc),
                    )

        try:
            migration_result = await migrate_legacy_plugin_layout()
            if migration_result.migrated:
                logger.info(
                    "legacy plugin layout migration completed: migrated={}",
                    list(migration_result.migrated),
                )
            for issue in migration_result.blocked:
                logger.warning(
                    "legacy plugin layout migration blocked: code={}, plugin_id={}, path={}, error={}",
                    issue.code,
                    issue.plugin_id,
                    issue.path,
                    issue.message,
                )
        except Exception as exc:
            # Migration is safety infrastructure, but a damaged legacy plugin
            # must not prevent the server from starting in read-only/degraded
            # mode. Registry refresh below may still discover valid roots.
            logger.error(
                "legacy plugin layout migration failed: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            return

        # Drain deferred pending_gc entries and sweep orphaned .g/.v dirs BEFORE
        # StartupReconciler scans disk so uninstalled generations never linger.
        if not self._host_state_ready:
            logger.warning(
                "skipping startup plugin garbage collection because host state import/load failed or was deferred"
            )
        else:
            try:
                gc_report = await asyncio.to_thread(PluginGarbageCollector().run)
                if gc_report.total_deleted:
                    logger.info(
                        "startup plugin garbage collection completed: deleted={}, pending_failed={}",
                        gc_report.total_deleted,
                        len(gc_report.pending_gc_failed),
                    )
            except Exception as exc:
                logger.warning(
                    "startup plugin garbage collection failed: err_type={}, err={}",
                    type(exc).__name__,
                    str(exc),
                )

        # In embedded-agent mode the HTTP lifespan starts before the
        # externally managed plugin lifecycle. Its install-source manager has
        # therefore already reconciled the pre-migration layout and may have
        # soft-deleted entries that the migration just restored. Replay it
        # while the same operation lock remains held.
        try:
            install_source_manager = get_install_source_manager()
            if install_source_manager is not None:
                await StartupReconciler(
                    install_source_manager, prune_uninstalled_grants=True
                ).run()
        except Exception as exc:
            logger.error(
                "install-source reconciliation after layout migration failed: "
                "err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )

    async def startup(self) -> None:
        self._running = False
        # A short shutdown wait may leave an old shielded reload alive. Drain it
        # while both gates remain closed before admitting the next server run.
        await self._hot_reload_service.wait_for_stopped()
        # Reopen the gate a previous shutdown closed: this service instance is
        # reused across a restart in the same process, and a latched-closed gate
        # would make every delivery-path start a no-op for the new run.
        async with _held(self._delivery_path_lock):
            self._delivery_path_shutting_down = False
        from plugin.core.shared_host import get_shared_host_manager

        # Reopen the shared host manager BEFORE lifting the plugin-operation gate
        # (with no intervening await) so manual starts during restart keep
        # returning retryable 409 instead of 500.
        get_shared_host_manager().reopen()
        # Reset the plugin-operation gate too: the gate set during shutdown makes start_plugin reject launches,
        # so it must be released after restart or every plugin startup returns 409.
        from plugin.server.application.plugins import lifecycle_service as _lifecycle_module
        _lifecycle_module._operations_shutting_down = False
        from plugin.server.application.plugins import call_audit
        call_audit.reopen()
        # From here on every use is audited (last use / unused for 30 days).
        from plugin.server.application.plugins.permission_usage import record_coverage_start, start_summary_saver
        record_coverage_start()
        # Keeps last uses past audit rotation and lost entries (usage_summary.json).
        start_summary_saver()
        # Ensure plugin_host_state.json is imported from legacy files (or loaded)
        # once before switch_store.load() and StartupReconciler run.
        self._host_state_ready = True
        self._host_state_no_legacy_files = False
        try:
            from plugin.server.infrastructure.host_state_store import get_host_state_store
            from plugin.server.infrastructure.legacy_host_state_import import (
                ensure_imported_or_load,
            )

            store = get_host_state_store()
            store_path = getattr(store, "path", None)
            existed_before_import = bool(
                store_path is not None and store_path.exists()
            )
            import_result = await asyncio.to_thread(
                ensure_imported_or_load, store
            )
            import_status = getattr(import_result, "status", None)
            if import_status == "corrupt_locked":
                self._host_state_ready = False
            elif not existed_before_import and import_status in {
                "no_legacy_files",
                "imported",
            }:
                self._host_state_no_legacy_files = True
        except Exception as exc:
            self._host_state_ready = False
            if getattr(exc, "code", None) == "CLOUDSAVE_WRITE_FENCE_ACTIVE":
                logger.warning(
                    "host state legacy import deferred at startup due to maintenance mode: {}",
                    exc,
                )
            else:
                logger.error(
                    "host state legacy import/load failed at startup: err_type={}, err={}",
                    type(exc).__name__,
                    str(exc),
                )
        # Load the master switch's host setting before anything asks for it;
        # checks only ever read the cached value.
        from plugin.server.infrastructure.permission_switch import switch_store
        await asyncio.to_thread(switch_store.load)
        from plugin.core.capability_policy import startup_notices
        for notice in startup_notices():
            logger.warning("{}", notice)
        # Keeps running plugins' ctx.permissions in step with the store.
        from plugin.server.application.plugins.permission_push import permission_push_service
        permission_push_service.start()

        try:
            emit_lifecycle_event({"type": "server_startup_begin", "plugin_id": "server", "time": now_iso()})
        except Exception as exc:
            logger.warning("failed to emit server_startup_begin event: {}", exc)

        self._clear_runtime_state()

        await self._migrate_layout_and_reconcile_install_sources()

        # Router only. The delivery path is started below on ``self`` -- going
        # through ``ensure_plugin_messaging_started`` here would start it on the
        # module singleton instead, which is the same object in production and a
        # second message plane anywhere else.
        await _ensure_plugin_router_started()

        await self.ensure_delivery_path_started()

        self._install_shared_host_migration_handler()

        from plugin.core.standby_pool import get_standby_shell_pool
        from plugin.server.application.runtime.lazy_activation_service import (
            get_lazy_activation_service,
        )

        get_standby_shell_pool().reopen()
        get_lazy_activation_service().reset_session_state()

        await self._refresh_registry_and_start_autostart_plugins()
        logger.debug("bus subscription manager started")

        def _get_hosts() -> dict[str, object]:
            return self._get_plugin_hosts_snapshot()

        await status_manager.start_status_consumer(plugin_hosts_getter=_get_hosts)
        logger.debug("status consumer started")

        await metrics_collector.start(plugin_hosts_getter=_get_hosts)
        logger.debug("metrics collector started")

        from plugin.server.application.runtime.lazy_activation_service import (
            get_lazy_activation_service,
        )

        await get_lazy_activation_service().start()
        logger.debug("lazy activation service started")

        # No-op on shutdown: PLUGIN_HOT_RELOAD defaults to false and must be explicitly enabled.
        self._hot_reload_started = self._hot_reload_service.start()
        # Discovery has run: the registry now reflects the plugin sources.
        self._running = True
        try:
            emit_lifecycle_event({"type": "server_startup_ready", "plugin_id": "server", "time": now_iso()})
        except Exception as exc:
            logger.warning("failed to emit server_startup_ready event: {}", exc)

    async def ensure_delivery_path_started(self) -> bool:
        """Bring up message plane + both bridges. Idempotent; safe to call twice.

        Returns whether plugin messages can actually be delivered. Callers start
        plugins either way -- refusing would break tool calls, which travel the
        router and work fine -- but they must not do it silently: a plugin
        brought up over a dead path pushes alerts that go nowhere while
        ``push_message()`` answers ``submitted=True``, which is the failure this
        whole mechanism exists to end.

        Everything a plugin says to the character -- ``push_message``, alerts,
        screenshots -- travels this path. The request router does NOT: it carries
        entry triggers and ``@llm_tool`` calls, which is why a half-started server
        can dispatch tools perfectly while every proactive message vanishes.

        That asymmetry was reachable in production. ``ensure_plugin_messaging_started``
        (the lazy path behind ``POST /plugin/{id}/start``) started only the router,
        so a plugin started by hand before the startup lifecycle reached this block
        ran with no delivery path at all -- while ``push_message()`` kept answering
        ``submitted=True``. Observed 2026-09-10: the Minecraft plugin dispatched a
        task fine, then emitted four priority-9 alerts including the character's
        own death, and not one reached the dialog LLM. Nothing logged above DEBUG.
        Both entry points funnel through here now.
        """
        async with _held(self._delivery_path_lock):
            if self._delivery_path_shutting_down:
                # Teardown owns the plane from here on. Standing a new one up now
                # would leak it past ``_shutdown_internal``, which has already
                # decided what there was to stop.
                logger.debug("delivery path start skipped: shutting down")
                return False
            await _on_subscription_loop(bus_subscription_manager.start())
            if self._delivery_path_started:
                # Revalidated, not trusted. Everything else in this file makes a
                # failure visible; a latch that is never re-read would quietly
                # become the last lie left: a thread that dies AFTER the probe
                # that latched it is never noticed, because this fast path never
                # reaches ``_start_message_plane`` where the liveness check
                # lives. Manual plugin starts keep answering "path is fine" and
                # nothing ever retires the corpse.
                #
                # Liveness only -- thread checks, essentially free. A full RPC
                # probe here would put a 1s round-trip on every plugin start to
                # catch the narrower "alive but wedged" case, which the unlatched
                # path already probes for.
                if self._delivery_path_threads_alive():
                    return True
                logger.warning(
                    "delivery path was marked ready but its threads are gone; "
                    "retiring and rebuilding it"
                )
                self._delivery_path_started = False
                # Retire here rather than letting the reuse branch discover it,
                # so this single entry recovers instead of spending one call to
                # notice and another to rebuild.
                await self._retire_message_plane()
            # Latch only a path that actually came up. Every step below swallows
            # its own failure so one broken component cannot abort startup -- but
            # latching a failed attempt would make the SECOND entry point useless,
            # and recovery is the whole reason that entry point exists: a later
            # manual plugin start would skip the retry and the plugin would stay
            # mute until the process restarts.
            failed = await self._start_delivery_path_locked()
            self._delivery_path_started = not failed
            if failed:
                # Worded from WHICH stage failed, because the two cases have
                # opposite prognoses and a single sentence lies about one of
                # them. Only the plane failing its probe is self-healing: both
                # bridges are up either way (nothing above returns early) and
                # their sockets reattach once the plane binds. A bridge that
                # raised is simply not running, and nothing reattaches it until
                # something calls in again.
                #
                # Both branches point at the same definitive signal instead of
                # asserting an outcome we cannot see from here: the per-message
                # "message NOT delivered" warnings on the plugin's push path.
                if failed == ["message_plane"]:
                    logger.warning(
                        "delivery path not verified: both bridges are up and "
                        "will attach on their own if the plane is merely slow, "
                        "and the next entry re-probes it. If it never arrives, "
                        "pushes are accepted and dropped -- look for "
                        "'message NOT delivered'"
                    )
                else:
                    logger.warning(
                        "delivery path incomplete: {} did not start. Nothing "
                        "reattaches these on their own; the next entry retries "
                        "them. Until then pushes are accepted and dropped -- "
                        "look for 'message NOT delivered'",
                        ", ".join(failed),
                    )
            return self._delivery_path_started

    async def _start_delivery_path_locked(self) -> list[str]:
        """Names the stages that did not come up; empty means the path is usable.

        A list rather than a bool because the caller words its warning from it:
        a plane that failed its probe self-heals, a bridge that raised does not,
        and one sentence covering both is false about whichever it is not.

        Every stage below catches ``Exception`` rather than an enumerated tuple.
        The job here is to record a stage as failed and let the caller degrade,
        and an enumeration cannot be complete: pyzmq raises ``ZMQError``, which
        derives from ``ZMQBaseError(Exception)`` and is NOT an ``OSError``, so a
        bind failure escaped the tuple this used to carry -- and through the
        manual-start entry that shares this method it surfaced as a 500 from the
        route instead of the degraded start where the router's tools stay usable.
        ``BaseException`` is still not caught, so cancellation propagates.
        """
        failed: list[str] = []
        try:
            if not await self._start_message_plane():
                failed.append("message_plane")
        except Exception as exc:
            logger.warning(
                "message_plane start failed: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            self._message_plane_runner = None
            failed.append("message_plane")

        if self._message_plane_runner is None:
            # No runner means no endpoint worth binding to, so stop before the
            # bridges. ``ProactiveBridge._run`` reads
            # ``NEKO_MESSAGE_PLANE_ZMQ_PUB_ENDPOINT`` once at thread start and
            # ``start()`` reuses a live thread, so a bridge started now is pinned
            # to the endpoint this attempt published. When the next entry's
            # ``build_message_plane_runner`` falls back to a different port -- the
            # old one may not be released yet -- that thread stays subscribed to a
            # plane nobody runs, looking perfectly healthy while every proactive
            # message goes nowhere.
            #
            # The condition is "is there a runner", not "did it raise". Both the
            # exception path and a probe-failure retirement end the attempt with
            # none, and the first version of this guard covered only the throw --
            # so a retirement walked straight into the split it was written to
            # prevent. A probe that merely returned False keeps its runner and so
            # still starts the bridges: the endpoint they read is the one that
            # plane actually holds.
            return failed

        # Start both bridges before any plugins. An autostart plugin may call push_message() in its startup
        # hook, while ProactiveBridge's SUB connects and subscribes on its own thread —
        # PUB/SUB drops messages for absent subscribers, so messages pushed before subscription readiness
        # will never be spoken even though push_message() already returned submitted=True.
        #
        # Ordering is only the first step: SUBSCRIBE takes a short time to propagate to PUB, so
        # wait for wait_for_proactive_subscriber before starting plugins below.
        #
        # ⚠️ Even this is not mathematically airtight: a successful ZMQ SUBSCRIBE does not mean the PUB side
        # has processed it yet (slow joiner), so a very small gap remains. To close it, the bridge would need to
        # read the store once after startup and deduplicate by message_id, at the cost of potential duplicate delivery.
        #
        # Also correct an earlier explanation of the mechanism: the plane bridge does **not** reject messages just because it has not started.
        # `_Bridge._enabled` reads the MESSAGE_PLANE_BRIDGE_ENABLED config
        # switch (once during construction), not whether start() has run — before start(),
        # enqueue_delta still queues messages and the thread drains them once started. In practice, publish_record returned
        # True before start_bridge().
        # Must happen after the runner starts and before the bridge starts: if the configured port is occupied, the runner chooses
        # a fallback port and writes it back to the environment, while _bridge was created at import time and
        # still has the original address frozen. Without refreshing it, a port conflict sends push_message /
        # frames / conversations to the occupied endpoint, even though the caller already received
        # submitted=True — exactly the silent non-delivery path this change is meant to eliminate.
        try:
            refresh_ingest_endpoint()
        except Exception as exc:
            logger.warning(
                "failed to refresh ingest endpoint: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            # Counts as a failure: an un-refreshed bridge publishes to whatever
            # endpoint was frozen at import, which is the silent non-delivery the
            # comment above describes.
            failed.append("ingest_endpoint")

        try:
            start_bridge()
        except Exception as exc:
            logger.warning(
                "failed to start message bridge: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            failed.append("message_bridge")
        else:
            # Returning without raising is not the same as running. The sender
            # thread waits for the ingest port and then connects, and it simply
            # returns if that connect fails -- nothing propagates back here.
            # There is no race in asking now: a thread still in socket setup is
            # alive, so a False answer means it has already left (or the bridge
            # is switched off in configuration, which reports alive).
            if not message_bridge_is_alive():
                logger.warning(
                    "message bridge is not running after start; plugin records "
                    "would queue up undelivered until a later entry rebuilds it"
                )
                failed.append("message_bridge")

        try:
            start_proactive_bridge()
        except Exception as exc:
            logger.warning(
                "failed to start proactive bridge: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            failed.append("proactive_bridge")

        # Wait until subscribers actually connect before starting plugins. Moving start before plugins alone does not close the
        # gap — SUBSCRIBE still takes time to propagate to PUB. Use a bounded wait: return immediately if the bridge is disabled
        # or already dead, and never hang the whole startup if it cannot start.
        #
        # A timeout here is NOT a failure by itself -- the SUB may still connect
        # after this bounded wait and the components are up, so retrying would
        # tear down a working plane to rebuild it.
        #
        # But ``wait_until_subscribed`` answers False for a DEAD thread too (it
        # returns the un-set event immediately rather than waiting), so the two
        # cases are indistinguishable from the return value alone. A bridge whose
        # thread exited during socket setup would otherwise leave ``failed``
        # empty, latch the path as started, and make every proactive message
        # undeliverable until a full shutdown -- with nothing ever retrying it.
        # Ask whether the thread is running and separate them.
        if not await asyncio.to_thread(
            wait_for_proactive_subscriber, _PROACTIVE_SUBSCRIBER_WAIT_SECONDS
        ):
            if not proactive_bridge_is_alive():
                logger.warning(
                    "proactive bridge is not running after start; proactive "
                    "messages cannot be delivered until a later entry restarts "
                    "it (start_proactive_bridge replaces a dead thread)"
                )
                if "proactive_bridge" not in failed:
                    failed.append("proactive_bridge")
            else:
                logger.warning(
                    "proactive subscriber not ready after {}s; the thread is "
                    "alive and its SUB may still attach, so autostart plugins "
                    "pushing from their startup hook may go unheard",
                    _PROACTIVE_SUBSCRIBER_WAIT_SECONDS,
                )

        return failed

    def _install_shared_host_migration_handler(self) -> None:
        """Connect shared-worker watchdog demotion & crash recovery to PluginLifecycleService."""
        from plugin.core.shared_host import get_shared_host_manager

        async def _migrate_plugin(
            plugin_id: str,
            reason: str,
            *,
            host_instance_id: str | None = None,
        ) -> None:
            from plugin.server.application.plugins import lifecycle_service as _lifecycle_mod

            if getattr(_lifecycle_mod, "_operations_shutting_down", False):
                return
            logger.warning(
                "Migrating/recovering shared plugin '{}' due to '{}'",
                plugin_id,
                reason,
            )
            try:
                await self._plugin_lifecycle_service.reload_plugin(
                    plugin_id,
                    only_if_running=True,
                    expected_host_instance_id=host_instance_id,
                )
            except Exception as exc:
                logger.warning(
                    "Shared plugin migration failed for '{}' ({}): {}",
                    plugin_id,
                    reason,
                    exc,
                )

        get_shared_host_manager().set_migration_handler(_migrate_plugin)

    async def _shutdown_hosts(self) -> bool:
        hosts_snapshot = self._get_plugin_hosts_snapshot()
        if not hosts_snapshot:
            return False

        per_host_timeout = PLUGIN_SHUTDOWN_TIMEOUT + 0.5

        async def _shutdown_one(plugin_id: str, host_obj: _PluginHostContract) -> None:
            try:
                await asyncio.wait_for(
                    host_obj.shutdown(timeout=PLUGIN_SHUTDOWN_TIMEOUT),
                    timeout=per_host_timeout,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "plugin {} shutdown timed out after {:.1f}s, force-killing",
                    plugin_id, per_host_timeout,
                )
                proc = getattr(host_obj, "process", None)
                if proc is not None and proc.is_alive():
                    try:
                        proc.terminate()
                    except Exception:
                        pass

        tasks: list[asyncio.Task[None]] = []
        for plugin_id, host_obj in hosts_snapshot.items():
            try:
                emit_lifecycle_event({"type": "plugin_shutdown_requested", "plugin_id": plugin_id, "time": now_iso()})
            except Exception as exc:
                logger.warning("failed to emit plugin_shutdown_requested event: plugin_id={}, err={}", plugin_id, exc)
            if not isinstance(host_obj, _PluginHostContract):
                logger.warning(
                    "invalid plugin host object skipped during shutdown: plugin_id={}, host_type={}",
                    plugin_id,
                    type(host_obj).__name__,
                )
                continue
            tasks.append(asyncio.create_task(_shutdown_one(plugin_id, host_obj)))

        if not tasks:
            return False

        had_errors = False
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                had_errors = True
                logger.warning(
                    "plugin shutdown task raised: err_type={}, err={}",
                    type(result).__name__,
                    str(result),
                )
        return had_errors

    async def _shutdown_internal(self) -> _ShutdownResult:
        # Shutdown gate: set it before touching any plugin host so start_plugin rejects new launches.
        # An in-flight reload protected by asyncio.shield may register a new host after the host
        # snapshot, leaving its child process orphaned. startup() resets the gate at the beginning.
        from plugin.server.application.plugins import lifecycle_service as _lifecycle_module
        _lifecycle_module._operations_shutting_down = True

        try:
            emit_lifecycle_event({"type": "server_shutdown_begin", "plugin_id": "server", "time": now_iso()})
        except Exception as exc:
            logger.warning("failed to emit server_shutdown_begin event: {}", exc)

        had_errors = False

        # Stop the lazy-activation sweep before touching plugin hosts so an
        # idle-freeze or wake_at trigger cannot race with server teardown.
        try:
            from plugin.server.application.runtime.lazy_activation_service import (
                get_lazy_activation_service,
            )

            await get_lazy_activation_service().stop()
        except Exception as exc:
            had_errors = True
            logger.warning("failed to stop lazy activation service: {}", exc)

        # Stop the hot-reload watcher before touching plugin hosts: its reload is a full
        # stop+start transaction, and concurrent shutdown could leave a plugin half-started. An in-flight
        # reload shielded from cancellation by the operation lock will finish its current step and exit.
        if self._hot_reload_started or self._hot_reload_service.is_running:
            try:
                await self._hot_reload_service.stop(timeout=0.05)
                self._hot_reload_started = False
            except Exception as exc:
                had_errors = True
                logger.warning("failed to stop plugin hot-reload watcher: {}", exc)

        # Phase 1: sync signals (instant)
        for stop_fn, label in [
            (stop_proactive_bridge, "proactive bridge"),
            (stop_bridge, "message bridge"),
        ]:
            try:
                stop_fn()
            except (RuntimeError, ValueError, TypeError, OSError, AttributeError, KeyError) as exc:
                had_errors = True
                logger.warning("failed to stop {}: {}", label, exc)

        runner = self._message_plane_runner
        self._message_plane_runner = None
        if runner is not None:
            try:
                runner.stop()
            except (RuntimeError, ValueError, TypeError, OSError, AttributeError, KeyError) as exc:
                had_errors = True
                logger.warning("failed to stop message_plane runner: {}", exc)

        # Keep control RPC available until plugin cleanup callbacks have finished.
        hosts_stopped = asyncio.Event()

        # Phase 2: parallel shutdown of async components; router follows hosts.
        async def _stop_metrics():
            await metrics_collector.stop()

        async def _stop_status():
            await status_manager.shutdown_status_consumer(timeout=PLUGIN_SHUTDOWN_TIMEOUT)

        async def _stop_bus():
            await _on_subscription_loop(bus_subscription_manager.stop())

        async def _stop_router():
            await hosts_stopped.wait()
            await plugin_router.stop()

        async def _stop_permission_push():
            from plugin.server.application.plugins.permission_push import permission_push_service

            await permission_push_service.stop()

        async def _stop_hosts():
            had_host_errors = False
            try:
                had_host_errors = await self._shutdown_hosts()
            finally:
                try:
                    from plugin.core.shared_host import get_shared_host_manager

                    mgr = get_shared_host_manager()
                    mgr.set_migration_handler(None)
                    settled = await mgr.shutdown_all(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
                    if settled is False:
                        had_host_errors = True
                except Exception as exc:
                    had_host_errors = True
                    logger.warning("failed to stop shared worker pools: {}", exc)
                try:
                    from plugin.core.standby_pool import get_standby_shell_pool

                    await get_standby_shell_pool().shutdown(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
                except Exception as exc:
                    had_host_errors = True
                    logger.warning("failed to stop standby shell pool: {}", exc)
                hosts_stopped.set()
            return had_host_errors

        parallel_tasks = {
            "metrics": asyncio.create_task(_stop_metrics()),
            "status_consumer": asyncio.create_task(_stop_status()),
            "hosts": asyncio.create_task(_stop_hosts()),
            "bus_subscriptions": asyncio.create_task(_stop_bus()),
            "router": asyncio.create_task(_stop_router()),
            "permission_push": asyncio.create_task(_stop_permission_push()),
        }

        results = await asyncio.gather(*parallel_tasks.values(), return_exceptions=True)
        for (label, _task), result in zip(parallel_tasks.items(), results):
            if isinstance(result, BaseException):
                had_errors = True
                logger.warning("failed to stop {}: {}", label, result)
            elif label == "hosts" and result is True:
                had_errors = True

        # Phase 3: resource cleanup
        self._close_conversation_service()
        # Hosts are stopped. The audit writer is a daemon thread: give it a
        # bounded flush and never let it hold up shutdown.
        try:
            from plugin.server.application.plugins import call_audit

            # Tagged with this run, so if it is still waiting for the lock
            # after a restart has reopened the audit, it does nothing.
            if not await asyncio.to_thread(call_audit.close, 1.0, call_audit.generation()):
                logger.warning("plugin call audit flush did not finish before shutdown")
        except Exception as exc:
            logger.warning("plugin call audit flush failed: error_type={}", type(exc).__name__)
        try:
            from plugin.server.application.plugins.permission_usage import stop_summary_saver

            # After the audit is closed, so what it could not write counts as lost.
            await asyncio.wait_for(asyncio.to_thread(stop_summary_saver), timeout=2.0)
        except Exception as exc:
            logger.warning("permission usage summary save failed: error_type={}", type(exc).__name__)
        try:
            await asyncio.wait_for(asyncio.to_thread(state.close_plugin_resources), timeout=0.5)
        except asyncio.TimeoutError:
            had_errors = True
            logger.warning("cleanup plugin communication resources timed out")
        except (RuntimeError, ValueError, TypeError, OSError, AttributeError, KeyError) as exc:
            had_errors = True
            logger.warning("failed to cleanup plugin communication resources: {}", exc)

        # Phase 4: clear registry for the next startup(), which reopens the gate.
        # Keep the shutdown latch closed until then: an old reload may still finish.
        _lifecycle_module._hot_reload_failed.clear()
        try:
            with state.acquire_plugin_hosts_write_lock():
                state.plugin_hosts.clear()
            with state.acquire_plugins_write_lock():
                state.plugins.clear()
            with state.acquire_event_handlers_write_lock():
                state.event_handlers.clear()
        except Exception as exc:
            had_errors = True
            logger.warning("failed to clear plugin registry during shutdown: {}", exc)

        try:
            emit_lifecycle_event({"type": "server_shutdown_complete", "plugin_id": "server", "time": now_iso()})
        except Exception as exc:
            logger.warning("failed to emit server_shutdown_complete event: {}", exc)
        return _ShutdownResult(had_errors=had_errors)

    async def shutdown(self) -> None:
        # Close the gate under the same lock the starter takes, so an
        # ``ensure_delivery_path_started`` already in flight finishes before
        # teardown proceeds and no later one can start a plane behind it. The
        # flag is cleared here too -- leaving it latched would make the starter a
        # silent no-op for the rest of the process. ``startup`` reopens the gate.
        async with _held(self._delivery_path_lock):
            self._delivery_path_shutting_down = True
            self._delivery_path_started = False
        self._running = False
        try:
            result = await asyncio.wait_for(self._shutdown_internal(), timeout=PLUGIN_SHUTDOWN_TOTAL_TIMEOUT)
        except asyncio.TimeoutError:
            logger.error("server shutdown timed out after {}s", PLUGIN_SHUTDOWN_TOTAL_TIMEOUT)
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(state.close_plugin_resources),
                    timeout=0.5,
                )
            except asyncio.TimeoutError:
                logger.warning("forced cleanup after timeout also timed out")
            except (RuntimeError, ValueError, TypeError, OSError, AttributeError, KeyError) as exc:
                logger.warning("forced cleanup after timeout failed: {}", exc)
            return
        finally:
            self._close_conversation_service()

        if result.had_errors:
            logger.warning("server shutdown completed with errors")
        else:
            logger.debug("server shutdown completed")


async def ensure_plugin_messaging_started() -> bool:
    """Start plugin messaging without running the full plugin lifecycle.

    Both halves, not just the router. A plugin started through this path (the
    lazy call behind ``POST /plugin/{id}/start``) pushes messages the moment it
    comes up, and the router does not carry those -- see
    ``ServerLifecycleService.ensure_delivery_path_started`` for what a
    router-only start actually looked like in production.

    Returns whether the delivery half is usable, so the caller can say which
    plugin it is about to start over a dead path instead of leaving that to be
    reconstructed from missing log lines afterwards.
    """
    await _ensure_plugin_router_started()


    # Idempotent, and bound to the module singleton on purpose: this entry has no
    # instance of its own. ``ServerLifecycleService.startup`` deliberately does
    # NOT come through here -- see ``_ensure_plugin_router_started``.
    return await _service.ensure_delivery_path_started()


async def _ensure_plugin_router_started() -> None:
    """Start the request router. Process-global, so instance-independent.

    Split out from ``ensure_plugin_messaging_started`` because the delivery half
    is NOT instance-independent. ``startup()`` used to call the full function and
    then start the path again on ``self``: identical in production, where ``self``
    is ``_service`` and the second call latches out, but on any other instance it
    builds TWO message planes. The first holds the configured ports, the second
    falls back to different ones, and the caller's ``shutdown()`` owns neither --
    the port split and orphaned runner this PR already fixed twice, reachable
    through a door the delivery-path call opened.
    """
    await plugin_router.start()
    logger.debug("plugin router started")


_service = ServerLifecycleService()


def get_conversation_service(*, require_ready: bool = True) -> ConversationService | None:
    """Access the current delivery-path instance without constructing another."""
    return _service.conversation_service(require_ready=require_ready)


async def probe_conversation_service() -> ConversationService | None:
    return await _service.probe_conversation_service()


def _final_log_flush() -> None:
    try:
        logger.debug("final log flush before process exit")
    except (RuntimeError, ValueError, TypeError, OSError, AttributeError):
        return

    try:
        import sys

        sys.stdout.flush()
        sys.stderr.flush()
    except (RuntimeError, OSError, AttributeError, ValueError):
        return


atexit.register(_final_log_flush)


async def startup() -> None:
    await _service.startup()


def lifecycle_running() -> bool:
    """Whether the plugin system has started and discovered the plugin sources."""
    return _service.running


async def shutdown() -> None:
    await _service.shutdown()
