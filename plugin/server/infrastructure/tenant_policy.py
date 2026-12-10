"""Persistent policy store for shared extension host pools, assignments, watchdog demotions, and marketplace hooks.

Stores machine-local runtime scheduling configuration atomically in
``<plugin_data_root>/config/plugin_runtime_policy.json`` (or the path given by
``NEKO_PLUGIN_RUNTIME_POLICY_PATH``).  Provides symmetric sync and async
(``a*``) methods so async server routes and background tasks never block the
shared event loop.

Also reserves the marketplace reputation metadata contract and desensitized
watchdog fault-event ledger tracked by Issue #4698.
"""
from __future__ import annotations

import asyncio
import copy
import math
import os
import platform
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from plugin.logging_config import get_logger
from utils.file_utils import atomic_write_json, read_json_tolerating_replace

logger = get_logger("server.infrastructure.tenant_policy")

POLICY_SCHEMA_VERSION = 1
ENV_TENANT_POLICY_PATH = "NEKO_PLUGIN_RUNTIME_POLICY_PATH"
ENV_SHARED_HOST_ENABLED = "NEKO_PLUGIN_SHARED_HOST_ENABLED"

BUILTIN_SHARED_POOL_ID = "builtin_shared"
MARKET_SHARED_POOL_ID = "market_shared"
DEDICATED_MODE = "dedicated"
SHARED_MODE = "shared"

_RESERVED_POOL_IDS = frozenset({"dedicated", "auto", "none", "default"})
_POOL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_SAFE_ENUM_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")

WatchdogSensitivity = Literal["standard", "strict", "relaxed"]
TargetIsolationMode = Literal["auto", "shared", "dedicated"]
ReputationTier = Literal["verified", "trusted", "standard", "restricted"]
DemotionReasonCode = Literal[
    "crash_suspect",
    "event_loop_blocking_demotion",
    "unclean_stop_threads",
]
FaultEventCode = Literal[
    "crash_suspect",
    "event_loop_blocking_demotion",
    "unclean_stop_threads",
    "system_audit_unauthorized",
]

_VALID_SENSITIVITIES = frozenset({"standard", "strict", "relaxed"})
_VALID_TARGET_MODES = frozenset({"auto", "shared", "dedicated"})
_VALID_REPUTATION_TIERS = frozenset({"verified", "trusted", "standard", "restricted"})
_VALID_DEMOTION_REASONS = frozenset(
    {"crash_suspect", "event_loop_blocking_demotion", "unclean_stop_threads"}
)
_VALID_FAULT_EVENT_CODES = frozenset(
    {
        "crash_suspect",
        "event_loop_blocking_demotion",
        "unclean_stop_threads",
        "system_audit_unauthorized",
    }
)

_MAX_FAULT_EVENTS = 200
_DEFAULT_FAULT_DEDUP_SECONDS = 3600.0
_DEFAULT_MIN_MARKET_REPUTATION_SCORE = 60.0

# Sensitivity presets for the shared-worker watchdog (Decision 2A).
WATCHDOG_THRESHOLDS: dict[str, dict[str, float | int]] = {
    "strict": {
        "soft_lag_ms": 80.0,
        "severe_block_ms": 150.0,
        "catastrophic_block_ms": 600.0,
        "severe_count_window": 2,
        "severe_window_seconds": 60.0,
        "crash_suspect_threshold": 2,
    },
    "standard": {
        "soft_lag_ms": 100.0,
        "severe_block_ms": 200.0,
        "catastrophic_block_ms": 1000.0,
        "severe_count_window": 3,
        "severe_window_seconds": 60.0,
        "crash_suspect_threshold": 2,
    },
    "relaxed": {
        "soft_lag_ms": 150.0,
        "severe_block_ms": 350.0,
        "catastrophic_block_ms": 1500.0,
        "severe_count_window": 5,
        "severe_window_seconds": 60.0,
        "crash_suspect_threshold": 3,
    },
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_pool_id(pool_id: str, *, allow_builtin: bool = True) -> str:
    """Validate and normalize a worker pool identifier."""
    if not isinstance(pool_id, str):
        raise ValueError("pool_id must be a string")
    normalized = pool_id.strip()
    if not normalized or not _POOL_ID_RE.fullmatch(normalized):
        raise ValueError(
            "pool_id must match ^[a-z][a-z0-9_-]{0,63}$"
        )
    if normalized in _RESERVED_POOL_IDS:
        raise ValueError(f"pool_id '{normalized}' is reserved")
    if not allow_builtin and normalized in {BUILTIN_SHARED_POOL_ID, MARKET_SHARED_POOL_ID}:
        raise ValueError(f"pool_id '{normalized}' is a built-in pool")
    return normalized


def sanitize_desensitized_metrics(raw: Mapping[str, Any] | None) -> dict[str, int | float | bool | str]:
    """Strip any non-primitive or path/secret-like values before recording fault summaries."""
    if not isinstance(raw, Mapping):
        return {}
    clean: dict[str, int | float | bool | str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _SAFE_ENUM_RE.fullmatch(key):
            continue
        if isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, int):
            clean[key] = value
        elif isinstance(value, float):
            if math.isfinite(value):
                clean[key] = round(value, 3)
        elif isinstance(value, str):
            trimmed = value.strip()
            if trimmed and _SAFE_ENUM_RE.fullmatch(trimmed):
                clean[key] = trimmed
    return clean


@dataclass(frozen=True)
class PoolPolicy:
    """Configuration for one shared extension host worker pool."""

    pool_id: str
    builtin: bool = False
    max_plugins: int = 16
    watchdog_sensitivity: WatchdogSensitivity = "standard"
    auto_demote: bool = True
    description: str = ""
    pool_instance_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PoolPolicy":
        pool_id = validate_pool_id(str(data.get("pool_id") or ""))
        builtin = bool(data.get("builtin", pool_id in {BUILTIN_SHARED_POOL_ID, MARKET_SHARED_POOL_ID}))
        raw_max = data.get("max_plugins", 16)
        max_plugins = int(raw_max) if isinstance(raw_max, int) and not isinstance(raw_max, bool) else 16
        max_plugins = max(1, min(64, max_plugins))
        raw_sens = str(data.get("watchdog_sensitivity") or "standard").strip().lower()
        sensitivity: WatchdogSensitivity = (
            raw_sens if raw_sens in _VALID_SENSITIVITIES else "standard"  # type: ignore[assignment]
        )
        auto_demote = bool(data.get("auto_demote", True))
        description = str(data.get("description") or "").strip()[:240]
        pool_instance_id = str(data.get("pool_instance_id") or "").strip()
        return cls(
            pool_id=pool_id,
            builtin=builtin,
            max_plugins=max_plugins,
            watchdog_sensitivity=sensitivity,
            auto_demote=auto_demote,
            description=description,
            pool_instance_id=pool_instance_id,
        )


@dataclass(frozen=True)
class PluginAssignmentOverride:
    """User-specified runtime placement override for one plugin."""

    plugin_id: str
    target_mode: TargetIsolationMode = "auto"
    pool_id: str | None = None
    lock_assignment: bool = False
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, plugin_id: str, data: Mapping[str, Any]) -> "PluginAssignmentOverride":
        raw_mode = str(data.get("target_mode") or "auto").strip().lower()
        target_mode: TargetIsolationMode = (
            raw_mode if raw_mode in _VALID_TARGET_MODES else "auto"  # type: ignore[assignment]
        )
        raw_pool = data.get("pool_id")
        pool_id: str | None = None
        if isinstance(raw_pool, str) and raw_pool.strip():
            try:
                pool_id = validate_pool_id(raw_pool)
            except ValueError:
                pool_id = None
        if target_mode != "shared":
            pool_id = None
        return cls(
            plugin_id=plugin_id,
            target_mode=target_mode,
            pool_id=pool_id,
            lock_assignment=bool(data.get("lock_assignment", False)),
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
        )


@dataclass(frozen=True)
class WatchdogDemotionRecord:
    """Version-bound watchdog auto-demotion record for one plugin."""

    plugin_id: str
    plugin_version: str
    reason_code: DemotionReasonCode
    pool_id: str | None = None
    demoted_at: str = field(default_factory=_utc_now_iso)
    evidence: dict[str, int | float | bool | str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, plugin_id: str, data: Mapping[str, Any]) -> "WatchdogDemotionRecord | None":
        raw_reason = str(data.get("reason_code") or "").strip()
        if raw_reason not in _VALID_DEMOTION_REASONS:
            return None
        raw_pool = data.get("pool_id")
        pool_id = raw_pool.strip() if isinstance(raw_pool, str) and raw_pool.strip() else None
        return cls(
            plugin_id=plugin_id,
            plugin_version=str(data.get("plugin_version") or "").strip(),
            reason_code=raw_reason,  # type: ignore[arg-type]
            pool_id=pool_id,
            demoted_at=str(data.get("demoted_at") or _utc_now_iso()),
            evidence=sanitize_desensitized_metrics(
                data.get("evidence") if isinstance(data.get("evidence"), Mapping) else None
            ),
        )


@dataclass(frozen=True)
class MarketReputationRecord:
    """Marketplace reputation metadata contract reserved for Issue #4698."""

    plugin_id: str
    version: str = ""
    package_sha256: str = ""
    reputation_score: float | None = None
    reputation_tier: ReputationTier | None = None
    shared_host_eligible: bool | None = None
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, plugin_id: str, data: Mapping[str, Any]) -> "MarketReputationRecord":
        raw_score = data.get("reputation_score")
        score: float | None = None
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
            val = float(raw_score)
            if math.isfinite(val) and 0.0 <= val <= 100.0:
                score = round(val, 2)
        raw_tier = data.get("reputation_tier")
        tier: ReputationTier | None = None
        if isinstance(raw_tier, str) and raw_tier.strip().lower() in _VALID_REPUTATION_TIERS:
            tier = raw_tier.strip().lower()  # type: ignore[assignment]
        raw_eligible = data.get("shared_host_eligible")
        eligible = raw_eligible if isinstance(raw_eligible, bool) else None
        return cls(
            plugin_id=plugin_id,
            version=str(data.get("version") or "").strip(),
            package_sha256=str(data.get("package_sha256") or "").strip().lower(),
            reputation_score=score,
            reputation_tier=tier,
            shared_host_eligible=eligible,
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
        )


@dataclass(frozen=True)
class MarketplaceFaultEvent:
    """Strictly desensitized fault signal reserved for opt-in Issue #4698 reporting."""

    plugin_id: str
    plugin_version: str
    event_code: FaultEventCode
    occurred_at: str
    neko_version: str
    sdk_version: str
    os: str
    arch: str
    metrics_summary: dict[str, int | float | bool | str] = field(default_factory=dict)
    dispatched: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MarketplaceFaultEvent | None":
        plugin_id = str(data.get("plugin_id") or "").strip()
        event_code = str(data.get("event_code") or "").strip()
        if not plugin_id or event_code not in _VALID_FAULT_EVENT_CODES:
            return None
        return cls(
            plugin_id=plugin_id,
            plugin_version=str(data.get("plugin_version") or "").strip(),
            event_code=event_code,  # type: ignore[arg-type]
            occurred_at=str(data.get("occurred_at") or _utc_now_iso()),
            neko_version=str(data.get("neko_version") or "").strip(),
            sdk_version=str(data.get("sdk_version") or "").strip(),
            os=str(data.get("os") or "").strip(),
            arch=str(data.get("arch") or "").strip(),
            metrics_summary=sanitize_desensitized_metrics(
                data.get("metrics_summary")
                if isinstance(data.get("metrics_summary"), Mapping)
                else None
            ),
            dispatched=bool(data.get("dispatched", False)),
        )


def _default_pools() -> dict[str, PoolPolicy]:
    return {
        BUILTIN_SHARED_POOL_ID: PoolPolicy(
            pool_id=BUILTIN_SHARED_POOL_ID,
            builtin=True,
            max_plugins=16,
            watchdog_sensitivity="standard",
            auto_demote=True,
            description="Built-in lightweight plugins",
        ),
        MARKET_SHARED_POOL_ID: PoolPolicy(
            pool_id=MARKET_SHARED_POOL_ID,
            builtin=True,
            max_plugins=12,
            watchdog_sensitivity="standard",
            auto_demote=True,
            description="Verified marketplace plugins passing 1B isolation checks",
        ),
    }


def _resolve_versions() -> tuple[str, str]:
    neko_version = ""
    sdk_version = ""
    try:
        import config as _config_mod

        neko_version = str(getattr(_config_mod, "APP_VERSION", "") or "").strip()
    except Exception:
        neko_version = ""
    try:
        from plugin.sdk import SDK_VERSION

        sdk_version = str(SDK_VERSION or "").strip()
    except Exception:
        sdk_version = ""
    return neko_version, sdk_version


def resolve_tenant_policy_path(*, state_root: Path | None = None) -> Path:
    """Resolve the machine-local path for ``plugin_runtime_policy.json``."""
    env_override = os.getenv(ENV_TENANT_POLICY_PATH, "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve(strict=False)
    if state_root is not None:
        base_root = Path(state_root).expanduser().resolve(strict=False).parent
    else:
        from plugin.settings import get_plugin_state_root

        base_root = get_plugin_state_root().parent.resolve(strict=False)
    return (base_root / "config" / "plugin_runtime_policy.json").resolve(strict=False)


def is_shared_host_env_enabled() -> bool | None:
    """Read optional env override ``NEKO_PLUGIN_SHARED_HOST_ENABLED``."""
    raw = os.getenv(ENV_SHARED_HOST_ENABLED)
    if raw is None or not raw.strip():
        return None
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return None


MarketReputationProvider = Callable[
    [str, str | None, str | None],
    MarketReputationRecord | None,
]
MarketplaceFaultReporter = Callable[[MarketplaceFaultEvent], None]


@dataclass
class TenantPolicySnapshot:
    """In-memory snapshot of the full runtime scheduling policy document."""

    schema_version: int = POLICY_SCHEMA_VERSION
    shared_host_enabled: bool = True
    min_market_reputation_score: float = _DEFAULT_MIN_MARKET_REPUTATION_SCORE
    marketplace_fault_reporting_enabled: bool = False
    pools: dict[str, PoolPolicy] = field(default_factory=_default_pools)
    user_overrides: dict[str, PluginAssignmentOverride] = field(default_factory=dict)
    watchdog_demotions: dict[str, WatchdogDemotionRecord] = field(default_factory=dict)
    market_reputations: dict[str, MarketReputationRecord] = field(default_factory=dict)
    fault_events: list[MarketplaceFaultEvent] = field(default_factory=list)
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "shared_host_enabled": self.shared_host_enabled,
            "min_market_reputation_score": self.min_market_reputation_score,
            "marketplace_fault_reporting_enabled": self.marketplace_fault_reporting_enabled,
            "pools": {pid: pool.to_dict() for pid, pool in sorted(self.pools.items())},
            "user_overrides": {
                pid: ov.to_dict() for pid, ov in sorted(self.user_overrides.items())
            },
            "watchdog_demotions": {
                pid: rec.to_dict() for pid, rec in sorted(self.watchdog_demotions.items())
            },
            "market_reputations": {
                pid: rec.to_dict() for pid, rec in sorted(self.market_reputations.items())
            },
            "fault_events": [ev.to_dict() for ev in self.fault_events[-_MAX_FAULT_EVENTS:]],
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> "TenantPolicySnapshot":
        snap = cls()
        if not isinstance(raw, Mapping):
            return snap
        snap.shared_host_enabled = bool(raw.get("shared_host_enabled", True))
        raw_min = raw.get("min_market_reputation_score", _DEFAULT_MIN_MARKET_REPUTATION_SCORE)
        if isinstance(raw_min, (int, float)) and not isinstance(raw_min, bool):
            val = float(raw_min)
            if math.isfinite(val) and 0.0 <= val <= 100.0:
                snap.min_market_reputation_score = round(val, 2)
        snap.marketplace_fault_reporting_enabled = bool(
            raw.get("marketplace_fault_reporting_enabled", False)
        )
        pools = _default_pools()
        raw_pools = raw.get("pools")
        if isinstance(raw_pools, Mapping):
            for key, entry in raw_pools.items():
                if not isinstance(entry, Mapping):
                    continue
                merged = dict(entry)
                merged.setdefault("pool_id", str(key))
                try:
                    policy = PoolPolicy.from_dict(merged)
                except ValueError:
                    continue
                # Preserve builtin marker on canonical pools; keep explicit empty descriptions.
                if policy.pool_id in {BUILTIN_SHARED_POOL_ID, MARKET_SHARED_POOL_ID}:
                    desc = (
                        pools[policy.pool_id].description
                        if merged.get("description") is None
                        else policy.description
                    )
                    policy = PoolPolicy(
                        pool_id=policy.pool_id,
                        builtin=True,
                        max_plugins=policy.max_plugins,
                        watchdog_sensitivity=policy.watchdog_sensitivity,
                        auto_demote=policy.auto_demote,
                        description=desc,
                        pool_instance_id=policy.pool_instance_id,
                    )
                else:
                    policy = PoolPolicy(
                        pool_id=policy.pool_id,
                        builtin=False,
                        max_plugins=policy.max_plugins,
                        watchdog_sensitivity=policy.watchdog_sensitivity,
                        auto_demote=policy.auto_demote,
                        description=policy.description,
                        pool_instance_id=policy.pool_instance_id,
                    )
                pools[policy.pool_id] = policy
        snap.pools = pools

        overrides: dict[str, PluginAssignmentOverride] = {}
        raw_overrides = raw.get("user_overrides")
        if isinstance(raw_overrides, Mapping):
            for pid, entry in raw_overrides.items():
                if isinstance(pid, str) and pid.strip() and isinstance(entry, Mapping):
                    ov = PluginAssignmentOverride.from_dict(pid.strip(), entry)
                    if ov.target_mode == "shared" and ov.pool_id not in pools:
                        ov = PluginAssignmentOverride(
                            plugin_id=ov.plugin_id,
                            target_mode="auto",
                            pool_id=None,
                            lock_assignment=ov.lock_assignment,
                            updated_at=ov.updated_at,
                        )
                    overrides[ov.plugin_id] = ov
        snap.user_overrides = overrides

        demotions: dict[str, WatchdogDemotionRecord] = {}
        raw_demotions = raw.get("watchdog_demotions")
        if isinstance(raw_demotions, Mapping):
            for pid, entry in raw_demotions.items():
                if isinstance(pid, str) and pid.strip() and isinstance(entry, Mapping):
                    rec = WatchdogDemotionRecord.from_dict(pid.strip(), entry)
                    if rec is not None:
                        demotions[rec.plugin_id] = rec
        snap.watchdog_demotions = demotions

        reputations: dict[str, MarketReputationRecord] = {}
        raw_reps = raw.get("market_reputations")
        if isinstance(raw_reps, Mapping):
            for pid, entry in raw_reps.items():
                if isinstance(pid, str) and pid.strip() and isinstance(entry, Mapping):
                    reputations[pid.strip()] = MarketReputationRecord.from_dict(pid.strip(), entry)
        snap.market_reputations = reputations

        events: list[MarketplaceFaultEvent] = []
        raw_events = raw.get("fault_events")
        if isinstance(raw_events, list):
            for item in raw_events[-_MAX_FAULT_EVENTS:]:
                if isinstance(item, Mapping):
                    parsed = MarketplaceFaultEvent.from_dict(item)
                    if parsed is not None:
                        events.append(parsed)
        snap.fault_events = events
        snap.updated_at = str(raw.get("updated_at") or _utc_now_iso())
        return snap


class TenantPolicyStore:
    """Thread-safe, atomic-write store for shared-host pool and watchdog policies."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        fault_dedup_seconds: float = _DEFAULT_FAULT_DEDUP_SECONDS,
    ) -> None:
        self._explicit_path = Path(path).expanduser().resolve(strict=False) if path is not None else None
        self._lock = threading.RLock()
        self._cached_path: Path | None = None
        self._cached_sig: tuple[int, int, int] | None = None
        self._snapshot: TenantPolicySnapshot | None = None
        self._last_good_path: Path | None = None
        self._last_good_snapshot: TenantPolicySnapshot | None = None
        self._fault_dedup_seconds = max(0.0, float(fault_dedup_seconds))
        self._fault_dedup_seen: dict[tuple[str, str, str], float] = {}
        self._fault_pending_persist: dict[tuple[str, str, str], tuple[float, MarketplaceFaultEvent]] = {}
        self._reputation_provider: MarketReputationProvider | None = None
        self._fault_reporter: MarketplaceFaultReporter | None = None

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return resolve_tenant_policy_path()

    def register_market_reputation_provider(
        self,
        provider: MarketReputationProvider | None,
    ) -> None:
        with self._lock:
            self._reputation_provider = provider

    def register_marketplace_fault_reporter(
        self,
        reporter: MarketplaceFaultReporter | None,
    ) -> None:
        with self._lock:
            self._fault_reporter = reporter

    def _file_sig(self, target: Path) -> tuple[int, int, int] | None:
        try:
            st = target.stat()
        except FileNotFoundError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def _load_locked(self, *, for_write: bool = False) -> TenantPolicySnapshot:
        target = self.path
        try:
            sig = self._file_sig(target)
        except OSError as exc:
            if for_write:
                raise OSError(
                    f"Refusing to mutate tenant policy while {target} cannot be stat'd: {type(exc).__name__}"
                ) from exc
            logger.warning(
                "Failed to stat tenant policy at {}; retaining last good snapshot or failing closed without caching: {}",
                target,
                type(exc).__name__,
            )
            if self._last_good_snapshot is not None and self._last_good_path == target:
                return self._last_good_snapshot
            return TenantPolicySnapshot(shared_host_enabled=False)
        if self._snapshot is not None and self._cached_path == target and self._cached_sig == sig:
            return self._snapshot
        if sig is None:
            snap = TenantPolicySnapshot()
            self._cached_path = target
            self._cached_sig = None
            self._snapshot = snap
            return snap
        try:
            raw = read_json_tolerating_replace(target)
            if not isinstance(raw, Mapping):
                raise ValueError(f"Tenant policy root must be a JSON object, got {type(raw).__name__}")
            snap = TenantPolicySnapshot.from_dict(raw)
        except Exception as exc:
            if for_write:
                raise OSError(
                    f"Refusing to mutate tenant policy while {target} cannot be read: {type(exc).__name__}"
                ) from exc
            logger.warning(
                "Failed to read tenant policy at {}; retaining last good snapshot or failing closed without caching: {}",
                target,
                type(exc).__name__,
            )
            if self._last_good_snapshot is not None and self._last_good_path == target:
                return self._last_good_snapshot
            # File exists (sig is not None) but is temporarily unreadable on cold start:
            # fail closed (disable shared host) without caching so the next read retries.
            return TenantPolicySnapshot(shared_host_enabled=False)
        self._cached_path = target
        self._cached_sig = sig
        self._snapshot = snap
        self._last_good_path = target
        self._last_good_snapshot = snap
        return snap

    def _persist_locked(self, snap: TenantPolicySnapshot) -> None:
        target = self.path
        snap.updated_at = _utc_now_iso()
        atomic_write_json(target, snap.to_dict(), ensure_ascii=False, indent=2)
        self._last_good_path = target
        self._last_good_snapshot = snap
        try:
            self._cached_sig = self._file_sig(target)
            self._cached_path = target
            self._snapshot = snap
        except OSError as exc:
            # Atomic replace already committed; invalidate the signature cache so
            # subsequent reads re-stat disk instead of failing a committed write.
            logger.warning(
                "Committed tenant policy to {} but post-write stat failed ({}); invalidating signature cache",
                target,
                type(exc).__name__,
            )
            self._cached_path = None
            self._cached_sig = None
            self._snapshot = None

    def snapshot(self) -> TenantPolicySnapshot:
        with self._lock:
            return copy.deepcopy(self._load_locked())

    async def asnapshot(self) -> TenantPolicySnapshot:
        return await asyncio.to_thread(self.snapshot)

    def effective_shared_host_enabled(self) -> bool:
        env_override = is_shared_host_env_enabled()
        if env_override is not None:
            return env_override
        return self.snapshot().shared_host_enabled

    def set_shared_host_enabled(self, enabled: bool) -> TenantPolicySnapshot:
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
            snap.shared_host_enabled = bool(enabled)
            self._persist_locked(snap)
            return copy.deepcopy(snap)

    async def aset_shared_host_enabled(self, enabled: bool) -> TenantPolicySnapshot:
        return await asyncio.to_thread(self.set_shared_host_enabled, enabled)

    def list_pools(self) -> list[PoolPolicy]:
        snap = self.snapshot()
        return [snap.pools[pid] for pid in sorted(snap.pools)]

    async def alist_pools(self) -> list[PoolPolicy]:
        return await asyncio.to_thread(self.list_pools)

    def get_pool(self, pool_id: str) -> PoolPolicy | None:
        return self.snapshot().pools.get(str(pool_id or "").strip())

    def run_with_pool_lock(
        self,
        pool_id: str,
        fn: Callable[[PoolPolicy | None], Any],
    ) -> Any:
        """Execute ``fn(policy)`` atomically under ``self._lock`` alongside pool mutations."""
        pid = str(pool_id or "").strip()
        with self._lock:
            snap = self._load_locked()
            policy = snap.pools.get(pid)
            return fn(copy.deepcopy(policy) if policy is not None else None)

    def create_pool(
        self,
        *,
        pool_id: str,
        max_plugins: int = 16,
        watchdog_sensitivity: WatchdogSensitivity = "standard",
        auto_demote: bool = True,
        description: str = "",
    ) -> PoolPolicy:
        pid = validate_pool_id(pool_id, allow_builtin=False)
        if watchdog_sensitivity not in _VALID_SENSITIVITIES:
            raise ValueError(f"invalid watchdog_sensitivity: {watchdog_sensitivity}")
        if not isinstance(max_plugins, int) or isinstance(max_plugins, bool) or not (1 <= max_plugins <= 64):
            raise ValueError("max_plugins must be an integer between 1 and 64")
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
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
            self._persist_locked(snap)
            return pool

    async def acreate_pool(self, **kwargs: Any) -> PoolPolicy:
        return await asyncio.to_thread(self.create_pool, **kwargs)

    def update_pool(
        self,
        pool_id: str,
        *,
        max_plugins: int | None = None,
        watchdog_sensitivity: WatchdogSensitivity | None = None,
        auto_demote: bool | None = None,
        description: str | None = None,
    ) -> PoolPolicy:
        pid = validate_pool_id(pool_id, allow_builtin=True)
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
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
                    existing.description
                    if description is None
                    else str(description).strip()[:240]
                ),
                pool_instance_id=existing.pool_instance_id,
            )
            snap.pools[pid] = updated
            self._persist_locked(snap)
            return updated

    async def aupdate_pool(self, pool_id: str, **kwargs: Any) -> PoolPolicy:
        return await asyncio.to_thread(self.update_pool, pool_id, **kwargs)

    def delete_pool(self, pool_id: str) -> list[str]:
        """Delete a custom pool and return plugin_ids whose override fell back to auto."""
        pid = validate_pool_id(pool_id, allow_builtin=True)
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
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
                    if ov.lock_assignment:
                        snap.user_overrides[plugin_id] = PluginAssignmentOverride(
                            plugin_id=plugin_id,
                            target_mode="auto",
                            pool_id=None,
                            lock_assignment=False,
                        )
                    else:
                        snap.user_overrides.pop(plugin_id, None)
            self._persist_locked(snap)
            return sorted(affected)

    async def adelete_pool(self, pool_id: str) -> list[str]:
        return await asyncio.to_thread(self.delete_pool, pool_id)

    def set_assignment(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode,
        pool_id: str | None = None,
        lock_assignment: bool = False,
    ) -> PluginAssignmentOverride | None:
        pid = str(plugin_id or "").strip()
        if not pid:
            raise ValueError("plugin_id must be non-empty")
        if target_mode not in _VALID_TARGET_MODES:
            raise ValueError(f"invalid target_mode: {target_mode}")
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
            if target_mode == "auto" and not lock_assignment:
                snap.user_overrides.pop(pid, None)
                self._persist_locked(snap)
                return None
            resolved_pool: str | None = None
            if target_mode == "shared":
                if not pool_id or not str(pool_id).strip():
                    raise ValueError("pool_id is required when target_mode is 'shared'")
                resolved_pool = validate_pool_id(str(pool_id), allow_builtin=True)
                if resolved_pool not in snap.pools:
                    raise KeyError(f"pool '{resolved_pool}' not found")
            override = PluginAssignmentOverride(
                plugin_id=pid,
                target_mode=target_mode,
                pool_id=resolved_pool,
                lock_assignment=bool(lock_assignment),
            )
            snap.user_overrides[pid] = override
            self._persist_locked(snap)
            return override

    async def aset_assignment(
        self,
        plugin_id: str,
        *,
        target_mode: TargetIsolationMode,
        pool_id: str | None = None,
        lock_assignment: bool = False,
    ) -> PluginAssignmentOverride | None:
        return await asyncio.to_thread(
            self.set_assignment,
            plugin_id,
            target_mode=target_mode,
            pool_id=pool_id,
            lock_assignment=lock_assignment,
        )

    def get_active_demotion(
        self,
        plugin_id: str,
        current_version: str | None = None,
    ) -> WatchdogDemotionRecord | None:
        """Return active watchdog demotion for ``plugin_id``, ignoring stale versions."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lock:
            snap = self._load_locked()
            rec = snap.watchdog_demotions.get(pid)
            if rec is None:
                return None
            ver = str(current_version or "").strip()
            if ver and rec.plugin_version and ver != rec.plugin_version:
                # Plugin upgraded to a newer version: automatically reset observation.
                try:
                    fresh = copy.deepcopy(self._load_locked(for_write=True))
                    fresh.watchdog_demotions.pop(pid, None)
                    self._persist_locked(fresh)
                except Exception:
                    pass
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
            snap = copy.deepcopy(self._load_locked(for_write=True))
            rec = WatchdogDemotionRecord(
                plugin_id=pid,
                plugin_version=str(plugin_version or "").strip(),
                reason_code=reason_code,
                pool_id=str(pool_id).strip() if isinstance(pool_id, str) and pool_id.strip() else None,
                evidence=sanitize_desensitized_metrics(evidence),
            )
            snap.watchdog_demotions[pid] = rec
            self._persist_locked(snap)
            return rec

    async def arecord_demotion(self, plugin_id: str, **kwargs: Any) -> WatchdogDemotionRecord:
        return await asyncio.to_thread(self.record_demotion, plugin_id, **kwargs)

    def clear_demotion(self, plugin_id: str) -> bool:
        pid = str(plugin_id or "").strip()
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
            existed = snap.watchdog_demotions.pop(pid, None) is not None
            if existed:
                self._persist_locked(snap)
            return existed

    async def aclear_demotion(self, plugin_id: str) -> bool:
        return await asyncio.to_thread(self.clear_demotion, plugin_id)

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
            snap = copy.deepcopy(self._load_locked(for_write=True))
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
            self._persist_locked(snap)
            return rec

    def resolve_market_reputation(
        self,
        plugin_id: str,
        *,
        version: str | None = None,
        package_sha256: str | None = None,
    ) -> MarketReputationRecord | None:
        """Resolve reputation via registered provider first, then stored snapshot."""
        pid = str(plugin_id or "").strip()
        if not pid:
            return None
        with self._lock:
            provider = self._reputation_provider
            stored = self._load_locked().market_reputations.get(pid)
        if provider is not None:
            try:
                live = provider(pid, version, package_sha256)
                if isinstance(live, MarketReputationRecord):
                    return live
            except Exception as exc:
                logger.debug(
                    "Market reputation provider failed for {}: {}",
                    pid,
                    type(exc).__name__,
                )
        if stored is None:
            return None
        ver = str(version or "").strip()
        sha = str(package_sha256 or "").strip().lower()
        if stored.package_sha256 and sha and stored.package_sha256 != sha:
            return None
        if stored.version and ver and stored.version != ver:
            return None
        return stored

    def set_fault_reporting_enabled(self, enabled: bool) -> bool:
        with self._lock:
            snap = copy.deepcopy(self._load_locked(for_write=True))
            snap.marketplace_fault_reporting_enabled = bool(enabled)
            self._persist_locked(snap)
            return snap.marketplace_fault_reporting_enabled

    async def aset_fault_reporting_enabled(self, enabled: bool) -> bool:
        return await asyncio.to_thread(self.set_fault_reporting_enabled, enabled)

    def record_fault_event(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        event_code: FaultEventCode,
        metrics_summary: Mapping[str, Any] | None = None,
    ) -> MarketplaceFaultEvent | None:
        """Record a strictly desensitized watchdog fault event with local dedup/rate-limit."""
        pid = str(plugin_id or "").strip()
        ver = str(plugin_version or "").strip()
        if not pid or event_code not in _VALID_FAULT_EVENT_CODES:
            return None
        dedup_key = (pid, ver, event_code)
        now_mono = time.monotonic()
        with self._lock:
            last_seen = self._fault_dedup_seen.get(dedup_key)
            if last_seen is not None and (now_mono - last_seen) < self._fault_dedup_seconds:
                return None

            snap = copy.deepcopy(self._load_locked(for_write=True))
            pending = self._fault_pending_persist.get(dedup_key)
            if pending is not None and (now_mono - pending[0]) < self._fault_dedup_seconds:
                # Re-persist the exact original event that was already dispatched to
                # the external reporter, without calling reporter again or marking a
                # newer distinct fault as dispatched.
                final_event = copy.deepcopy(pending[1])
            else:
                if pending is not None:
                    self._fault_pending_persist.pop(dedup_key, None)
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
                reporter = self._fault_reporter if snap.marketplace_fault_reporting_enabled else None
                dispatched = False
                if reporter is not None:
                    try:
                        reporter(event)
                        dispatched = True
                    except Exception as exc:
                        logger.debug(
                            "Marketplace fault reporter failed for {}: {}",
                            pid,
                            type(exc).__name__,
                        )
                final_event = MarketplaceFaultEvent(
                    **{**event.to_dict(), "dispatched": dispatched}
                )
                if dispatched:
                    if len(self._fault_pending_persist) > 1024:
                        self._fault_pending_persist.clear()
                    self._fault_pending_persist[dedup_key] = (now_mono, copy.deepcopy(final_event))
            snap.fault_events.append(final_event)
            if len(snap.fault_events) > _MAX_FAULT_EVENTS:
                snap.fault_events = snap.fault_events[-_MAX_FAULT_EVENTS:]
            self._persist_locked(snap)
            self._fault_pending_persist.pop(dedup_key, None)
            if len(self._fault_dedup_seen) > 1024:
                self._fault_dedup_seen.clear()
            self._fault_dedup_seen[dedup_key] = now_mono
            return final_event

    async def arecord_fault_event(self, **kwargs: Any) -> MarketplaceFaultEvent | None:
        return await asyncio.to_thread(self.record_fault_event, **kwargs)

    def list_fault_events(self, *, plugin_id: str | None = None) -> list[MarketplaceFaultEvent]:
        snap = self.snapshot()
        if plugin_id is None:
            return list(snap.fault_events)
        target = str(plugin_id).strip()
        return [ev for ev in snap.fault_events if ev.plugin_id == target]

    async def alist_fault_events(self, *, plugin_id: str | None = None) -> list[MarketplaceFaultEvent]:
        return await asyncio.to_thread(self.list_fault_events, plugin_id=plugin_id)

    def reset_cache(self) -> None:
        with self._lock:
            self._cached_path = None
            self._cached_sig = None
            self._snapshot = None
            self._last_good_path = None
            self._last_good_snapshot = None
            self._fault_dedup_seen.clear()
            self._fault_pending_persist.clear()


_GLOBAL_POLICY_STORE = TenantPolicyStore()


def get_tenant_policy_store() -> TenantPolicyStore:
    return _GLOBAL_POLICY_STORE
