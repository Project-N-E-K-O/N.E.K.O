"""Application service for shared extension host pools, assignments, and watchdog telemetry."""
from __future__ import annotations

import asyncio
import inspect
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.monitoring import MetricsQueryService
from plugin.server.application.plugins.lifecycle_service import (
    PluginLifecycleService,
    _project_source_dir_sync,
    _resolve_bound_vendor_key_sync,
    capture_reload_settled_outcome,
    plugin_in_development,
    plugin_needs_hot_reload_recovery,
)
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    _wait_deadline,
)
from plugin.server.application.runtime.tenant_planner import (
    TenantPlanner,
    get_cached_capability_report_sync,
    get_tenant_planner,
    resolve_effective_plugin_config_sync,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.tenant_policy import (
    TargetIsolationMode,
    TenantPolicyStore,
    WatchdogSensitivity,
    get_tenant_policy_store,
    is_shared_host_env_enabled,
)
from plugin.utils.cross_loop_lock import CrossLoopLock

if TYPE_CHECKING:
    from plugin.core.shared_host import SharedHostManager

logger = get_logger("server.application.runtime.scheduler")


def _snapshot_plugins_and_hosts_sync() -> tuple[dict[str, dict[str, Any]], dict[str, object]]:
    with state.acquire_plugins_read_lock():
        plugins_copy = {
            str(pid): dict(meta)
            for pid, meta in state.plugins.items()
            if isinstance(pid, str) and isinstance(meta, dict)
        }
    with state.acquire_plugin_hosts_read_lock():
        hosts_copy = dict(state.plugin_hosts)
    return plugins_copy, hosts_copy


def _get_plugin_meta_sync(plugin_id: str) -> dict[str, Any] | None:
    with state.acquire_plugins_read_lock():
        meta = state.plugins.get(plugin_id)
        return dict(meta) if isinstance(meta, dict) else None


def _get_plugin_host_sync(plugin_id: str) -> object | None:
    with state.acquire_plugin_hosts_read_lock():
        return state.plugin_hosts.get(plugin_id)


def _get_cached_capability_report_sync(
    plugin_id: str,
    config_path: Path,
    *,
    plugin_version: str = "",
    verify_revision: bool = False,
) -> dict[str, Any] | None:
    return get_cached_capability_report_sync(
        plugin_id,
        config_path,
        plugin_version=plugin_version,
        verify_revision=verify_revision,
    )


class _PoolLockEntry:
    """Reference-counted per-pool CrossLoopLock entry."""

    __slots__ = ("lock", "refs")

    def __init__(self, pool_id: str) -> None:
        self.lock = CrossLoopLock(
            timeout_error_factory=lambda: PluginOperationBusy(
                f"another pool lifecycle operation is holding pool '{pool_id}'"
            ),
        )
        self.refs = 0


class _PoolLockGuard:
    """Ref-counted per-pool lock guard honoring ``bounded_operation_wait``.

    Plain async context manager class (not ``@asynccontextmanager``) so raised
    ``ServerDomainError`` instances propagate without ``__traceback__`` mutation.
    """

    __slots__ = ("_registry", "_registry_lock", "_pool_id", "_entry", "_acquired")

    def __init__(
        self,
        registry: dict[str, _PoolLockEntry],
        registry_lock: threading.Lock,
        pool_id: str,
    ) -> None:
        self._registry = registry
        self._registry_lock = registry_lock
        self._pool_id = pool_id
        self._entry: _PoolLockEntry | None = None
        self._acquired = False

    def _release_ref(self) -> None:
        entry = self._entry
        if entry is None:
            return
        self._entry = None
        with self._registry_lock:
            entry.refs = max(0, entry.refs - 1)
            if entry.refs == 0 and self._registry.get(self._pool_id) is entry:
                self._registry.pop(self._pool_id, None)

    async def __aenter__(self) -> None:
        with self._registry_lock:
            entry = self._registry.get(self._pool_id)
            if entry is None:
                entry = _PoolLockEntry(self._pool_id)
                self._registry[self._pool_id] = entry
            entry.refs += 1
        self._entry = entry
        try:
            await entry.lock.acquire(deadline=_wait_deadline())
            self._acquired = True
        except BaseException:
            self._release_ref()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: Any,
    ) -> bool:
        entry = self._entry
        try:
            if self._acquired and entry is not None:
                self._acquired = False
                entry.lock.release()
        finally:
            self._release_ref()
        return False


class RuntimeSchedulerService:
    """Coordinate tenant policy mutations, eligibility queries, and live pool migrations."""

    def __init__(
        self,
        *,
        policy_store: TenantPolicyStore | None = None,
        planner: TenantPlanner | None = None,
        shared_manager: SharedHostManager | None = None,
        metrics_service: MetricsQueryService | None = None,
        lifecycle_service: PluginLifecycleService | None = None,
    ) -> None:
        self._policy_store = policy_store
        self._planner = planner
        self._shared_manager = shared_manager
        self._metrics_service = metrics_service or MetricsQueryService()
        self._lifecycle_service = lifecycle_service or PluginLifecycleService()
        self._pending_pool_drains: dict[str, set[str]] = {}
        self._pending_global_disable_drains: set[str] = set()
        self._draining_pools: set[str] = set()
        self._pool_lifecycle_locks: dict[str, _PoolLockEntry] = {}
        self._pool_lifecycle_locks_guard = threading.Lock()
        self._settings_lock = CrossLoopLock(
            timeout_error_factory=lambda: PluginOperationBusy(
                "another runtime settings operation is holding the lock"
            ),
        )

    def _pool_lock(self, pool_id: str) -> _PoolLockGuard:
        """Return a ref-counted per-pool async lock guard respecting operation wait budgets."""
        return _PoolLockGuard(
            self._pool_lifecycle_locks,
            self._pool_lifecycle_locks_guard,
            pool_id,
        )

    async def _shutdown_pool_shielded(self, norm_pool_id: str) -> tuple[bool, bool]:
        """Wait shielded for ``shared_manager.shutdown_pool`` to finish; returns ``(exited, cancelled)``."""
        shutdown_task = asyncio.create_task(self.shared_manager.shutdown_pool(norm_pool_id))
        cancelled = False
        while not shutdown_task.done():
            try:
                await asyncio.shield(shutdown_task)
            except asyncio.CancelledError:
                cancelled = True
                continue
            except Exception:
                break
        if shutdown_task.cancelled():
            return False, True
        exc = shutdown_task.exception()
        if exc is not None:
            if cancelled:
                return False, True
            raise exc
        raw_res = shutdown_task.result()
        exited = True if raw_res is None else bool(raw_res)
        return exited, cancelled

    @property
    def policy_store(self) -> TenantPolicyStore:
        return self._policy_store or get_tenant_policy_store()

    @property
    def planner(self) -> TenantPlanner:
        return self._planner or get_tenant_planner()

    @property
    def shared_manager(self) -> SharedHostManager:
        if self._shared_manager is not None:
            return self._shared_manager
        from plugin.core.shared_host import get_shared_host_manager

        return get_shared_host_manager()

    def _evaluate_plugin_sync(
        self,
        plugin_id: str,
        meta: dict[str, Any],
        *,
        member_counts: dict[str, int],
        verify_capability_revision: bool = False,
        policy_snapshot: Any | None = None,
    ) -> dict[str, Any]:
        raw_cfg = meta.get("config_path")
        config_path = Path(str(raw_cfg)) if raw_cfg else None
        if config_path is None:
            return {
                "plugin_id": plugin_id,
                "name": str(meta.get("name") or plugin_id),
                "version": str(meta.get("version") or ""),
                "placement": None,
                "eligibility": None,
            }
        # Match PluginLifecycleService.start_plugin(): any workspace project directory
        # forces source_only=True even after leaving development mode.
        source_only = bool(plugin_in_development(plugin_id)) or (
            _project_source_dir_sync(plugin_id) is not None
        )
        bound_vendor_key = _resolve_bound_vendor_key_sync(plugin_id, config_path)
        effective_conf: dict[str, Any] | None = None
        config_resolution_failed = False
        try:
            effective_conf = resolve_effective_plugin_config_sync(plugin_id, config_path)
        except Exception as exc:
            logger.warning(
                "Failed to resolve effective runtime config for '{}' during evaluation ({}); failing closed to dedicated",
                plugin_id,
                type(exc).__name__,
            )
            config_resolution_failed = True
        cap_report = _get_cached_capability_report_sync(
            plugin_id,
            config_path,
            plugin_version=str(meta.get("version") or ""),
            verify_revision=verify_capability_revision,
        )
        placement = self.planner.resolve_placement(
            plugin_id,
            config_path,
            source_only=source_only,
            conf=effective_conf,
            config_resolution_failed=config_resolution_failed,
            vendor_key=bound_vendor_key,
            capability_report=cap_report,
            pool_member_counts=member_counts,
            policy_snapshot=policy_snapshot,
        )
        return {
            "plugin_id": plugin_id,
            "name": str(meta.get("name") or plugin_id),
            "version": placement.eligibility.plugin_version or str(meta.get("version") or ""),
            "placement": placement.to_dict(),
            "eligibility": placement.eligibility.to_dict(),
        }

    async def get_overview(self, *, refresh_telemetry: bool = True) -> dict[str, Any]:
        """Return deduplicated resource totals, live pools, and per-plugin scheduling state."""
        metrics_payload = await self._metrics_service.get_all_plugin_metrics()
        if refresh_telemetry:
            pool_telemetry = await self.shared_manager.refresh_all_telemetry(timeout=1.5)
        else:
            pool_telemetry = self.shared_manager.get_runtime_telemetry_snapshot()

        snap = await self.policy_store.asnapshot()
        plugins_map, hosts_map = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
        member_counts = dict(self.shared_manager.pool_member_counts())
        pool_members_by_pool: dict[str, set[str]] = {}
        get_pool_fn = getattr(self.shared_manager, "get_pool", None)
        if callable(get_pool_fn):
            for pool_id in member_counts:
                live_pool = get_pool_fn(pool_id)
                if live_pool is not None:
                    member_ids_fn = getattr(live_pool, "member_plugin_ids", None)
                    if callable(member_ids_fn):
                        raw_ids = member_ids_fn()
                        if isinstance(raw_ids, (list, tuple, set)):
                            pool_members_by_pool[pool_id] = set(raw_ids)

        # Index per-process metrics by pool_id and pid for pool-card enrichment.
        processes = metrics_payload.get("processes", [])
        process_by_pool: dict[str, dict[str, Any]] = {}
        if isinstance(processes, list):
            for proc in processes:
                if isinstance(proc, dict) and proc.get("pool_id"):
                    process_by_pool[str(proc["pool_id"])] = proc

        pools_view: list[dict[str, Any]] = []
        for pool_id in sorted(snap.pools):
            policy = snap.pools[pool_id]
            live = pool_telemetry.get(pool_id) or {}
            proc_metrics = process_by_pool.get(pool_id)
            pools_view.append(
                {
                    **policy.to_dict(),
                    "alive": bool(live.get("alive", False)),
                    "pid": live.get("pid"),
                    "plugin_ids": list(live.get("plugin_ids") or []),
                    "plugin_count": int(live.get("plugin_count") or 0),
                    "event_loop_lag_ms_p95": float(live.get("event_loop_lag_ms_p95") or 0.0),
                    "metrics": proc_metrics,
                }
            )

        def _evaluate_all_sync() -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for pid in sorted(plugins_map):
                row_member_counts = {
                    pool_id: (
                        max(0, count - 1)
                        if pid in pool_members_by_pool.get(pool_id, ())
                        else count
                    )
                    for pool_id, count in member_counts.items()
                }
                info = self._evaluate_plugin_sync(
                    pid,
                    plugins_map[pid],
                    member_counts=row_member_counts,
                    policy_snapshot=snap,
                )
                host = hosts_map.get(pid)
                running = host is not None and bool(getattr(host, "is_alive", lambda: False)())
                running_pool_id = getattr(host, "pool_id", None) if running else None
                override = snap.user_overrides.get(pid)
                watchdog_profile = (
                    self.shared_manager.get_tenant_profile(pid, preferred_pool_id=running_pool_id)
                    if isinstance(running_pool_id, str) and running_pool_id.strip()
                    else self.shared_manager.get_tenant_profile(pid)
                )
                info.update(
                    {
                        "running": running,
                        "running_isolation_mode": (
                            str(getattr(host, "isolation_mode", "dedicated")) if running else None
                        ),
                        "running_pool_id": running_pool_id,
                        "startup_ms": getattr(host, "last_startup_ms", None) if running else None,
                        "user_override": override.to_dict() if override is not None else None,
                        "watchdog_profile": watchdog_profile,
                    }
                )
                rows.append(info)
            return rows

        plugin_rows = await asyncio.to_thread(_evaluate_all_sync)
        effective_enabled = await self._resolve_effective_shared_host_enabled(snap)
        return {
            "shared_host_enabled": effective_enabled,
            "policy_shared_host_enabled": snap.shared_host_enabled,
            "min_market_reputation_score": snap.min_market_reputation_score,
            "marketplace_fault_reporting_enabled": snap.marketplace_fault_reporting_enabled,
            "global": metrics_payload.get("global", {}),
            "processes": processes,
            "pools": pools_view,
            "plugins": plugin_rows,
            "watchdog_demotions": {
                pid: rec.to_dict() for pid, rec in sorted(snap.watchdog_demotions.items())
            },
            "fault_events_count": len(snap.fault_events),
        }

    async def list_pools(self) -> dict[str, Any]:
        pools = await self.policy_store.alist_pools()
        telemetry = self.shared_manager.get_runtime_telemetry_snapshot()
        items = []
        for pool in pools:
            live = telemetry.get(pool.pool_id) or {}
            items.append(
                {
                    **pool.to_dict(),
                    "alive": bool(live.get("alive", False)),
                    "pid": live.get("pid"),
                    "plugin_ids": list(live.get("plugin_ids") or []),
                    "plugin_count": int(live.get("plugin_count") or 0),
                    "event_loop_lag_ms_p95": float(live.get("event_loop_lag_ms_p95") or 0.0),
                }
            )
        return {"pools": items}

    async def create_pool(
        self,
        *,
        pool_id: str,
        max_plugins: int = 16,
        watchdog_sensitivity: WatchdogSensitivity = "standard",
        auto_demote: bool = True,
        description: str = "",
    ) -> dict[str, Any]:
        norm_pool_id = str(pool_id or "").strip()
        if norm_pool_id in self._draining_pools:
            raise ServerDomainError(
                code="POOL_DRAIN_PENDING",
                message=(
                    f"Pool '{norm_pool_id}' is currently draining from a delete operation; "
                    "wait for drain completion before recreating it"
                ),
                status_code=409,
                details={
                    "pool_id": norm_pool_id,
                    "draining": True,
                },
            )
        async with self._pool_lock(norm_pool_id):
            pending_drains = set(self._pending_pool_drains.get(norm_pool_id) or ())
            live_pool = self.shared_manager.get_pool(norm_pool_id)
            live_members = live_pool.member_plugin_ids() if live_pool is not None else []
            live_pool_alive = live_pool is not None and live_pool.is_alive() is True
            active_unload_fn = getattr(live_pool, "active_unload_count", None) if live_pool is not None else None
            live_pool_unloads = active_unload_fn() if callable(active_unload_fn) else 0
            live_pool_unloading = isinstance(live_pool_unloads, int) and live_pool_unloads > 0
            existing_policy = None
            if live_pool is not None:
                existing_policy = await asyncio.to_thread(self.policy_store.get_pool, norm_pool_id)
            live_orphan_members = (
                list(live_members) if (live_members and existing_policy is None) else []
            )
            live_orphan_worker = bool((live_pool_alive or live_pool_unloading) and existing_policy is None)
            if (
                norm_pool_id in self._draining_pools
                or pending_drains
                or live_orphan_members
                or live_orphan_worker
            ):
                raise ServerDomainError(
                    code="POOL_DRAIN_PENDING",
                    message=(
                        f"Pool '{norm_pool_id}' still has pending tenant migrations or a live worker "
                        "from a prior delete; drain it before recreating"
                    ),
                    status_code=409,
                    details={
                        "pool_id": norm_pool_id,
                        "pending_plugins": sorted(pending_drains | set(live_orphan_members)),
                        "live_worker": live_orphan_worker,
                    },
                )
            if live_pool is not None and existing_policy is None and not live_members and not live_pool_alive:
                # Retire any idle empty pool object left behind by a prior delete before recreating.
                evicted, evict_cancelled = await self._shutdown_pool_shielded(norm_pool_id)
                if evict_cancelled:
                    raise asyncio.CancelledError()
                if not evicted:
                    pool_after = self.shared_manager.get_pool(norm_pool_id)
                    raise ServerDomainError(
                        code="POOL_DRAIN_PENDING",
                        message=(
                            f"Pool '{norm_pool_id}' still has unsettled cleanup from a prior delete; "
                            "retry recreating it once cleanup settles"
                        ),
                        status_code=409,
                        details={
                            "pool_id": norm_pool_id,
                            "pending_plugins": [],
                            "live_worker": bool(
                                pool_after is not None and pool_after.is_alive() is True
                            ),
                        },
                    )
            create_task = asyncio.create_task(
                self.policy_store.acreate_pool(
                    pool_id=norm_pool_id,
                    max_plugins=max_plugins,
                    watchdog_sensitivity=watchdog_sensitivity,
                    auto_demote=auto_demote,
                    description=description,
                )
            )
            create_cancelled = False
            while not create_task.done():
                try:
                    await asyncio.shield(create_task)
                except asyncio.CancelledError:
                    create_cancelled = True
                    continue
                except Exception:
                    break
            try:
                pool = create_task.result()
            except FileExistsError as exc:
                if create_cancelled:
                    raise asyncio.CancelledError() from exc
                raise ServerDomainError(
                    code="POOL_ALREADY_EXISTS",
                    message=str(exc),
                    status_code=409,
                    details={"pool_id": norm_pool_id},
                ) from exc
            except ValueError as exc:
                if create_cancelled:
                    raise asyncio.CancelledError() from exc
                raise ServerDomainError(
                    code="INVALID_POOL_CONFIG",
                    message=str(exc),
                    status_code=400,
                    details={"pool_id": norm_pool_id},
                ) from exc
            except Exception as exc:
                if create_cancelled:
                    raise asyncio.CancelledError() from exc
                raise
            if create_cancelled:
                raise asyncio.CancelledError()
            return {"success": True, "pool": pool.to_dict()}

    async def update_pool(
        self,
        pool_id: str,
        *,
        max_plugins: int | None = None,
        watchdog_sensitivity: WatchdogSensitivity | None = None,
        auto_demote: bool | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        norm_pool_id = str(pool_id or "").strip()
        async with self._pool_lock(norm_pool_id):
            update_task = asyncio.create_task(
                self.policy_store.aupdate_pool(
                    norm_pool_id,
                    max_plugins=max_plugins,
                    watchdog_sensitivity=watchdog_sensitivity,
                    auto_demote=auto_demote,
                    description=description,
                )
            )
            cancelled = False
            while not update_task.done():
                try:
                    await asyncio.shield(update_task)
                except asyncio.CancelledError:
                    cancelled = True
                    continue
                except Exception:
                    break
            try:
                pool = update_task.result()
            except KeyError as exc:
                if cancelled:
                    raise asyncio.CancelledError() from exc
                raise ServerDomainError(
                    code="POOL_NOT_FOUND",
                    message=str(exc),
                    status_code=404,
                    details={"pool_id": norm_pool_id},
                ) from exc
            except ValueError as exc:
                if cancelled:
                    raise asyncio.CancelledError() from exc
                raise ServerDomainError(
                    code="INVALID_POOL_CONFIG",
                    message=str(exc),
                    status_code=400,
                    details={"pool_id": norm_pool_id},
                ) from exc
            except Exception as exc:
                if cancelled:
                    raise asyncio.CancelledError() from exc
                raise
            sync_task = asyncio.create_task(self.shared_manager.sync_pool_policy(pool))
            while not sync_task.done():
                try:
                    await asyncio.shield(sync_task)
                except asyncio.CancelledError:
                    cancelled = True
                    continue
                except Exception:
                    break
            if cancelled:
                if not sync_task.cancelled():
                    sync_task.exception()
                raise asyncio.CancelledError()
            sync_result = sync_task.result()
            live_sync_applied = bool(sync_result.get("applied", True)) if isinstance(sync_result, dict) else True
            pending_policy_sync = bool(sync_result.get("pending_sync", False)) if isinstance(sync_result, dict) else False
            payload: dict[str, Any] = {
                "success": live_sync_applied,
                "persisted": True,
                "live_sync_applied": live_sync_applied,
                "pending_policy_sync": pending_policy_sync,
                "pool": pool.to_dict(),
            }
            if isinstance(sync_result, dict) and sync_result.get("error"):
                payload["sync_error"] = str(sync_result["error"])
            return payload

    async def delete_pool(self, pool_id: str, *, apply_now: bool = False) -> dict[str, Any]:
        norm_pool_id = str(pool_id or "").strip()
        async with self._pool_lock(norm_pool_id):
            self._draining_pools.add(norm_pool_id)
            migrated: list[str] = []
            handled_targets: set[str] = set()
            failed_migrations: list[dict[str, str]] = []
            targets: list[str] = []
            policy_deleted = False
            try:
                live_pool = self.shared_manager.get_pool(norm_pool_id)
                live_members = live_pool.member_plugin_ids() if live_pool is not None else []
                pending_drain_ids = set(self._pending_pool_drains.get(norm_pool_id, ()))
                already_deleted = False
                delete_task = asyncio.create_task(self.policy_store.adelete_pool(norm_pool_id))
                delete_cancelled = False
                while not delete_task.done():
                    try:
                        await asyncio.shield(delete_task)
                    except asyncio.CancelledError:
                        delete_cancelled = True
                        continue
                    except Exception:
                        break
                try:
                    affected = delete_task.result()
                    policy_deleted = True
                except KeyError as exc:
                    if live_pool is not None or pending_drain_ids:
                        # Allow retrying drain/migration/retirement whenever the pool object
                        # is still registered in shared_manager (even if its worker exited on
                        # its own) or pending drains remain from an earlier delete attempt.
                        affected = []
                        already_deleted = True
                        policy_deleted = True
                    elif delete_cancelled:
                        raise asyncio.CancelledError() from exc
                    else:
                        raise ServerDomainError(
                            code="POOL_NOT_FOUND",
                            message=str(exc),
                            status_code=404,
                            details={"pool_id": norm_pool_id},
                        ) from exc
                except ValueError as exc:
                    if delete_cancelled:
                        raise asyncio.CancelledError() from exc
                    raise ServerDomainError(
                        code="POOL_DELETE_FORBIDDEN",
                        message=str(exc),
                        status_code=400,
                        details={"pool_id": norm_pool_id},
                    ) from exc
                except Exception as exc:
                    if delete_cancelled:
                        raise asyncio.CancelledError() from exc
                    raise

                # Re-snapshot live pool membership AFTER policy deletion commits: any concurrent
                # tenant admission that won TenantPolicyStore._lock just before delete_pool()
                # is already registered in self._tenants now, while any admission arriving after
                # delete_pool() sees policy=None and rejects with PoolUnavailableError.
                post_delete_pool = self.shared_manager.get_pool(norm_pool_id)
                if post_delete_pool is not None:
                    live_pool = post_delete_pool
                    live_members = sorted(set(live_members) | set(post_delete_pool.member_plugin_ids()))

                if delete_cancelled:
                    # Only record new migration pending-drain entries when apply_now=True;
                    # apply_now=False preserves prior pending_drain_ids and relies on live
                    # pool members / live worker to block premature recreation.
                    if policy_deleted and apply_now:
                        targets = sorted(set(affected) | set(live_members) | pending_drain_ids)
                        if targets:
                            self._pending_pool_drains[norm_pool_id] = (
                                set(self._pending_pool_drains.get(norm_pool_id, ())) | set(targets)
                            )
                    elif (
                        policy_deleted
                        and not apply_now
                        and live_pool is not None
                        and not live_members
                    ):
                        active_unload_fn = getattr(live_pool, "active_unload_count", None)
                        active_unloads = active_unload_fn() if callable(active_unload_fn) else 0
                        if not isinstance(active_unloads, int) or active_unloads == 0:
                            await self._shutdown_pool_shielded(norm_pool_id)
                    raise asyncio.CancelledError()

                pool_shutdown = False
                shutdown_attempted = False
                shutdown_cancelled = False
                unloads_drain_timed_out = False
                if apply_now:
                    targets = sorted(set(affected) | set(live_members) | pending_drain_ids)
                    still_pending: set[str] = set()
                    reload_fn = self._lifecycle_service.reload_plugin

                    for pid in targets:
                        cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                        if cur_host is not None and (
                            getattr(cur_host, "isolation_mode", None) != "shared"
                            or getattr(cur_host, "pool_id", None) != norm_pool_id
                        ):
                            # Already migrated to another pool or dedicated host; do not restart it.
                            handled_targets.add(pid)
                            continue
                        if cur_host is None and hasattr(self.shared_manager, "list_pools"):
                            hosted_elsewhere = False
                            in_deleted_pool = False
                            for other_pool in self.shared_manager.list_pools():
                                members = other_pool.member_plugin_ids()
                                if other_pool.pool_id == norm_pool_id:
                                    if pid in members:
                                        in_deleted_pool = True
                                elif pid in members:
                                    hosted_elsewhere = True
                            if hosted_elsewhere and not in_deleted_pool:
                                handled_targets.add(pid)
                                continue
                        # Await reload_plugin directly without an outer shield so cancellation
                        # reaches @serialized_plugin_operation: reloads still queued on
                        # plugin_operation_lock cancel immediately (leaving pid pending for the
                        # next DELETE), whereas reloads that already acquired the lock settle
                        # and record their outcome via capture_reload_settled_outcome.
                        settled_outcome: dict[str, Any] = {}
                        try:
                            with capture_reload_settled_outcome(settled_outcome):
                                res = await reload_fn(
                                    pid,
                                    only_if_running=True,
                                    only_if_in_pool=norm_pool_id,
                                )
                            handled_targets.add(pid)
                            if not res.get("skipped"):
                                migrated.append(pid)
                        except asyncio.CancelledError:
                            if "result" in settled_outcome:
                                handled_targets.add(pid)
                                settled_res = settled_outcome["result"]
                                if isinstance(settled_res, Mapping) and not settled_res.get("skipped"):
                                    migrated.append(pid)
                            else:
                                still_pending.add(pid)
                            raise
                        except Exception as exc:
                            logger.warning("Failed to migrate '{}' after deleting pool '{}': {}", pid, norm_pool_id, exc)
                            failed_migrations.append({"plugin_id": pid, "error": str(exc) or type(exc).__name__})
                            still_pending.add(pid)
                    if still_pending:
                        self._pending_pool_drains[norm_pool_id] = still_pending
                    else:
                        self._pending_pool_drains.pop(norm_pool_id, None)
                    current_pool = self.shared_manager.get_pool(norm_pool_id)
                    remaining = current_pool.member_plugin_ids() if current_pool is not None else []
                    if not failed_migrations and not remaining:
                        wait_unloads = (
                            getattr(current_pool, "wait_for_active_unloads", None)
                            if current_pool is not None
                            else None
                        )
                        drained = True
                        if inspect.iscoroutinefunction(wait_unloads):
                            drained = bool(await wait_unloads())
                        if not drained:
                            unloads_drain_timed_out = True
                        else:
                            current_pool = self.shared_manager.get_pool(norm_pool_id)
                            remaining = current_pool.member_plugin_ids() if current_pool is not None else []
                            if not remaining:
                                shutdown_attempted = True
                                pool_shutdown, shutdown_cancelled = await self._shutdown_pool_shielded(norm_pool_id)
                else:
                    if already_deleted and pending_drain_ids and not live_members:
                        # Explicit apply_now=False on an already-deleted pool with no live members
                        # cancels pending drain recovery for that deleted pool.
                        self._pending_pool_drains.pop(norm_pool_id, None)
                    current_pool = self.shared_manager.get_pool(norm_pool_id)
                    remaining = current_pool.member_plugin_ids() if current_pool is not None else []
                    if not remaining and current_pool is not None:
                        wait_unloads = getattr(current_pool, "wait_for_active_unloads", None)
                        drained = True
                        if inspect.iscoroutinefunction(wait_unloads):
                            drained = bool(await wait_unloads())
                        if not drained:
                            unloads_drain_timed_out = True
                        else:
                            current_pool = self.shared_manager.get_pool(norm_pool_id)
                            remaining = current_pool.member_plugin_ids() if current_pool is not None else []
                            if not remaining and current_pool is not None:
                                shutdown_attempted = True
                                pool_shutdown, shutdown_cancelled = await self._shutdown_pool_shielded(norm_pool_id)
                            elif current_pool is None:
                                pool_shutdown = True

                if shutdown_cancelled:
                    raise asyncio.CancelledError()

                current_pool_after = self.shared_manager.get_pool(norm_pool_id)
                live_remaining = current_pool_after.member_plugin_ids() if current_pool_after is not None else []
                pool_alive_after = current_pool_after is not None and current_pool_after.is_alive() is True
                after_unload_fn = (
                    getattr(current_pool_after, "active_unload_count", None)
                    if current_pool_after is not None
                    else None
                )
                after_unloads = after_unload_fn() if callable(after_unload_fn) else 0
                pool_unloading_after = isinstance(after_unloads, int) and after_unloads > 0
                remaining_after = sorted(set(live_remaining) | set(self._pending_pool_drains.get(norm_pool_id, ())))
                shutdown_failed = (shutdown_attempted and not pool_shutdown) or unloads_drain_timed_out
                pending_drain = bool(
                    failed_migrations
                    or remaining_after
                    or shutdown_failed
                    or pool_alive_after
                    or pool_unloading_after
                )
                return {
                    "success": len(failed_migrations) == 0 and not shutdown_failed,
                    "pool_id": norm_pool_id,
                    "already_deleted": already_deleted,
                    "affected_plugins": affected,
                    "migrated_plugins": migrated,
                    "failed_migrations": failed_migrations,
                    "remaining_plugins": remaining_after,
                    "pool_shutdown": pool_shutdown,
                    "pending_drain": pending_drain,
                }
            except BaseException:
                if policy_deleted and apply_now and targets:
                    existing_pending = set(self._pending_pool_drains.get(norm_pool_id, ()))
                    updated_pending = (existing_pending - handled_targets) | (set(targets) - handled_targets)
                    if updated_pending:
                        self._pending_pool_drains[norm_pool_id] = updated_pending
                    else:
                        self._pending_pool_drains.pop(norm_pool_id, None)
                raise
            finally:
                self._draining_pools.discard(norm_pool_id)

    async def set_assignment(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode,
        pool_id: str | None = None,
        lock_assignment: bool = False,
        apply_now: bool = False,
    ) -> dict[str, Any]:
        meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
        if meta is None:
            raise ServerDomainError(
                code="PLUGIN_NOT_FOUND",
                message=f"Plugin '{plugin_id}' not found",
                status_code=404,
                details={"plugin_id": plugin_id},
            )

        if target_mode == "shared":
            member_counts = self.shared_manager.pool_member_counts()
            evaluated = await asyncio.to_thread(
                self._evaluate_plugin_sync,
                plugin_id,
                meta,
                member_counts=member_counts,
                verify_capability_revision=True,
            )
            elig = evaluated.get("eligibility")
            if isinstance(elig, dict) and not elig.get("technically_eligible", False):
                raise ServerDomainError(
                    code="PLUGIN_SHARED_HOST_INELIGIBLE",
                    message=f"Plugin '{plugin_id}' failed 1B shared-host eligibility checks",
                    status_code=400,
                    details={
                        "plugin_id": plugin_id,
                        "hard_blocked_reasons": list(elig.get("hard_blocked_reasons") or []),
                        "findings": list(elig.get("findings") or []),
                    },
                )

        try:
            override = await self.policy_store.aset_assignment(
                plugin_id,
                target_mode=target_mode,
                pool_id=pool_id,
                lock_assignment=lock_assignment,
            )
        except KeyError as exc:
            raise ServerDomainError(
                code="POOL_NOT_FOUND",
                message=str(exc),
                status_code=404,
                details={"plugin_id": plugin_id, "pool_id": pool_id},
            ) from exc
        except ValueError as exc:
            raise ServerDomainError(
                code="INVALID_ASSIGNMENT",
                message=str(exc),
                status_code=400,
                details={"plugin_id": plugin_id, "pool_id": pool_id},
            ) from exc

        migrated = False
        if apply_now:
            res = await self._lifecycle_service.reload_plugin(plugin_id, only_if_running=True)
            migrated = not bool(res.get("skipped"))

        return {
            "success": True,
            "plugin_id": plugin_id,
            "override": override.to_dict() if override is not None else None,
            "migrated": migrated,
        }

    async def clear_demotion(self, plugin_id: str, *, apply_now: bool = False) -> dict[str, Any]:
        cleared = await self.policy_store.aclear_demotion(plugin_id)
        migrated = False
        should_reload = cleared
        if apply_now and not should_reload:
            # Support retrying apply_now=True after a previous clear persisted
            # but its live reload failed (either before stop or after stop).
            plugins_map, hosts_map = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
            host = hosts_map.get(plugin_id)
            meta = plugins_map.get(plugin_id)
            if host is not None and meta is not None:
                member_counts = dict(self.shared_manager.pool_member_counts())
                cur_mode = str(getattr(host, "isolation_mode", "dedicated") or "dedicated")
                cur_pool = getattr(host, "pool_id", None)
                if cur_mode == "shared" and isinstance(cur_pool, str) and cur_pool in member_counts:
                    live_pool = self.shared_manager.get_pool(cur_pool)
                    live_ids = live_pool.member_plugin_ids() if live_pool is not None else ()
                    if isinstance(live_ids, (list, tuple, set)) and plugin_id in live_ids:
                        member_counts[cur_pool] = max(0, member_counts[cur_pool] - 1)
                evaluated = await asyncio.to_thread(
                    self._evaluate_plugin_sync,
                    plugin_id,
                    meta,
                    member_counts=member_counts,
                    verify_capability_revision=True,
                )
                placement = evaluated.get("placement")
                if isinstance(placement, dict):
                    target_mode = str(placement.get("isolation_mode") or "dedicated")
                    target_pool = placement.get("pool_id")
                    if cur_mode != target_mode or cur_pool != target_pool:
                        should_reload = True
            elif host is None and plugin_needs_hot_reload_recovery(plugin_id):
                should_reload = True
        if apply_now and should_reload:
            res = await self._lifecycle_service.reload_plugin(plugin_id, only_if_running=True)
            migrated = not bool(res.get("skipped"))
        return {
            "success": True,
            "plugin_id": plugin_id,
            "cleared": cleared,
            "migrated": migrated,
        }

    async def _read_policy_snapshot(self, *, unbounded: bool = False) -> Any:
        if unbounded and isinstance(self.policy_store, TenantPolicyStore):
            return await self.policy_store.apolicy_snapshot(lock_deadline=None)
        fn = getattr(self.policy_store, "apolicy_snapshot", None)
        if callable(fn):
            return await fn()
        return await self.policy_store.asnapshot()

    async def _resolve_effective_shared_host_enabled(self, snap: Any) -> bool:
        """Compute effective shared-host admission from an already-read snapshot without blocking the event loop."""
        store = self.policy_store
        if (
            isinstance(store, TenantPolicyStore)
            and type(store).effective_shared_host_enabled is TenantPolicyStore.effective_shared_host_enabled
            and "effective_shared_host_enabled" not in store.__dict__
            and hasattr(snap, "shared_host_enabled")
        ):
            env_override = is_shared_host_env_enabled()
            if env_override is not None:
                return env_override
            return bool(snap.shared_host_enabled)
        return bool(await asyncio.to_thread(store.effective_shared_host_enabled))

    async def list_fault_events(self, *, plugin_id: str | None = None) -> dict[str, Any]:
        snap = await self._read_policy_snapshot()
        events = await self.policy_store.alist_fault_events(plugin_id=plugin_id)
        return {
            "marketplace_fault_reporting_enabled": snap.marketplace_fault_reporting_enabled,
            "events": [ev.to_dict() for ev in events],
        }

    async def set_fault_reporting_enabled(self, enabled: bool) -> dict[str, Any]:
        new_value = await self.policy_store.aset_fault_reporting_enabled(bool(enabled))
        return {"success": True, "marketplace_fault_reporting_enabled": new_value}

    async def set_shared_host_enabled(
        self,
        enabled: bool,
        *,
        apply_now: bool = False,
    ) -> dict[str, Any]:
        """Toggle global shared-host admission and optionally drain live shared pools."""
        await self._settings_lock.acquire(deadline=_wait_deadline())
        try:
            update_task = asyncio.create_task(self.policy_store.aset_shared_host_enabled(bool(enabled)))
            cancelled = False
            while not update_task.done():
                try:
                    await asyncio.shield(update_task)
                except asyncio.CancelledError:
                    cancelled = True
                    continue
                except Exception:
                    break
            if cancelled:
                if not update_task.cancelled():
                    update_task.exception()
                raise asyncio.CancelledError()
            snap = update_task.result()
            requested_disable = not bool(enabled)
            effective_enabled = await self._resolve_effective_shared_host_enabled(snap)
            if effective_enabled:
                for pending_pid in list(self._pending_global_disable_drains):
                    if not plugin_needs_hot_reload_recovery(pending_pid):
                        self._pending_global_disable_drains.discard(pending_pid)

            migrated: list[str] = []
            failed_migrations: list[dict[str, str]] = []
            shutdown_pools: list[str] = []
            failed_pool_shutdowns: list[str] = []

            if apply_now and not effective_enabled:
                targets_by_pool: dict[str, set[str]] = {}
                live_pool_ids: set[str] = set()
                list_pools_fn = getattr(self.shared_manager, "list_pools", None)
                if callable(list_pools_fn):
                    raw_pools = list_pools_fn()
                    if isinstance(raw_pools, (list, tuple, set)):
                        for pool_obj in raw_pools:
                            pid_pool = str(getattr(pool_obj, "pool_id", "") or "").strip()
                            if not pid_pool:
                                continue
                            live_pool_ids.add(pid_pool)
                            members = pool_obj.member_plugin_ids()
                            if isinstance(members, (list, tuple, set)):
                                targets_by_pool.setdefault(pid_pool, set()).update(
                                    str(member) for member in members if member
                                )
                for known_pool_id in snap.pools:
                    pool_obj = self.shared_manager.get_pool(known_pool_id)
                    if pool_obj is not None:
                        live_pool_ids.add(known_pool_id)
                        members = pool_obj.member_plugin_ids()
                        if isinstance(members, (list, tuple, set)):
                            targets_by_pool.setdefault(known_pool_id, set()).update(
                                str(member) for member in members if member
                            )

                _, hosts_map = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
                orphan_shared_targets: set[str] = set()
                for plugin_id, host in hosts_map.items():
                    if getattr(host, "isolation_mode", None) != "shared":
                        continue
                    host_pool = str(getattr(host, "pool_id", "") or "").strip()
                    if host_pool:
                        live_pool_ids.add(host_pool)
                        targets_by_pool.setdefault(host_pool, set()).add(plugin_id)
                    else:
                        orphan_shared_targets.add(plugin_id)

                reload_fn = self._lifecycle_service.reload_plugin
                handled_pids: set[str] = set()
                for norm_pool_id in sorted(live_pool_ids | set(targets_by_pool)):
                    async with self._pool_lock(norm_pool_id):
                        live_pool = self.shared_manager.get_pool(norm_pool_id)
                        pool_targets = set(targets_by_pool.get(norm_pool_id, ()))
                        if live_pool is not None:
                            live_members = live_pool.member_plugin_ids()
                            if isinstance(live_members, (list, tuple, set)):
                                pool_targets.update(str(member) for member in live_members if member)
                        pool_had_failure = False
                        for pid in sorted(pool_targets):
                            cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                            if cur_host is not None and getattr(cur_host, "isolation_mode", None) != "shared":
                                if not plugin_needs_hot_reload_recovery(pid):
                                    self._pending_global_disable_drains.discard(pid)
                                handled_pids.add(pid)
                                continue
                            try:
                                res = await reload_fn(
                                    pid,
                                    only_if_running=True,
                                    only_if_in_pool=norm_pool_id,
                                )
                                if not res.get("skipped"):
                                    migrated.append(pid)
                                    self._pending_global_disable_drains.discard(pid)
                                    handled_pids.add(pid)
                                elif plugin_needs_hot_reload_recovery(pid):
                                    self._pending_global_disable_drains.add(pid)
                                else:
                                    self._pending_global_disable_drains.discard(pid)
                                    handled_pids.add(pid)
                            except (asyncio.CancelledError, PluginOperationBusy):
                                if plugin_needs_hot_reload_recovery(pid):
                                    self._pending_global_disable_drains.add(pid)
                                raise
                            except Exception as exc:
                                pool_had_failure = True
                                self._pending_global_disable_drains.add(pid)
                                handled_pids.add(pid)
                                logger.warning(
                                    "Failed to drain '{}' from pool '{}' while disabling shared host: {}",
                                    pid,
                                    norm_pool_id,
                                    exc,
                                )
                                failed_migrations.append(
                                    {"plugin_id": pid, "error": str(exc) or type(exc).__name__}
                                )

                        current_pool = self.shared_manager.get_pool(norm_pool_id)
                        remaining = current_pool.member_plugin_ids() if current_pool is not None else []
                        if not pool_had_failure and current_pool is not None and not remaining:
                            wait_unloads = getattr(current_pool, "wait_for_active_unloads", None)
                            drained = True
                            if inspect.iscoroutinefunction(wait_unloads):
                                drained = bool(await wait_unloads())
                            if not drained:
                                failed_pool_shutdowns.append(norm_pool_id)
                            else:
                                current_pool = self.shared_manager.get_pool(norm_pool_id)
                                remaining = current_pool.member_plugin_ids() if current_pool is not None else []
                                if current_pool is not None and not remaining:
                                    exited, shutdown_cancelled = await self._shutdown_pool_shielded(norm_pool_id)
                                    if exited:
                                        shutdown_pools.append(norm_pool_id)
                                    else:
                                        failed_pool_shutdowns.append(norm_pool_id)
                                    if shutdown_cancelled:
                                        raise asyncio.CancelledError()

                for pid in sorted(orphan_shared_targets):
                    cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                    if cur_host is not None and getattr(cur_host, "isolation_mode", None) != "shared":
                        if not plugin_needs_hot_reload_recovery(pid):
                            self._pending_global_disable_drains.discard(pid)
                        handled_pids.add(pid)
                        continue
                    try:
                        res = await reload_fn(pid, only_if_running=True)
                        if not res.get("skipped"):
                            migrated.append(pid)
                            self._pending_global_disable_drains.discard(pid)
                        elif not plugin_needs_hot_reload_recovery(pid):
                            self._pending_global_disable_drains.discard(pid)
                        handled_pids.add(pid)
                    except (asyncio.CancelledError, PluginOperationBusy):
                        if plugin_needs_hot_reload_recovery(pid):
                            self._pending_global_disable_drains.add(pid)
                        raise
                    except Exception as exc:
                        self._pending_global_disable_drains.add(pid)
                        handled_pids.add(pid)
                        logger.warning(
                            "Failed to drain shared plugin '{}' while disabling shared host: {}",
                            pid,
                            exc,
                        )
                        failed_migrations.append(
                            {"plugin_id": pid, "error": str(exc) or type(exc).__name__}
                        )

                # Retry any plugin left offline after a prior failed dedicated restart during
                # global disable drain, reusing lifecycle_service's hot-reload recovery guard.
                for pid in sorted(self._pending_global_disable_drains - handled_pids):
                    cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                    if cur_host is not None and getattr(cur_host, "isolation_mode", None) != "shared":
                        if not plugin_needs_hot_reload_recovery(pid):
                            self._pending_global_disable_drains.discard(pid)
                        continue
                    try:
                        res = await reload_fn(pid, only_if_running=True)
                        if not res.get("skipped"):
                            migrated.append(pid)
                            self._pending_global_disable_drains.discard(pid)
                        elif not plugin_needs_hot_reload_recovery(pid):
                            self._pending_global_disable_drains.discard(pid)
                    except (asyncio.CancelledError, PluginOperationBusy):
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Failed to recover pending disabled-shared plugin '{}': {}",
                            pid,
                            exc,
                        )
                        failed_migrations.append(
                            {"plugin_id": pid, "error": str(exc) or type(exc).__name__}
                        )

            snap_after = await self._read_policy_snapshot(unbounded=True)
            effective_after = await self._resolve_effective_shared_host_enabled(snap_after)
            env_overridden = bool(
                requested_disable
                and effective_after
                and is_shared_host_env_enabled() is True
            )
            superseded = bool(
                apply_now
                and requested_disable
                and effective_after
                and not env_overridden
            )

            remaining_shared: set[str] = set()
            if apply_now and requested_disable:
                list_pools_fn = getattr(self.shared_manager, "list_pools", None)
                if callable(list_pools_fn):
                    raw_after = list_pools_fn()
                    if isinstance(raw_after, (list, tuple, set)):
                        for pool_obj in raw_after:
                            members = pool_obj.member_plugin_ids()
                            if isinstance(members, (list, tuple, set)):
                                remaining_shared.update(str(member) for member in members if member)
                for known_pool_id in set(snap.pools) | set(snap_after.pools):
                    pool_obj = self.shared_manager.get_pool(known_pool_id)
                    if pool_obj is not None:
                        members = pool_obj.member_plugin_ids()
                        if isinstance(members, (list, tuple, set)):
                            remaining_shared.update(str(member) for member in members if member)
                _, hosts_after = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
                for plugin_id, host in hosts_after.items():
                    if getattr(host, "isolation_mode", None) == "shared":
                        remaining_shared.add(plugin_id)

            immediate_disable_incomplete = bool(apply_now and requested_disable and effective_after)
            success = (
                len(failed_migrations) == 0
                and len(failed_pool_shutdowns) == 0
                and len(remaining_shared) == 0
                and not superseded
                and not immediate_disable_incomplete
            )

            return {
                "success": success,
                "shared_host_enabled": effective_after,
                "policy_shared_host_enabled": snap_after.shared_host_enabled,
                "env_overridden": env_overridden,
                "superseded": superseded,
                "migrated_plugins": migrated,
                "failed_migrations": failed_migrations,
                "shutdown_pools": shutdown_pools,
                "failed_pool_shutdowns": failed_pool_shutdowns,
                "remaining_shared_plugins": sorted(remaining_shared),
            }
        finally:
            self._settings_lock.release()


runtime_scheduler_service = RuntimeSchedulerService()

__all__ = ["RuntimeSchedulerService", "runtime_scheduler_service"]
