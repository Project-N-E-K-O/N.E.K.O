from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from plugin._types.errors import ErrorCode
from plugin._types.exceptions import (
    HostFreezingError,
    RUNS_PASSTHROUGH_ERROR_CODES,
    PluginError,
)
from plugin.core.rpc import RpcRemoteError, remote_error_details
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.utils.time_utils import now_iso
from plugin.core.responses import fail, is_envelope, ok
from plugin.sdk.shared.core.entry_runtime import resolve_entry_timeout
from plugin.settings import PLUGIN_EXECUTION_TIMEOUT

logger = get_logger("server.runs.trigger")
_TIMEOUT_UNSET = object()
_REDACTED_ARG_VALUE = "<redacted>"
_SENSITIVE_ARG_NAMES = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "sessdata",
        "bili_jct",
        "buvid3",
        "dedeuserid",
        "ac_time_value",
        "authorization",
        "api_key",
        "document_text",
    }
)
_SENSITIVE_ARG_SUFFIXES = (
    "_password",
    "_passwd",
    "_secret",
    "_token",
    "_cookie",
    "_credential",
    "_api_key",
)


class TriggerResult(BaseModel):
    success: bool
    plugin_id: str
    entry_id: str
    args: dict[str, object] = Field(default_factory=dict)
    plugin_response: object = None
    received_at: str = ""


def _normalize_timeout_value(value: object) -> float | None | object:
    if value is _TIMEOUT_UNSET:
        return _TIMEOUT_UNSET
    if value is None:
        return None
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return _TIMEOUT_UNSET
    return timeout if timeout > 0 else None


@runtime_checkable
class HostHealthContract(Protocol):
    alive: bool
    status: object
    pid: object
    exitcode: object


@runtime_checkable
class TriggerHostContract(Protocol):
    async def trigger(
        self, entry_id: str, args: dict[str, object], timeout: float | None
    ) -> object: ...

    def health_check(self) -> HostHealthContract: ...


def _write_only_fields_from_schema(schema: object) -> set[str]:
    if not isinstance(schema, Mapping):
        return set()
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return set()
    return {
        str(name)
        for name, definition in properties.items()
        if isinstance(definition, Mapping)
        and (
            definition.get("writeOnly") is True
            or definition.get("x-sensitive") is True
        )
    }


def _has_known_input_schema_properties(schema: object) -> bool:
    """Return True when ``schema`` is a JSON-Schema mapping with a concrete ``properties`` object."""
    return isinstance(schema, Mapping) and isinstance(schema.get("properties"), Mapping)


def _entry_write_only_arguments(plugin_id: str, entry_id: str) -> set[str] | None:
    """Resolve JSON-Schema fields that must not be copied into run events.

    Returns ``None`` when neither a live handler nor a concrete static preview
    schema (with a ``properties`` mapping) is available, so callers fail closed
    instead of storing unredacted arguments for unknown schemas.
    """
    try:
        handlers_snapshot = state.get_event_handlers_snapshot_cached(timeout=1.0)
    except (RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError):
        return None
    if not isinstance(handlers_snapshot, Mapping):
        return None

    prefix_dot = f"{plugin_id}."
    prefix_colon = f"{plugin_id}:plugin_entry:"
    for event_key_obj, handler_obj in handlers_snapshot.items():
        if not isinstance(event_key_obj, str):
            continue
        if not (
            event_key_obj.startswith(prefix_dot)
            or event_key_obj.startswith(prefix_colon)
        ):
            continue
        meta = getattr(handler_obj, "meta", None)
        if getattr(meta, "event_type", None) != "plugin_entry":
            continue
        if getattr(meta, "id", None) != entry_id:
            continue
        return _write_only_fields_from_schema(getattr(meta, "input_schema", None))

    # Standby/stopped plugins have no live handlers yet; fall back to static
    # entries_preview only when the preview carries a concrete property schema
    # (PLACEHOLDER_INPUT_SCHEMA omits ``properties`` and must fail closed).
    try:
        plugins_snapshot = state.get_plugins_snapshot_cached(timeout=1.0)
        plugin_meta = (
            plugins_snapshot.get(plugin_id)
            if isinstance(plugins_snapshot, Mapping)
            else None
        )
        preview = (
            plugin_meta.get("entries_preview")
            if isinstance(plugin_meta, Mapping)
            else None
        )
        if isinstance(preview, list):
            for item in preview:
                if isinstance(item, Mapping) and item.get("id") == entry_id:
                    schema = item.get("input_schema")
                    if _has_known_input_schema_properties(schema):
                        return _write_only_fields_from_schema(schema)
                    return None
    except (RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError):
        return None
    return None


def _argument_name_is_sensitive(name: object) -> bool:
    normalized = str(name or "").strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_ARG_NAMES or normalized.endswith(
        _SENSITIVE_ARG_SUFFIXES
    )


def _redact_trigger_args(
    *,
    plugin_id: str,
    entry_id: str,
    args: Mapping[str, object],
) -> dict[str, object]:
    """Return a copy safe for event records while leaving execution args intact."""
    if not isinstance(args, Mapping):
        return {}
    write_only = _entry_write_only_arguments(plugin_id, entry_id)
    if write_only is None:
        return {str(key): _REDACTED_ARG_VALUE for key in args}

    def redact_value(value: object) -> object:
        if isinstance(value, Mapping):
            return {
                str(key): (
                    _REDACTED_ARG_VALUE
                    if str(key) in write_only or _argument_name_is_sensitive(key)
                    else redact_value(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [redact_value(item) for item in value]
        if isinstance(value, tuple):
            return [redact_value(item) for item in value]
        return value

    redacted = redact_value(args)
    return redacted if isinstance(redacted, dict) else {}


def _enqueue_trigger_event(event: Mapping[str, object]) -> None:
    normalized = dict(event)
    trace_id_obj = normalized.get("trace_id")
    trace_id = (
        trace_id_obj
        if isinstance(trace_id_obj, str) and trace_id_obj
        else str(uuid.uuid4())
    )
    normalized["trace_id"] = trace_id

    event_id_obj = normalized.get("event_id")
    if not isinstance(event_id_obj, str) or not event_id_obj:
        normalized["event_id"] = trace_id

    received_at_obj = normalized.get("received_at")
    if not isinstance(received_at_obj, str) or not received_at_obj:
        normalized["received_at"] = now_iso()

    event_queue = state.event_queue
    try:
        event_queue.put_nowait(normalized)
    except asyncio.QueueFull:
        try:
            event_queue.get_nowait()
            event_queue.put_nowait(normalized)
        except (asyncio.QueueEmpty, RuntimeError, AttributeError):
            logger.debug("event queue overflow during trigger event enqueue")
    except (RuntimeError, AttributeError):
        logger.debug("event queue unavailable during trigger event enqueue")

    try:
        state.append_event_record(normalized)
    except (RuntimeError, ValueError, TypeError, AttributeError):
        logger.debug("failed to append trigger event record")


def _resolve_host(
    plugin_id: str,
    trace_id: str,
    *,
    force_refresh: bool = False,
) -> tuple[TriggerHostContract | None, dict[str, object] | None]:
    try:
        plugins_snapshot = state.get_plugins_snapshot_cached(timeout=1.0, force=force_refresh)
        hosts_snapshot = state.get_plugin_hosts_snapshot_cached(timeout=1.0, force=force_refresh)
    except (
        RuntimeError,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ) as exc:
        logger.warning(
            "failed to get host snapshots for plugin {}: err_type={}, err={}",
            plugin_id,
            type(exc).__name__,
            str(exc),
        )
        return None, fail(
            ErrorCode.NOT_READY,
            "System is busy, please retry",
            details={"hint": "State snapshots unavailable"},
            retriable=True,
            trace_id=trace_id,
        )
    if not isinstance(plugins_snapshot, Mapping) or not isinstance(
        hosts_snapshot, Mapping
    ):
        logger.warning(
            "invalid snapshot shape for plugin {}: plugins_type={}, hosts_type={}",
            plugin_id,
            type(plugins_snapshot).__name__,
            type(hosts_snapshot).__name__,
        )
        return None, fail(
            ErrorCode.NOT_READY,
            "System is busy, please retry",
            details={"hint": "State snapshots invalid"},
            retriable=True,
            trace_id=trace_id,
        )

    host_obj = hosts_snapshot.get(plugin_id)
    if not isinstance(host_obj, TriggerHostContract):
        plugin_registered = plugin_id in plugins_snapshot
        running_plugins = [key for key in hosts_snapshot.keys() if isinstance(key, str)]
        if plugin_registered:
            return None, fail(
                ErrorCode.NOT_READY,
                f"Plugin '{plugin_id}' is registered but not running",
                details={
                    "hint": f"Start the plugin via POST /plugin/{plugin_id}/start",
                    "running_plugins": running_plugins,
                },
                retriable=True,
                trace_id=trace_id,
            )
        known_plugins = [key for key in plugins_snapshot.keys() if isinstance(key, str)]
        return None, fail(
            ErrorCode.NOT_FOUND,
            f"Plugin '{plugin_id}' is not found/registered",
            details={"known_plugins": known_plugins},
            trace_id=trace_id,
        )

    try:
        health = host_obj.health_check()
    except (
        RuntimeError,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ) as exc:
        logger.warning(
            "health check failed for plugin {}: err_type={}, err={}",
            plugin_id,
            type(exc).__name__,
            str(exc),
        )
        return None, fail(
            ErrorCode.NOT_READY,
            f"Plugin '{plugin_id}' health check failed",
            details={"error": str(exc)},
            retriable=True,
            trace_id=trace_id,
        )

    alive_obj = getattr(health, "alive", None)
    status_obj = getattr(health, "status", None)
    pid_obj = getattr(health, "pid", None)
    exitcode_obj = getattr(health, "exitcode", None)

    if alive_obj is None:
        return None, fail(
            ErrorCode.NOT_READY,
            f"Plugin '{plugin_id}' health payload is invalid",
            details={"hint": "health_check contract mismatch"},
            retriable=True,
            trace_id=trace_id,
        )

    try:
        alive = bool(alive_obj)
    except (RuntimeError, ValueError, TypeError):
        return None, fail(
            ErrorCode.NOT_READY,
            f"Plugin '{plugin_id}' health payload is invalid",
            details={"hint": "health_check contract mismatch"},
            retriable=True,
            trace_id=trace_id,
        )

    if not alive:
        return None, fail(
            ErrorCode.NOT_READY,
            f"Plugin '{plugin_id}' process is not alive",
            details={
                "status": status_obj,
                "pid": pid_obj,
                "exitcode": exitcode_obj,
            },
            retriable=True,
            trace_id=trace_id,
        )

    return host_obj, None


def _preview_timeout_mapping(mapping: object) -> dict[str, object] | None:
    if not isinstance(mapping, Mapping):
        return None
    raw_timeout = mapping.get("timeout")
    if isinstance(raw_timeout, bool):
        return None
    return {"timeout": raw_timeout}


def resolve_entry_execution_timeout(
    plugin_id: str,
    entry_id: str,
    default_timeout: float | None,
) -> float | None:
    """Resolve per-entry timeout from live handlers or static ``entries_preview``."""
    resolved_timeout: float | None = default_timeout
    found_handler = False
    try:
        handlers_snapshot = state.get_event_handlers_snapshot_cached(timeout=1.0)
        prefix_dot = f"{plugin_id}."
        prefix_colon = f"{plugin_id}:plugin_entry:"
        for event_key_obj, handler_obj in handlers_snapshot.items():
            if not isinstance(event_key_obj, str):
                continue
            if not (
                event_key_obj.startswith(prefix_dot)
                or event_key_obj.startswith(prefix_colon)
            ):
                continue
            meta = getattr(handler_obj, "meta", None)
            if getattr(meta, "event_type", None) != "plugin_entry":
                continue
            if getattr(meta, "id", None) != entry_id:
                continue
            resolved_timeout = resolve_entry_timeout(meta, resolved_timeout)
            found_handler = True
            break
        if not found_handler:
            plugins_snapshot = state.get_plugins_snapshot_cached(timeout=1.0)
            plugin_meta = plugins_snapshot.get(plugin_id) if isinstance(plugins_snapshot, Mapping) else None
            preview = plugin_meta.get("entries_preview") if isinstance(plugin_meta, Mapping) else None
            if isinstance(preview, list):
                for item in preview:
                    if not isinstance(item, Mapping) or item.get("id") != entry_id:
                        continue
                    raw_direct = item.get("timeout")
                    preview_meta = SimpleNamespace(
                        timeout=None if isinstance(raw_direct, bool) else raw_direct,
                        extra=_preview_timeout_mapping(item.get("extra")),
                        metadata=_preview_timeout_mapping(item.get("metadata")),
                    )
                    resolved_timeout = resolve_entry_timeout(preview_meta, resolved_timeout)
                    break
    except (
        RuntimeError,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ) as exc:
        logger.debug(
            "failed to resolve per-entry timeout for plugin {} entry {}: err_type={}, err={}",
            plugin_id,
            entry_id,
            type(exc).__name__,
            str(exc),
        )
    return resolved_timeout


async def _execute_trigger(
    *,
    host: TriggerHostContract,
    plugin_id: str,
    entry_id: str,
    args: dict[str, object],
    trace_id: str,
) -> object:
    resolved_timeout = resolve_entry_execution_timeout(
        plugin_id,
        entry_id,
        PLUGIN_EXECUTION_TIMEOUT,
    )

    try:
        ctx_obj = args.get("_ctx")
        if isinstance(ctx_obj, Mapping):
            requested_timeout = _normalize_timeout_value(
                ctx_obj.get("entry_timeout", _TIMEOUT_UNSET),
            )
            if requested_timeout is not _TIMEOUT_UNSET:
                resolved_timeout = requested_timeout
    except Exception:
        logger.debug("failed to read requested entry timeout from _ctx", exc_info=True)

    try:
        response = await host.trigger(entry_id, args, timeout=resolved_timeout)
        logger.debug(
            "plugin trigger response received: plugin_id={}, entry_id={}",
            plugin_id,
            entry_id,
        )
        return response
    except HostFreezingError:
        raise
    except (TimeoutError, asyncio.TimeoutError):
        return fail(
            ErrorCode.TIMEOUT,
            "Plugin execution timed out",
            details={
                "plugin_id": plugin_id,
                "entry_id": entry_id,
                "timeout": resolved_timeout,
            },
            retriable=True,
            trace_id=trace_id,
        )
    except PluginError as exc:
        cause = exc.__cause__
        if isinstance(cause, RpcRemoteError) and cause.code in RUNS_PASSTHROUGH_ERROR_CODES:
            return fail(
                cause.code,
                str(exc),
                details={
                    **remote_error_details(exc),
                    "plugin_id": plugin_id,
                    "entry_id": entry_id,
                    "event_id": entry_id,
                    "type": type(exc).__name__,
                },
                trace_id=trace_id,
            )
        if isinstance(cause, RpcRemoteError) and cause.code in ("CANCELLED", "CANCELED", "CANCELLED_BY_USER"):
            return fail(
                "CANCELLED",
                str(exc),
                details={
                    "plugin_id": plugin_id,
                    "entry_id": entry_id,
                    "type": type(exc).__name__,
                },
                trace_id=trace_id,
            )
        return fail(
            ErrorCode.INTERNAL,
            str(exc),
            details={
                "plugin_id": plugin_id,
                "entry_id": entry_id,
                "type": type(exc).__name__,
            },
            trace_id=trace_id,
        )
    except (ConnectionError, OSError) as exc:
        return fail(
            ErrorCode.NOT_READY,
            "Communication error with plugin",
            details={
                "plugin_id": plugin_id,
                "entry_id": entry_id,
                "type": type(exc).__name__,
            },
            retriable=True,
            trace_id=trace_id,
        )
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        return fail(
            ErrorCode.VALIDATION_ERROR,
            "Invalid request parameters",
            details={
                "plugin_id": plugin_id,
                "entry_id": entry_id,
                "type": type(exc).__name__,
            },
            trace_id=trace_id,
        )
    except RuntimeError as exc:
        return fail(
            ErrorCode.INTERNAL,
            "An internal error occurred",
            details={
                "plugin_id": plugin_id,
                "entry_id": entry_id,
                "type": type(exc).__name__,
            },
            trace_id=trace_id,
        )


def _normalize_plugin_response(
    plugin_response: object, trace_id: str
) -> dict[str, object]:
    if not is_envelope(plugin_response):
        if isinstance(plugin_response, Mapping):
            return ok(data=dict(plugin_response), trace_id=trace_id)
        if plugin_response is None:
            return ok(trace_id=trace_id)
        return ok(data=plugin_response, trace_id=trace_id)

    if not isinstance(plugin_response, Mapping):
        return ok(trace_id=trace_id)

    normalized_response = dict(plugin_response)
    trace_id_obj = normalized_response.get("trace_id")
    if not isinstance(trace_id_obj, str) or not trace_id_obj:
        normalized_response["trace_id"] = trace_id
    return normalized_response


def _notify_host_resolved(
    callback: Callable[[TriggerHostContract | None], None] | None,
    host: TriggerHostContract | None,
) -> None:
    """Invoke optional host-binding hook for run-scoped cancellation tracking."""
    if callback is not None:
        callback(host)


async def trigger_plugin(
    *,
    plugin_id: str,
    entry_id: str,
    args: dict[str, object],
    task_id: str | None = None,
    client_host: str | None = None,
    on_host_resolved: Callable[[TriggerHostContract | None], None] | None = None,
) -> TriggerResult:
    """Resolve the target plugin host (waking standby if needed) and invoke ``entry_id``.

    When ``on_host_resolved`` is supplied (e.g. by ``plugin.runs.manager``), it
    is called with the concrete execution host immediately before dispatch,
    cleared with ``None`` if ``HostFreezingError`` rejects admission, and called
    again with ``woken_host`` before retrying after wake/abort recovery. The
    callback runs outside ``HostFreezingError`` handling so callers may raise an
    exception (such as a pre-dispatch cancel sentinel) to abort execution before
    ``_execute_trigger`` invokes the plugin host.
    """
    trace_id = str(uuid.uuid4())
    received_at = now_iso()

    async def _wake_standby_and_resolve() -> tuple[TriggerHostContract | None, dict[str, object] | None]:
        from plugin.server.application.runtime.lazy_activation_service import (
            get_lazy_activation_service,
        )

        lazy_service = get_lazy_activation_service()
        if not await asyncio.to_thread(
            lazy_service.is_standby_sync,
            plugin_id,
            allow_freezing_host=True,
        ):
            return None, None
        try:
            await lazy_service.ensure_awake(plugin_id, reason="trigger")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Failed to wake standby plugin '{}' for entry '{}': {}",
                plugin_id,
                entry_id,
                exc,
            )
            return None, fail(
                ErrorCode.NOT_READY,
                f"Failed to wake standby plugin '{plugin_id}': {exc}",
                details={"wake_error": str(exc) or type(exc).__name__},
                retriable=True,
                trace_id=trace_id,
            )
        # Invalidate handler/plugin snapshot caches so redaction and timeout
        # resolution immediately observe the freshly started plugin's live schema.
        try:
            state.invalidate_snapshot_cache("handlers")
            state.invalidate_snapshot_cache("plugins")
        except (RuntimeError, AttributeError):
            pass
        return _resolve_host(plugin_id, trace_id, force_refresh=True)

    # Wake standby/freezing plugins before redacting and recording the trigger
    # event so live ``writeOnly`` / ``x-sensitive`` schemas are applied before
    # any bus/event record becomes readable.
    host, resolve_error = _resolve_host(plugin_id, trace_id)
    if resolve_error is not None:
        top_code = resolve_error.get("code") if isinstance(resolve_error, Mapping) else None
        err_obj = resolve_error.get("error") if isinstance(resolve_error, Mapping) else None
        err_code = err_obj.get("code") if isinstance(err_obj, Mapping) else None
        if top_code == ErrorCode.NOT_READY.value or err_code == ErrorCode.NOT_READY.name:
            woken_host, woken_err = await _wake_standby_and_resolve()
            if woken_host is not None or woken_err is not None:
                host, resolve_error = woken_host, woken_err
    elif bool(getattr(host, "is_freezing", False)):
        woken_host, woken_err = await _wake_standby_and_resolve()
        if woken_host is not None or woken_err is not None:
            host, resolve_error = woken_host, woken_err
        else:
            live_host, live_err = _resolve_host(plugin_id, trace_id, force_refresh=True)
            if live_host is not None and not bool(getattr(live_host, "is_freezing", False)):
                host, resolve_error = live_host, None
            else:
                host, resolve_error = None, live_err or fail(
                    ErrorCode.NOT_READY,
                    f"Plugin '{plugin_id}' is freezing into standby; please retry",
                    retriable=True,
                    trace_id=trace_id,
                )

    redacted_args = _redact_trigger_args(
        plugin_id=plugin_id,
        entry_id=entry_id,
        args=args,
    )

    _enqueue_trigger_event(
        {
            "type": "plugin_triggered",
            "plugin_id": plugin_id,
            "entry_id": entry_id,
            "args": redacted_args,
            "task_id": task_id,
            "client": client_host,
            "received_at": received_at,
            "trace_id": trace_id,
        }
    )

    if resolve_error is not None:
        return TriggerResult(
            success=False,
            plugin_id=plugin_id,
            entry_id=entry_id,
            args=redacted_args,
            plugin_response=resolve_error,
            received_at=received_at,
        )

    _notify_host_resolved(on_host_resolved, host)
    try:
        response = await _execute_trigger(
            host=host,
            plugin_id=plugin_id,
            entry_id=entry_id,
            args=args,
            trace_id=trace_id,
        )
    except HostFreezingError:
        # Host closed trigger admission for an in-flight idle freeze: clear the
        # rejected host binding before waiting for freeze completion and wake
        # cleanly behind the serialized lock, or reuse the live host if the
        # freeze was aborted.
        _notify_host_resolved(on_host_resolved, None)
        woken_host, woken_err = await _wake_standby_and_resolve()
        if woken_host is None and woken_err is None:
            live_host, _live_err = _resolve_host(plugin_id, trace_id, force_refresh=True)
            if live_host is not None and not bool(getattr(live_host, "is_freezing", False)):
                woken_host = live_host
        if woken_host is None:
            return TriggerResult(
                success=False,
                plugin_id=plugin_id,
                entry_id=entry_id,
                args=redacted_args,
                plugin_response=woken_err
                or fail(
                    ErrorCode.NOT_READY,
                    f"Plugin '{plugin_id}' is freezing into standby; please retry",
                    retriable=True,
                    trace_id=trace_id,
                ),
                received_at=received_at,
            )
        _notify_host_resolved(on_host_resolved, woken_host)
        try:
            response = await _execute_trigger(
                host=woken_host,
                plugin_id=plugin_id,
                entry_id=entry_id,
                args=args,
                trace_id=trace_id,
            )
        except HostFreezingError:
            _notify_host_resolved(on_host_resolved, None)
            return TriggerResult(
                success=False,
                plugin_id=plugin_id,
                entry_id=entry_id,
                args=redacted_args,
                plugin_response=fail(
                    ErrorCode.NOT_READY,
                    f"Plugin '{plugin_id}' is freezing into standby; please retry",
                    retriable=True,
                    trace_id=trace_id,
                ),
                received_at=received_at,
            )
    normalized_response = _normalize_plugin_response(response, trace_id)
    return TriggerResult(
        success=bool(normalized_response.get("success")),
        plugin_id=plugin_id,
        entry_id=entry_id,
        args=redacted_args,
        plugin_response=normalized_response,
        received_at=received_at,
    )
