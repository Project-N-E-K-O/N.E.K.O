"""Persistent policy store for shared extension host pools, assignments, watchdog demotions, and marketplace hooks.

Low-frequency control-plane scheduling state (``shared_host_enabled``,
``min_market_reputation_score``, ``marketplace_fault_reporting_enabled``,
``pools``, ``user_overrides``, ``watchdog_demotions``, and
``market_reputations``) is consolidated inside ``HostStateStore``
(``<DATA_ROOT>/plugin_host_state.json`` under ``runtime_policy``).

High-frequency desensitized watchdog ``fault_events`` (bounded ring buffer,
200 entries) are persisted separately as regenerable telemetry under
``<STATE_ROOT>/runtime_fault_events.json``.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import replace
import os
import platform
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from plugin.core.tenant_policy_types import (
    BUILTIN_SHARED_POOL_ID,
    DEDICATED_MODE,
    ENV_SHARED_HOST_ENABLED,
    ENV_TENANT_POLICY_PATH,
    MARKET_SHARED_POOL_ID,
    MAX_IDLE_FREEZE_SECONDS,
    MIN_IDLE_FREEZE_SECONDS,
    POLICY_SCHEMA_VERSION,
    SHARED_MODE,
    WATCHDOG_THRESHOLDS,
    ActivationMode,
    DemotionReasonCode,
    FaultEventCode,
    MarketReputationProvider,
    MarketReputationRecord,
    MarketplaceFaultEvent,
    MarketplaceFaultReporter,
    PluginAssignmentOverride,
    PoolPolicy,
    ReputationTier,
    TargetActivationMode,
    TargetIsolationMode,
    TenantPolicySnapshot,
    WatchdogDemotionRecord,
    WatchdogSensitivity,
    _DEFAULT_FAULT_DEDUP_SECONDS,
    _DEFAULT_MIN_MARKET_REPUTATION_SCORE,
    _MAX_DISMISSED_ADVISORIES,
    _MAX_FAULT_EVENTS,
    _POOL_ID_RE,
    _RESERVED_POOL_IDS,
    _SAFE_ENUM_RE,
    _VALID_ACTIVATION_MODES,
    _VALID_DEMOTION_REASONS,
    _VALID_FAULT_EVENT_CODES,
    _VALID_REPUTATION_TIERS,
    _VALID_SENSITIVITIES,
    _VALID_TARGET_ACTIVATION_MODES,
    _VALID_TARGET_MODES,
    _default_pools,
    _utc_now_iso,
    is_shared_host_env_enabled,
    register_default_tenant_policy_store_provider,
    sanitize_desensitized_metrics,
    validate_advisory_id,
    validate_pool_id,
)
from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.operation_wait import PluginOperationBusy, _wait_deadline
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
    resolve_host_state_path,
)
from utils.file_utils import atomic_write_json, read_json_tolerating_replace

logger = get_logger("server.infrastructure.tenant_policy")

FAULT_EVENTS_FILENAME = "runtime_fault_events.json"
FAULT_EVENTS_SCHEMA_VERSION = 1
_STAT_UNREADABLE = object()
_UNSET_DEADLINE: Any = object()
UNSET_FIELD: Any = object()


def _resolve_versions() -> tuple[str, str]:
    neko_version = ""
    sdk_version = ""
    try:
        import config as _config_mod

        neko_version = str(getattr(_config_mod, "APP_VERSION", "") or "").strip()
    except Exception:
        pass
    try:
        from plugin.sdk import SDK_VERSION

        sdk_version = str(SDK_VERSION or "").strip()
    except Exception:
        pass
    return neko_version, sdk_version


def _resolve_lock_deadline(lock_deadline: Any) -> float | None:
    if lock_deadline is _UNSET_DEADLINE:
        return _wait_deadline()
    return lock_deadline


def _make_policy_busy_error(
    message: str = "another runtime policy operation is holding the lock",
) -> PluginOperationBusy:
    return PluginOperationBusy(message)


def resolve_tenant_policy_path(*, state_root: Path | None = None) -> Path:
    """Resolve the active ``plugin_host_state.json`` path holding ``runtime_policy``."""
    return resolve_host_state_path(state_root=state_root)


def resolve_fault_events_path(*, state_root: Path | None = None) -> Path:
    """Resolve the regenerable ``<STATE_ROOT>/runtime_fault_events.json`` telemetry file."""
    if state_root is not None:
        resolved_root = Path(state_root).expanduser().resolve(strict=False)
    else:
        from plugin.settings import get_plugin_state_root

        resolved_root = get_plugin_state_root().resolve(strict=False)
    return (resolved_root / FAULT_EVENTS_FILENAME).resolve(strict=False)


class TenantPolicyStore:
    """Thread-safe store bridging ``HostStateStore`` (control-plane) and ``runtime_fault_events.json`` (telemetry)."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        host_state_store: HostStateStore | None = None,
        fault_events_path: Path | None = None,
        fault_dedup_seconds: float = _DEFAULT_FAULT_DEDUP_SECONDS,
    ) -> None:
        self._explicit_path = (
            Path(path).expanduser().resolve(strict=False) if path is not None else None
        )
        self._bound_host_store: HostStateStore | None = host_state_store
        if self._bound_host_store is None and self._explicit_path is not None:
            self._bound_host_store = HostStateStore(path=self._explicit_path)
        self._explicit_fault_events_path = (
            Path(fault_events_path).expanduser().resolve(strict=False)
            if fault_events_path is not None
            else None
        )

        self._lock = threading.RLock()
        self._fault_lock = threading.RLock()
        self._last_good_path: Path | None = None
        self._last_good_snapshot: TenantPolicySnapshot | None = None
        self._fault_cache_path: Path | None = None
        self._fault_cache_sig: tuple[int, int, int] | None = None
        self._fault_cache_events: list[MarketplaceFaultEvent] | None = None
        self._fault_dedup_seconds = max(0.0, float(fault_dedup_seconds))
        self._fault_dedup_seen: dict[tuple[str, str, str], float] = {}
        self._reputation_provider: MarketReputationProvider | None = None
        self._fault_reporter: MarketplaceFaultReporter | None = None

    @contextmanager
    def _acquire_policy_lock(self, lock_deadline: float | None = None) -> Iterator[None]:
        if lock_deadline is None:
            self._lock.acquire()
        else:
            remaining = lock_deadline - time.monotonic()
            acquired = (
                self._lock.acquire(blocking=False)
                if remaining <= 0
                else self._lock.acquire(timeout=remaining)
            )
            if not acquired:
                raise _make_policy_busy_error()
        try:
            yield
        finally:
            self._lock.release()

    def _resolve_host_store(self) -> HostStateStore:
        return self._bound_host_store if self._bound_host_store is not None else get_host_state_store()

    @property
    def host_state_store(self) -> HostStateStore:
        return self._resolve_host_store()

    @property
    def path(self) -> Path:
        return self._resolve_host_store().path

    @property
    def fault_events_path(self) -> Path:
        if self._explicit_fault_events_path is not None:
            return self._explicit_fault_events_path
        if self._explicit_path is not None:
            return self._explicit_path.parent / f"{self._explicit_path.stem}.fault_events.json"
        if self._bound_host_store is not None:
            return self._bound_host_store.path.parent / "state" / FAULT_EVENTS_FILENAME
        env_override = os.getenv(ENV_TENANT_POLICY_PATH, "").strip()
        if env_override:
            p = Path(env_override).expanduser().resolve(strict=False)
            return p.parent / f"{p.stem}.fault_events.json"
        return resolve_fault_events_path()

    def register_market_reputation_provider(self, provider: MarketReputationProvider | None) -> None:
        with self._lock:
            self._reputation_provider = provider

    def register_marketplace_fault_reporter(self, reporter: MarketplaceFaultReporter | None) -> None:
        with self._lock:
            self._fault_reporter = reporter

    # ------------------------------------------------------------------
    # Control-plane reads & writes via HostStateStore
    # ------------------------------------------------------------------

    def _load_policy_locked(self, *, lock_deadline: float | None = None) -> TenantPolicySnapshot:
        host_store = self._resolve_host_store()
        target = host_store.path
        host_store.refresh_if_changed(
            lock_deadline=lock_deadline,
            lock_timeout_error=_make_policy_busy_error if lock_deadline is not None else None,
        )
        if host_store.corrupt_locked:
            err = host_store.corrupt_error
            retryable = bool(err.details.get("retryable", False)) if isinstance(err, ServerDomainError) else False
            if retryable and self._last_good_snapshot is not None and self._last_good_path == target:
                return copy.deepcopy(self._last_good_snapshot)
            return TenantPolicySnapshot(shared_host_enabled=False)
        try:
            doc = host_store.snapshot()
            raw_policy = doc.get("runtime_policy")
            snap = TenantPolicySnapshot.from_dict(
                raw_policy if isinstance(raw_policy, Mapping) else None
            )
        except Exception as exc:
            logger.warning(
                "Failed to decode runtime_policy from {}: {}",
                target.name,
                type(exc).__name__,
            )
            return TenantPolicySnapshot(shared_host_enabled=False)
        self._last_good_path = target
        self._last_good_snapshot = snap
        return copy.deepcopy(snap)

    def _mutate_policy_locked(
        self,
        fn: Callable[[TenantPolicySnapshot], Any],
        *,
        skip_if_unchanged: bool = False,
        lock_deadline: float | None = None,
    ) -> Any:
        host_store = self._resolve_host_store()
        committed_snap: TenantPolicySnapshot | None = None

        def _apply(draft: dict[str, Any]) -> Any:
            nonlocal committed_snap
            raw_existing = draft.get("runtime_policy")
            snap = TenantPolicySnapshot.from_dict(
                raw_existing if isinstance(raw_existing, Mapping) else None
            )
            before = snap.to_host_state_dict()
            res = fn(snap)
            if skip_if_unchanged and snap.to_host_state_dict() == before and "runtime_policy" in draft:
                committed_snap = snap
                return res
            snap.updated_at = _utc_now_iso()
            draft["runtime_policy"] = snap.to_host_state_dict()
            committed_snap = snap
            return res

        result = host_store.mutate(
            _apply,
            skip_if_unchanged=skip_if_unchanged,
            lock_deadline=lock_deadline,
            lock_timeout_error=_make_policy_busy_error if lock_deadline is not None else None,
        )
        if committed_snap is not None:
            self._last_good_path = host_store.path
            self._last_good_snapshot = copy.deepcopy(committed_snap)
        return result

    # ------------------------------------------------------------------
    # Regenerable fault-event ring buffer (<STATE_ROOT>/runtime_fault_events.json)
    # ------------------------------------------------------------------

    @staticmethod
    def _stat_sig(path: Path) -> tuple[int, int, int] | None | object:
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            return None
        except OSError:
            return _STAT_UNREADABLE

    def _update_fault_cache(
        self,
        target: Path,
        events: list[MarketplaceFaultEvent],
        sig: Any,
    ) -> None:
        if sig is _STAT_UNREADABLE:
            self._fault_cache_path = None
            self._fault_cache_sig = None
            self._fault_cache_events = None
        else:
            self._fault_cache_path = target
            self._fault_cache_sig = sig
            self._fault_cache_events = list(events)

    def _read_fault_events_locked(self, *, raise_on_read_error: bool = False) -> list[MarketplaceFaultEvent]:
        target = self.fault_events_path
        sig = self._stat_sig(target)
        if (
            sig is not _STAT_UNREADABLE
            and self._fault_cache_path == target
            and self._fault_cache_sig == sig
            and self._fault_cache_events is not None
        ):
            return list(self._fault_cache_events)
        if sig is None:
            self._update_fault_cache(target, [], None)
            return []
        try:
            raw = read_json_tolerating_replace(target)
        except FileNotFoundError:
            self._update_fault_cache(target, [], None)
            return []
        except OSError as exc:
            if raise_on_read_error:
                raise
            logger.debug("Ignoring unreadable fault telemetry at {}: {}", target.name, type(exc).__name__)
            return []
        except Exception as exc:
            logger.debug("Ignoring corrupt fault telemetry at {}: {}", target.name, type(exc).__name__)
            return []
        if not isinstance(raw, Mapping) or not isinstance(raw.get("events"), list):
            return []
        events = [
            parsed
            for item in raw["events"][-_MAX_FAULT_EVENTS:]
            if isinstance(item, Mapping)
            and (parsed := MarketplaceFaultEvent.from_dict(item)) is not None
        ]
        self._update_fault_cache(target, events, self._stat_sig(target))
        return events

    def _write_fault_events_locked(self, events: list[MarketplaceFaultEvent]) -> None:
        target = self.fault_events_path
        trimmed = list(events[-_MAX_FAULT_EVENTS:])
        payload = {
            "schema_version": FAULT_EVENTS_SCHEMA_VERSION,
            "updated_at": _utc_now_iso(),
            "events": [ev.to_dict() for ev in trimmed],
        }
        atomic_write_json(target, payload, ensure_ascii=False, indent=2)
        self._update_fault_cache(target, trimmed, self._stat_sig(target))

    async def _run_with_deadline(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        raw_dl = kwargs.get("lock_deadline", _UNSET_DEADLINE)
        if raw_dl is _UNSET_DEADLINE or raw_dl is None:
            # Resolve caller ContextVar deadline on the event-loop thread before offloading.
            if raw_dl is _UNSET_DEADLINE:
                kwargs = {**kwargs, "lock_deadline": _wait_deadline()}
        return await asyncio.to_thread(fn, *args, **kwargs)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def policy_snapshot(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> TenantPolicySnapshot:
        """Return control-plane policy snapshot without reading fault telemetry from disk."""
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            return self._load_policy_locked(lock_deadline=deadline)

    async def apolicy_snapshot(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> TenantPolicySnapshot:
        return await self._run_with_deadline(self.policy_snapshot, lock_deadline=lock_deadline)

    def snapshot(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> TenantPolicySnapshot:
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            snap = self._load_policy_locked(lock_deadline=deadline)
        with self._fault_lock:
            snap.fault_events = self._read_fault_events_locked()
        return snap

    async def asnapshot(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> TenantPolicySnapshot:
        return await self._run_with_deadline(self.snapshot, lock_deadline=lock_deadline)

    def effective_shared_host_enabled(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> bool:
        env_override = is_shared_host_env_enabled()
        if env_override is not None:
            return env_override
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            return self._load_policy_locked(lock_deadline=deadline).shared_host_enabled

    def set_shared_host_enabled(
        self,
        enabled: bool,
        *,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> TenantPolicySnapshot:
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> TenantPolicySnapshot:
                snap.shared_host_enabled = bool(enabled)
                return snap

            return copy.deepcopy(self._mutate_policy_locked(_mut, lock_deadline=deadline))

    async def aset_shared_host_enabled(
        self,
        enabled: bool,
        *,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> TenantPolicySnapshot:
        return await self._run_with_deadline(
            self.set_shared_host_enabled, enabled, lock_deadline=lock_deadline
        )

    def list_pools(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> list[PoolPolicy]:
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            snap = self._load_policy_locked(lock_deadline=deadline)
        return [snap.pools[pid] for pid in sorted(snap.pools)]

    async def alist_pools(self, *, lock_deadline: Any = _UNSET_DEADLINE) -> list[PoolPolicy]:
        return await self._run_with_deadline(self.list_pools, lock_deadline=lock_deadline)

    def get_pool(self, pool_id: str, *, lock_deadline: Any = _UNSET_DEADLINE) -> PoolPolicy | None:
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            snap = self._load_policy_locked(lock_deadline=deadline)
        return snap.pools.get(str(pool_id or "").strip())

    def run_with_pool_lock(self, pool_id: str, fn: Callable[[PoolPolicy | None], Any]) -> Any:
        """Execute ``fn(policy)`` atomically under ``self._lock`` alongside pool mutations."""
        pid = str(pool_id or "").strip()
        with self._lock:
            policy = self._load_policy_locked().pools.get(pid)
            return fn(copy.deepcopy(policy) if policy is not None else None)

    def run_with_policy_lock(self, fn: Callable[[TenantPolicySnapshot], Any]) -> Any:
        """Execute ``fn(policy_snapshot)`` atomically under ``self._lock`` alongside policy mutations."""
        with self._lock:
            return fn(copy.deepcopy(self._load_policy_locked()))

    def create_pool(
        self,
        *,
        pool_id: str,
        max_plugins: int = 16,
        watchdog_sensitivity: WatchdogSensitivity = "standard",
        auto_demote: bool = True,
        description: str = "",
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> PoolPolicy:
        pid = validate_pool_id(pool_id, allow_builtin=False)
        if watchdog_sensitivity not in _VALID_SENSITIVITIES:
            raise ValueError(f"invalid watchdog_sensitivity: {watchdog_sensitivity}")
        if not isinstance(max_plugins, int) or isinstance(max_plugins, bool) or not (1 <= max_plugins <= 64):
            raise ValueError("max_plugins must be an integer between 1 and 64")
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> PoolPolicy:
                if pid in snap.pools:
                    raise FileExistsError(f"pool '{pid}' already exists")
                pool = PoolPolicy(
                    pool_id=pid,
                    builtin=False,
                    max_plugins=max_plugins,
                    watchdog_sensitivity=watchdog_sensitivity,
                    auto_demote=bool(auto_demote),
                    description=str(description or "").strip()[:240],
                    pool_instance_id=uuid.uuid4().hex,
                )
                snap.pools[pid] = pool
                return pool

            return self._mutate_policy_locked(_mut, lock_deadline=deadline)

    async def acreate_pool(self, **kwargs: Any) -> PoolPolicy:
        return await self._run_with_deadline(self.create_pool, **kwargs)

    def update_pool(
        self,
        pool_id: str,
        *,
        max_plugins: int | None = None,
        watchdog_sensitivity: WatchdogSensitivity | None = None,
        auto_demote: bool | None = None,
        description: str | None = None,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> PoolPolicy:
        pid = validate_pool_id(pool_id, allow_builtin=True)
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> PoolPolicy:
                existing = snap.pools.get(pid)
                if existing is None:
                    raise KeyError(f"pool '{pid}' not found")
                new_max = existing.max_plugins
                if max_plugins is not None:
                    if not isinstance(max_plugins, int) or isinstance(max_plugins, bool) or not (1 <= max_plugins <= 64):
                        raise ValueError("max_plugins must be an integer between 1 and 64")
                    new_max = max_plugins
                new_sens = existing.watchdog_sensitivity
                if watchdog_sensitivity is not None:
                    if watchdog_sensitivity not in _VALID_SENSITIVITIES:
                        raise ValueError(f"invalid watchdog_sensitivity: {watchdog_sensitivity}")
                    new_sens = watchdog_sensitivity
                updated = PoolPolicy(
                    pool_id=existing.pool_id,
                    builtin=existing.builtin,
                    max_plugins=new_max,
                    watchdog_sensitivity=new_sens,
                    auto_demote=existing.auto_demote if auto_demote is None else bool(auto_demote),
                    description=(
                        existing.description if description is None else str(description).strip()[:240]
                    ),
                    pool_instance_id=existing.pool_instance_id,
                )
                snap.pools[pid] = updated
                return updated

            return self._mutate_policy_locked(_mut, lock_deadline=deadline)

    async def aupdate_pool(self, pool_id: str, **kwargs: Any) -> PoolPolicy:
        return await self._run_with_deadline(self.update_pool, pool_id, **kwargs)

    def delete_pool(self, pool_id: str, *, lock_deadline: Any = _UNSET_DEADLINE) -> list[str]:
        """Delete a custom pool and return plugin_ids whose override fell back to auto."""
        pid = validate_pool_id(pool_id, allow_builtin=True)
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> list[str]:
                existing = snap.pools.get(pid)
                if existing is None:
                    raise KeyError(f"pool '{pid}' not found")
                if existing.builtin:
                    raise ValueError(f"built-in pool '{pid}' cannot be deleted")
                del snap.pools[pid]
                affected: list[str] = []
                for plugin_id, ov in list(snap.user_overrides.items()):
                    if ov.pool_id == pid:
                        affected.append(plugin_id)
                        updated_ov = replace(
                            ov,
                            target_mode="auto",
                            pool_id=None,
                            lock_assignment=False,
                        )
                        has_other_overrides = (
                            updated_ov.activation_mode != "auto"
                            or updated_ov.idle_freeze_seconds is not None
                        )
                        if has_other_overrides:
                            snap.user_overrides[plugin_id] = updated_ov
                        else:
                            snap.user_overrides.pop(plugin_id, None)
                return sorted(affected)

            return self._mutate_policy_locked(_mut, lock_deadline=deadline)

    async def adelete_pool(self, pool_id: str, *, lock_deadline: Any = _UNSET_DEADLINE) -> list[str]:
        return await self._run_with_deadline(self.delete_pool, pool_id, lock_deadline=lock_deadline)

    def set_assignment_with_previous(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode | Any = UNSET_FIELD,
        pool_id: Any = UNSET_FIELD,
        lock_assignment: Any = UNSET_FIELD,
        activation_mode: Any = UNSET_FIELD,
        idle_freeze_seconds: Any = UNSET_FIELD,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> tuple[PluginAssignmentOverride | None, PluginAssignmentOverride | None]:
        """Atomically update ``plugin_id`` assignment and return ``(saved_override, replaced_previous)``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            raise ValueError("plugin_id must be non-empty")
        if target_mode is not UNSET_FIELD and target_mode not in _VALID_TARGET_MODES:
            raise ValueError(f"invalid target_mode: {target_mode}")
        norm_activation_override: TargetActivationMode | None = None
        if activation_mode is not UNSET_FIELD:
            norm_act = str(activation_mode or "auto").strip().lower()
            if norm_act not in _VALID_TARGET_ACTIVATION_MODES:
                raise ValueError(f"invalid activation_mode: {activation_mode}")
            norm_activation_override = norm_act  # type: ignore[assignment]
        resolved_idle_override: Any = UNSET_FIELD
        if idle_freeze_seconds is not UNSET_FIELD:
            if idle_freeze_seconds is None:
                resolved_idle_override = None
            else:
                if isinstance(idle_freeze_seconds, bool) or not isinstance(idle_freeze_seconds, int):
                    raise ValueError(
                        f"idle_freeze_seconds must be 0 or an integer between "
                        f"{MIN_IDLE_FREEZE_SECONDS} and {MAX_IDLE_FREEZE_SECONDS}"
                    )
                if idle_freeze_seconds != 0 and not (
                    MIN_IDLE_FREEZE_SECONDS <= idle_freeze_seconds <= MAX_IDLE_FREEZE_SECONDS
                ):
                    raise ValueError(
                        f"idle_freeze_seconds must be 0 or an integer between "
                        f"{MIN_IDLE_FREEZE_SECONDS} and {MAX_IDLE_FREEZE_SECONDS}"
                    )
                resolved_idle_override = idle_freeze_seconds
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(
                snap: TenantPolicySnapshot,
            ) -> tuple[PluginAssignmentOverride | None, PluginAssignmentOverride | None]:
                existing = snap.user_overrides.get(pid)
                replaced_previous = copy.deepcopy(existing) if existing is not None else None
                final_mode: TargetIsolationMode = (
                    target_mode
                    if target_mode is not UNSET_FIELD
                    else (existing.target_mode if existing is not None else "auto")
                )
                final_lock: bool = (
                    bool(lock_assignment)
                    if lock_assignment is not UNSET_FIELD
                    else (bool(existing.lock_assignment) if existing is not None else False)
                )
                final_activation: TargetActivationMode = (
                    norm_activation_override
                    if norm_activation_override is not None
                    else (existing.activation_mode if existing is not None else "auto")
                )
                final_idle: int | None = (
                    resolved_idle_override
                    if resolved_idle_override is not UNSET_FIELD
                    else (existing.idle_freeze_seconds if existing is not None else None)
                )
                if (
                    final_mode == "auto"
                    and not final_lock
                    and final_activation == "auto"
                    and final_idle is None
                ):
                    snap.user_overrides.pop(pid, None)
                    return None, replaced_previous
                resolved_pool: str | None = None
                if final_mode == "shared":
                    raw_pool = (
                        pool_id
                        if pool_id is not UNSET_FIELD
                        else (existing.pool_id if existing is not None else None)
                    )
                    if not raw_pool or not str(raw_pool).strip():
                        raise ValueError("pool_id is required when target_mode is 'shared'")
                    resolved_pool = validate_pool_id(str(raw_pool), allow_builtin=True)
                    if resolved_pool not in snap.pools:
                        raise KeyError(f"pool '{resolved_pool}' not found")
                override = PluginAssignmentOverride(
                    plugin_id=pid,
                    target_mode=final_mode,
                    pool_id=resolved_pool,
                    lock_assignment=final_lock,
                    activation_mode=final_activation,
                    idle_freeze_seconds=final_idle,
                )
                snap.user_overrides[pid] = override
                return override, replaced_previous

            return self._mutate_policy_locked(_mut, lock_deadline=deadline)

    def set_assignment(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode | Any = UNSET_FIELD,
        pool_id: Any = UNSET_FIELD,
        lock_assignment: Any = UNSET_FIELD,
        activation_mode: Any = UNSET_FIELD,
        idle_freeze_seconds: Any = UNSET_FIELD,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> PluginAssignmentOverride | None:
        saved, _previous = self.set_assignment_with_previous(
            plugin_id,
            target_mode=target_mode,
            pool_id=pool_id,
            lock_assignment=lock_assignment,
            activation_mode=activation_mode,
            idle_freeze_seconds=idle_freeze_seconds,
            lock_deadline=lock_deadline,
        )
        return saved

    async def aset_assignment_with_previous(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode | Any = UNSET_FIELD,
        pool_id: Any = UNSET_FIELD,
        lock_assignment: Any = UNSET_FIELD,
        activation_mode: Any = UNSET_FIELD,
        idle_freeze_seconds: Any = UNSET_FIELD,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> tuple[PluginAssignmentOverride | None, PluginAssignmentOverride | None]:
        return await self._run_with_deadline(
            self.set_assignment_with_previous,
            plugin_id,
            target_mode=target_mode,
            pool_id=pool_id,
            lock_assignment=lock_assignment,
            activation_mode=activation_mode,
            idle_freeze_seconds=idle_freeze_seconds,
            lock_deadline=lock_deadline,
        )

    async def aset_assignment(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode | Any = UNSET_FIELD,
        pool_id: Any = UNSET_FIELD,
        lock_assignment: Any = UNSET_FIELD,
        activation_mode: Any = UNSET_FIELD,
        idle_freeze_seconds: Any = UNSET_FIELD,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> PluginAssignmentOverride | None:
        return await self._run_with_deadline(
            self.set_assignment,
            plugin_id,
            target_mode=target_mode,
            pool_id=pool_id,
            lock_assignment=lock_assignment,
            activation_mode=activation_mode,
            idle_freeze_seconds=idle_freeze_seconds,
            lock_deadline=lock_deadline,
        )

    def rollback_assignment_if_unchanged(
        self,
        plugin_id: str,
        *,
        expected_current: PluginAssignmentOverride | None,
        restore_previous: PluginAssignmentOverride | None,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> bool:
        """Atomically restore ``restore_previous`` only if the stored override still equals ``expected_current``."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return False
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> bool:
                current = snap.user_overrides.get(pid)
                if current != expected_current:
                    return False
                if restore_previous is None:
                    snap.user_overrides.pop(pid, None)
                else:
                    restored = copy.deepcopy(restore_previous)
                    if (
                        restored.target_mode == "shared"
                        and restored.pool_id is not None
                        and restored.pool_id not in snap.pools
                    ):
                        # Target shared pool was concurrently deleted; match
                        # delete_pool() semantics by clearing pool_id and
                        # lock_assignment while preserving activation fields.
                        restored = replace(
                            restored,
                            target_mode="auto",
                            pool_id=None,
                            lock_assignment=False,
                        )
                        if (
                            not restored.lock_assignment
                            and restored.activation_mode == "auto"
                            and restored.idle_freeze_seconds is None
                        ):
                            snap.user_overrides.pop(pid, None)
                            return True
                    snap.user_overrides[pid] = restored
                return True

            return self._mutate_policy_locked(_mut, skip_if_unchanged=True, lock_deadline=deadline)

    async def arollback_assignment_if_unchanged(
        self,
        plugin_id: str,
        *,
        expected_current: PluginAssignmentOverride | None,
        restore_previous: PluginAssignmentOverride | None,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> bool:
        return await self._run_with_deadline(
            self.rollback_assignment_if_unchanged,
            plugin_id,
            expected_current=expected_current,
            restore_previous=restore_previous,
            lock_deadline=lock_deadline,
        )

    def get_active_demotion(
        self,
        plugin_id: str,
        current_version: str | None = None,
        *,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> WatchdogDemotionRecord | None:
        """Return active watchdog demotion for ``plugin_id``, ignoring mismatched versions read-only."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            rec = self._load_policy_locked(lock_deadline=deadline).watchdog_demotions.get(pid)
        if rec is None:
            return None
        ver = str(current_version or "").strip()
        if ver and rec.plugin_version and ver != rec.plugin_version:
            return None
        return rec

    def record_demotion(
        self,
        plugin_id: str,
        *,
        plugin_version: str,
        reason_code: DemotionReasonCode,
        pool_id: str | None = None,
        evidence: Mapping[str, Any] | None = None,
    ) -> WatchdogDemotionRecord:
        pid = str(plugin_id or "").strip()
        if not pid:
            raise ValueError("plugin_id must be non-empty")
        if reason_code not in _VALID_DEMOTION_REASONS:
            raise ValueError(f"invalid demotion reason_code: {reason_code}")
        with self._lock:
            def _mut(snap: TenantPolicySnapshot) -> WatchdogDemotionRecord:
                rec = WatchdogDemotionRecord(
                    plugin_id=pid,
                    plugin_version=str(plugin_version or "").strip(),
                    reason_code=reason_code,
                    pool_id=str(pool_id).strip() if isinstance(pool_id, str) and pool_id.strip() else None,
                    evidence=sanitize_desensitized_metrics(evidence),
                )
                snap.watchdog_demotions[pid] = rec
                return rec

            return self._mutate_policy_locked(_mut)

    async def arecord_demotion(self, plugin_id: str, **kwargs: Any) -> WatchdogDemotionRecord:
        return await asyncio.to_thread(self.record_demotion, plugin_id, **kwargs)

    def clear_demotion(self, plugin_id: str, *, lock_deadline: Any = _UNSET_DEADLINE) -> bool:
        pid = str(plugin_id or "").strip()
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> bool:
                return snap.watchdog_demotions.pop(pid, None) is not None

            return bool(
                self._mutate_policy_locked(_mut, skip_if_unchanged=True, lock_deadline=deadline)
            )

    async def aclear_demotion(self, plugin_id: str, *, lock_deadline: Any = _UNSET_DEADLINE) -> bool:
        return await self._run_with_deadline(self.clear_demotion, plugin_id, lock_deadline=lock_deadline)

    def set_market_reputation(
        self,
        plugin_id: str,
        *,
        version: str = "",
        package_sha256: str = "",
        reputation_score: float | None = None,
        reputation_tier: ReputationTier | None = None,
        shared_host_eligible: bool | None = None,
    ) -> MarketReputationRecord:
        pid = str(plugin_id or "").strip()
        if not pid:
            raise ValueError("plugin_id must be non-empty")
        with self._lock:
            def _mut(snap: TenantPolicySnapshot) -> MarketReputationRecord:
                rec = MarketReputationRecord.from_dict(
                    pid,
                    {
                        "version": version,
                        "package_sha256": package_sha256,
                        "reputation_score": reputation_score,
                        "reputation_tier": reputation_tier,
                        "shared_host_eligible": shared_host_eligible,
                    },
                )
                snap.market_reputations[pid] = rec
                return rec

            return self._mutate_policy_locked(_mut)

    def resolve_market_reputation(
        self,
        plugin_id: str,
        *,
        version: str | None = None,
        package_sha256: str | None = None,
        lock_deadline: Any = _UNSET_DEADLINE,
        policy_snapshot: TenantPolicySnapshot | None = None,
    ) -> MarketReputationRecord | None:
        """Resolve reputation via registered provider first, then stored snapshot."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        if policy_snapshot is not None:
            with self._lock:
                provider = self._reputation_provider
            stored = policy_snapshot.market_reputations.get(pid)
        else:
            deadline = _resolve_lock_deadline(lock_deadline)
            with self._acquire_policy_lock(deadline):
                provider = self._reputation_provider
                stored = self._load_policy_locked(lock_deadline=deadline).market_reputations.get(pid)
        if provider is not None:
            try:
                live = provider(pid, version, package_sha256)
                if isinstance(live, MarketReputationRecord):
                    return live
            except Exception as exc:
                logger.debug("Market reputation provider failed for {}: {}", pid, type(exc).__name__)
        if stored is None:
            return None
        ver = str(version or "").strip()
        sha = str(package_sha256 or "").strip().lower()
        if stored.package_sha256 and sha and stored.package_sha256 != sha:
            return None
        if stored.version and ver and stored.version != ver:
            return None
        return stored

    def set_fault_reporting_enabled(
        self,
        enabled: bool,
        *,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> bool:
        deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(deadline):
            def _mut(snap: TenantPolicySnapshot) -> bool:
                snap.marketplace_fault_reporting_enabled = bool(enabled)
                return snap.marketplace_fault_reporting_enabled

            return bool(self._mutate_policy_locked(_mut, lock_deadline=deadline))

    async def aset_fault_reporting_enabled(
        self,
        enabled: bool,
        *,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> bool:
        return await self._run_with_deadline(
            self.set_fault_reporting_enabled, enabled, lock_deadline=lock_deadline
        )

    def record_fault_event(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        event_code: FaultEventCode,
        metrics_summary: Mapping[str, Any] | None = None,
    ) -> MarketplaceFaultEvent | None:
        """Record a strictly desensitized watchdog fault event into ``runtime_fault_events.json``."""
        pid = str(plugin_id or "").strip()
        ver = str(plugin_version or "").strip()
        if not pid or event_code not in _VALID_FAULT_EVENT_CODES:
            return None
        dedup_key = (pid, ver, event_code)
        now_mono = time.monotonic()

        with self._lock:
            reporting_enabled = self._load_policy_locked().marketplace_fault_reporting_enabled
            reporter = self._fault_reporter if reporting_enabled else None

        with self._fault_lock:
            last_seen = self._fault_dedup_seen.get(dedup_key)
            if last_seen is not None and (now_mono - last_seen) < self._fault_dedup_seconds:
                return None

            events = self._read_fault_events_locked(raise_on_read_error=True)
            neko_ver, sdk_ver = _resolve_versions()
            event = MarketplaceFaultEvent(
                plugin_id=pid,
                plugin_version=ver,
                event_code=event_code,
                occurred_at=_utc_now_iso(),
                neko_version=neko_ver,
                sdk_version=sdk_ver,
                os=platform.system().lower(),
                arch=platform.machine().lower(),
                metrics_summary=sanitize_desensitized_metrics(metrics_summary),
                dispatched=False,
            )
            dispatched = False
            if reporter is not None:
                try:
                    reporter(event)
                    dispatched = True
                except Exception as exc:
                    logger.debug("Marketplace fault reporter failed for {}: {}", pid, type(exc).__name__)
            final_event = MarketplaceFaultEvent(**{**event.to_dict(), "dispatched": dispatched})
            events.append(final_event)
            if len(events) > _MAX_FAULT_EVENTS:
                events = events[-_MAX_FAULT_EVENTS:]
            self._write_fault_events_locked(events)
            if len(self._fault_dedup_seen) > 1024:
                self._fault_dedup_seen.clear()
            self._fault_dedup_seen[dedup_key] = now_mono
            return final_event

    async def arecord_fault_event(self, **kwargs: Any) -> MarketplaceFaultEvent | None:
        return await asyncio.to_thread(self.record_fault_event, **kwargs)

    def dismiss_advisory(
        self,
        advisory_id: str,
        *,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> str:
        """Persist a dismissed runtime advisory identifier and return its timestamp."""
        aid = validate_advisory_id(advisory_id)
        effective_deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(effective_deadline):

            def _apply(snap: TenantPolicySnapshot) -> str:
                ts = _utc_now_iso()
                snap.dismissed_advisories[aid] = ts
                if len(snap.dismissed_advisories) > _MAX_DISMISSED_ADVISORIES:
                    others = sorted(
                        (
                            (k, v)
                            for k, v in snap.dismissed_advisories.items()
                            if k != aid
                        ),
                        key=lambda pair: (pair[1], pair[0]),
                    )
                    keep_others = others[-(_MAX_DISMISSED_ADVISORIES - 1) :] if _MAX_DISMISSED_ADVISORIES > 1 else []
                    snap.dismissed_advisories = {**dict(keep_others), aid: ts}
                return ts

            return self._mutate_policy_locked(_apply, lock_deadline=effective_deadline)

    async def adismiss_advisory(self, advisory_id: str) -> str:
        deadline = _wait_deadline()
        return await asyncio.to_thread(
            self.dismiss_advisory,
            advisory_id,
            lock_deadline=deadline,
        )

    def undismiss_advisory(
        self,
        advisory_id: str,
        *,
        expected_dismissed_at: str | None = None,
        lock_deadline: Any = _UNSET_DEADLINE,
    ) -> bool:
        """Remove a persisted advisory dismissal; returns True when an entry existed.

        When ``expected_dismissed_at`` is provided, the entry is only removed if
        its stored timestamp still matches, preventing a stale caller from
        clobbering a concurrent re-dismissal.
        """
        aid = validate_advisory_id(advisory_id)
        effective_deadline = _resolve_lock_deadline(lock_deadline)
        with self._acquire_policy_lock(effective_deadline):

            def _apply(snap: TenantPolicySnapshot) -> bool:
                if expected_dismissed_at is not None:
                    if snap.dismissed_advisories.get(aid) != expected_dismissed_at:
                        return False
                return snap.dismissed_advisories.pop(aid, None) is not None

            return bool(
                self._mutate_policy_locked(
                    _apply,
                    skip_if_unchanged=True,
                    lock_deadline=effective_deadline,
                )
            )

    async def aundismiss_advisory(
        self,
        advisory_id: str,
        *,
        expected_dismissed_at: str | None = None,
    ) -> bool:
        deadline = _wait_deadline()
        return await asyncio.to_thread(
            self.undismiss_advisory,
            advisory_id,
            expected_dismissed_at=expected_dismissed_at,
            lock_deadline=deadline,
        )

    def list_fault_events(self, *, plugin_id: str | None = None) -> list[MarketplaceFaultEvent]:
        with self._fault_lock:
            events = self._read_fault_events_locked()
        if plugin_id is None:
            return events
        target = str(plugin_id).strip()
        return [ev for ev in events if ev.plugin_id == target]

    async def alist_fault_events(self, *, plugin_id: str | None = None) -> list[MarketplaceFaultEvent]:
        return await asyncio.to_thread(self.list_fault_events, plugin_id=plugin_id)

    def reset_cache(self) -> None:
        with self._lock:
            self._last_good_path = None
            self._last_good_snapshot = None
            self._resolve_host_store().reset_cache()
        with self._fault_lock:
            self._fault_cache_path = None
            self._fault_cache_sig = None
            self._fault_cache_events = None
            self._fault_dedup_seen.clear()


_GLOBAL_POLICY_STORE = TenantPolicyStore()


def get_tenant_policy_store() -> TenantPolicyStore:
    return _GLOBAL_POLICY_STORE


register_default_tenant_policy_store_provider(get_tenant_policy_store)

__all__ = [
    "BUILTIN_SHARED_POOL_ID",
    "DEDICATED_MODE",
    "ENV_SHARED_HOST_ENABLED",
    "ENV_TENANT_POLICY_PATH",
    "FAULT_EVENTS_FILENAME",
    "FAULT_EVENTS_SCHEMA_VERSION",
    "MARKET_SHARED_POOL_ID",
    "POLICY_SCHEMA_VERSION",
    "SHARED_MODE",
    "WATCHDOG_THRESHOLDS",
    "DemotionReasonCode",
    "FaultEventCode",
    "MarketReputationProvider",
    "MarketReputationRecord",
    "MarketplaceFaultEvent",
    "MarketplaceFaultReporter",
    "PluginAssignmentOverride",
    "PoolPolicy",
    "ReputationTier",
    "TargetIsolationMode",
    "TenantPolicySnapshot",
    "TenantPolicyStore",
    "WatchdogDemotionRecord",
    "WatchdogSensitivity",
    "_DEFAULT_FAULT_DEDUP_SECONDS",
    "_DEFAULT_MIN_MARKET_REPUTATION_SCORE",
    "_MAX_FAULT_EVENTS",
    "_POOL_ID_RE",
    "_RESERVED_POOL_IDS",
    "_SAFE_ENUM_RE",
    "_VALID_DEMOTION_REASONS",
    "_VALID_FAULT_EVENT_CODES",
    "_VALID_REPUTATION_TIERS",
    "_VALID_SENSITIVITIES",
    "_VALID_TARGET_MODES",
    "_default_pools",
    "_utc_now_iso",
    "get_tenant_policy_store",
    "is_shared_host_env_enabled",
    "resolve_fault_events_path",
    "resolve_tenant_policy_path",
    "sanitize_desensitized_metrics",
    "validate_pool_id",
]
