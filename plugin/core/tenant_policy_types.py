"""Core data contracts, constants, and store protocol for shared extension host policies.

Kept inside ``plugin.core`` with zero ``plugin.server`` imports so shared-host
runtime orchestration preserves the strict one-way ``server -> core`` layering.
Concrete persistence backed by ``HostStateStore`` lives in
``plugin.server.infrastructure.tenant_policy``.
"""
from __future__ import annotations

import copy
import math
import os
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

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
_ADVISORY_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_MAX_DISMISSED_ADVISORIES = 200

WatchdogSensitivity = Literal["standard", "strict", "relaxed"]
TargetIsolationMode = Literal["auto", "shared", "dedicated"]
ActivationMode = Literal["always", "on_demand"]
TargetActivationMode = Literal["auto", "always", "on_demand"]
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
_VALID_ACTIVATION_MODES = frozenset({"always", "on_demand"})
_VALID_TARGET_ACTIVATION_MODES = frozenset({"auto", "always", "on_demand"})
MIN_IDLE_FREEZE_SECONDS = 10
MAX_IDLE_FREEZE_SECONDS = 86400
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
        raise ValueError("pool_id must match ^[a-z][a-z0-9_-]{0,63}$")
    if normalized in _RESERVED_POOL_IDS:
        raise ValueError(f"pool_id '{normalized}' is reserved")
    if not allow_builtin and normalized in {BUILTIN_SHARED_POOL_ID, MARKET_SHARED_POOL_ID}:
        raise ValueError(f"pool_id '{normalized}' is a built-in pool")
    return normalized


def validate_advisory_id(advisory_id: str) -> str:
    """Validate and normalize a runtime advisory identifier."""
    if not isinstance(advisory_id, str):
        raise ValueError("advisory_id must be a string")
    normalized = advisory_id.strip()
    if not normalized or not _ADVISORY_ID_RE.fullmatch(normalized):
        raise ValueError("advisory_id must match ^[A-Za-z0-9_.:-]{1,128}$")
    return normalized


def sanitize_desensitized_metrics(
    raw: Mapping[str, Any] | None,
) -> dict[str, int | float | bool | str]:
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
        builtin = bool(
            data.get("builtin", pool_id in {BUILTIN_SHARED_POOL_ID, MARKET_SHARED_POOL_ID})
        )
        raw_max = data.get("max_plugins", 16)
        max_plugins = (
            int(raw_max) if isinstance(raw_max, int) and not isinstance(raw_max, bool) else 16
        )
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
    """User-specified runtime placement and activation override for one plugin."""

    plugin_id: str
    target_mode: TargetIsolationMode = "auto"
    pool_id: str | None = None
    lock_assignment: bool = False
    activation_mode: TargetActivationMode = "auto"
    idle_freeze_seconds: int | None = None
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
        raw_activation = str(data.get("activation_mode") or "auto").strip().lower()
        activation_mode: TargetActivationMode = (
            raw_activation
            if raw_activation in _VALID_TARGET_ACTIVATION_MODES
            else "auto"  # type: ignore[assignment]
        )
        raw_idle = data.get("idle_freeze_seconds")
        idle_freeze_seconds: int | None = None
        if isinstance(raw_idle, int) and not isinstance(raw_idle, bool):
            if raw_idle == 0 or (MIN_IDLE_FREEZE_SECONDS <= raw_idle <= MAX_IDLE_FREEZE_SECONDS):
                idle_freeze_seconds = raw_idle
        return cls(
            plugin_id=plugin_id,
            target_mode=target_mode,
            pool_id=pool_id,
            lock_assignment=bool(data.get("lock_assignment", False)),
            activation_mode=activation_mode,
            idle_freeze_seconds=idle_freeze_seconds,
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
        if (
            isinstance(raw_score, (int, float))
            and not isinstance(raw_score, bool)
            and (not isinstance(raw_score, float) or math.isfinite(raw_score))
            and 0 <= raw_score <= 100
        ):
            score = round(float(raw_score), 2)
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


MarketReputationProvider = Callable[
    [str, str | None, str | None],
    MarketReputationRecord | None,
]
MarketplaceFaultReporter = Callable[[MarketplaceFaultEvent], None]


@dataclass
class TenantPolicySnapshot:
    """In-memory snapshot of the control-plane runtime scheduling policy."""

    schema_version: int = POLICY_SCHEMA_VERSION
    shared_host_enabled: bool = True
    min_market_reputation_score: float = _DEFAULT_MIN_MARKET_REPUTATION_SCORE
    marketplace_fault_reporting_enabled: bool = False
    pools: dict[str, PoolPolicy] = field(default_factory=_default_pools)
    user_overrides: dict[str, PluginAssignmentOverride] = field(default_factory=dict)
    watchdog_demotions: dict[str, WatchdogDemotionRecord] = field(default_factory=dict)
    market_reputations: dict[str, MarketReputationRecord] = field(default_factory=dict)
    dismissed_advisories: dict[str, str] = field(default_factory=dict)
    fault_events: list[MarketplaceFaultEvent] = field(default_factory=list)
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_host_state_dict(self) -> dict[str, Any]:
        """Serialize low-frequency control-plane policy for ``plugin_host_state.json``."""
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
            "dismissed_advisories": dict(sorted(self.dismissed_advisories.items())),
            "updated_at": self.updated_at,
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self.to_host_state_dict()
        payload["fault_events"] = [ev.to_dict() for ev in self.fault_events[-_MAX_FAULT_EVENTS:]]
        return payload

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> "TenantPolicySnapshot":
        snap = cls()
        if not isinstance(raw, Mapping):
            return snap
        raw_version = raw.get("schema_version")
        if raw_version is not None:
            if not isinstance(raw_version, int) or isinstance(raw_version, bool):
                raise ValueError(f"Invalid runtime policy schema_version: {raw_version!r}")
            if raw_version > POLICY_SCHEMA_VERSION:
                raise ValueError(
                    f"Unsupported runtime policy schema_version: {raw_version} "
                    f"(supported <= {POLICY_SCHEMA_VERSION})"
                )
            if raw_version < 1:
                raise ValueError(f"Invalid runtime policy schema_version: {raw_version}")
        snap.shared_host_enabled = bool(raw.get("shared_host_enabled", True))
        raw_min = raw.get("min_market_reputation_score", _DEFAULT_MIN_MARKET_REPUTATION_SCORE)
        if (
            isinstance(raw_min, (int, float))
            and not isinstance(raw_min, bool)
            and (not isinstance(raw_min, float) or math.isfinite(raw_min))
            and 0 <= raw_min <= 100
        ):
            snap.min_market_reputation_score = round(float(raw_min), 2)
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
                        ov = replace(ov, target_mode="auto", pool_id=None)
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

        dismissed: dict[str, str] = {}
        raw_dismissed = raw.get("dismissed_advisories")
        if isinstance(raw_dismissed, Mapping):
            valid_pairs: list[tuple[str, str]] = []
            for raw_aid, raw_ts in raw_dismissed.items():
                if not isinstance(raw_aid, str):
                    continue
                try:
                    aid = validate_advisory_id(raw_aid)
                except ValueError:
                    continue
                ts = str(raw_ts or "").strip() or _utc_now_iso()
                valid_pairs.append((aid, ts))
            if len(valid_pairs) > _MAX_DISMISSED_ADVISORIES:
                valid_pairs.sort(key=lambda pair: (pair[1], pair[0]))
                valid_pairs = valid_pairs[-_MAX_DISMISSED_ADVISORIES:]
            dismissed = dict(valid_pairs)
        snap.dismissed_advisories = dismissed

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


@runtime_checkable
class TenantPolicyStoreProtocol(Protocol):
    """Minimal store interface required by ``SharedWorkerPool`` and ``SharedHostManager``."""

    def snapshot(self) -> TenantPolicySnapshot: ...

    def policy_snapshot(self) -> TenantPolicySnapshot: ...

    def effective_shared_host_enabled(self) -> bool: ...

    def get_pool(self, pool_id: str) -> PoolPolicy | None: ...

    def run_with_pool_lock(
        self,
        pool_id: str,
        fn: Callable[[PoolPolicy | None], Any],
    ) -> Any: ...

    async def arecord_demotion(
        self,
        plugin_id: str,
        **kwargs: Any,
    ) -> WatchdogDemotionRecord: ...

    async def arecord_fault_event(
        self,
        **kwargs: Any,
    ) -> MarketplaceFaultEvent | None: ...


class _InMemoryFallbackPolicyStore:
    """Standalone core fallback used only if no server-layer store provider was registered."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._snap = TenantPolicySnapshot()

    def snapshot(self) -> TenantPolicySnapshot:
        with self._lock:
            return copy.deepcopy(self._snap)

    def policy_snapshot(self) -> TenantPolicySnapshot:
        with self._lock:
            return copy.deepcopy(self._snap)

    def effective_shared_host_enabled(self) -> bool:
        env_override = is_shared_host_env_enabled()
        if env_override is not None:
            return env_override
        with self._lock:
            return bool(self._snap.shared_host_enabled)

    def get_pool(self, pool_id: str) -> PoolPolicy | None:
        with self._lock:
            pool = self._snap.pools.get(str(pool_id or "").strip())
            return copy.deepcopy(pool) if pool is not None else None

    def run_with_pool_lock(
        self,
        pool_id: str,
        fn: Callable[[PoolPolicy | None], Any],
    ) -> Any:
        pid = str(pool_id or "").strip()
        with self._lock:
            pool = self._snap.pools.get(pid)
            return fn(copy.deepcopy(pool) if pool is not None else None)

    def run_with_policy_lock(
        self,
        fn: Callable[[TenantPolicySnapshot], Any],
    ) -> Any:
        with self._lock:
            return fn(copy.deepcopy(self._snap))

    async def arecord_demotion(
        self,
        plugin_id: str,
        *,
        plugin_version: str = "",
        reason_code: DemotionReasonCode = "event_loop_blocking_demotion",
        pool_id: str | None = None,
        evidence: Mapping[str, Any] | None = None,
    ) -> WatchdogDemotionRecord:
        rec = WatchdogDemotionRecord(
            plugin_id=str(plugin_id).strip(),
            plugin_version=str(plugin_version or "").strip(),
            reason_code=reason_code,
            pool_id=pool_id,
            evidence=sanitize_desensitized_metrics(evidence),
        )
        with self._lock:
            self._snap.watchdog_demotions[rec.plugin_id] = rec
        return rec

    async def arecord_fault_event(self, **kwargs: Any) -> MarketplaceFaultEvent | None:
        del kwargs
        return None


_PROVIDER_LOCK = threading.Lock()
_DEFAULT_STORE_PROVIDER: Callable[[], TenantPolicyStoreProtocol] | None = None
_FALLBACK_STORE = _InMemoryFallbackPolicyStore()


def register_default_tenant_policy_store_provider(
    provider: Callable[[], TenantPolicyStoreProtocol] | None,
) -> None:
    """Register the server-layer persistent ``TenantPolicyStore`` provider for ``plugin.core``."""
    global _DEFAULT_STORE_PROVIDER
    with _PROVIDER_LOCK:
        _DEFAULT_STORE_PROVIDER = provider


def get_default_tenant_policy_store() -> TenantPolicyStoreProtocol:
    """Return the registered persistent policy store, or an in-memory core fallback."""
    with _PROVIDER_LOCK:
        provider = _DEFAULT_STORE_PROVIDER
    if provider is not None:
        return provider()
    return _FALLBACK_STORE


__all__ = [
    "BUILTIN_SHARED_POOL_ID",
    "DEDICATED_MODE",
    "ENV_SHARED_HOST_ENABLED",
    "ENV_TENANT_POLICY_PATH",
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
    "TenantPolicyStoreProtocol",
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
    "get_default_tenant_policy_store",
    "is_shared_host_env_enabled",
    "register_default_tenant_policy_store_provider",
    "sanitize_desensitized_metrics",
    "validate_pool_id",
]
