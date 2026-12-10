from __future__ import annotations

import asyncio

from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.contracts import (
    AllPluginMetricsResponse,
    MetricRecord,
    PluginMetricsHistoryResponse,
    PluginMetricsResponse,
    ProcessMetricsGroup,
)
from plugin.server.domain import IO_RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.normalization import (
    coerce_optional_float,
    coerce_optional_int,
    normalize_mapping_list,
    normalize_optional_iso_datetime,
)
from plugin.utils.time_utils import now_iso
from plugin.server.monitoring.metrics import metrics_collector

logger = get_logger("server.application.monitoring.query")


def _to_float(value: object, *, default: float = 0.0) -> float:
    parsed = coerce_optional_float(value)
    return parsed if parsed is not None else default


def _to_int(value: object, *, default: int = 0) -> int:
    parsed = coerce_optional_int(value)
    return parsed if parsed is not None else default


def _metrics_snapshot_for_plugin_sync(
    plugin_id: str,
) -> tuple[bool, bool, bool, list[str]]:
    plugins_snapshot = state.get_plugins_snapshot_cached(timeout=1.0)
    hosts_snapshot = state.get_plugin_hosts_snapshot_cached(timeout=1.0)

    plugin_registered = plugin_id in plugins_snapshot
    plugin_running = plugin_id in hosts_snapshot
    process_alive = False

    if plugin_running:
        host = hosts_snapshot.get(plugin_id)
        process_obj = getattr(host, "process", None) if host is not None else None
        if process_obj is not None and hasattr(process_obj, "is_alive"):
            try:
                process_alive = bool(process_obj.is_alive())
            except IO_RUNTIME_ERRORS:
                process_alive = False

    running_plugin_ids = [str(pid) for pid in hosts_snapshot.keys()]
    return plugin_registered, plugin_running, process_alive, running_plugin_ids


def _aggregate_metrics_by_process(
    metrics: list[MetricRecord],
) -> tuple[list[ProcessMetricsGroup], float, float, float | None, float, int, int, int, int]:
    """Deduplicate OS process resource metrics by PID while preserving per-plugin counts.

    Co-located plugins in a shared worker process share one OS PID; summing
    raw per-plugin rows would count the worker's RSS/USS/CPU/threads once per
    tenant. Grouping by PID keeps totals truthful and exposes process topology.
    """
    by_pid: dict[int, list[MetricRecord]] = {}
    pidless: list[MetricRecord] = []
    for metric in metrics:
        raw_pid = metric.get("pid")
        if isinstance(raw_pid, int) and not isinstance(raw_pid, bool):
            by_pid.setdefault(raw_pid, []).append(metric)
        else:
            pidless.append(metric)

    processes: list[ProcessMetricsGroup] = []
    total_cpu = 0.0
    total_memory_mb = 0.0
    total_memory_percent = 0.0
    total_threads = 0
    uss_samples: list[float] = []
    shared_process_count = 0

    for pid in sorted(by_pid):
        group_rows = by_pid[pid]
        plugin_ids = sorted(
            {
                str(row.get("plugin_id"))
                for row in group_rows
                if isinstance(row.get("plugin_id"), str) and row.get("plugin_id")
            }
        )
        # Pick one coherent process snapshot from the newest timestamp cohort so
        # stale and fresh ticks for co-located plugins never mix fields (e.g.
        # max(old_cpu) with max(new_rss)).  Sort the cohort by plugin_id so
        # tie-breaking and pool_id selection never depend on dict iteration order.
        # Per-plugin pending_requests still sums across every plugin on the PID.
        timestamps = [
            str(row.get("timestamp"))
            for row in group_rows
            if isinstance(row.get("timestamp"), str) and row.get("timestamp")
        ]
        if timestamps:
            latest_ts = max(timestamps)
            cohort = [row for row in group_rows if row.get("timestamp") == latest_ts]
        else:
            cohort = list(group_rows)
        cohort.sort(key=lambda row: str(row.get("plugin_id") or ""))

        representative = next(
            (row for row in cohort if row.get("memory_uss_mb") is not None),
            cohort[0],
        )
        cpu_percent = _to_float(representative.get("cpu_percent"))
        memory_mb = _to_float(representative.get("memory_mb"))
        memory_percent = _to_float(representative.get("memory_percent"))
        num_threads = _to_int(representative.get("num_threads"))
        pending_requests = sum(_to_int(row.get("pending_requests")) for row in group_rows)

        raw_uss = representative.get("memory_uss_mb")
        memory_uss_mb = round(_to_float(raw_uss), 2) if raw_uss is not None else None

        pool_id: str | None = None
        for row in cohort:
            raw_pool = row.get("pool_id")
            if isinstance(raw_pool, str) and raw_pool.strip():
                pool_id = raw_pool.strip()
                break

        explicit_modes = {
            str(row.get("isolation_mode")).strip()
            for row in cohort
            if isinstance(row.get("isolation_mode"), str) and str(row.get("isolation_mode")).strip()
        }
        is_shared = len(plugin_ids) > 1 or "shared" in explicit_modes
        isolation_mode = "shared" if is_shared else (sorted(explicit_modes)[0] if explicit_modes else "dedicated")
        if is_shared:
            shared_process_count += 1

        processes.append(
            {
                "pid": pid,
                "pool_id": pool_id,
                "isolation_mode": isolation_mode,
                "plugin_ids": plugin_ids,
                "plugin_count": len(plugin_ids),
                "cpu_percent": round(cpu_percent, 2),
                "memory_mb": round(memory_mb, 2),
                "memory_uss_mb": memory_uss_mb,
                "memory_percent": round(memory_percent, 2),
                "num_threads": num_threads,
                "pending_requests": pending_requests,
            }
        )

        total_cpu += cpu_percent
        total_memory_mb += memory_mb
        total_memory_percent += memory_percent
        total_threads += num_threads
        if memory_uss_mb is not None:
            uss_samples.append(memory_uss_mb)

    # Preserve legacy fallback totals for any synthetic metric rows without a PID.
    for row in pidless:
        total_cpu += _to_float(row.get("cpu_percent"))
        total_memory_mb += _to_float(row.get("memory_mb"))
        total_memory_percent += _to_float(row.get("memory_percent"))
        total_threads += _to_int(row.get("num_threads"))
        if row.get("memory_uss_mb") is not None:
            uss_samples.append(_to_float(row.get("memory_uss_mb")))

    total_memory_uss_mb = round(sum(uss_samples), 2) if uss_samples else None
    active_plugins = sum(len(rows) for rows in by_pid.values())
    process_count = len(by_pid)
    return (
        processes,
        total_cpu,
        total_memory_mb,
        total_memory_uss_mb,
        total_memory_percent,
        total_threads,
        active_plugins,
        process_count,
        shared_process_count,
    )


class MetricsQueryService:
    async def get_all_plugin_metrics(self) -> AllPluginMetricsResponse:
        try:
            raw_metrics = await asyncio.to_thread(metrics_collector.get_current_metrics)
            if not isinstance(raw_metrics, list):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message="metrics collector returned non-array",
                    status_code=500,
                    details={"result_type": type(raw_metrics).__name__},
                )
            metrics: list[MetricRecord] = normalize_mapping_list(raw_metrics, context="plugin_metrics")

            (
                processes,
                total_cpu,
                total_memory_mb,
                total_memory_uss_mb,
                total_memory_percent,
                total_threads,
                active_plugins,
                process_count,
                shared_process_count,
            ) = _aggregate_metrics_by_process(metrics)

            return {
                "metrics": metrics,
                "processes": processes,
                "count": len(metrics),
                "global": {
                    "total_cpu_percent": round(total_cpu, 2),
                    "total_memory_mb": round(total_memory_mb, 2),
                    "total_memory_uss_mb": total_memory_uss_mb,
                    "total_memory_percent": round(total_memory_percent, 2),
                    "total_threads": total_threads,
                    "active_plugins": active_plugins,
                    "process_count": process_count,
                    "shared_process_count": shared_process_count,
                },
                "time": now_iso(),
            }
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_all_plugin_metrics failed: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="METRICS_QUERY_FAILED",
                message="Failed to get plugin metrics",
                status_code=500,
                details={"error_type": type(exc).__name__},
            ) from exc

    async def get_plugin_metrics(self, plugin_id: str) -> PluginMetricsResponse:
        try:
            plugin_registered, plugin_running, process_alive, running_plugin_ids = await asyncio.to_thread(
                _metrics_snapshot_for_plugin_sync,
                plugin_id,
            )

            if not plugin_registered:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )

            raw_metrics = await asyncio.to_thread(metrics_collector.get_current_metrics, plugin_id)
            if not isinstance(raw_metrics, list):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message="metrics collector returned non-array",
                    status_code=500,
                    details={
                        "plugin_id": plugin_id,
                        "result_type": type(raw_metrics).__name__,
                    },
                )
            metrics: list[MetricRecord] = normalize_mapping_list(raw_metrics, context=f"plugin_metrics[{plugin_id}]")

            if not metrics:
                logger.info(
                    "No metrics for plugin {}: running={}, process_alive={}, running_plugins={}",
                    plugin_id,
                    plugin_running,
                    process_alive,
                    running_plugin_ids,
                )
                if not plugin_running:
                    message = "Plugin is registered but not running (start the plugin to collect metrics)"
                elif not process_alive:
                    message = "Plugin process is not alive (may have crashed or stopped)"
                else:
                    message = "Plugin is running but no metrics available yet (may be collecting, check collector status)"

                return {
                    "plugin_id": plugin_id,
                    "metrics": None,
                    "message": message,
                    "plugin_running": plugin_running,
                    "process_alive": process_alive,
                    "time": now_iso(),
                }

            return {
                "plugin_id": plugin_id,
                "metrics": metrics[0],
                "time": now_iso(),
            }
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_plugin_metrics failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="METRICS_QUERY_FAILED",
                message=f"Failed to get metrics for plugin {plugin_id}",
                status_code=500,
                details={
                    "plugin_id": plugin_id,
                    "error_type": type(exc).__name__,
                },
            ) from exc

    async def get_plugin_metrics_history(
        self,
        *,
        plugin_id: str,
        limit: int,
        start_time: str | None,
        end_time: str | None,
    ) -> PluginMetricsHistoryResponse:
        try:
            normalized_start_time = normalize_optional_iso_datetime(start_time, field="start_time")
            normalized_end_time = normalize_optional_iso_datetime(end_time, field="end_time")
            raw_history = await asyncio.to_thread(
                metrics_collector.get_metrics_history,
                plugin_id,
                limit,
                normalized_start_time,
                normalized_end_time,
            )
            if not isinstance(raw_history, list):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message="metrics history result is not an array",
                    status_code=500,
                    details={
                        "plugin_id": plugin_id,
                        "result_type": type(raw_history).__name__,
                    },
                )

            history: list[MetricRecord] = normalize_mapping_list(raw_history, context=f"metrics_history[{plugin_id}]")
            return {
                "plugin_id": plugin_id,
                "history": history,
                "count": len(history),
                "time": now_iso(),
            }
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_plugin_metrics_history failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="METRICS_HISTORY_QUERY_FAILED",
                message=f"Failed to get metrics history for plugin {plugin_id}",
                status_code=500,
                details={
                    "plugin_id": plugin_id,
                    "error_type": type(exc).__name__,
                },
            ) from exc
