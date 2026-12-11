"""Application service for shared extension host pools, assignments, and watchdog telemetry."""
from __future__ import annotations

import asyncio
import inspect
import threading
from collections.abc import Awaitable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.monitoring import MetricsQueryService
from plugin.server.application.plugins.lifecycle_service import (
    PluginLifecycleService,
    _project_source_dir_sync,
    _resolve_bound_vendor_key_sync,
    plugin_in_development,
    plugin_needs_hot_reload_recovery,
)
from plugin.server.application.runtime.tenant_planner import (
    TenantPlanner,
    get_cached_capability_report_sync,
    get_tenant_planner,
    resolve_effective_plugin_config_sync,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.operation_wait import PluginOperationBusy, _wait_deadline
from plugin.server.infrastructure.tenant_policy import (
    UNSET_FIELD,
    TargetIsolationMode,
    TenantPolicyStore,
    WatchdogSensitivity,
    get_tenant_policy_store,
    is_shared_host_env_enabled,
)
from plugin.utils.asyncio_utils import await_cancellation_safe
from plugin.utils.cross_loop_lock import CrossLoopLock

if TYPE_CHECKING:
    from plugin.core.shared_host import SharedHostManager

logger = get_logger("server.application.runtime.scheduler")
_T = TypeVar("_T")


async def _run_shielded(coro: Awaitable[_T]) -> _T:
    """Run ``coro`` to completion even if the caller is cancelled, then propagate cancellation."""
    return await await_cancellation_safe(asyncio.create_task(coro))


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
    __slots__ = ("lock", "refs")

    def __init__(self, pool_id: str) -> None:
        self.lock = CrossLoopLock(
            timeout_error_factory=lambda: PluginOperationBusy(
                f"another pool lifecycle operation is holding pool '{pool_id}'"
            ),
        )
        self.refs = 0


class _PoolLockGuard:
    """Ref-counted per-pool lock guard honoring ``bounded_operation_wait``."""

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

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        del exc_type, exc, tb
        entry = self._entry
        try:
            if self._acquired and entry is not None:
                self._acquired = False
                entry.lock.release()
        finally:
            self._release_ref()
        return False


class RuntimeSchedulerService:
    """Coordinate tenant policy mutations, eligibility queries, and live pool migrations.

    All drain/migration state is derived directly from two authoritative truth
    sources — persisted ``TenantPolicyStore`` and live ``SharedHostManager``
    membership — with no shadow in-memory pending-drain tables.
    """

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
        self._pool_lifecycle_locks: dict[str, _PoolLockEntry] = {}
        self._pool_lifecycle_locks_guard = threading.Lock()
        self._settings_lock = CrossLoopLock(
            timeout_error_factory=lambda: PluginOperationBusy(
                "another runtime settings operation is holding the lock"
            ),
        )

    def _pool_lock(self, pool_id: str) -> _PoolLockGuard:
        return _PoolLockGuard(self._pool_lifecycle_locks, self._pool_lifecycle_locks_guard, pool_id)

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
        source_only = bool(plugin_in_development(plugin_id)) or (_project_source_dir_sync(plugin_id) is not None)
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

    async def _shutdown_empty_pool(
        self,
        pool_id: str,
        *,
        always_invoke_shutdown: bool = False,
    ) -> tuple[bool, bool]:
        """Shut down ``pool_id`` if it has no members left; returns ``(attempted, shutdown_ok)``."""
        pool = self.shared_manager.get_pool(pool_id)
        if pool is not None:
            if pool.member_plugin_ids():
                return False, False
            wait_unloads = getattr(pool, "wait_for_active_unloads", None)
            if inspect.iscoroutinefunction(wait_unloads):
                if not bool(await wait_unloads()):
                    return True, False
            pool = self.shared_manager.get_pool(pool_id)
            if pool is not None and pool.member_plugin_ids():
                return False, False
        elif not always_invoke_shutdown:
            return False, True
        raw = await _run_shielded(self.shared_manager.shutdown_pool(pool_id))
        return True, (True if raw is None else bool(raw))

    async def _read_policy_snapshot(self, *, unbounded: bool = False) -> Any:
        if unbounded and isinstance(self.policy_store, TenantPolicyStore):
            return await self.policy_store.apolicy_snapshot(lock_deadline=None)
        fn = getattr(self.policy_store, "apolicy_snapshot", None)
        if callable(fn):
            return await fn()
        return await self.policy_store.asnapshot()

    async def _resolve_effective_shared_host_enabled(self, snap: Any) -> bool:
        store = self.policy_store
        if (
            isinstance(store, TenantPolicyStore)
            and type(store).effective_shared_host_enabled is TenantPolicyStore.effective_shared_host_enabled
            and "effective_shared_host_enabled" not in store.__dict__
            and hasattr(snap, "shared_host_enabled")
        ):
            env_override = is_shared_host_env_enabled()
            return env_override if env_override is not None else bool(snap.shared_host_enabled)
        return bool(await asyncio.to_thread(store.effective_shared_host_enabled))

    async def get_overview(self, *, refresh_telemetry: bool = True) -> dict[str, Any]:
        """Return deduplicated resource totals, live pools, and per-plugin scheduling state."""
        metrics_payload = await self._metrics_service.get_all_plugin_metrics()
        pool_telemetry = (
            await self.shared_manager.refresh_all_telemetry(timeout=1.5)
            if refresh_telemetry
            else self.shared_manager.get_runtime_telemetry_snapshot()
        )
        snap = await self.policy_store.asnapshot()
        plugins_map, hosts_map = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
        member_counts = dict(self.shared_manager.pool_member_counts())
        pool_members_by_pool: dict[str, set[str]] = {}
        get_pool_fn = getattr(self.shared_manager, "get_pool", None)
        if callable(get_pool_fn):
            for pool_id in member_counts:
                live_pool = get_pool_fn(pool_id)
                if live_pool is not None:
                    raw_ids = live_pool.member_plugin_ids()
                    if isinstance(raw_ids, (list, tuple, set)):
                        pool_members_by_pool[pool_id] = set(raw_ids)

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
            pools_view.append(
                {
                    **policy.to_dict(),
                    "alive": bool(live.get("alive", False)),
                    "pid": live.get("pid"),
                    "plugin_ids": list(live.get("plugin_ids") or []),
                    "plugin_count": int(live.get("plugin_count") or 0),
                    "event_loop_lag_ms_p95": float(live.get("event_loop_lag_ms_p95") or 0.0),
                    "metrics": process_by_pool.get(pool_id),
                }
            )

        def _evaluate_all_sync() -> list[dict[str, Any]]:
            from plugin.server.application.plugins.consent_service import denied_plugin_ids
            from plugin.server.application.runtime.lazy_activation_service import (
                get_lazy_activation_service,
            )
            from plugin.server.infrastructure.autostart_approvals import (
                get_autostart_pending_snapshot_status,
            )

            lazy_service = get_lazy_activation_service()
            autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
            denied_ids = frozenset(denied_plugin_ids(plugins_map.keys()))
            rows: list[dict[str, Any]] = []
            for pid in sorted(plugins_map):
                row_counts = {
                    pool_id: (max(0, count - 1) if pid in pool_members_by_pool.get(pool_id, ()) else count)
                    for pool_id, count in member_counts.items()
                }
                info = self._evaluate_plugin_sync(
                    pid,
                    plugins_map[pid],
                    member_counts=row_counts,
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
                lazy_info = lazy_service.get_plugin_telemetry(
                    pid,
                    plugins_map[pid],
                    host=host,
                    running=running,
                    policy_snapshot=snap,
                    autostart_pending_ids=autostart_pending,
                    autostart_store_readable=autostart_readable,
                    denied_ids=denied_ids,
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
                        "lazy_activation": lazy_info,
                    }
                )
                rows.append(info)
            return rows

        plugin_rows = await asyncio.to_thread(_evaluate_all_sync)
        effective_enabled = await self._resolve_effective_shared_host_enabled(snap)
        standby_pool_snapshot: dict[str, Any] = {}
        try:
            from plugin.core.standby_pool import get_standby_shell_pool

            standby_pool_snapshot = get_standby_shell_pool().snapshot()
        except Exception:
            standby_pool_snapshot = {}
        return {
            "shared_host_enabled": effective_enabled,
            "policy_shared_host_enabled": snap.shared_host_enabled,
            "min_market_reputation_score": snap.min_market_reputation_score,
            "marketplace_fault_reporting_enabled": snap.marketplace_fault_reporting_enabled,
            "global": metrics_payload.get("global", {}),
            "processes": processes,
            "pools": pools_view,
            "standby_pool": standby_pool_snapshot,
            "plugins": plugin_rows,
            "watchdog_demotions": {
                pid: rec.to_dict() for pid, rec in sorted(snap.watchdog_demotions.items())
            },
            "fault_events_count": len(snap.fault_events),
        }

    async def list_pools(self) -> dict[str, Any]:
        pools = await self.policy_store.alist_pools()
        telemetry = self.shared_manager.get_runtime_telemetry_snapshot()
        return {
            "pools": [
                {
                    **pool.to_dict(),
                    "alive": bool((telemetry.get(pool.pool_id) or {}).get("alive", False)),
                    "pid": (telemetry.get(pool.pool_id) or {}).get("pid"),
                    "plugin_ids": list((telemetry.get(pool.pool_id) or {}).get("plugin_ids") or []),
                    "plugin_count": int((telemetry.get(pool.pool_id) or {}).get("plugin_count") or 0),
                    "event_loop_lag_ms_p95": float(
                        (telemetry.get(pool.pool_id) or {}).get("event_loop_lag_ms_p95") or 0.0
                    ),
                }
                for pool in pools
            ]
        }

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
        async with self._pool_lock(norm_pool_id):
            live_pool = self.shared_manager.get_pool(norm_pool_id)
            if live_pool is not None:
                existing_policy = await asyncio.to_thread(self.policy_store.get_pool, norm_pool_id)
                if existing_policy is None:
                    live_members = live_pool.member_plugin_ids()
                    if live_members or live_pool.is_alive() is True:
                        raise ServerDomainError(
                            code="POOL_DRAIN_PENDING",
                            message=(
                                f"Pool '{norm_pool_id}' still has live tenants or a running worker "
                                "from a prior delete; drain it before recreating"
                            ),
                            status_code=409,
                            details={
                                "pool_id": norm_pool_id,
                                "pending_plugins": sorted(live_members),
                                "live_worker": bool(live_pool.is_alive()),
                            },
                        )
                    await _run_shielded(self.shared_manager.shutdown_pool(norm_pool_id))
            try:
                pool = await _run_shielded(
                    self.policy_store.acreate_pool(
                        pool_id=norm_pool_id,
                        max_plugins=max_plugins,
                        watchdog_sensitivity=watchdog_sensitivity,
                        auto_demote=auto_demote,
                        description=description,
                    )
                )
            except FileExistsError as exc:
                raise ServerDomainError(
                    code="POOL_ALREADY_EXISTS",
                    message=str(exc),
                    status_code=409,
                    details={"pool_id": norm_pool_id},
                ) from exc
            except ValueError as exc:
                raise ServerDomainError(
                    code="INVALID_POOL_CONFIG",
                    message=str(exc),
                    status_code=400,
                    details={"pool_id": norm_pool_id},
                ) from exc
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
            async def _persist_and_sync() -> tuple[Any, Any]:
                updated = await self.policy_store.aupdate_pool(
                    norm_pool_id,
                    max_plugins=max_plugins,
                    watchdog_sensitivity=watchdog_sensitivity,
                    auto_demote=auto_demote,
                    description=description,
                )
                synced = await self.shared_manager.sync_pool_policy(updated)
                return updated, synced

            try:
                pool, sync_result = await _run_shielded(_persist_and_sync())
            except KeyError as exc:
                raise ServerDomainError(
                    code="POOL_NOT_FOUND",
                    message=str(exc),
                    status_code=404,
                    details={"pool_id": norm_pool_id},
                ) from exc
            except ValueError as exc:
                raise ServerDomainError(
                    code="INVALID_POOL_CONFIG",
                    message=str(exc),
                    status_code=400,
                    details={"pool_id": norm_pool_id},
                ) from exc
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
            live_pool = self.shared_manager.get_pool(norm_pool_id)
            live_members = list(live_pool.member_plugin_ids()) if live_pool is not None else []
            already_deleted = False
            try:
                affected = await _run_shielded(self.policy_store.adelete_pool(norm_pool_id))
            except KeyError as exc:
                if live_pool is not None:
                    affected = []
                    already_deleted = True
                else:
                    raise ServerDomainError(
                        code="POOL_NOT_FOUND",
                        message=str(exc),
                        status_code=404,
                        details={"pool_id": norm_pool_id},
                    ) from exc
            except ValueError as exc:
                raise ServerDomainError(
                    code="POOL_DELETE_FORBIDDEN",
                    message=str(exc),
                    status_code=400,
                    details={"pool_id": norm_pool_id},
                ) from exc

            post_pool = self.shared_manager.get_pool(norm_pool_id)
            if post_pool is not None:
                live_members = sorted(set(live_members) | set(post_pool.member_plugin_ids()))

            migrated: list[str] = []
            failed_migrations: list[dict[str, str]] = []
            if apply_now:
                for pid in sorted(set(affected) | set(live_members)):
                    cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                    if cur_host is not None and (
                        getattr(cur_host, "isolation_mode", None) != "shared"
                        or getattr(cur_host, "pool_id", None) != norm_pool_id
                    ):
                        continue
                    try:
                        res = await self._lifecycle_service.reload_plugin(
                            pid,
                            only_if_running=True,
                            only_if_in_pool=norm_pool_id,
                        )
                        if not res.get("skipped"):
                            migrated.append(pid)
                    except (asyncio.CancelledError, PluginOperationBusy):
                        raise
                    except Exception as exc:
                        logger.warning("Failed to migrate '{}' after deleting pool '{}': {}", pid, norm_pool_id, exc)
                        failed_migrations.append({"plugin_id": pid, "error": str(exc) or type(exc).__name__})

            shutdown_attempted = False
            pool_shutdown = False
            if not failed_migrations:
                shutdown_attempted, pool_shutdown = await self._shutdown_empty_pool(
                    norm_pool_id,
                    always_invoke_shutdown=apply_now,
                )

            pool_after = self.shared_manager.get_pool(norm_pool_id)
            remaining_after = sorted(pool_after.member_plugin_ids()) if pool_after is not None else []
            pool_alive_after = pool_after is not None and pool_after.is_alive() is True
            shutdown_failed = shutdown_attempted and not pool_shutdown
            pending_drain = bool(failed_migrations or remaining_after or shutdown_failed or pool_alive_after)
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

    async def set_assignment(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode,
        pool_id: str | None = None,
        lock_assignment: bool = False,
        activation_mode: Any = UNSET_FIELD,
        idle_freeze_seconds: Any = UNSET_FIELD,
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
            evaluated = await asyncio.to_thread(
                self._evaluate_plugin_sync,
                plugin_id,
                meta,
                member_counts=self.shared_manager.pool_member_counts(),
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

        from plugin.server.application.plugins.operation_lock import plugin_operation_lock
        from plugin.server.application.runtime.lazy_activation_service import (
            get_lazy_activation_service,
            resolve_activation_config,
        )

        lazy_service = get_lazy_activation_service()

        async def _save_and_apply() -> tuple[Any, bool]:
            prev_override = None
            was_standby_before = False
            is_running_before = False
            if apply_now:
                try:
                    prev_snap = await asyncio.to_thread(self.policy_store.policy_snapshot)
                    prev_override = prev_snap.user_overrides.get(plugin_id)
                except Exception:
                    prev_override = None
                was_standby_before = bool(
                    await asyncio.to_thread(lazy_service.is_standby_sync, plugin_id)
                )
                _, hosts_before = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
                host_before = hosts_before.get(plugin_id)
                is_running_before = bool(
                    host_before is not None
                    and hasattr(host_before, "is_alive")
                    and host_before.is_alive()
                )

            try:
                saved_override = await self.policy_store.aset_assignment(
                    plugin_id,
                    target_mode=target_mode,
                    pool_id=pool_id,
                    lock_assignment=lock_assignment,
                    activation_mode=activation_mode,
                    idle_freeze_seconds=idle_freeze_seconds,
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

            async def _rollback_assignment() -> None:
                try:
                    if prev_override is None:
                        await self.policy_store.aset_assignment(
                            plugin_id,
                            target_mode="auto",
                            pool_id=None,
                            lock_assignment=False,
                            activation_mode="auto",
                            idle_freeze_seconds=None,
                        )
                    else:
                        await self.policy_store.aset_assignment(
                            plugin_id,
                            target_mode=prev_override.target_mode,
                            pool_id=prev_override.pool_id,
                            lock_assignment=prev_override.lock_assignment,
                            activation_mode=prev_override.activation_mode,
                            idle_freeze_seconds=prev_override.idle_freeze_seconds,
                        )
                except Exception as rollback_exc:
                    logger.warning(
                        "Failed to roll back assignment for '{}' after start failure: {}",
                        plugin_id,
                        rollback_exc,
                    )

            did_migrate = False
            if apply_now:
                effective_activation, _ = await asyncio.to_thread(
                    resolve_activation_config,
                    plugin_id,
                    meta,
                    policy_store=self.policy_store,
                )
                explicit_always_start = False
                if (
                    activation_mode == "always"
                    and not is_running_before
                    and not lazy_service.is_manually_stopped(plugin_id)
                    and meta.get("source") != "project"
                    and not (isinstance(meta.get("service"), Mapping) and meta["service"].get("enabled") is True)
                    and meta.get("runtime_enabled") is not False
                    and meta.get("runtime_auto_start") is True
                    and meta.get("runtime_source_missing") is not True
                    and meta.get("runtime_load_state") != "failed"
                ):
                    from plugin.server.application.plugins.consent_service import denied_plugin_ids
                    from plugin.server.infrastructure.autostart_approvals import is_autostart_approved

                    approved = await asyncio.to_thread(is_autostart_approved, plugin_id)
                    denied = await asyncio.to_thread(denied_plugin_ids, (plugin_id,))
                    explicit_always_start = bool(approved and plugin_id not in denied)
                if effective_activation == "always" and (was_standby_before or explicit_always_start):
                    try:
                        start_res = await self._lifecycle_service.start_plugin(
                            plugin_id,
                            restore_state=True,
                            refresh_registry=False,
                        )
                    except BaseException:
                        await _rollback_assignment()
                        raise
                    if not bool(start_res.get("success")):
                        await _rollback_assignment()
                        raise ServerDomainError(
                            code="PLUGIN_START_FAILED",
                            message=str(start_res.get("message") or f"Failed to start plugin '{plugin_id}'"),
                            status_code=500,
                            details={"plugin_id": plugin_id},
                        )
                    did_migrate = not bool(start_res.get("already_running"))
                else:
                    res = await self._lifecycle_service.reload_plugin(plugin_id, only_if_running=True)
                    did_migrate = not bool(res.get("skipped"))
            return saved_override, did_migrate

        if apply_now:
            # Hold the serialized plugin operation lock across standby inspection,
            # policy save, and live start/reload so a concurrent stop_plugin cannot
            # race between the standby read and startup.
            async with plugin_operation_lock.hold():
                override, migrated = await _save_and_apply()
        else:
            override, migrated = await _save_and_apply()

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
            plugins_map, hosts_map = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
            host = hosts_map.get(plugin_id)
            meta = plugins_map.get(plugin_id)
            if host is not None and meta is not None:
                member_counts = dict(self.shared_manager.pool_member_counts())
                cur_mode = str(getattr(host, "isolation_mode", "dedicated") or "dedicated")
                cur_pool = getattr(host, "pool_id", None)
                if cur_mode == "shared" and isinstance(cur_pool, str) and cur_pool in member_counts:
                    live_pool = self.shared_manager.get_pool(cur_pool)
                    if live_pool is not None and plugin_id in live_pool.member_plugin_ids():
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
                    if cur_mode != str(placement.get("isolation_mode") or "dedicated") or cur_pool != placement.get("pool_id"):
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

    def _collect_live_shared_targets(
        self,
        pool_ids: set[str],
        hosts_map: dict[str, object],
    ) -> tuple[dict[str, set[str]], set[str]]:
        targets_by_pool: dict[str, set[str]] = {}
        orphan_targets: set[str] = set()
        seen_pools: set[str] = set(pool_ids)

        list_pools_fn = getattr(self.shared_manager, "list_pools", None)
        if callable(list_pools_fn):
            for pool_obj in list_pools_fn() or ():
                pid_pool = str(getattr(pool_obj, "pool_id", "") or "").strip()
                if pid_pool:
                    seen_pools.add(pid_pool)
                    targets_by_pool.setdefault(pid_pool, set()).update(pool_obj.member_plugin_ids())

        for known_pid in seen_pools:
            pool_obj = self.shared_manager.get_pool(known_pid)
            if pool_obj is not None:
                targets_by_pool.setdefault(known_pid, set()).update(pool_obj.member_plugin_ids())

        for plugin_id, host in hosts_map.items():
            if getattr(host, "isolation_mode", None) != "shared":
                continue
            host_pool = str(getattr(host, "pool_id", "") or "").strip()
            if host_pool:
                targets_by_pool.setdefault(host_pool, set()).add(plugin_id)
            else:
                orphan_targets.add(plugin_id)
        return targets_by_pool, orphan_targets

    async def set_shared_host_enabled(
        self,
        enabled: bool,
        *,
        apply_now: bool = False,
    ) -> dict[str, Any]:
        """Toggle global shared-host admission and optionally drain live shared pools."""
        await self._settings_lock.acquire(deadline=_wait_deadline())
        try:
            snap = await _run_shielded(self.policy_store.aset_shared_host_enabled(bool(enabled)))
            requested_disable = not bool(enabled)
            effective_enabled = await self._resolve_effective_shared_host_enabled(snap)

            migrated: list[str] = []
            failed_migrations: list[dict[str, str]] = []
            shutdown_pools: list[str] = []
            failed_pool_shutdowns: list[str] = []

            if apply_now and not effective_enabled:
                _, hosts_map = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
                targets_by_pool, orphan_targets = self._collect_live_shared_targets(set(snap.pools), hosts_map)

                for norm_pool_id in sorted(targets_by_pool):
                    async with self._pool_lock(norm_pool_id):
                        live_pool = self.shared_manager.get_pool(norm_pool_id)
                        pool_targets = set(targets_by_pool[norm_pool_id])
                        if live_pool is not None:
                            pool_targets.update(live_pool.member_plugin_ids())
                        pool_had_failure = False
                        for pid in sorted(pool_targets):
                            cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                            if cur_host is not None and getattr(cur_host, "isolation_mode", None) != "shared":
                                continue
                            try:
                                res = await self._lifecycle_service.reload_plugin(
                                    pid,
                                    only_if_running=True,
                                    only_if_in_pool=norm_pool_id,
                                )
                                if not res.get("skipped"):
                                    migrated.append(pid)
                            except (asyncio.CancelledError, PluginOperationBusy):
                                raise
                            except Exception as exc:
                                pool_had_failure = True
                                logger.warning(
                                    "Failed to drain '{}' from pool '{}' while disabling shared host: {}",
                                    pid,
                                    norm_pool_id,
                                    exc,
                                )
                                failed_migrations.append({"plugin_id": pid, "error": str(exc) or type(exc).__name__})

                        if not pool_had_failure:
                            attempted, exited = await self._shutdown_empty_pool(norm_pool_id)
                            if attempted:
                                (shutdown_pools if exited else failed_pool_shutdowns).append(norm_pool_id)

                # Reload any live shared host without a pool_id (never touch offline dedicated plugins).
                for pid in sorted(orphan_targets):
                    cur_host = await asyncio.to_thread(_get_plugin_host_sync, pid)
                    if cur_host is not None and getattr(cur_host, "isolation_mode", None) != "shared":
                        continue
                    try:
                        res = await self._lifecycle_service.reload_plugin(pid, only_if_running=True)
                        if not res.get("skipped"):
                            migrated.append(pid)
                    except (asyncio.CancelledError, PluginOperationBusy):
                        raise
                    except Exception as exc:
                        logger.warning("Failed to drain shared plugin '{}' while disabling shared host: {}", pid, exc)
                        failed_migrations.append({"plugin_id": pid, "error": str(exc) or type(exc).__name__})

            snap_after = await self._read_policy_snapshot(unbounded=True)
            effective_after = await self._resolve_effective_shared_host_enabled(snap_after)
            env_overridden = bool(requested_disable and effective_after and is_shared_host_env_enabled() is True)
            superseded = bool(apply_now and requested_disable and effective_after and not env_overridden)

            remaining_shared: set[str] = set()
            if apply_now and requested_disable:
                _, hosts_after = await asyncio.to_thread(_snapshot_plugins_and_hosts_sync)
                by_pool_after, orphans_after = self._collect_live_shared_targets(
                    set(snap.pools) | set(snap_after.pools), hosts_after
                )
                for members in by_pool_after.values():
                    remaining_shared.update(members)
                remaining_shared.update(orphans_after)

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
