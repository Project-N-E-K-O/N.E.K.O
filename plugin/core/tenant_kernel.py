"""Shared single-tenant plugin execution and command-dispatch kernel.

Used by both the dedicated single-plugin process runner
(:mod:`plugin.core.child_runner`, 1 tenant) and the multi-tenant shared
extension host worker (:mod:`plugin.core.shared_worker`, N tenants) so
``PluginContext`` assembly, Host-SSoT startup config application, freeze state
restoration, ``EntryExecutor`` wiring, UI context/action serialization, and
``CH_CMD`` dispatch stay defined in one place.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import inspect
import json
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from plugin._types.events import EVENT_META_ATTR
from plugin.core.bus.types import dispatch_bus_change
from plugin.core._async_bridge import AsyncBridgeEvent
from plugin.core.child_settings import (
    STARTUP_RESULT_REQ_ID,
    get_plugin_trigger_timeout,
)
from plugin.core.config_fingerprint import fingerprint_config
from plugin.core.entry_executor import EntryExecutor, execute_entry_command
from plugin.core.json_sanitize import sanitize_json_value
from plugin.core.rpc import request_deadline
from plugin.core.zmq_transport import CH_CMD, CH_RESP
from plugin.sdk import PERSIST_ATTR
from plugin.sdk.plugin.ui import UI_ACTION_META_ATTR, UI_CONTEXT_META_ATTR
from plugin.sdk.shared.core.call_chain_view import call_chain_scope
from plugin.sdk.shared.core.finish import normalize_structured_data
from plugin.sdk.shared.core.result_contract import model_schema_from_type
from plugin.sdk.shared.permissions.runtime import PERMISSIONS_UPDATE

# Minimum provider budget matching child_runner._UI_CONTEXT_MIN_SENSIBLE_BUDGET (1 ms).
UI_CONTEXT_MIN_SENSIBLE_BUDGET = 0.001


def build_plugin_context(
    *,
    plugin_context_cls: type[Any],
    plugin_id: str,
    logger: Any,
    config_path: Any,
    status_sender: Any,
    message_sender: Any,
    comm_sender: Any,
    child_transport: Any,
    launch_permissions: Any,
    model_gateway_options: dict[str, Any] | None = None,
    service_options: dict[str, Any] | None = None,
) -> Any:
    """Construct and initialize a ``PluginContext`` and scrub launch credentials."""
    ctx = plugin_context_cls(
        plugin_id=plugin_id,
        logger=logger,
        config_path=config_path,
        status_queue=status_sender,
        message_queue=message_sender,
        _plugin_comm_queue=comm_sender,
        _image_transport=child_transport,
        _video_transport=child_transport,
        _entry_map=None,
        _instance=None,
        _model_gateway_base_url=str((model_gateway_options or {}).get("base_url") or ""),
        _model_gateway_token=str((model_gateway_options or {}).get("token") or ""),
        _service_enabled=bool((service_options or {}).get("enabled", False)),
        _service_websocket=bool((service_options or {}).get("websocket", False)),
        _service_token=str((service_options or {}).get("token") or ""),
        _service_host_base_url=str((service_options or {}).get("host_base_url") or ""),
        _service_public_path=str((service_options or {}).get("public_path") or ""),
        _service_permission_checks_disabled=bool(
            (service_options or {}).get("permission_checks_disabled", False)
        ),
    )
    if model_gateway_options is not None:
        model_gateway_options.clear()
    if service_options is not None:
        service_options.clear()
    ctx._permissions = launch_permissions
    ctx._downlink_ready = AsyncBridgeEvent()
    return ctx


def apply_startup_config_snapshot(
    ctx: Any,
    startup_options: Mapping[str, Any] | None,
    *,
    require_snapshot: bool = False,
) -> tuple[dict[str, Any], str | None]:
    """Install the Host-SSoT startup config snapshot on ``ctx`` before ``cls(ctx)``."""
    opts = startup_options or {}
    initial_config = opts.get("initial_config")
    initial_config_rev = opts.get("initial_config_rev")
    initial_config_fp = opts.get("initial_config_fingerprint")
    startup_config_fingerprint: str | None = (
        initial_config_fp
        if isinstance(initial_config_fp, str) and initial_config_fp
        else None
    )
    if not isinstance(initial_config, Mapping):
        if require_snapshot:
            raise ValueError("Host-SSoT initial_config snapshot is required")
        return {}, startup_config_fingerprint

    effective_cfg = copy.deepcopy(dict(initial_config))
    rev = (
        int(initial_config_rev)
        if isinstance(initial_config_rev, int)
        and not isinstance(initial_config_rev, bool)
        and initial_config_rev > 0
        else 1
    )
    apply_snapshot = getattr(ctx, "_apply_config_snapshot", None)
    if callable(apply_snapshot):
        apply_snapshot(
            effective_cfg,
            config_rev=rev,
            allow_equal_rev=True,
            notify=False,
        )
    else:
        ctx._effective_config = copy.deepcopy(effective_cfg)
        ctx._config_rev = rev
    if startup_config_fingerprint is None:
        startup_config_fingerprint = fingerprint_config(effective_cfg)
    return effective_cfg, startup_config_fingerprint


async def restore_frozen_plugin_state(
    instance: Any,
    ctx: Any,
    freezable_keys: list[str],
    *,
    logger: Any,
    log_prefix: str = "[Plugin Process]",
) -> bool:
    """Restore saved freeze checkpoint state into ``instance`` and set ``ctx._restored_from_freeze``."""
    ctx._restored_from_freeze = False
    if not freezable_keys:
        return False
    state_persistence = getattr(instance, "_state_persistence", None) or getattr(
        instance, "_freeze_checkpoint", None
    )
    if state_persistence is None:
        return False

    def _unwrap(op_name: str, result_obj: object) -> object:
        is_ok = getattr(result_obj, "is_ok", None)
        if callable(is_ok):
            if is_ok():
                return getattr(result_obj, "value", None)
            error_obj = getattr(result_obj, "error", None)
            logger.warning("{} State persistence {} failed: {}", log_prefix, op_name, error_obj)
            raise RuntimeError(f"state persistence {op_name} failed: {error_obj}")
        return result_obj

    try:
        has_saved_raw = await state_persistence.has_saved_state()
        if bool(_unwrap("has_saved_state", has_saved_raw)):
            logger.debug("{} Restoring saved state...", log_prefix)
            loaded_raw = await state_persistence.load(instance)
            if bool(_unwrap("load", loaded_raw)):
                # State has already been mutated into instance; keep _restored_from_freeze=True
                # so the unfreeze hook still runs even if checkpoint deletion fails.
                ctx._restored_from_freeze = True
                try:
                    cleared_raw = await state_persistence.clear()
                    if not bool(_unwrap("clear", cleared_raw)):
                        logger.warning(
                            "{} Restored saved freeze state, but clearing the checkpoint "
                            "returned a falsy result; checkpoint may remain on disk",
                            log_prefix,
                        )
                except Exception as clear_exc:
                    logger.warning(
                        "{} Restored saved freeze state, but clearing the checkpoint "
                        "failed ({}); checkpoint may remain on disk",
                        log_prefix,
                        clear_exc,
                    )
                return True
    except Exception as exc:
        logger.warning("{} Failed to restore saved state: {}", log_prefix, exc)
    return False


def make_should_persist_fn(
    freezable_keys: list[str],
    persist_mode: str,
) -> Callable[[Any], bool]:
    """Build the per-entry state persistence predicate."""

    def _should_persist(method: Any) -> bool:
        if not freezable_keys or persist_mode == "off":
            return False
        method_persist = getattr(method, PERSIST_ATTR, None)
        if method_persist is not None:
            return bool(method_persist)
        return persist_mode == "auto"

    return _should_persist


def get_wrapped_meta_attr(member: Any, attr_name: str) -> dict[str, Any] | None:
    """Unwrap bound methods / decorator chains to read UI metadata dicts."""
    candidates: list[Any] = [member]
    if hasattr(member, "__func__"):
        candidates.append(member.__func__)
    current = getattr(member, "__wrapped__", None)
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        candidates.append(current)
        if hasattr(current, "__func__"):
            candidates.append(current.__func__)
        current = getattr(current, "__wrapped__", None)
    for candidate in candidates:
        meta = getattr(candidate, attr_name, None)
        if isinstance(meta, dict):
            return dict(meta)
    return None


def rebuild_ui_context_map(
    instance: Any,
    ui_context_map: dict[str, Any],
    *,
    iter_methods: Callable[[Any], Any],
) -> None:
    """Populate ``ui_context_map`` from ``@ui.context`` decorated methods on ``instance``."""
    ui_context_map.clear()
    for _name, member in iter_methods(instance):
        meta = get_wrapped_meta_attr(member, UI_CONTEXT_META_ATTR)
        if not meta:
            continue
        context_id = str(meta.get("id") or "main").strip() or "main"
        ui_context_map[context_id] = member


def collect_ui_actions(
    entry_map: Mapping[str, Any],
    entry_meta_map: Mapping[str, Any],
    *,
    logger: Any,
) -> list[dict[str, Any]]:
    """Collect and JSON-normalize ``@ui.action`` authorization whitelist entries."""
    actions: list[dict[str, Any]] = []
    for entry_id, handler in entry_map.items():
        try:
            entry_meta = entry_meta_map.get(entry_id)
            if (getattr(entry_meta, "event_type", None) or "plugin_entry") != "plugin_entry":
                continue
            ui_meta = get_wrapped_meta_attr(handler, UI_ACTION_META_ATTR)
            if not ui_meta:
                continue
            action_id = str(ui_meta.get("id") or entry_id)
            raw_schema = getattr(entry_meta, "input_schema", None)
            actions.append(
                {
                    "id": action_id,
                    "entry_id": entry_id,
                    "label": ui_meta.get("label") or getattr(entry_meta, "name", entry_id),
                    "description": getattr(entry_meta, "description", ""),
                    "input_schema": dict(raw_schema) if isinstance(raw_schema, dict) else {},
                    "icon": ui_meta.get("icon"),
                    "tone": ui_meta.get("tone") or "default",
                    "group": ui_meta.get("group"),
                    "order": int(ui_meta.get("order") or 0),
                    "confirm": ui_meta.get("confirm") or False,
                    "refresh_context": bool(ui_meta.get("refresh_context", True)),
                }
            )
        except Exception:
            logger.exception("Skipping malformed UI action metadata for entry '{}'", entry_id)
    actions.sort(
        key=lambda item: (
            str(item.get("group") or ""),
            int(item.get("order") or 0),
            str(item.get("label") or item.get("id")),
        )
    )
    return json.loads(
        json.dumps(
            sanitize_json_value(normalize_structured_data(actions)),
            default=str,
            ensure_ascii=False,
            allow_nan=False,
        )
    )


def serialize_ui_context_result(result: Any) -> dict[str, Any]:
    """Normalize a ``@ui.context`` provider result to JSON-safe ``{state, state_schema}``."""
    schema: dict[str, Any] | None = None
    if callable(getattr(result, "model_dump", None)):
        data = normalize_structured_data(result)
        schema = model_schema_from_type(type(result))
    elif isinstance(result, (dict, list)):
        data = normalize_structured_data(result)
    else:
        data = {"value": normalize_structured_data(result)}
    data = json.loads(
        json.dumps(sanitize_json_value(data), default=str, ensure_ascii=False, allow_nan=False)
    )
    if schema is not None:
        schema = json.loads(
            json.dumps(sanitize_json_value(schema), default=str, ensure_ascii=False, allow_nan=False)
        )
    return {"state": data, "state_schema": schema}


def resolve_startup_config_fingerprint(
    ctx: Any,
    fallback_fingerprint: str | None = None,
) -> str | None:
    """Compute the effective configuration fingerprint currently active on ``ctx``."""
    current_cfg: dict[str, Any] | None = None
    get_copy = getattr(ctx, "get_effective_config_copy", None)
    if callable(get_copy):
        candidate = get_copy()
        if isinstance(candidate, Mapping):
            current_cfg = copy.deepcopy(dict(candidate))
    else:
        lock = getattr(ctx, "_config_lock", None)
        if lock is not None:
            with lock:
                eff = getattr(ctx, "_effective_config", None)
                if isinstance(eff, Mapping):
                    current_cfg = copy.deepcopy(dict(eff))
        else:
            eff = getattr(ctx, "_effective_config", None)
            if isinstance(eff, Mapping):
                current_cfg = copy.deepcopy(dict(eff))
    if current_cfg is not None:
        return fingerprint_config(current_cfg)
    return fallback_fingerprint


def build_startup_result_payload(
    ctx: Any,
    instance: Any,
    *,
    startup_error: str | None,
    fallback_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Build the standardized ``STARTUP_RESULT_REQ_ID`` reply envelope."""
    startup_success = startup_error is None
    startup_data: dict[str, Any] = {
        "status": "ready" if startup_success else "failed",
    }
    effective_fp = resolve_startup_config_fingerprint(ctx, fallback_fingerprint)
    if effective_fp:
        startup_data["config_fingerprint"] = effective_fp
    if startup_success and getattr(ctx, "_service_enabled", False):
        svc = instance.__dict__.get("service") if hasattr(instance, "__dict__") else None
        bound_port = getattr(svc, "local_port", None)
        if (
            isinstance(bound_port, int)
            and not isinstance(bound_port, bool)
            and 1 <= bound_port <= 65535
        ):
            startup_data["service_port"] = bound_port
    if startup_error is not None:
        startup_data["startup_error"] = startup_error
    return {
        "req_id": STARTUP_RESULT_REQ_ID,
        "success": startup_success,
        "data": startup_data,
        "error": startup_error,
    }


def iter_autostart_interval_timers(
    events_by_type: Mapping[str, Mapping[str, Any]],
) -> Iterator[tuple[str, Any, float]]:
    """Yield ``(event_id, handler, interval_seconds)`` for auto-starting interval timers."""
    timer_events = events_by_type.get("timer", {})
    for eid, fn in timer_events.items():
        meta = getattr(fn, EVENT_META_ATTR, None)
        if not meta or not getattr(meta, "auto_start", False):
            continue
        extra = getattr(meta, "extra", {}) or {}
        if extra.get("mode") == "interval":
            seconds = extra.get("seconds", 0)
            if seconds and seconds > 0:
                yield eid, fn, float(seconds)


def iter_autostart_custom_events(
    events_by_type: Mapping[str, Mapping[str, Any]],
) -> Iterator[tuple[str, str, Any]]:
    """Yield ``(event_type, event_id, handler)`` for auto-starting custom event handlers."""
    for event_type, events in events_by_type.items():
        if event_type in ("plugin_entry", "lifecycle", "message", "timer"):
            continue
        for eid, fn in events.items():
            meta = getattr(fn, EVENT_META_ATTR, None)
            if not meta or not getattr(meta, "auto_start", False):
                continue
            extra = getattr(meta, "extra", {}) or {}
            if extra.get("trigger_method", "auto") == "auto":
                yield event_type, eid, fn


def is_async_lifecycle_handler(fn: Any) -> bool:
    """Return True if *fn* is a coroutine function or callable with async ``__call__``."""
    return inspect.iscoroutinefunction(fn) or (
        callable(fn) and inspect.iscoroutinefunction(getattr(fn, "__call__", None))
    )


def ensure_async_lifecycle_handler(fn: Any, lifecycle_id: str) -> None:
    """Validate that a lifecycle hook is declared ``async def`` before invocation."""
    if not is_async_lifecycle_handler(fn):
        raise TypeError(f"Lifecycle handler '{lifecycle_id}' must be 'async def'")


class TenantCommandKernel:
    """Single-tenant ``CH_CMD`` / ``CH_RESP`` execution kernel shared by dedicated & shared modes."""

    def __init__(
        self,
        *,
        plugin_id: str,
        ctx: Any,
        instance: Any,
        logger: Any,
        res_sender: Any,
        entry_map: dict[str, Any],
        entry_meta_map: dict[str, Any],
        events_by_type: dict[str, dict[str, Any]],
        ui_context_map: dict[str, Any],
        freezable_keys: list[str],
        persist_mode: str,
        executor: EntryExecutor,
        run_tasks: dict[str, asyncio.Task[Any]],
        iter_methods: Callable[[Any], Any],
        ui_context_budget_fn: Callable[[Any], float],
        await_within_budget_fn: Callable[[Any, float], Awaitable[tuple[bool, Any]]],
        resolve_cancel_run_id_fn: Callable[[dict[str, Any]], str | None],
        resolve_trigger_task_key_fn: Callable[[dict[str, Any]], str],
        persist_state_fn: Callable[[Any, list[str], str], Awaitable[None]],
        run_with_downlink_fn: Callable[[Any, str], Awaitable[Any]],
        handle_config_update_fn: Callable[[dict[str, Any]], Awaitable[Any]],
        spawn_task_fn: Callable[[Awaitable[Any], str], asyncio.Task[Any]] | None = None,
        execution_scope_fn: Callable[[], AbstractContextManager[Any]] | None = None,
        sync_owner_scope_fn: Callable[[str], AbstractContextManager[Any]] | None = None,
        wrap_awaitable_fn: Callable[[Any, str], Any] | None = None,
        notify_receiver_ready_plugin_id: str | None = None,
        send_response_via_thread: bool = True,
        send_control_response_via_thread: bool | None = None,
        control_reply_executor: Any | None = None,
        log_prefix: str = "[Plugin Process]",
    ) -> None:
        self.plugin_id = plugin_id
        self.ctx = ctx
        self.instance = instance
        self.logger = logger
        self.res_sender = res_sender
        self.entry_map = entry_map
        self.entry_meta_map = entry_meta_map
        self.events_by_type = events_by_type
        self.ui_context_map = ui_context_map
        self.freezable_keys = freezable_keys
        self.persist_mode = persist_mode
        self.executor = executor
        self.run_tasks = run_tasks
        self._iter_methods = iter_methods
        self._ui_context_budget_fn = ui_context_budget_fn
        self._await_within_budget_fn = await_within_budget_fn
        self._resolve_cancel_run_id_fn = resolve_cancel_run_id_fn
        self._resolve_trigger_task_key_fn = resolve_trigger_task_key_fn
        self._persist_state_fn = persist_state_fn
        self._run_with_downlink_fn = run_with_downlink_fn
        self._handle_config_update_fn = handle_config_update_fn
        self._spawn_task_fn = spawn_task_fn
        self._execution_scope_fn = execution_scope_fn
        self._sync_owner_scope_fn = sync_owner_scope_fn
        self._wrap_awaitable_fn = wrap_awaitable_fn
        self._notify_receiver_ready_plugin_id = notify_receiver_ready_plugin_id
        self._send_response_via_thread = send_response_via_thread
        self._send_control_response_via_thread = (
            send_response_via_thread
            if send_control_response_via_thread is None
            else bool(send_control_response_via_thread)
        )
        self._control_reply_executor = control_reply_executor
        self._log_prefix = log_prefix
        self.unreported_exit_reason: str | None = None
        self.pending_rollback_future: Any | None = None
        self._sync_can_freeze_inflight = threading.Event()
        self._async_can_freeze_inflight = threading.Event()

    def _exec_scope(self) -> AbstractContextManager[Any]:
        return self._execution_scope_fn() if self._execution_scope_fn is not None else nullcontext()

    def _sync_scope(self, handler: str) -> AbstractContextManager[Any]:
        return (
            self._sync_owner_scope_fn(handler)
            if self._sync_owner_scope_fn is not None
            else nullcontext()
        )

    def _wrap_await(self, awaitable: Any, handler: str) -> Any:
        if self._wrap_awaitable_fn is not None:
            return self._wrap_awaitable_fn(awaitable, handler)
        return awaitable

    def _spawn(self, coro: Awaitable[Any], name: str) -> asyncio.Task[Any]:
        if self._spawn_task_fn is not None:
            return self._spawn_task_fn(coro, name)
        return asyncio.create_task(coro, name=name)

    async def _send_reply(
        self,
        payload: dict[str, Any],
        *,
        label: str,
        use_thread: bool | None = None,
        executor: Any | None = None,
    ) -> bool:
        via_thread = self._send_response_via_thread if use_thread is None else use_thread
        try:
            if via_thread:
                if executor is not None:
                    loop = asyncio.get_running_loop()
                    await loop.run_in_executor(
                        executor,
                        lambda: self.res_sender.put(payload, timeout=10.0),
                    )
                else:
                    await asyncio.to_thread(self.res_sender.put, payload, timeout=10.0)
            else:
                self.res_sender.put(payload, timeout=10.0)
            return True
        except Exception:
            self.logger.exception("Failed to send {} response for req_id={}", label, payload.get("req_id"))
            return False

    def rebuild_ui_context_map(self) -> None:
        rebuild_ui_context_map(
            self.instance,
            self.ui_context_map,
            iter_methods=self._iter_methods,
        )

    def collect_ui_actions(self) -> list[dict[str, Any]]:
        return collect_ui_actions(
            self.entry_map,
            self.entry_meta_map,
            logger=self.logger,
        )

    async def on_command_loop_start(self) -> None:
        """Invoke optional ``_on_command_loop_start`` hook and open the downlink gate."""
        with self._exec_scope():
            on_start = getattr(self.instance, "_on_command_loop_start", None)
            if callable(on_start):
                try:
                    with self.ctx._handler_scope("lifecycle.command_loop_start"):
                        with self._sync_scope("lifecycle.command_loop_start"):
                            res = on_start()
                        if inspect.isawaitable(res):
                            await self._wrap_await(res, "lifecycle.command_loop_start")
                except Exception:
                    self.logger.exception("{} _on_command_loop_start failed", self._log_prefix)

            try:
                self.ctx._downlink_ready.set()
                from plugin.core.bus.rev import notify_receiver_ready

                if self._notify_receiver_ready_plugin_id is not None:
                    notify_receiver_ready(plugin_id=self._notify_receiver_ready_plugin_id)
                else:
                    notify_receiver_ready()
            except Exception:
                self.logger.exception("{} failed to mark downlink ready", self._log_prefix)

    async def handle_entry_command(self, msg: dict[str, Any]) -> None:
        """Execute a ``TRIGGER`` or ``TRIGGER_CUSTOM`` command and send its reply."""
        entry_label = str(msg.get("event_id") or msg.get("entry_id") or "entry")
        self.logger.info(
            "{} {} entry={} req_id={}",
            self._log_prefix,
            msg.get("type"),
            entry_label,
            msg.get("req_id"),
        )
        with self._exec_scope():
            with call_chain_scope(self.plugin_id, msg.get("_call_chain")):
                ret = await self._wrap_await(
                    execute_entry_command(self.executor, msg),
                    f"entry.{entry_label}",
                )
        await self._send_reply(ret, label="entry")

    async def handle_ui_context(self, msg: dict[str, Any]) -> None:
        """Execute a ``UI_CONTEXT`` command with action-whitelist preservation."""
        req_id = msg.get("req_id", "unknown")
        context_id = str(msg.get("context_id") or "main")
        ret: dict[str, Any] = {"req_id": req_id, "success": False, "data": None, "error": None}
        actions: list[dict[str, Any]] = []
        context_payload: dict[str, Any] = {"state": {}, "state_schema": None}
        context_error: str | None = None
        try:
            with self._exec_scope():
                actions = self.collect_ui_actions()
                if context_id == "__chat_card__":
                    ret.update(success=True, data={"state": {}, "actions": actions})
                    return
                provider_budget = self._ui_context_budget_fn(msg.get("timeout"))
                deadline = request_deadline(msg, None)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    provider_budget = (
                        min(provider_budget, self._ui_context_budget_fn(remaining))
                        if remaining >= UI_CONTEXT_MIN_SENSIBLE_BUDGET
                        else 0.0
                    )
                provider = self.ui_context_map.get(context_id)
                if provider is None:
                    try:
                        self.rebuild_ui_context_map()
                    except Exception:
                        self.logger.exception("Failed to rebuild UI context map for '{}'", context_id)
                    provider = self.ui_context_map.get(context_id)

                if provider is None:
                    context_error = f"UI context '{context_id}' not found"
                    self.logger.warning(
                        "UI context '{}' not found; serving actions without state",
                        context_id,
                    )
                elif provider_budget <= 0.0:
                    self.logger.warning(
                        "UI context '{}' timed out before execution",
                        context_id,
                    )
                    context_error = f"UI context '{context_id}' timed out before execution"
                else:
                    try:
                        with self._sync_scope(f"ui_context.{context_id}"):
                            result = provider()
                        completed = True
                        if inspect.isawaitable(result):
                            completed, result = await self._await_within_budget_fn(
                                self._wrap_await(result, f"ui_context.{context_id}"),
                                provider_budget,
                            )
                        if completed:
                            context_payload = serialize_ui_context_result(result)
                        else:
                            self.logger.warning(
                                "UI context '{}' timed out after {}s",
                                context_id,
                                provider_budget,
                            )
                            context_error = (
                                f"UI context '{context_id}' timed out after {provider_budget}s"
                            )
                    except Exception as exc:
                        self.logger.exception("Failed to execute UI context '{}'", context_id)
                        context_error = str(exc) or type(exc).__name__

                ret["success"] = True
                ret["data"] = {
                    **context_payload,
                    "actions": actions,
                    "context_error": context_error,
                }
        except Exception as exc:
            self.logger.exception("Failed to build UI context '{}'", context_id)
            reason = str(exc) or type(exc).__name__
            if actions:
                ret["success"] = True
                ret["data"] = {
                    "state": {},
                    "state_schema": None,
                    "actions": actions,
                    "context_error": reason,
                }
            else:
                ret["error"] = reason
        finally:
            await self._send_reply(ret, label="UI context")

    async def dispatch_message(self, ch: str, msg: Any) -> bool:
        """Process one downlink frame. Returns ``False`` if the tenant loop should exit."""
        if ch == CH_RESP:
            if not self.ctx._dispatch_rpc_response(msg):
                self.logger.warning("Unknown plugin RPC response type")
            return True

        if ch != CH_CMD or not isinstance(msg, dict):
            return True
        msg_type = msg.get("type")
        if not msg_type:
            return True

        if msg_type == "STOP":
            return False

        if msg_type == "CANCEL_RUN":
            run_id = self._resolve_cancel_run_id_fn(msg)
            task = self.run_tasks.get(run_id) if run_id else None
            if task and not task.done():
                task.cancel()
                self.logger.info("{} Cancel sent for run_id={}", self._log_prefix, run_id)
            return True

        if msg_type == "CAN_FREEZE":
            req_id = msg.get("req_id", "unknown")
            raw_timeout = msg.get("timeout", 5.0)
            try:
                probe_timeout = max(0.2, min(float(raw_timeout), 30.0))
            except (TypeError, ValueError):
                probe_timeout = 5.0
            decision: dict[str, Any] = {
                "allow": True,
                "reason": None,
                "wake_at": None,
            }
            can_freeze_fn = self.events_by_type.get("lifecycle", {}).get("can_freeze")
            if can_freeze_fn is not None:
                try:
                    probe_deadline = time.monotonic() + probe_timeout
                    is_coro_fn = is_async_lifecycle_handler(can_freeze_fn)
                    if self._sync_can_freeze_inflight.is_set() or self._async_can_freeze_inflight.is_set():
                        decision["allow"] = False
                        decision["reason"] = "previous can_freeze probe is still running"
                        raw_res = None
                        probe_timed_out = True
                    elif is_coro_fn:
                        async def _run_async_can_freeze() -> Any:
                            self._async_can_freeze_inflight.set()
                            try:
                                with self._exec_scope():
                                    with self.ctx._handler_scope("lifecycle.can_freeze"):
                                        with self._sync_scope("lifecycle.can_freeze"):
                                            coro = can_freeze_fn()
                                        if inspect.isawaitable(coro):
                                            return await coro
                                        return coro
                            finally:
                                self._async_can_freeze_inflight.clear()

                        async def _bounded_async_probe() -> tuple[bool, Any]:
                            probe_task: asyncio.Task[Any] = asyncio.create_task(_run_async_can_freeze())
                            return await self._await_within_budget_fn(probe_task, probe_timeout)

                        completed, outcome = await self._run_with_downlink_fn(
                            _bounded_async_probe(), "lifecycle.can_freeze"
                        )
                        if not completed:
                            decision["allow"] = False
                            decision["reason"] = f"can_freeze timed out after {probe_timeout:g}s"
                            raw_res = None
                            probe_timed_out = True
                        else:
                            raw_res = outcome
                            probe_timed_out = False
                    else:
                        async def _run_sync_can_freeze() -> Any:
                            loop = asyncio.get_running_loop()
                            fut: asyncio.Future[Any] = loop.create_future()
                            copied_ctx = contextvars.copy_context()
                            self._sync_can_freeze_inflight.set()

                            def _worker() -> None:
                                try:
                                    def _call() -> Any:
                                        with self._exec_scope():
                                            with self.ctx._handler_scope("lifecycle.can_freeze"):
                                                return can_freeze_fn()

                                    try:
                                        val = copied_ctx.run(_call)
                                    finally:
                                        # Before the answer is handed over: the host may
                                        # probe again at once, and this thread may not get
                                        # to run in between. The hook itself is over.
                                        self._sync_can_freeze_inflight.clear()
                                except BaseException as exc:
                                    if not fut.done() and not loop.is_closed():
                                        try:
                                            loop.call_soon_threadsafe(
                                                lambda e=exc: None if fut.done() else fut.set_exception(e)
                                            )
                                        except RuntimeError:
                                            pass
                                else:
                                    if fut.done() or loop.is_closed():
                                        if inspect.iscoroutine(val):
                                            val.close()
                                    else:
                                        def _resolve(v: Any = val) -> None:
                                            if fut.done():
                                                if inspect.iscoroutine(v):
                                                    v.close()
                                            else:
                                                fut.set_result(v)

                                        try:
                                            loop.call_soon_threadsafe(_resolve)
                                        except RuntimeError:
                                            if inspect.iscoroutine(val):
                                                val.close()

                            try:
                                threading.Thread(
                                    target=_worker,
                                    name=f"can-freeze-{self.plugin_id}",
                                    daemon=True,
                                ).start()
                            except BaseException:
                                self._sync_can_freeze_inflight.clear()
                                raise
                            return await fut

                        async def _bounded_sync_probe() -> tuple[bool, Any]:
                            sync_task: asyncio.Task[Any] = asyncio.create_task(_run_sync_can_freeze())
                            completed, outcome = await self._await_within_budget_fn(sync_task, probe_timeout)
                            if not completed:
                                return False, None
                            if inspect.isawaitable(outcome):
                                remaining = probe_deadline - time.monotonic()
                                if remaining <= 0:
                                    if inspect.iscoroutine(outcome):
                                        outcome.close()
                                    return False, None

                                async def _run_returned_awaitable(awaitable_obj: Any = outcome) -> Any:
                                    self._async_can_freeze_inflight.set()
                                    try:
                                        with self._exec_scope():
                                            with self.ctx._handler_scope("lifecycle.can_freeze"):
                                                return await awaitable_obj
                                    finally:
                                        self._async_can_freeze_inflight.clear()

                                await_task: asyncio.Task[Any] = asyncio.create_task(_run_returned_awaitable())
                                return await self._await_within_budget_fn(await_task, remaining)
                            return True, outcome

                        completed, outcome = await self._run_with_downlink_fn(
                            _bounded_sync_probe(), "lifecycle.can_freeze"
                        )
                        if not completed:
                            decision["allow"] = False
                            decision["reason"] = f"can_freeze timed out after {probe_timeout:g}s"
                            raw_res = None
                            probe_timed_out = True
                        else:
                            raw_res = outcome
                            probe_timed_out = False

                    if not probe_timed_out:
                        if raw_res is None:
                            decision["allow"] = True
                        elif isinstance(raw_res, bool):
                            decision["allow"] = raw_res
                        elif isinstance(raw_res, Mapping):
                            allow_val = raw_res.get("allow", True)
                            if not isinstance(allow_val, bool):
                                decision["allow"] = False
                                decision["reason"] = "invalid can_freeze allow value"
                            else:
                                decision["allow"] = allow_val
                                raw_reason = raw_res.get("reason")
                                if isinstance(raw_reason, str) and raw_reason.strip():
                                    decision["reason"] = raw_reason.strip()[:240]
                                raw_wake = raw_res.get("wake_at")
                                if isinstance(raw_wake, str) and raw_wake.strip():
                                    decision["wake_at"] = raw_wake.strip()
                        else:
                            decision["allow"] = False
                            decision["reason"] = "invalid can_freeze return type"
                except asyncio.CancelledError:
                    cur_task = asyncio.current_task()
                    if cur_task is not None and cur_task.cancelling() > 0:
                        raise
                    decision["allow"] = False
                    decision["reason"] = "can_freeze hook cancelled"
                except asyncio.TimeoutError:
                    decision["allow"] = False
                    decision["reason"] = f"can_freeze timed out after {probe_timeout:g}s"
                except Exception as exc:
                    self.logger.warning("{} lifecycle.can_freeze failed: {}", self._log_prefix, exc)
                    decision["allow"] = False
                    decision["reason"] = str(exc)[:240] or type(exc).__name__
            await self._send_reply(
                {
                    "req_id": req_id,
                    "success": True,
                    "data": decision,
                    "error": None,
                },
                label="CAN_FREEZE",
                use_thread=self._send_control_response_via_thread,
                executor=self._control_reply_executor,
            )
            return True

        if msg_type == "FREEZE":
            req_id = msg.get("req_id", "unknown")
            self.logger.info("{} FREEZE req_id={}", self._log_prefix, req_id)
            self.ctx._image_uploads_blocked = True
            self.ctx._video_uploads_blocked = True
            ret: dict[str, Any] = {"req_id": req_id, "success": False, "data": None, "error": None}
            persisted_state = False
            try:
                with self._exec_scope():
                    freeze_fn = self.events_by_type.get("lifecycle", {}).get("freeze")
                    if freeze_fn is not None:
                        ensure_async_lifecycle_handler(freeze_fn, "freeze")
                        with self.ctx._handler_scope("lifecycle.freeze"):
                            with self._sync_scope("lifecycle.freeze"):
                                res = freeze_fn()
                            await self._run_with_downlink_fn(res, "lifecycle.freeze")
                    if self.freezable_keys:
                        await self._persist_state_fn(self.instance, self.freezable_keys, "freeze")
                        persisted_state = True
                ret["success"] = True
                ret["data"] = {"frozen": True, "freezable_keys": self.freezable_keys}
            except Exception as exc:
                self.logger.exception("{} Freeze failed", self._log_prefix)
                ret["error"] = str(exc)
            sent = await self._send_reply(
                ret,
                label="FREEZE",
                use_thread=self._send_control_response_via_thread,
                executor=self._control_reply_executor,
            )
            if ret["success"] and sent:
                return False
            if ret["success"] and not sent:
                rollback_ok = True
                if persisted_state:
                    rollback_ok = False
                    state_persistence = getattr(self.instance, "_state_persistence", None) or getattr(
                        self.instance, "_freeze_checkpoint", None
                    )
                    sync_clear = getattr(state_persistence, "_clear_state", None)
                    clear_fn = getattr(state_persistence, "clear", None)
                    try:
                        if callable(sync_clear) and self._control_reply_executor is not None:
                            loop = asyncio.get_running_loop()
                            cf_fut = self._control_reply_executor.submit(sync_clear)
                            rb_aw = asyncio.wrap_future(cf_fut, loop=loop)
                            try:
                                clear_res = await asyncio.wait_for(
                                    asyncio.shield(rb_aw),
                                    timeout=2.0,
                                )
                            except (TimeoutError, asyncio.CancelledError):
                                if not cf_fut.cancel() and not cf_fut.done():
                                    self.pending_rollback_future = cf_fut
                                raise
                        elif callable(sync_clear) and not self._send_control_response_via_thread:
                            clear_res = sync_clear()
                        elif callable(clear_fn):
                            raw_clear = clear_fn()
                            clear_res = (
                                await asyncio.wait_for(raw_clear, timeout=2.0)
                                if inspect.isawaitable(raw_clear)
                                else raw_clear
                            )
                        else:
                            clear_res = None
                        is_ok = getattr(clear_res, "is_ok", None)
                        if callable(is_ok):
                            rollback_ok = bool(is_ok())
                        elif callable(sync_clear) or callable(clear_fn):
                            rollback_ok = True
                    except Exception:
                        self.logger.warning(
                            "{} Failed to roll back freeze checkpoint after reply delivery failure",
                            self._log_prefix,
                        )
                        rollback_ok = False
                if not rollback_ok:
                    self.logger.error(
                        "{} Freeze succeeded locally for plugin '{}' and reply delivery failed, "
                        "and freeze checkpoint rollback could not be confirmed; exiting command loop "
                        "to avoid resuming with a stale on-disk checkpoint",
                        self._log_prefix,
                        self.plugin_id,
                    )
                    self.unreported_exit_reason = "freeze_rollback_failed"
                    return False
                self.logger.error(
                    "{} Freeze succeeded locally for plugin '{}' but reply delivery failed; "
                    "rolled back checkpoint and keeping command loop active so host does not observe a silent exit",
                    self._log_prefix,
                    self.plugin_id,
                )
            self.ctx._image_uploads_blocked = False
            self.ctx._video_uploads_blocked = False
            return True

        if msg_type == "BUS_CHANGE":
            try:
                bus_name = str(msg.get("bus") or "")
                with self._exec_scope():
                    with self._sync_scope(f"bus_change.{bus_name or 'unknown'}"):
                        dispatch_bus_change(
                            sub_id=str(msg.get("sub_id") or ""),
                            bus=bus_name,
                            op=str(msg.get("op") or ""),
                            delta=msg.get("delta") if isinstance(msg.get("delta"), dict) else None,
                        )
            except Exception as exc:
                self.logger.debug("Failed to dispatch bus change: {}", exc)
            return True

        if msg_type == PERMISSIONS_UPDATE:
            try:
                with self._exec_scope():
                    with self.ctx._handler_scope("lifecycle.permissions_update"):
                        with self._sync_scope("lifecycle.permissions_update"):
                            accepted = self.ctx.permissions.apply(msg)
                    if accepted:
                        checks_off = msg.get("checks_disabled")
                        if isinstance(checks_off, bool):
                            self.ctx._service_permission_checks_disabled = checks_off
                        if getattr(self.ctx, "_service_enabled", False):
                            svc = getattr(self.instance, "service", None)
                            sync_fn = getattr(svc, "_sync_permission_state", None)
                            if callable(sync_fn):
                                sync_res = sync_fn()
                                if inspect.isawaitable(sync_res):
                                    await self._run_with_downlink_fn(
                                        sync_res,
                                        "lifecycle.permissions_update",
                                    )
            except Exception:
                self.logger.exception("{} failed to apply permission update", self._log_prefix)
            return True

        if msg_type == "CONFIG_UPDATE":
            self.ctx._downlink_ready.clear()
            try:
                with self._exec_scope():
                    await self._run_with_downlink_fn(
                        self._handle_config_update_fn(msg),
                        "lifecycle.config_update",
                    )
            finally:
                self.ctx._downlink_ready.set()
            return True

        if msg_type == "TRIGGER_CUSTOM":
            req_id = str(msg.get("req_id") or uuid.uuid4())
            task_key = f"custom:{req_id}"
            task = self._spawn(
                self.handle_entry_command(msg),
                f"tenant-custom:{self.plugin_id}:{req_id}",
            )
            self.run_tasks[task_key] = task
            task.add_done_callback(lambda _t, key=task_key: self.run_tasks.pop(key, None))
            return True

        if msg_type == "UI_CONTEXT":
            req_id = str(msg.get("req_id") or uuid.uuid4())
            task_key = f"ui_context:{req_id}"
            task = self._spawn(
                self.handle_ui_context(msg),
                f"tenant-ui-ctx:{self.plugin_id}:{req_id}",
            )
            self.run_tasks[task_key] = task
            task.add_done_callback(lambda _t, key=task_key: self.run_tasks.pop(key, None))
            return True

        if msg_type == "TRIGGER":
            task_key = self._resolve_trigger_task_key_fn(msg)
            task = self._spawn(
                self.handle_entry_command(msg),
                f"tenant-trigger:{self.plugin_id}:{task_key}",
            )
            self.run_tasks[task_key] = task
            task.add_done_callback(
                lambda _t, key=task_key: (
                    self.run_tasks.pop(key, None) if self.run_tasks.get(key) is _t else None
                )
            )
            return True

        return True


def build_entry_executor_for_tenant(
    *,
    plugin_id: str,
    ctx: Any,
    instance: Any,
    entry_map: dict[str, Any],
    entry_meta_map: dict[str, Any],
    events_by_type: dict[str, dict[str, Any]],
    freezable_keys: list[str],
    persist_mode: str,
    collect_entry_tables_fn: Callable[[Any], tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]],
    persist_state_fn: Callable[[Any, list[str], str], Awaitable[None]],
    logger: Any,
    initial_maps_generation: Any,
    manifest_entry_ids: Any = None,
) -> EntryExecutor:
    """Construct a wired ``EntryExecutor`` with shared refresh & persistence callbacks."""

    def _rebuild_entry_map() -> None:
        new_entries, new_metadata, new_events = collect_entry_tables_fn(instance)
        entry_map.clear()
        entry_map.update(new_entries)
        entry_meta_map.clear()
        entry_meta_map.update(new_metadata)
        events_by_type.clear()
        events_by_type.update(new_events)
        ctx._entry_map = entry_map

    should_persist = make_should_persist_fn(freezable_keys, persist_mode)

    async def _save_plugin_state(reason: str) -> None:
        await persist_state_fn(instance, freezable_keys, reason)

    return EntryExecutor(
        plugin_id=plugin_id,
        context=ctx,
        instance=instance,
        entries=entry_map,
        metadata=entry_meta_map,
        events=events_by_type,
        default_timeout=get_plugin_trigger_timeout(),
        refresh=_rebuild_entry_map,
        should_persist=should_persist,
        persist=_save_plugin_state,
        logger=logger,
        maps_generation=initial_maps_generation,
        manifest_entry_ids=manifest_entry_ids,
    )


__all__ = [
    "TenantCommandKernel",
    "UI_CONTEXT_MIN_SENSIBLE_BUDGET",
    "apply_startup_config_snapshot",
    "build_entry_executor_for_tenant",
    "build_plugin_context",
    "build_startup_result_payload",
    "collect_ui_actions",
    "ensure_async_lifecycle_handler",
    "get_wrapped_meta_attr",
    "is_async_lifecycle_handler",
    "iter_autostart_custom_events",
    "iter_autostart_interval_timers",
    "make_should_persist_fn",
    "rebuild_ui_context_map",
    "resolve_startup_config_fingerprint",
    "restore_frozen_plugin_state",
    "serialize_ui_context_result",
]
