"""Opt-in lazy activation, idle freeze with plugin veto, and host-managed wake scheduling.

All lazy behavior is strictly opt-in: a plugin only enters ``standby`` when its
manifest ``[plugin_runtime].activation`` or a user ``PluginAssignmentOverride``
selects ``"on_demand"``, ``auto_start`` is enabled and approved, and static
``entries_preview`` metadata is available so callers (such as NekoPower) can
discover entries before spawning a process or loading a shared tenant.

Host-managed ``wake_at`` scheduling is strictly in-process (no OS hardware
sleep/wake timers) and honors explicit user stops and runtime disable switches.
"""
from __future__ import annotations

import ast
import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import threading
import time
from typing import Any

from plugin._types.events import STANDARD_EVENT_TYPES
from plugin.core.runtime_registry import (
    LifecycleTransitionError,
    PluginLifecycleState,
    PluginRuntimeRegistry,
    ScheduledWakeRecord,
)
from plugin.core.state import state
from plugin.core.tenant_policy_types import (
    ActivationMode,
    MAX_IDLE_FREEZE_SECONDS,
    MIN_IDLE_FREEZE_SECONDS,
    TenantPolicySnapshot,
    _VALID_ACTIVATION_MODES,
)
from plugin.logging_config import get_logger
from utils.asyncio_executor import to_thread_through_cancellation
from plugin.server.application.plugins.operation_lock import serialized_plugin_operation
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.autostart_approvals import (
    get_autostart_pending_snapshot_status,
    is_autostart_approved,
)
from plugin.server.infrastructure.tenant_policy import (
    TenantPolicyStore,
    get_tenant_policy_store,
)
from plugin.settings import PLUGIN_SHUTDOWN_TIMEOUT
from plugin.utils.time_utils import now_iso

logger = get_logger("server.application.runtime.lazy_activation")

PROJECT_SOURCE = "project"
DEFAULT_SWEEP_INTERVAL_SECONDS = 10.0
DEFAULT_CAN_FREEZE_TIMEOUT_SECONDS = 5.0
_METADATA_SCAN_HEADROOM_SECONDS = 10.0
_WAKE_TIMEOUT_MARGIN_SECONDS = 5.0
DEFAULT_WAKE_TIMEOUT_SECONDS = 45.0
_MAX_WAKE_TIMEOUT_SECONDS = 315.0
_MAX_CUMULATIVE_WAKE_TIMEOUT_SECONDS = 600.0
_MIN_SWEEP_INTERVAL_SECONDS = 1.0
_MAX_WAKE_AT_RETRY_ATTEMPTS = 5
_NON_RETRYABLE_WAKE_ERROR_CODES = frozenset(
    {
        "PLUGIN_STOPPED",
        "PLUGIN_CONSENT_DENIED",
        "PLUGIN_NOT_FOUND",
        "PLUGIN_NOT_STANDBY",
        "PLUGIN_DISABLED",
    }
)


def resolve_wake_headroom_seconds(plugin_meta: Mapping[str, Any] | None) -> float:
    """Derive standby wake headroom from ``[plugin_runtime].timeout`` plus cold metadata-scan budget."""
    if isinstance(plugin_meta, Mapping):
        raw = plugin_meta.get("runtime_timeout")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            val = float(raw)
            if math.isfinite(val) and val > 0:
                return min(
                    _MAX_WAKE_TIMEOUT_SECONDS,
                    max(
                        DEFAULT_WAKE_TIMEOUT_SECONDS,
                        val + _METADATA_SCAN_HEADROOM_SECONDS + _WAKE_TIMEOUT_MARGIN_SECONDS,
                    ),
                )
    return DEFAULT_WAKE_TIMEOUT_SECONDS


def _get_denied_plugin_ids(plugin_ids: Any) -> frozenset[str]:
    try:
        from plugin.server.application.plugins.consent_service import denied_plugin_ids

        return frozenset(denied_plugin_ids(plugin_ids))
    except Exception:
        return frozenset()


def _env_sweep_interval() -> float:
    raw = os.getenv("NEKO_PLUGIN_LAZY_SWEEP_INTERVAL", "").strip()
    if not raw:
        return DEFAULT_SWEEP_INTERVAL_SECONDS
    try:
        val = float(raw)
    except ValueError:
        return DEFAULT_SWEEP_INTERVAL_SECONDS
    if not math.isfinite(val) or val < _MIN_SWEEP_INTERVAL_SECONDS:
        return DEFAULT_SWEEP_INTERVAL_SECONDS
    return val


@dataclass(frozen=True)
class CanFreezeDecision:
    """Normalized result of a plugin ``@lifecycle(id="can_freeze")`` probe."""

    allow: bool
    reason: str | None = None
    wake_at_epoch: float | None = None
    wake_at_iso: str | None = None


_ScheduledWake = ScheduledWakeRecord


def parse_wake_at_iso(raw: object) -> tuple[float, str] | None:
    """Parse an ISO-8601 timestamp into ``(unix_epoch_seconds, utc_iso_string)``."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        epoch = dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    if not math.isfinite(epoch):
        return None
    return epoch, dt.isoformat()


def normalize_can_freeze_decision(raw: object) -> CanFreezeDecision:
    """Normalize a raw ``CAN_FREEZE`` IPC reply into a fail-safe decision."""
    if raw is None:
        return CanFreezeDecision(allow=True)
    if isinstance(raw, bool):
        return CanFreezeDecision(allow=raw)
    if isinstance(raw, Mapping):
        if raw.get("error") and "allow" not in raw:
            return CanFreezeDecision(
                allow=False,
                reason=str(raw.get("error"))[:240],
            )
        allow_val = raw.get("allow", True)
        if not isinstance(allow_val, bool):
            return CanFreezeDecision(
                allow=False,
                reason="invalid can_freeze allow value",
            )
        raw_reason = raw.get("reason")
        reason = (
            raw_reason.strip()[:240]
            if isinstance(raw_reason, str) and raw_reason.strip()
            else None
        )
        parsed_wake = parse_wake_at_iso(raw.get("wake_at"))
        return CanFreezeDecision(
            allow=allow_val,
            reason=reason,
            wake_at_epoch=parsed_wake[0] if parsed_wake else None,
            wake_at_iso=parsed_wake[1] if parsed_wake else None,
        )
    return CanFreezeDecision(allow=False, reason="invalid can_freeze response")


def has_static_entries_preview(plugin_meta: Mapping[str, Any]) -> bool:
    """Return True when ``plugin_meta`` carries at least one static entry preview."""
    preview = plugin_meta.get("entries_preview")
    if not isinstance(preview, list) or not preview:
        return False
    return any(
        isinstance(item, Mapping)
        and isinstance(item.get("id"), str)
        and bool(item["id"].strip())
        for item in preview
    )


def _normalize_manifest_activation(plugin_meta: Mapping[str, Any]) -> ActivationMode:
    raw = plugin_meta.get("runtime_activation")
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if norm in _VALID_ACTIVATION_MODES:
            return norm  # type: ignore[return-value]
    return "always"


def _normalize_manifest_idle_freeze(plugin_meta: Mapping[str, Any]) -> int | None:
    raw = plugin_meta.get("runtime_idle_freeze_seconds")
    if isinstance(raw, int) and not isinstance(raw, bool):
        if MIN_IDLE_FREEZE_SECONDS <= raw <= MAX_IDLE_FREEZE_SECONDS:
            return raw
    return None


def resolve_activation_config(
    plugin_id: str,
    plugin_meta: Mapping[str, Any],
    *,
    policy_snapshot: TenantPolicySnapshot | None = None,
    policy_store: TenantPolicyStore | None = None,
) -> tuple[ActivationMode, int | None]:
    """Resolve effective ``(activation_mode, idle_freeze_seconds)`` for one plugin.

    Precedence: user ``PluginAssignmentOverride`` > manifest ``[plugin_runtime]`` >
    safe defaults (``"always"``, ``None``). When effective activation is ``"always"``,
    idle freeze is always disabled (``None``).
    """
    snap = policy_snapshot
    if snap is None:
        try:
            store = policy_store or get_tenant_policy_store()
            snap = store.policy_snapshot()
        except Exception:
            snap = None

    override = snap.user_overrides.get(plugin_id) if snap is not None else None
    activation: ActivationMode = _normalize_manifest_activation(plugin_meta)
    if override is not None and override.activation_mode in _VALID_ACTIVATION_MODES:
        activation = override.activation_mode  # type: ignore[assignment]

    if activation != "on_demand":
        return "always", None

    if override is not None and override.idle_freeze_seconds is not None:
        if override.idle_freeze_seconds == 0:
            return "on_demand", None
        if MIN_IDLE_FREEZE_SECONDS <= override.idle_freeze_seconds <= MAX_IDLE_FREEZE_SECONDS:
            return "on_demand", override.idle_freeze_seconds

    return "on_demand", _normalize_manifest_idle_freeze(plugin_meta)


def _is_service_enabled(plugin_meta: Mapping[str, Any]) -> bool:
    service = plugin_meta.get("service")
    return isinstance(service, Mapping) and service.get("enabled") is True


def _has_hosted_ui_surfaces(plugin_meta: Mapping[str, Any]) -> bool:
    """Return True when ``plugin_meta`` declares any enabled hosted TSX surface.

    Hosted UI context and action routes require a live plugin host; until
    ``ui_query_service`` supports lazy wake (deferred to follow-up PR), keep
    plugins with hosted UI surfaces excluded from standby and idle-freeze.
    """
    plugin_ui = plugin_meta.get("plugin_ui")
    if not isinstance(plugin_ui, Mapping):
        return False
    if plugin_ui.get("enabled") is False:
        return False
    for key in ("panel", "guide", "docs", "surfaces"):
        items = plugin_ui.get(key)
        if isinstance(items, Mapping):
            items = [items]
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            if item.get("available") is False:
                continue
            if str(item.get("mode") or "").strip().lower() == "hosted-tsx":
                return True
    return False


def _is_standard_plugin_type(plugin_meta: Mapping[str, Any]) -> bool:
    raw_type = plugin_meta.get("plugin_type") or plugin_meta.get("type") or "plugin"
    return str(raw_type).strip().lower() == "plugin"


_PUSH_CAPABILITY_SKIP_DIRS = frozenset(
    {"vendor", ".venv", "venv", "__pycache__", ".git", "node_modules", "tests", "test"}
)
_PUSH_CAPABILITY_MAX_FILES = 200
_PUSH_CAPABILITY_CACHE_LOCK = threading.Lock()
_PUSH_CAPABILITY_FILE_CACHE: dict[str, tuple[int, int, tuple[str, ...]]] = {}


def _scan_python_file_push_capabilities(py_path: Path) -> tuple[str, ...]:
    """Static AST scan detecting push-only capabilities (``@llm_tool``, ``@custom_event``, reply hooks).

    Never imports or executes plugin code. Results are cached per file
    ``(mtime_ns, size)``. Fails closed with ``("source_unreadable",)`` if a
    source file cannot be parsed.
    """
    try:
        st = py_path.stat()
    except OSError:
        return ("source_unreadable",)
    cache_key = str(py_path)
    sig = (st.st_mtime_ns, st.st_size)
    with _PUSH_CAPABILITY_CACHE_LOCK:
        cached = _PUSH_CAPABILITY_FILE_CACHE.get(cache_key)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2]

    reasons: set[str] = set()
    try:
        source = py_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=cache_key)
    except (OSError, UnicodeDecodeError, SyntaxError):
        return ("source_unreadable",)

    tracked_symbols = frozenset(
        {
            "llm_tool",
            "custom_event",
            "register_llm_tool",
            "register_llm_tool_async",
            "register_reply_hook",
            "subscribe_reply_completed",
        }
    )
    import_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in tracked_symbols:
                    import_aliases[alias.asname or alias.name] = alias.name

    def _tail_name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return import_aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Call):
            return _tail_name(node.func)
        return None

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                dec_name = _tail_name(dec)
                if dec_name == "llm_tool":
                    reasons.add("llm_tool")
                elif dec_name == "custom_event":
                    reasons.add("custom_event")
        elif isinstance(node, ast.Call):
            callee = _tail_name(node.func)
            if callee in {"register_llm_tool", "register_llm_tool_async"}:
                reasons.add("llm_tool")
            elif callee in {"register_reply_hook", "subscribe_reply_completed"}:
                reasons.add("reply_hook")
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "register":
                parent_name = _tail_name(node.func.value)
                if parent_name == "reply_tail":
                    reasons.add("reply_hook")

    frozen_reasons = tuple(sorted(reasons))
    with _PUSH_CAPABILITY_CACHE_LOCK:
        if len(_PUSH_CAPABILITY_FILE_CACHE) > 2048:
            _PUSH_CAPABILITY_FILE_CACHE.clear()
        _PUSH_CAPABILITY_FILE_CACHE[cache_key] = (sig[0], sig[1], frozen_reasons)
    return frozen_reasons


def _entry_has_known_input_schema(entry: Mapping[str, Any]) -> bool:
    """Return True when a static entry preview declares a concrete ``properties`` schema.

    Entries without usable packaged metadata receive ``PLACEHOLDER_INPUT_SCHEMA``
    (which intentionally omits ``properties``). Without a concrete property schema,
    sensitive ``writeOnly`` / ``x-sensitive`` arguments cannot be known statically.
    """
    schema = entry.get("input_schema")
    return isinstance(schema, Mapping) and isinstance(schema.get("properties"), Mapping)


def detect_standby_blocking_capabilities(
    plugin_id: str,
    plugin_meta: Mapping[str, Any],
) -> tuple[str, ...]:
    """Return capabilities or metadata gaps that disqualify ``plugin_id`` from standby/freeze.

    Covers:
    - Live registered LLM tools (``llm_tool_registry.get_plugin_tool_names``)
    - Live registered non-standard custom-event handlers
    - Explicit metadata markers (``llm_tools``, ``has_llm_tools``, ``has_custom_events``,
      ``entries_preview`` entries with ``__llm_tool__`` prefix or non-standard ``event_type``)
    - Entry previews whose ``input_schema`` is missing or placeholder (lacks a
      ``properties`` mapping, so ``writeOnly`` / ``x-sensitive`` fields are unknown)
    - Static AST scan of plugin ``.py`` source files when ``config_path`` exists on disk
    """
    reasons: set[str] = set()
    if _has_hosted_ui_surfaces(plugin_meta):
        reasons.add("hosted_ui")
    if _has_registered_llm_tools_sync(plugin_id):
        reasons.add("llm_tool")
    if _has_custom_event_handlers_sync(plugin_id):
        reasons.add("custom_event")
    if plugin_meta.get("has_llm_tools") is True or bool(plugin_meta.get("llm_tools")):
        reasons.add("llm_tool")
    if plugin_meta.get("has_custom_events") is True or bool(plugin_meta.get("custom_events")):
        reasons.add("custom_event")
    preview = plugin_meta.get("entries_preview")
    if isinstance(preview, list):
        for item in preview:
            if not isinstance(item, Mapping):
                continue
            eid = str(item.get("id") or "")
            if eid.startswith("__llm_tool__"):
                reasons.add("llm_tool")
            etype = item.get("event_type")
            if isinstance(etype, str) and etype and etype not in STANDARD_EVENT_TYPES:
                reasons.add("custom_event")
            elif (
                eid.strip()
                and not eid.startswith("__llm_tool__")
                and (not isinstance(etype, str) or not etype or etype == "plugin_entry")
                and not _entry_has_known_input_schema(item)
            ):
                reasons.add("unknown_input_schema")

    raw_cfg = plugin_meta.get("config_path")
    if isinstance(raw_cfg, (str, Path)) and str(raw_cfg).strip():
        cfg_path = Path(str(raw_cfg))
        plugin_dir = cfg_path.parent
        if plugin_dir.is_dir():
            scanned = 0
            try:
                for dirpath, dirnames, filenames in os.walk(
                    plugin_dir,
                    onerror=lambda _err: reasons.add("source_unreadable"),
                ):
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if d not in _PUSH_CAPABILITY_SKIP_DIRS and not d.startswith(".")
                    )
                    for fname in sorted(filenames):
                        if not fname.endswith(".py"):
                            continue
                        scanned += 1
                        if scanned > _PUSH_CAPABILITY_MAX_FILES:
                            reasons.add("source_scan_truncated")
                            break
                        reasons.update(_scan_python_file_push_capabilities(Path(dirpath) / fname))
                    if scanned > _PUSH_CAPABILITY_MAX_FILES:
                        break
            except OSError:
                reasons.add("source_unreadable")
    return tuple(sorted(reasons))


def _has_registered_llm_tools_sync(plugin_id: str) -> bool:
    try:
        from plugin.server.messaging.llm_tool_registry import get_plugin_tool_names

        return bool(get_plugin_tool_names(plugin_id))
    except Exception:
        return False


def _may_start_by_itself(
    plugin_id: str,
    plugin_meta: Mapping[str, Any],
    *,
    autostart_pending_ids: frozenset[str] | None = None,
    autostart_store_readable: bool = True,
    denied_ids: set[str] | frozenset[str] | None = None,
    manually_stopped: bool = False,
    is_frozen: bool = False,
) -> bool:
    """Return True when the host may start ``plugin_id`` without the user asking right now.

    The same gate as startup autostart, plus the stops and refusals of this session.
    """
    if not isinstance(plugin_meta, Mapping):
        return False
    if plugin_meta.get("source") == PROJECT_SOURCE:
        return False
    if plugin_meta.get("runtime_enabled") is False:
        return False
    if plugin_meta.get("runtime_auto_start") is not True:
        return False
    if plugin_meta.get("runtime_source_missing") is True:
        return False
    if plugin_meta.get("runtime_load_state") == "failed":
        return False
    if manually_stopped or is_frozen:
        return False
    if not autostart_store_readable:
        return False
    if autostart_pending_ids is not None:
        if plugin_id in autostart_pending_ids:
            return False
    elif not is_autostart_approved(plugin_id):
        return False
    if denied_ids is not None:
        if plugin_id in denied_ids:
            return False
    elif plugin_id in _get_denied_plugin_ids((plugin_id,)):
        return False
    return True


def _qualifies_for_standby(
    plugin_id: str,
    plugin_meta: Mapping[str, Any],
    *,
    policy_snapshot: TenantPolicySnapshot | None = None,
    policy_store: TenantPolicyStore | None = None,
    unreadable_source_blocks: bool = True,
) -> bool:
    """Return True when ``plugin_id`` opted in and can be woken by everything it offers."""
    if not _is_standard_plugin_type(plugin_meta):
        return False
    if _is_service_enabled(plugin_meta):
        return False
    activation, _ = resolve_activation_config(
        plugin_id,
        plugin_meta,
        policy_snapshot=policy_snapshot,
        policy_store=policy_store,
    )
    if activation != "on_demand":
        return False
    if not has_static_entries_preview(plugin_meta):
        return False
    blocked = [
        reason
        for reason in detect_standby_blocking_capabilities(plugin_id, plugin_meta)
        if unreadable_source_blocks or reason != "source_unreadable"
    ]
    if blocked:
        logger.debug(
            "Plugin '{}' excluded from standby/idle-freeze due to push-only capabilities: {}",
            plugin_id,
            ", ".join(blocked),
        )
        return False
    return True


def is_lazy_standby_eligible(
    plugin_id: str,
    plugin_meta: Mapping[str, Any],
    *,
    autostart_pending_ids: frozenset[str] | None = None,
    autostart_store_readable: bool = True,
    denied_ids: set[str] | frozenset[str] | None = None,
    policy_snapshot: TenantPolicySnapshot | None = None,
    policy_store: TenantPolicyStore | None = None,
    manually_stopped: bool = False,
    is_frozen: bool = False,
) -> bool:
    """Return True when ``plugin_id`` qualifies for opt-in ``standby`` status."""
    return _may_start_by_itself(
        plugin_id,
        plugin_meta,
        autostart_pending_ids=autostart_pending_ids,
        autostart_store_readable=autostart_store_readable,
        denied_ids=denied_ids,
        manually_stopped=manually_stopped,
        is_frozen=is_frozen,
    ) and _qualifies_for_standby(
        plugin_id,
        plugin_meta,
        policy_snapshot=policy_snapshot,
        policy_store=policy_store,
    )


def _host_is_alive(host_obj: object) -> bool:
    try:
        return bool(hasattr(host_obj, "is_alive") and host_obj.is_alive())
    except Exception:
        return False


def _snapshot_plugins_and_hosts_sync() -> tuple[dict[str, dict[str, Any]], dict[str, object]]:
    with state.acquire_plugins_read_lock():
        plugins_copy = {
            str(pid): dict(meta)
            for pid, meta in state.plugins.items()
            if isinstance(pid, str) and isinstance(meta, Mapping)
        }
    with state.acquire_plugin_hosts_read_lock():
        hosts_copy = dict(state.plugin_hosts)
    return plugins_copy, hosts_copy


def _get_plugin_meta_and_host_sync(plugin_id: str) -> tuple[dict[str, Any] | None, object | None]:
    with state.acquire_plugins_read_lock():
        raw_meta = state.plugins.get(plugin_id)
        meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else None
    with state.acquire_plugin_hosts_read_lock():
        host = state.plugin_hosts.get(plugin_id)
    return meta, host


def _dep_field(dep_obj: object, name: str) -> object:
    return dep_obj.get(name) if isinstance(dep_obj, Mapping) else getattr(dep_obj, name, None)


def _plugins_with_custom_event_handlers_sync(
    handlers_snapshot: Mapping[object, object] | None = None,
) -> set[str]:
    """Return plugin IDs currently exposing at least one non-standard custom event."""
    if handlers_snapshot is None:
        try:
            with state.acquire_event_handlers_read_lock():
                handlers_snapshot = dict(state.event_handlers)
        except Exception:
            return set()
    if not isinstance(handlers_snapshot, Mapping):
        return set()
    result: set[str] = set()
    for key_obj, handler_obj in handlers_snapshot.items():
        if not isinstance(key_obj, str) or ":" not in key_obj:
            continue
        parts = key_obj.split(":", 2)
        if len(parts) != 3 or not parts[0] or not parts[1]:
            continue
        plugin_id, key_event_type, _ = parts
        meta = getattr(handler_obj, "meta", None)
        meta_event_type = getattr(meta, "event_type", None)
        event_type = (
            meta_event_type
            if isinstance(meta_event_type, str) and meta_event_type
            else key_event_type
        )
        if event_type not in STANDARD_EVENT_TYPES:
            result.add(plugin_id)
    return result


def _coerce_plugin_dependency(dep_obj: Any) -> Any | None:
    from plugin._types.models import PluginDependency

    if isinstance(dep_obj, PluginDependency):
        return dep_obj
    if isinstance(dep_obj, Mapping):
        data = dict(dep_obj)
        if data.get("conflicts") is not True and data.get("untested") is None:
            data["untested"] = ">=0.0.0"
        try:
            return PluginDependency.model_validate(data)
        except Exception:
            return None
    return None


def _filter_unsatisfied_dependencies_sync(
    plugin_id: str,
    raw_dependencies: Sequence[Any] | None,
) -> list[Any]:
    """Return only dependencies not currently satisfied by live plugin state."""
    if not raw_dependencies:
        return []
    from plugin.core.dependency import _check_plugin_dependency

    unsatisfied: list[Any] = []
    for raw_dep in raw_dependencies:
        dep_obj = _coerce_plugin_dependency(raw_dep)
        if dep_obj is None:
            unsatisfied.append(raw_dep)
            continue
        try:
            satisfied, _err = _check_plugin_dependency(dep_obj, logger, plugin_id)
        except Exception:
            satisfied = False
        if not satisfied:
            unsatisfied.append(raw_dep)
    return unsatisfied


def _has_custom_event_handlers_sync(plugin_id: str) -> bool:
    return plugin_id in _plugins_with_custom_event_handlers_sync()


def _has_active_runs_for_plugin(plugin_id: str) -> bool:
    try:
        from plugin.runs import manager as runs_manager

        list_fn = getattr(runs_manager, "has_active_runs_for_plugin", None)
        if callable(list_fn):
            return bool(list_fn(plugin_id))
    except Exception:
        pass
    return False


class LazyActivationService:
    """Coordinate opt-in standby detection, coalesced on-demand wake, idle freeze, and wake_at."""

    def __init__(
        self,
        *,
        policy_store: TenantPolicyStore | None = None,
        sweep_interval: float | None = None,
        can_freeze_timeout: float = DEFAULT_CAN_FREEZE_TIMEOUT_SECONDS,
        runtime_registry: PluginRuntimeRegistry | None = None,
    ) -> None:
        self._policy_store = policy_store
        self._runtime_registry = runtime_registry
        self._sweep_interval = (
            max(_MIN_SWEEP_INTERVAL_SECONDS, float(sweep_interval))
            if sweep_interval is not None
            else _env_sweep_interval()
        )
        self._can_freeze_timeout = max(0.5, float(can_freeze_timeout))
        self._wake_waiting_on: dict[str, dict[int, set[str]]] = {}
        self._warm_trigger_tasks: set[asyncio.Task[Any]] = set()
        self._outgrown_starts: set[asyncio.Task[bool]] = set()
        self._sweep_task: asyncio.Task[None] | None = None
        self._sweep_stop: asyncio.Event | None = None

    @property
    def _registry(self) -> PluginRuntimeRegistry:
        return self._runtime_registry if self._runtime_registry is not None else state.runtime_registry

    @property
    def _state_lock(self) -> threading.RLock:
        return self._registry._lifecycle_lock

    @property
    def _manually_stopped(self) -> set[str]:
        return self._registry.get_manually_stopped_ids()

    @property
    def _stop_generations(self) -> dict[str, int]:
        return self._registry.get_stop_generations_snapshot()

    @property
    def _wake_schedule_generations(self) -> dict[str, int]:
        return self._registry.get_wake_schedule_generations_snapshot()

    @property
    def _scheduled_wakes(self) -> dict[str, _ScheduledWake]:
        return self._registry.get_scheduled_wakes_snapshot()

    @property
    def _last_freeze_veto(self) -> dict[str, dict[str, Any]]:
        return self._registry.get_last_freeze_vetos_snapshot()

    @property
    def _idle_freeze_counts(self) -> dict[str, int]:
        return self._registry.get_idle_freeze_counts_snapshot()

    @property
    def _wake_counts(self) -> dict[str, int]:
        return self._registry.get_wake_counts_snapshot()

    @property
    def _wake_inflight(
        self,
    ) -> dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Task[dict[str, object]], int]]:
        return self._registry.get_wake_inflight_snapshot()

    @property
    def policy_store(self) -> TenantPolicyStore:
        return self._policy_store or get_tenant_policy_store()

    def reset_session_state(self) -> None:
        """Clear transient per-session stop/wake state at server startup."""
        self._registry.reset_lazy_state(include_counts_and_inflight=False)

    def reset_for_tests(self) -> None:
        """Clear in-memory standby, veto, and wake-schedule state for test isolation."""
        with self._state_lock:
            self._registry.reset_lazy_state(include_counts_and_inflight=True)
            self._wake_waiting_on.clear()

    def mark_manually_stopped(self, plugin_id: str) -> None:
        """Record an explicit user stop so an on-demand plugin stays ``stopped``."""
        self._registry.mark_manually_stopped(plugin_id)

    def get_stop_generation(self, plugin_id: str) -> int:
        """Return the monotonic manual-stop generation counter for ``plugin_id``."""
        return self._registry.get_stop_generation(plugin_id)

    def clear_manually_stopped(self, plugin_id: str) -> None:
        """Clear explicit-stop state when the plugin starts or is re-enabled."""
        self._registry.clear_manually_stopped(plugin_id)

    def is_manually_stopped(self, plugin_id: str) -> bool:
        return self._registry.is_manually_stopped(plugin_id)

    def schedule_wake(
        self,
        plugin_id: str,
        wake_at_epoch: float,
        wake_at_iso: str,
        *,
        reason: str | None = None,
    ) -> None:
        """Register an in-process wake alarm for a frozen standby plugin."""
        self._registry.schedule_wake(
            plugin_id,
            wake_at_epoch,
            wake_at_iso,
            reason=reason,
        )

    def cancel_scheduled_wake(self, plugin_id: str) -> None:
        self._registry.cancel_scheduled_wake(plugin_id)

    def get_next_wake_at(self, plugin_id: str) -> str | None:
        return self._registry.get_next_wake_at(plugin_id)

    def is_standby_for_meta(
        self,
        plugin_id: str,
        plugin_meta: Mapping[str, Any],
        *,
        running_plugin_ids: set[str] | frozenset[str] | None = None,
        autostart_pending_ids: frozenset[str] | None = None,
        autostart_store_readable: bool = True,
        denied_ids: set[str] | frozenset[str] | None = None,
        policy_snapshot: TenantPolicySnapshot | None = None,
    ) -> bool:
        """Evaluate whether ``plugin_id`` is currently in ``standby`` from snapshots.

        A plugin already asleep stays in standby after it stops qualifying (an
        upgrade added a panel, say): calls keep waking it until the sweep starts it.
        """
        if running_plugin_ids is not None and plugin_id in running_plugin_ids:
            return False
        return _may_start_by_itself(
            plugin_id,
            plugin_meta,
            autostart_pending_ids=autostart_pending_ids,
            autostart_store_readable=autostart_store_readable,
            denied_ids=denied_ids,
            manually_stopped=self.is_manually_stopped(plugin_id),
            is_frozen=state.is_plugin_frozen(plugin_id),
        ) and (
            self._registry.awaits_wake(plugin_id)
            or _qualifies_for_standby(
                plugin_id,
                plugin_meta,
                policy_snapshot=policy_snapshot,
                policy_store=self._policy_store,
            )
        )

    def _outgrown_standby_ids_sync(self, plugin_ids: Sequence[str] | None = None) -> list[str]:
        """Return plugins that are still asleep although they no longer qualify for standby."""
        try:
            snap = self.policy_store.policy_snapshot()
        except Exception:
            # The user may have chosen on demand there over the manifest, so
            # nothing is known to have outgrown standby. The next sweep asks again.
            return []
        plugins_map, _ = _snapshot_plugins_and_hosts_sync()
        target_ids = [
            pid
            for pid in (plugins_map if plugin_ids is None else plugin_ids)
            if pid in plugins_map and self._registry.awaits_wake(pid)
        ]
        if not target_ids:
            return []
        autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
        denied_ids = _get_denied_plugin_ids(target_ids)
        return [
            pid
            for pid in target_ids
            if self.is_standby_for_meta(
                pid,
                plugins_map[pid],
                autostart_pending_ids=autostart_pending,
                autostart_store_readable=autostart_readable,
                denied_ids=denied_ids,
                policy_snapshot=snap,
            )
            and not _qualifies_for_standby(
                pid,
                plugins_map[pid],
                policy_snapshot=snap,
                policy_store=self._policy_store,
                # Shows nothing new about the plugin, and may be over in a moment.
                unreadable_source_blocks=False,
            )
        ]

    def is_standby_sync(
        self,
        plugin_id: str,
        *,
        policy_snapshot: TenantPolicySnapshot | None = None,
        allow_freezing_host: bool = False,
    ) -> bool:
        """Synchronously inspect live state to check if ``plugin_id`` is standby."""
        meta, host = _get_plugin_meta_and_host_sync(plugin_id)
        if meta is None:
            return False
        if host is not None and _host_is_alive(host):
            if not (allow_freezing_host and bool(getattr(host, "is_freezing", False))):
                return False
        autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
        result = self.is_standby_for_meta(
            plugin_id,
            meta,
            autostart_pending_ids=autostart_pending,
            autostart_store_readable=autostart_readable,
            policy_snapshot=policy_snapshot,
        )
        mark_standby = getattr(self._registry, "mark_standby_plugins", None)
        if callable(mark_standby):
            if result:
                mark_standby((plugin_id,))
            elif autostart_readable:
                mark_standby((), demote_ids=(plugin_id,))
        return result

    def reconcile_standby_states_sync(
        self,
        plugin_ids: Sequence[str] | None = None,
        *,
        policy_snapshot: TenantPolicySnapshot | None = None,
    ) -> None:
        """Reconcile ``STANDBY`` / ``REGISTERED`` lifecycle states from effective activation config.

        Unreadable approvals keep every plugin from starting but end nobody's standby:
        a plugin that outgrew it meanwhile would never be started afterwards.
        """
        mark_standby = getattr(self._registry, "mark_standby_plugins", None)
        if not callable(mark_standby):
            return
        snap = policy_snapshot
        if snap is None:
            try:
                snap = self.policy_store.policy_snapshot()
            except Exception:
                snap = None
        plugins_map, hosts_map = _snapshot_plugins_and_hosts_sync()
        target_ids = list(plugin_ids) if plugin_ids is not None else list(plugins_map)
        if not target_ids:
            return
        autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
        denied_ids = _get_denied_plugin_ids(target_ids)
        running_ids = {pid for pid, h in hosts_map.items() if isinstance(pid, str) and _host_is_alive(h)}
        standby_ids: list[str] = []
        demote_ids: list[str] = []
        for pid in target_ids:
            meta = plugins_map.get(pid)
            if not isinstance(meta, Mapping):
                continue
            if self.is_standby_for_meta(
                pid,
                meta,
                running_plugin_ids=running_ids,
                autostart_pending_ids=autostart_pending,
                autostart_store_readable=autostart_readable,
                denied_ids=denied_ids,
                policy_snapshot=snap,
            ):
                standby_ids.append(pid)
            elif autostart_readable:
                demote_ids.append(pid)
        if standby_ids or demote_ids:
            mark_standby(standby_ids, demote_ids=demote_ids)

    def should_defer_autostart_sync(
        self,
        plugin_id: str,
        plugin_meta: Mapping[str, Any],
        *,
        policy_snapshot: TenantPolicySnapshot | None = None,
        autostart_pending_ids: frozenset[str] | None = None,
    ) -> bool:
        """Return True when startup autostart should leave ``plugin_id`` in ``standby``."""
        return is_lazy_standby_eligible(
            plugin_id,
            plugin_meta,
            autostart_pending_ids=autostart_pending_ids,
            policy_snapshot=policy_snapshot,
            policy_store=self._policy_store,
            manually_stopped=False,
            is_frozen=state.is_plugin_frozen(plugin_id),
        )

    def has_enabled_dedicated_on_demand_plugins_sync(self) -> bool:
        """Return True when at least one enabled ``on_demand`` plugin plans to run dedicated."""
        try:
            snap = self.policy_store.policy_snapshot()
        except Exception:
            snap = None
        plugins_map, _ = _snapshot_plugins_and_hosts_sync()
        if not plugins_map:
            return False
        autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
        if not autostart_readable:
            return False
        from pathlib import Path
        from plugin.server.application.runtime.tenant_planner import get_tenant_planner

        planner = get_tenant_planner()
        for pid, meta in plugins_map.items():
            if not is_lazy_standby_eligible(
                pid,
                meta,
                autostart_pending_ids=autostart_pending,
                autostart_store_readable=autostart_readable,
                policy_snapshot=snap,
                policy_store=self._policy_store,
                manually_stopped=self.is_manually_stopped(pid),
                is_frozen=state.is_plugin_frozen(pid),
            ):
                continue
            raw_cfg = meta.get("config_path")
            if not raw_cfg:
                return True
            try:
                placement = planner.resolve_placement(
                    pid,
                    Path(str(raw_cfg)),
                    policy_snapshot=snap,
                )
                if placement.isolation_mode == "dedicated":
                    return True
            except Exception:
                return True
        return False

    def _schedule_standby_shell_warm(self) -> None:
        try:
            from plugin.core.standby_pool import get_standby_shell_pool

            pool = get_standby_shell_pool()
        except Exception:
            return

        # Keep strong references to background warm tasks and avoid piling up
        # redundant warm tasks when one is already running.
        for existing in list(self._warm_trigger_tasks):
            if not existing.done():
                return
            self._warm_trigger_tasks.discard(existing)

        async def _maybe_warm() -> None:
            try:
                needed = await asyncio.to_thread(self.has_enabled_dedicated_on_demand_plugins_sync)
                await pool.ensure_warm(target_size=1 if needed else 0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Standby shell warm skipped: {}", exc)

        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(_maybe_warm(), name="plugin_standby_pool_warm")
            self._warm_trigger_tasks.add(task)
            task.add_done_callback(self._warm_trigger_tasks.discard)
        except RuntimeError:
            pass

    def _would_create_wake_cycle(self, waiter_id: str, target_id: str) -> bool:
        if waiter_id == target_id:
            return True
        with self._state_lock:
            stack = [target_id]
            seen: set[str] = set()
            while stack:
                cur = stack.pop()
                if cur == waiter_id:
                    return True
                if cur in seen:
                    continue
                seen.add(cur)
                for targets in self._wake_waiting_on.get(cur, {}).values():
                    stack.extend(targets)
        return False

    def record_standby_wake_completed(self, plugin_id: str) -> None:
        """Update standby wake counters and trigger standby shell warm after a wake.

        Manual-stop flags are cleared inside ``PluginLifecycleService`` under the
        operation lock, so this post-lock helper deliberately does not clear
        ``_manually_stopped`` (avoiding races with a stop issued right after wake).
        """
        pid = str(plugin_id or "").strip()
        if not pid:
            return
        self._registry.record_standby_wake_completed(pid)
        self._schedule_standby_shell_warm()

    def _resolve_standby_dependency_providers_sync(
        self,
        plugin_id: str,
        *,
        root_dependencies: Sequence[Any] | None = None,
    ) -> list[str]:
        """Return transitive standby dependency providers in provider-first topological order."""
        plugins_map, hosts_map = _snapshot_plugins_and_hosts_sync()
        if plugin_id not in plugins_map and not root_dependencies:
            return []
        try:
            snap = self.policy_store.policy_snapshot()
        except Exception:
            snap = None
        autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
        if not autostart_readable:
            return []
        denied_ids = _get_denied_plugin_ids(list(plugins_map))

        standby_ids: set[str] = set()
        for pid, pmeta in plugins_map.items():
            host = hosts_map.get(pid)
            if host is not None and _host_is_alive(host) and not bool(getattr(host, "is_freezing", False)):
                continue
            if self.is_standby_for_meta(
                pid,
                pmeta,
                autostart_pending_ids=autostart_pending,
                autostart_store_readable=autostart_readable,
                denied_ids=denied_ids,
                policy_snapshot=snap,
            ):
                standby_ids.add(pid)

        if not standby_ids - {plugin_id}:
            return []

        standby_by_entry: dict[str, set[str]] = {}
        standby_by_event_key: dict[str, set[str]] = {}
        for spid in standby_ids:
            preview = plugins_map.get(spid, {}).get("entries_preview")
            if not isinstance(preview, list):
                continue
            for item in preview:
                if not isinstance(item, Mapping):
                    continue
                eid = item.get("id")
                if isinstance(eid, str) and eid.strip():
                    eid_s = eid.strip()
                    standby_by_entry.setdefault(eid_s, set()).add(spid)
                    standby_by_entry.setdefault(f"{spid}:{eid_s}", set()).add(spid)
                    standby_by_entry.setdefault(f"{spid}.{eid_s}", set()).add(spid)
                ekey = item.get("event_key")
                if isinstance(ekey, str) and ekey.strip():
                    standby_by_event_key.setdefault(ekey.strip(), set()).add(spid)

        ordered: list[str] = []
        visited: set[str] = set()
        visiting: set[str] = set()

        def _direct_standby_deps(cur_id: str) -> list[str]:
            deps = (
                root_dependencies
                if cur_id == plugin_id and root_dependencies is not None
                else plugins_map.get(cur_id, {}).get("dependencies")
            )
            if not isinstance(deps, (list, tuple)):
                return []
            matched: list[str] = []
            seen_local: set[str] = set()

            def _add(candidate: str) -> None:
                if candidate != cur_id and candidate in standby_ids and candidate not in seen_local:
                    seen_local.add(candidate)
                    matched.append(candidate)

            for dep in deps:
                if _dep_field(dep, "conflicts") is True:
                    continue
                dep_id = _dep_field(dep, "id")
                if isinstance(dep_id, str):
                    _add(dep_id)
                dep_providers = _dep_field(dep, "providers")
                if isinstance(dep_providers, list):
                    for prov in dep_providers:
                        if isinstance(prov, str):
                            _add(prov)
                dep_entry = _dep_field(dep, "entry")
                if isinstance(dep_entry, str) and dep_entry.strip():
                    entry_ref = dep_entry.strip()
                    for cand in sorted(standby_by_entry.get(entry_ref, ())):
                        _add(cand)
                    for cand in sorted(standby_by_event_key.get(entry_ref, ())):
                        _add(cand)
                    if ":" in entry_ref:
                        owner_id = entry_ref.split(":", 1)[0].strip()
                        _add(owner_id)
                dep_custom = _dep_field(dep, "custom_event")
                if isinstance(dep_custom, str) and dep_custom.strip():
                    parts = dep_custom.strip().split(":")
                    if len(parts) >= 3:
                        _add(parts[0])
                    elif len(parts) == 2:
                        target_etype, target_eid = parts[0].strip(), parts[1].strip()
                        from plugin.core.dependency import _find_plugins_by_custom_event

                        if not _find_plugins_by_custom_event(target_etype, target_eid):
                            for cand in sorted(standby_ids):
                                cmeta = plugins_map.get(cand, {})
                                declared = cmeta.get("custom_events")
                                if isinstance(declared, list):
                                    for ce in declared:
                                        if (
                                            isinstance(ce, str)
                                            and ce.strip() == f"{target_etype}:{target_eid}"
                                        ) or (
                                            isinstance(ce, Mapping)
                                            and str(ce.get("event_type") or "").strip() == target_etype
                                            and str(ce.get("id") or "").strip() == target_eid
                                        ):
                                            _add(cand)
            return matched

        def _dfs(cur_id: str) -> None:
            if cur_id in visited or cur_id in visiting:
                return
            visiting.add(cur_id)
            for dep_pid in _direct_standby_deps(cur_id):
                _dfs(dep_pid)
            visiting.remove(cur_id)
            visited.add(cur_id)
            if cur_id != plugin_id:
                ordered.append(cur_id)

        _dfs(plugin_id)
        return ordered

    def is_dependency_satisfiable_by_standby_sync(
        self,
        plugin_id: str,
        dependency: Any,
    ) -> bool:
        """Return True when ``dependency`` can be satisfied by waking an eligible standby provider.

        Used during registry discovery/refresh so an ``on_demand`` consumer whose
        provider is currently idle-frozen in ``standby`` is not falsely marked
        ``runtime_load_state = "failed"``.
        """
        dep_obj = _coerce_plugin_dependency(dependency)
        if dep_obj is None or dep_obj.conflicts is True:
            return False
        if dep_obj.providers or dep_obj.custom_event:
            return False
        if not dep_obj.entry:
            return False
        entry_ref = str(dep_obj.entry).strip()
        if not entry_ref:
            return False

        from plugin.core.dependency import _check_single_plugin_version

        plugins_map, hosts_map = _snapshot_plugins_and_hosts_sync()
        try:
            snap = self.policy_store.policy_snapshot()
        except Exception:
            snap = None
        autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
        if not autostart_readable:
            return False
        denied_ids = _get_denied_plugin_ids(list(plugins_map))

        target_owner: str | None = None
        target_entry_id = entry_ref
        if ":" in entry_ref:
            owner_part, entry_part = entry_ref.split(":", 1)
            target_owner = owner_part.strip()
            target_entry_id = entry_part.strip()
            if not target_owner or not target_entry_id:
                return False

        for pid, pmeta in plugins_map.items():
            if pid == plugin_id:
                continue
            if target_owner is not None and pid != target_owner:
                continue
            host = hosts_map.get(pid)
            if host is not None and _host_is_alive(host) and not bool(getattr(host, "is_freezing", False)):
                continue
            if not self.is_standby_for_meta(
                pid,
                pmeta,
                autostart_pending_ids=autostart_pending,
                autostart_store_readable=autostart_readable,
                denied_ids=denied_ids,
                policy_snapshot=snap,
            ):
                continue
            preview = pmeta.get("entries_preview")
            if not isinstance(preview, list):
                continue
            has_entry = any(
                isinstance(item, Mapping)
                and isinstance(item.get("id"), str)
                and item["id"].strip() == target_entry_id
                for item in preview
            )
            if not has_entry:
                continue
            version_ok, _err = _check_single_plugin_version(
                pid,
                pmeta,
                dep_obj,
                logger,
                plugin_id,
            )
            if version_ok:
                return True
        return False

    def resolve_cumulative_wake_headroom_sync(self, plugin_id: str) -> float:
        """Compute cumulative standby wake headroom across ``plugin_id`` and standby dependencies."""
        plugins_map, _ = _snapshot_plugins_and_hosts_sync()
        dep_providers = self._resolve_standby_dependency_providers_sync(plugin_id)
        total = 0.0
        seen: set[str] = set()
        for pid in [*dep_providers, plugin_id]:
            if pid in seen:
                continue
            seen.add(pid)
            total += resolve_wake_headroom_seconds(plugins_map.get(pid))
        return min(_MAX_CUMULATIVE_WAKE_TIMEOUT_SECONDS, total)

    async def ensure_awake(
        self,
        plugin_id: str,
        *,
        reason: str = "trigger",
        wake_timeout: float | None = None,
        _waking_chain: frozenset[str] = frozenset(),
        expected_stop_generation: int | None = None,
    ) -> dict[str, object]:
        """Wake a standby plugin on demand, coalescing concurrent callers across event loops.

        Cancelling an individual caller does not cancel the shared wake task for
        other concurrent waiters.
        """
        pid = str(plugin_id or "").strip()
        if not pid:
            raise ServerDomainError(
                code="PLUGIN_NOT_FOUND",
                message="Plugin id is required",
                status_code=400,
            )
        if expected_stop_generation is not None and (
            self.is_manually_stopped(pid)
            or self.get_stop_generation(pid) != expected_stop_generation
        ):
            raise ServerDomainError(
                code="PLUGIN_STOPPED",
                message=f"Plugin '{pid}' was manually stopped while wake was pending",
                status_code=409,
                details={"plugin_id": pid},
            )

        cur_loop = asyncio.get_running_loop()

        def _get_or_create_wake_task() -> tuple[asyncio.AbstractEventLoop, asyncio.Task[dict[str, object]]]:
            with self._state_lock:
                current_stop_gen = self._registry.get_stop_generation(pid)
                if expected_stop_generation is not None:
                    if (
                        self._registry.is_manually_stopped(pid)
                        or current_stop_gen != int(expected_stop_generation)
                    ):
                        raise ServerDomainError(
                            code="PLUGIN_STOPPED",
                            message=f"Plugin '{pid}' was manually stopped while wake was pending",
                            status_code=409,
                            details={"plugin_id": pid},
                        )
                    target_stop_gen = int(expected_stop_generation)
                else:
                    target_stop_gen = current_stop_gen

                for key, entry_task in self._registry.prune_stale_wake_inflight(
                    lambda entry: entry[0].is_closed() or not entry[0].is_running() or entry[1].done()
                ):
                    by_task = self._wake_waiting_on.get(key)
                    if by_task is not None:
                        by_task.pop(id(entry_task), None)
                        if not by_task:
                            self._wake_waiting_on.pop(key, None)
                existing = self._registry.get_wake_inflight(pid)
                if existing is not None and existing[2] == target_stop_gen:
                    return existing[0], existing[1]
                created_task = cur_loop.create_task(
                    self._perform_wake(
                        pid,
                        reason=reason,
                        _waking_chain=_waking_chain,
                        expected_stop_generation=target_stop_gen,
                    ),
                    name=f"lazy_wake:{pid}",
                )
                self._registry.set_wake_inflight(pid, (cur_loop, created_task, target_stop_gen))

                def _cleanup(
                    done_task: asyncio.Task[dict[str, object]],
                    target_id: str = pid,
                ) -> None:
                    with self._state_lock:
                        self._registry.clear_wake_inflight(target_id, expected_task=done_task)
                        by_task = self._wake_waiting_on.get(target_id)
                        if by_task is not None:
                            by_task.pop(id(done_task), None)
                            if not by_task:
                                self._wake_waiting_on.pop(target_id, None)
                    if not done_task.cancelled():
                        try:
                            done_task.exception()
                        except BaseException:
                            pass

                created_task.add_done_callback(_cleanup)
                return cur_loop, created_task

        owner_loop, task = _get_or_create_wake_task()
        if owner_loop is cur_loop:
            wait_target: Any = asyncio.shield(task)
        else:
            async def _bridge(target_task: asyncio.Task[dict[str, object]] = task) -> dict[str, object]:
                return await asyncio.shield(target_task)

            bridge_coro = _bridge()
            try:
                cfut = asyncio.run_coroutine_threadsafe(bridge_coro, owner_loop)
            except RuntimeError:
                bridge_coro.close()
                with self._state_lock:
                    self._registry.clear_wake_inflight(pid, expected_task=task)
                    by_task = self._wake_waiting_on.get(pid)
                    if by_task is not None:
                        by_task.pop(id(task), None)
                        if not by_task:
                            self._wake_waiting_on.pop(pid, None)
                owner_loop, task = _get_or_create_wake_task()
                if owner_loop is cur_loop:
                    wait_target = asyncio.shield(task)
                else:
                    retry_coro = _bridge(task)
                    try:
                        cfut = asyncio.run_coroutine_threadsafe(retry_coro, owner_loop)
                    except RuntimeError:
                        retry_coro.close()
                        raise
                    wait_target = asyncio.wrap_future(cfut)
            else:
                wait_target = asyncio.wrap_future(cfut)

        if wake_timeout is not None and wake_timeout > 0:
            return await asyncio.wait_for(wait_target, timeout=wake_timeout)
        return await wait_target

    async def _perform_wake(
        self,
        plugin_id: str,
        *,
        reason: str,
        _waking_chain: frozenset[str] = frozenset(),
        expected_stop_generation: int | None = None,
    ) -> dict[str, object]:
        expected_stop_gen = (
            self.get_stop_generation(plugin_id)
            if expected_stop_generation is None
            else int(expected_stop_generation)
        )
        if self.is_manually_stopped(plugin_id) or self.get_stop_generation(plugin_id) != expected_stop_gen:
            raise ServerDomainError(
                code="PLUGIN_STOPPED",
                message=f"Plugin '{plugin_id}' was manually stopped while wake was pending",
                status_code=409,
                details={"plugin_id": plugin_id},
            )
        meta, host = await asyncio.to_thread(_get_plugin_meta_and_host_sync, plugin_id)
        if host is not None and _host_is_alive(host) and not bool(getattr(host, "is_freezing", False)):
            return {"success": True, "plugin_id": plugin_id, "already_running": True}
        if meta is None:
            raise ServerDomainError(
                code="PLUGIN_NOT_FOUND",
                message=f"Plugin '{plugin_id}' is not registered",
                status_code=404,
                details={"plugin_id": plugin_id},
            )
        denied = await asyncio.to_thread(_get_denied_plugin_ids, (plugin_id,))
        if plugin_id in denied:
            raise ServerDomainError(
                code="PLUGIN_CONSENT_DENIED",
                message=f"Plugin '{plugin_id}' consent is denied and cannot be lazily woken",
                status_code=403,
                details={"plugin_id": plugin_id},
            )
        eligible = await asyncio.to_thread(
            self.is_standby_sync,
            plugin_id,
            allow_freezing_host=True,
        )
        if not eligible:
            raise ServerDomainError(
                code="PLUGIN_NOT_STANDBY",
                message=f"Plugin '{plugin_id}' is not in standby mode",
                status_code=409,
                details={"plugin_id": plugin_id},
            )

        # Wake required standby dependency providers in provider-first order
        # only for dependencies not already satisfied by live plugins/handlers.
        raw_deps = meta.get("dependencies")
        unsatisfied_deps = (
            await asyncio.to_thread(_filter_unsatisfied_dependencies_sync, plugin_id, raw_deps)
            if isinstance(raw_deps, list) and raw_deps
            else []
        )
        dep_providers = (
            await asyncio.to_thread(
                self._resolve_standby_dependency_providers_sync,
                plugin_id,
                root_dependencies=unsatisfied_deps,
            )
            if unsatisfied_deps
            else []
        )
        next_chain = _waking_chain | {plugin_id}
        cur_task = asyncio.current_task()
        cur_task_id = id(cur_task) if cur_task is not None else 0
        for prov_id in dep_providers:
            if not unsatisfied_deps:
                break
            if self.is_manually_stopped(plugin_id) or self.get_stop_generation(plugin_id) != expected_stop_gen:
                raise ServerDomainError(
                    code="PLUGIN_STOPPED",
                    message=f"Plugin '{plugin_id}' was manually stopped while wake was pending",
                    status_code=409,
                    details={"plugin_id": plugin_id},
                )
            with self._state_lock:
                if prov_id in next_chain or self._would_create_wake_cycle(plugin_id, prov_id):
                    continue
                task_edges = self._wake_waiting_on.setdefault(plugin_id, {})
                task_edges.setdefault(cur_task_id, set()).add(prov_id)
            try:
                await self.ensure_awake(
                    prov_id,
                    reason=f"dependency:{plugin_id}",
                    _waking_chain=next_chain,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Failed to wake standby dependency '{}' for '{}': {}",
                    prov_id,
                    plugin_id,
                    exc,
                )
            else:
                unsatisfied_deps = await asyncio.to_thread(
                    _filter_unsatisfied_dependencies_sync,
                    plugin_id,
                    unsatisfied_deps,
                )
            finally:
                with self._state_lock:
                    by_task = self._wake_waiting_on.get(plugin_id)
                    if by_task is not None:
                        cur_waiters = by_task.get(cur_task_id)
                        if cur_waiters is not None:
                            cur_waiters.discard(prov_id)
                            if not cur_waiters:
                                by_task.pop(cur_task_id, None)
                        if not by_task:
                            self._wake_waiting_on.pop(plugin_id, None)

        from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

        logger.info("Waking standby plugin '{}' (reason={})", plugin_id, reason)
        result = await PluginLifecycleService().start_standby_plugin(
            plugin_id,
            expected_stop_generation=expected_stop_gen,
            restore_state=True,
            refresh_registry=False,
        )
        self.record_standby_wake_completed(plugin_id)
        return result

    async def start(self) -> None:
        """Start the periodic idle-freeze and wake_at sweep task (idempotent)."""
        if self._sweep_task is not None and not self._sweep_task.done():
            return
        self._sweep_stop = asyncio.Event()
        self._sweep_task = asyncio.create_task(
            self._sweep_loop(),
            name="plugin_lazy_activation_sweep",
        )
        self._schedule_standby_shell_warm()

    async def stop(self) -> None:
        """Stop the periodic sweep task and wait for clean exit."""
        stop_ev = self._sweep_stop
        if stop_ev is not None:
            stop_ev.set()
        task = self._sweep_task
        self._sweep_task = None
        self._sweep_stop = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        warm_tasks = [t for t in list(self._warm_trigger_tasks) if not t.done()]
        self._warm_trigger_tasks.clear()
        for wt in warm_tasks:
            wt.cancel()
        if warm_tasks:
            await asyncio.gather(*warm_tasks, return_exceptions=True)

    async def _sweep_loop(self) -> None:
        stop_ev = self._sweep_stop
        while stop_ev is not None and not stop_ev.is_set():
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=self._sweep_interval)
                break
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                break
            try:
                await self.run_sweep_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Lazy activation sweep failed: {}", exc)

    async def run_sweep_once(
        self,
        *,
        now_epoch: float | None = None,
        now_monotonic: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> dict[str, list[str]]:
        """Execute one deterministic sweep of due ``wake_at`` alarms and idle plugins."""
        now_fn = clock if clock is not None else (time.time if now_epoch is None else None)
        cur_epoch = (
            float(now_epoch)
            if now_epoch is not None
            else (float(now_fn()) if now_fn is not None else time.time())
        )
        cur_mono = time.monotonic() if now_monotonic is None else float(now_monotonic)
        woken: list[str] = []
        frozen: list[str] = []
        vetoed: list[str] = []

        # 1. Process due host-managed wake_at alarms.
        due_entries = self._registry.pop_due_scheduled_wakes(cur_epoch)

        for pid, rec, stop_gen_before, wake_gen_before in due_entries:
            if self._registry.is_wake_stale(
                pid,
                expected_stop_generation=stop_gen_before,
                expected_wake_generation=wake_gen_before,
            ):
                continue
            try:
                if await asyncio.to_thread(self.is_standby_sync, pid):
                    if self._registry.is_wake_stale(
                        pid,
                        expected_stop_generation=stop_gen_before,
                        expected_wake_generation=wake_gen_before,
                    ):
                        continue
                    await self.ensure_awake(
                        pid,
                        reason="wake_at",
                        expected_stop_generation=stop_gen_before,
                    )
                    woken.append(pid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Scheduled wake_at failed for plugin '{}': {}", pid, exc)
                err_code = getattr(exc, "code", None)
                if (
                    err_code not in _NON_RETRYABLE_WAKE_ERROR_CODES
                    and rec.attempts < _MAX_WAKE_AT_RETRY_ATTEMPTS
                ):
                    backoff = min(300.0, 15.0 * (2 ** min(rec.attempts, 4)))
                    failed_epoch = float(now_fn()) if now_fn is not None else cur_epoch
                    retry_epoch = failed_epoch + backoff
                    retry_iso = datetime.fromtimestamp(retry_epoch, tz=timezone.utc).isoformat()
                    self._registry.reschedule_wake_if_unchanged(
                        pid,
                        _ScheduledWake(
                            wake_at_epoch=retry_epoch,
                            wake_at_iso=retry_iso,
                            reason=rec.reason,
                            attempts=rec.attempts + 1,
                        ),
                        expected_stop_generation=stop_gen_before,
                        expected_wake_generation=wake_gen_before,
                    )

        # 2. Start sleeping plugins that no longer qualify for standby. Startup
        # autostart skipped them only because they did, and it does not run again.
        for pid in await asyncio.to_thread(self._outgrown_standby_ids_sync):
            # Shielded, so stopping the sweep at shutdown does not wait for the start.
            start = asyncio.create_task(self._start_outgrown_plugin(pid), name=f"outgrown_start:{pid}")
            self._outgrown_starts.add(start)
            start.add_done_callback(self._outgrown_starts.discard)
            try:
                if await asyncio.shield(start):
                    woken.append(pid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Failed to start plugin '{}' that outgrew standby: {}", pid, exc)

        # 3. Scan running opt-in on_demand plugins for idle freeze off-loop so
        # directory walks and AST capability checks never block the event loop.
        def _collect_idle_freeze_candidates_sync() -> list[tuple[str, Any, float]]:
            try:
                snap = self.policy_store.policy_snapshot()
            except Exception:
                snap = None
            plugins_map, hosts_map = _snapshot_plugins_and_hosts_sync()
            autostart_pending, autostart_readable = get_autostart_pending_snapshot_status()
            denied_ids = _get_denied_plugin_ids(list(hosts_map))
            custom_event_plugins = _plugins_with_custom_event_handlers_sync()
            try:
                self.reconcile_standby_states_sync(policy_snapshot=snap)
            except Exception:
                # Best-effort standby state sync during sweep; never abort idle-freeze scan.
                pass

            selected: list[tuple[str, Any, float]] = []
            for pid, host in hosts_map.items():
                if not isinstance(pid, str) or not _host_is_alive(host):
                    continue
                if pid in custom_event_plugins or _has_registered_llm_tools_sync(pid):
                    continue
                meta = plugins_map.get(pid)
                if not isinstance(meta, Mapping):
                    continue
                if not is_lazy_standby_eligible(
                    pid,
                    meta,
                    autostart_pending_ids=autostart_pending,
                    autostart_store_readable=autostart_readable,
                    denied_ids=denied_ids,
                    policy_snapshot=snap,
                    policy_store=self._policy_store,
                    manually_stopped=self.is_manually_stopped(pid),
                    is_frozen=state.is_plugin_frozen(pid),
                ):
                    continue
                activation, idle_threshold = resolve_activation_config(
                    pid,
                    meta,
                    policy_snapshot=snap,
                    policy_store=self._policy_store,
                )
                if activation != "on_demand" or idle_threshold is None:
                    continue
                if int(getattr(host, "in_flight_count", 0) or 0) > 0:
                    continue
                if _has_active_runs_for_plugin(pid):
                    continue
                idle_fn = getattr(host, "idle_seconds", None)
                if not callable(idle_fn):
                    continue
                try:
                    idle_secs = float(idle_fn(cur_mono))
                except Exception:
                    continue
                if idle_secs < float(idle_threshold):
                    continue
                selected.append((pid, host, float(idle_threshold)))
            return selected

        candidates = await asyncio.to_thread(_collect_idle_freeze_candidates_sync)
        for pid, host, idle_threshold in candidates:
            can_freeze_fn = getattr(host, "can_freeze", None)
            if callable(can_freeze_fn):
                try:
                    raw_decision = await can_freeze_fn(timeout=self._can_freeze_timeout)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    raw_decision = {"allow": False, "reason": str(exc) or type(exc).__name__}
                decision = normalize_can_freeze_decision(raw_decision)
            else:
                decision = CanFreezeDecision(allow=True)

            if not decision.allow:
                self._registry.record_freeze_veto(
                    pid,
                    {
                        "reason": decision.reason,
                        "at": now_iso(),
                        "wake_at": decision.wake_at_iso,
                    },
                )
                vetoed.append(pid)
                continue

            try:
                did_freeze = await self._freeze_idle_plugin(
                    pid,
                    expected_host=host,
                    idle_threshold=idle_threshold,
                    now_monotonic=cur_mono,
                    decision=decision,
                )
            except (LifecycleTransitionError, TimeoutError) as exc:
                logger.warning(
                    "Idle freeze skipped for plugin '{}' due to lifecycle/lock error: {}",
                    pid,
                    exc,
                )
                did_freeze = False
            if did_freeze:
                frozen.append(pid)

        # Periodically retire unneeded/expired standby shells and replenish when needed.
        try:
            from plugin.core.standby_pool import get_standby_shell_pool

            pool = get_standby_shell_pool()
            needed = await asyncio.to_thread(self.has_enabled_dedicated_on_demand_plugins_sync)
            if not needed:
                await pool.ensure_warm(target_size=0)
            elif not pool.has_ready_shell():
                self._schedule_standby_shell_warm()
        except Exception:
            pass

        return {"woken": woken, "frozen": frozen, "vetoed": vetoed}

    @serialized_plugin_operation
    async def _start_outgrown_plugin(self, plugin_id: str) -> bool:
        """Start one sleeping plugin that stopped qualifying for standby, once.

        Asks again under the operation lock and keeps it until the plugin runs: an
        upgrade may have rolled back meanwhile, or the user changed the setting back.
        """
        from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

        if not await asyncio.to_thread(self._outgrown_standby_ids_sync, (plugin_id,)):
            return False
        logger.info("Starting plugin '{}': it no longer qualifies for standby", plugin_id)
        try:
            await PluginLifecycleService().start_standby_plugin(
                plugin_id,
                expected_stop_generation=self.get_stop_generation(plugin_id),
            )
        except Exception:
            # As with startup autostart, a failed start is not retried: a plugin
            # still marked asleep here would be started again by every sweep. One no
            # longer due was refused, for example because approvals became unreadable.
            if await asyncio.to_thread(self._outgrown_standby_ids_sync, (plugin_id,)):
                await asyncio.to_thread(self._registry.mark_standby_plugins, (), demote_ids=(plugin_id,))
            raise
        self.record_standby_wake_completed(plugin_id)
        return True

    @serialized_plugin_operation
    async def _freeze_idle_plugin(
        self,
        plugin_id: str,
        *,
        expected_host: Any,
        idle_threshold: float,
        now_monotonic: float | None,
        decision: CanFreezeDecision,
    ) -> bool:
        """Freeze one idle plugin under the serialized operation lock with TOCTOU checks."""
        from plugin.server.application.plugins.lifecycle_service import (
            _clear_static_ui_config_sync,
            _emit_lifecycle_event,
            _remove_event_handlers_sync,
            clear_plugin_llm_tools,
        )

        cur_meta, cur_host = await asyncio.to_thread(_get_plugin_meta_and_host_sync, plugin_id)
        if cur_host is not expected_host or not _host_is_alive(cur_host) or cur_meta is None:
            return False
        still_eligible = await asyncio.to_thread(
            is_lazy_standby_eligible,
            plugin_id,
            cur_meta,
            policy_store=self._policy_store,
            manually_stopped=self.is_manually_stopped(plugin_id),
            is_frozen=state.is_plugin_frozen(plugin_id),
        )
        if not still_eligible:
            return False
        # Re-resolve idle freeze threshold under lock so concurrent config edits
        # (disabling idle freeze or raising the threshold) are honored.
        current_activation, current_idle_threshold = await asyncio.to_thread(
            resolve_activation_config,
            plugin_id,
            cur_meta,
            policy_store=self._policy_store,
        )
        if current_activation != "on_demand" or current_idle_threshold is None:
            return False
        effective_idle_threshold = float(current_idle_threshold)
        if await asyncio.to_thread(_has_custom_event_handlers_sync, plugin_id):
            return False
        if _has_registered_llm_tools_sync(plugin_id):
            return False
        if int(getattr(cur_host, "in_flight_count", 0) or 0) > 0:
            return False
        if _has_active_runs_for_plugin(plugin_id):
            return False
        idle_fn = getattr(cur_host, "idle_seconds", None)
        if callable(idle_fn):
            check_now = time.monotonic() if now_monotonic is None else max(now_monotonic, time.monotonic())
            if float(idle_fn(check_now)) < effective_idle_threshold:
                return False

        freeze_fn = getattr(cur_host, "freeze", None)
        if not callable(freeze_fn):
            return False

        if not decision.allow:
            return False

        try_begin_freeze = getattr(cur_host, "try_begin_freeze", None)
        abort_freeze = getattr(cur_host, "abort_freeze", None)
        if callable(try_begin_freeze) and not try_begin_freeze():
            return False

        entered_freezing = False

        def _enter_freezing_state_sync() -> None:
            nonlocal entered_freezing
            self._registry.sync_record_with_tables(plugin_id)
            if self._registry.get_lifecycle_state(plugin_id) is not PluginLifecycleState.RUNNING:
                self._registry.attach_host(plugin_id, cur_host, invalidate_cache=False)
            self._registry.begin_freeze(plugin_id)
            entered_freezing = True

        freeze_succeeded = False
        freeze_failure_error: str | None = None
        try:
            try:
                await to_thread_through_cancellation(_enter_freezing_state_sync)
            except (LifecycleTransitionError, TimeoutError) as exc:
                freeze_failure_error = str(exc) or type(exc).__name__
                logger.warning(
                    "Skipping idle freeze for plugin '{}': lifecycle transition unavailable ({})",
                    plugin_id,
                    freeze_failure_error,
                )
                try:
                    self._registry.record_freeze_veto(
                        plugin_id,
                        {
                            "reason": f"lifecycle_transition_unavailable:{freeze_failure_error}",
                            "at": now_iso(),
                            "wake_at": None,
                        },
                    )
                except Exception:
                    # Best-effort veto telemetry; never mask the skipped idle freeze.
                    pass
                return False
            # Re-confirm can_freeze after closing trigger admission under the
            # operation lock so work started between pre-probe and lock acquisition
            # can still veto the freeze.
            final_decision = decision
            can_freeze_confirm = getattr(cur_host, "can_freeze", None)
            if callable(can_freeze_confirm):
                try:
                    raw_confirm = await can_freeze_confirm(timeout=self._can_freeze_timeout)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    raw_confirm = {"allow": False, "reason": str(exc) or type(exc).__name__}
                final_decision = normalize_can_freeze_decision(raw_confirm)
                if not final_decision.allow:
                    self._registry.record_freeze_veto(
                        plugin_id,
                        {
                            "reason": final_decision.reason,
                            "at": now_iso(),
                            "wake_at": final_decision.wake_at_iso,
                        },
                    )
                    return False

            logger.info("Idle-freezing standby plugin '{}'", plugin_id)
            try:
                freeze_result = await freeze_fn(timeout=PLUGIN_SHUTDOWN_TIMEOUT)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                freeze_failure_error = str(exc) or type(exc).__name__
                logger.warning("Idle freeze failed for plugin '{}': {}", plugin_id, exc)
                return False

            if not isinstance(freeze_result, Mapping) or not freeze_result.get("success"):
                err_msg = freeze_result.get("error") if isinstance(freeze_result, Mapping) else freeze_result
                freeze_failure_error = str(err_msg) if err_msg else "idle freeze rejected"
                logger.warning(
                    "Idle freeze rejected for plugin '{}': {}",
                    plugin_id,
                    err_msg,
                )
                return False
            freeze_succeeded = True
        finally:
            if not freeze_succeeded:
                if callable(abort_freeze):
                    abort_freeze()
                if entered_freezing:
                    try:
                        await to_thread_through_cancellation(
                            self._registry.abort_freeze,
                            plugin_id,
                            error=freeze_failure_error,
                        )
                    except TimeoutError as rollback_exc:
                        logger.warning(
                            "Idle freeze rollback timed out for plugin '{}': {}",
                            plugin_id,
                            rollback_exc,
                        )

        scheduled_wake = (
            _ScheduledWake(
                wake_at_epoch=final_decision.wake_at_epoch,
                wake_at_iso=final_decision.wake_at_iso,
                reason=final_decision.reason,
            )
            if final_decision.wake_at_epoch is not None and final_decision.wake_at_iso is not None
            else None
        )
        try:
            await asyncio.to_thread(
                self._registry.commit_freeze,
                plugin_id,
                expected_host=cur_host,
                scheduled_wake=scheduled_wake,
                clear_manual_stop=True,
                increment_idle_freeze_count=True,
            )
        except TimeoutError as commit_exc:
            logger.warning(
                "Idle freeze commit timed out for plugin '{}': {}",
                plugin_id,
                commit_exc,
            )
            try:
                await to_thread_through_cancellation(
                    self._registry.abort_freeze,
                    plugin_id,
                    error=f"commit_freeze timed out: {commit_exc}",
                )
            except TimeoutError as rollback_exc:
                logger.warning(
                    "Idle freeze post-commit rollback timed out for plugin '{}': {}",
                    plugin_id,
                    rollback_exc,
                )
            return False
        if self._registry.get_lifecycle_state(plugin_id) is not PluginLifecycleState.FROZEN:
            return False
        await asyncio.to_thread(_remove_event_handlers_sync, plugin_id)
        await asyncio.to_thread(_clear_static_ui_config_sync, plugin_id)
        try:
            await clear_plugin_llm_tools(plugin_id, timeout=2.0)
        except Exception as exc:
            logger.debug("Best-effort LLM tool cleanup after idle freeze failed for '{}': {}", plugin_id, exc)

        _emit_lifecycle_event(
            event_type="plugin_idle_frozen",
            plugin_id=plugin_id,
            data={"wake_at": final_decision.wake_at_iso} if final_decision.wake_at_iso else None,
        )
        return True

    def get_plugin_telemetry(
        self,
        plugin_id: str,
        plugin_meta: Mapping[str, Any],
        *,
        host: object | None = None,
        running: bool | None = None,
        policy_snapshot: TenantPolicySnapshot | None = None,
        autostart_pending_ids: frozenset[str] | None = None,
        autostart_store_readable: bool = True,
        denied_ids: set[str] | frozenset[str] | None = None,
    ) -> dict[str, Any]:
        """Build additive lazy-activation telemetry fields for runtime overview."""
        activation, idle_threshold = resolve_activation_config(
            plugin_id,
            plugin_meta,
            policy_snapshot=policy_snapshot,
            policy_store=self._policy_store,
        )
        is_running = (host is not None and _host_is_alive(host)) if running is None else bool(running)
        standby = (
            False
            if is_running
            else self.is_standby_for_meta(
                plugin_id,
                plugin_meta,
                autostart_pending_ids=autostart_pending_ids,
                autostart_store_readable=autostart_store_readable,
                denied_ids=denied_ids,
                policy_snapshot=policy_snapshot,
            )
        )
        idle_secs: float | None = None
        if is_running and callable(getattr(host, "idle_seconds", None)):
            try:
                idle_secs = round(float(host.idle_seconds()), 2)  # type: ignore[union-attr]
            except Exception:
                idle_secs = None
        wake_rec, last_veto, freeze_count, wake_count, manual_stop = (
            self._registry.get_lazy_telemetry_fields(plugin_id)
        )
        blocked_reasons = (
            list(detect_standby_blocking_capabilities(plugin_id, plugin_meta))
            if activation == "on_demand"
            else []
        )
        return {
            "activation_mode": activation,
            "idle_freeze_seconds": idle_threshold,
            "standby": standby,
            "standby_blocked_reasons": blocked_reasons,
            "manually_stopped": manual_stop,
            "idle_seconds": idle_secs,
            "next_wake_at": wake_rec.wake_at_iso if wake_rec is not None else None,
            "last_freeze_veto": last_veto,
            "idle_freeze_count": freeze_count,
            "wake_count": wake_count,
        }


lazy_activation_service = LazyActivationService()


def get_lazy_activation_service() -> LazyActivationService:
    """Return the process-wide ``LazyActivationService`` singleton."""
    return lazy_activation_service


__all__ = [
    "CanFreezeDecision",
    "DEFAULT_CAN_FREEZE_TIMEOUT_SECONDS",
    "DEFAULT_SWEEP_INTERVAL_SECONDS",
    "DEFAULT_WAKE_TIMEOUT_SECONDS",
    "LazyActivationService",
    "get_lazy_activation_service",
    "has_static_entries_preview",
    "is_lazy_standby_eligible",
    "lazy_activation_service",
    "normalize_can_freeze_decision",
    "parse_wake_at_iso",
    "resolve_activation_config",
    "resolve_wake_headroom_seconds",
]
