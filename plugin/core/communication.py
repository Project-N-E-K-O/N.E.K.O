"""Plugin interprocess communication resource manager, ZMQ implementation.

Communicates with subprocesses through :class:`~plugin.core.zmq_transport.HostTransport`.
Control messages share downlink/uplink and route by channel tag; image bytes use a dedicated
media uplink so large payloads cannot block results, status, or stop commands.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, ClassVar, Dict, Optional, TypeVar

from plugin._types.entry_metadata import MAX_SCHEMA_DEPTH, entry_contract_fields, schema_depth_exceeds
from plugin._types.exceptions import PluginExecutionError
from plugin.core.call_registry import CallLink, current_delivery_link
from plugin.core.child_settings import STARTUP_RESULT_REQ_ID
from plugin.core._process_wait import wait_for_process_exit, wait_two_events
from plugin.core.status import notify_plugin_status_available
from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.core.rpc import RpcPeer, RpcRemoteError
from plugin.sdk.shared.permissions.runtime import PERMISSIONS_UPDATE
from plugin.utils.long_path import is_symlink_or_junction
from plugin.core.zmq_transport import (
    CH_COMM,
    CH_MSG,
    CH_MSG_BATCH,
    CH_RES,
    CH_STS,
    HostTransport,
)
from plugin.logging_config import format_log_text as _format_log_text
from plugin.logging_config import logger
from plugin.settings import (
    MESSAGE_CONSUMER_SLEEP_INTERVAL,
    PLUGIN_LOG_MESSAGE_FORWARD,
    PLUGIN_MESSAGE_FORWARD_LOG_DEDUP_WINDOW_SECONDS,
    PLUGIN_SHUTDOWN_TIMEOUT,
    PLUGIN_TRIGGER_TIMEOUT,
    PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE,
    QUEUE_GET_TIMEOUT,
)
from plugin.utils.time_utils import now_iso

_T = TypeVar("_T")


def _has_symlink_or_junction_in_chain(target: Path, root: Path) -> bool:
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    current = root
    if is_symlink_or_junction(current):
        return True
    for part in rel.parts:
        current = current / part
        if is_symlink_or_junction(current):
            return True
    return False


def _resolve_contained_static_dir(
    directory_obj: Any,
    config_path_obj: Any,
    plugin_id: str | None = None,
) -> Path | None:
    if not isinstance(directory_obj, str) or not directory_obj.strip():
        return None
    if not isinstance(config_path_obj, (str, Path)) or not str(config_path_obj).strip():
        return None
    try:
        config_path = Path(config_path_obj)
        if is_symlink_or_junction(config_path):
            return None
        resolved_config_path = config_path.resolve(strict=True)
        if not resolved_config_path.is_file():
            return None
        raw_plugin_dir = config_path.parent
        if is_symlink_or_junction(raw_plugin_dir):
            return None
        plugin_dir = raw_plugin_dir.resolve(strict=True)
        if not plugin_dir.is_dir():
            return None

        allowed_roots: list[tuple[Path, Path]] = [(raw_plugin_dir, plugin_dir)]
        if isinstance(plugin_id, str) and plugin_id.strip():
            try:
                raw_data_dir = resolve_plugin_layout(plugin_id.strip(), plugin_dir).data_dir
            except ValueError:
                raw_data_dir = None
            if raw_data_dir is not None and not is_symlink_or_junction(raw_data_dir):
                try:
                    resolved_data_dir = raw_data_dir.resolve(strict=True)
                    if resolved_data_dir.is_dir():
                        allowed_roots.append((raw_data_dir, resolved_data_dir))
                except (OSError, RuntimeError, ValueError):
                    pass

        raw_dir = Path(directory_obj)
        if is_symlink_or_junction(raw_dir):
            return None
        resolved_dir = raw_dir.resolve(strict=True)
        if not resolved_dir.is_dir():
            return None
        for raw_root, resolved_root in allowed_roots:
            if not resolved_dir.is_relative_to(resolved_root):
                continue
            if _has_symlink_or_junction_in_chain(resolved_dir, resolved_root):
                continue
            if raw_dir.is_relative_to(raw_root) and _has_symlink_or_junction_in_chain(raw_dir, raw_root):
                return None
            return resolved_dir
        return None
    except (OSError, RuntimeError, ValueError):
        return None


async def _cancel_and_wait(task: asyncio.Task[Any]) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _resolve_plugin_server_base_url() -> str:
    """Return the plugin server's actual loopback origin for media URLs.

    Delegates so the consumer that proxies these URLs to the browser cannot
    resolve them differently from the process that minted them.
    """
    from config.network import resolve_user_plugin_base

    return resolve_user_plugin_base()


# One "message NOT delivered" warning per minute per reason, per plugin. Same
# value and same reasoning as ``plane_bridge._FRAME_WARN_THROTTLE_SECONDS``: a
# broken plane would otherwise turn a per-message diagnostic into a log flood
# that buries the first occurrence.
_PLANE_DROP_WARN_THROTTLE_SECONDS = 60.0


@dataclass
class PluginCommunicationResourceManager:
    """Host-side communication manager backed by ZMQ transport.

    Uses separate consumer tasks for control traffic (``res`` / ``sts`` /
    ``comm``) and plugin messages (``msg`` / ``msg_batch``).
    """

    plugin_id: str
    transport: HostTransport
    logger: Any = field(default_factory=lambda: logger.bind(component="communication"))
    process_status: Optional[Callable[[], bool | None]] = None
    on_process_exit: Optional[Callable[[], None]] = None
    # Returns the process object being watched; lets the watcher wait on its sentinel
    # instead of polling ``process_status``.
    process_getter: Optional[Callable[[], Any]] = None
    # ``process_status`` depends on state its owner reports through
    # ``notify_process_status_changed`` (shared-worker tenants), so it is re-read on
    # that signal rather than on a timer.
    process_status_push_driven: bool = False
    # Tells ``PluginStatusManager`` that frames arriving here wake it, so it can sleep.
    _notifies_status_manager: ClassVar[bool] = True

    # async internals
    _rpc_peer: Optional[RpcPeer] = field(default=None, init=False, repr=False)
    _startup_ready: Optional[asyncio.Event] = field(default=None, init=False, repr=False)
    _process_watch_task: Optional[asyncio.Task] = field(default=None, init=False, repr=False)
    _process_state_event: Optional[asyncio.Event] = field(default=None, init=False, repr=False)
    _process_state_loop: Optional[asyncio.AbstractEventLoop] = field(default=None, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)
    _connection_id: str = field(default_factory=lambda: str(uuid.uuid4()), init=False, repr=False)
    _uplink_consumer_task: Optional[asyncio.Task] = None
    _message_consumer_task: Optional[asyncio.Task] = None
    _image_consumer_task: Optional[asyncio.Task] = None
    _shutdown_event: Optional[asyncio.Event] = None
    _owner_loop: Optional[asyncio.AbstractEventLoop] = None
    _startup_result: Optional[dict] = field(default=None, init=False, repr=False)
    _startup_cancelled: bool = field(default=False, init=False, repr=False)
    _last_forward_log_key: Optional[tuple] = field(default=None, init=False, repr=False)
    _last_forward_log_time: float = field(default=0.0, init=False, repr=False)
    _last_forward_log_repeat_count: int = field(default=0, init=False, repr=False)
    # Throttle state for the "message NOT delivered" warnings, keyed by reason.
    # A plugin that pushes a frame every few seconds would otherwise emit one
    # warning (plus a traceback) per message for as long as the plane is down,
    # burying the first one -- the same reason plane_bridge throttles its own
    # terminal frame-drop warnings.
    _plane_drop_warn_last: dict = field(default_factory=dict, init=False, repr=False)
    _plane_drop_warn_suppressed: dict = field(default_factory=dict, init=False, repr=False)
    # Consumer tasks currently parked in a transport poll, and the ones
    # shutdown has cancelled only to wake them; see _poll_transport.
    _polling_tasks: set = field(default_factory=set, init=False, repr=False)
    _poll_wakeups: set = field(default_factory=set, init=False, repr=False)
    _last_service_port_update_token: str | None = field(default=None, init=False, repr=False)

    def has_service_port_update(self, token: str) -> bool:
        return bool(token) and self._last_service_port_update_token == token

    # ── lifecycle ────────────────────────────────────────────────

    def _ensure_shutdown_event(self) -> None:
        if self._shutdown_event is None:
            self._shutdown_event = asyncio.Event()

    def _ensure_process_state_event(self) -> asyncio.Event:
        if self._process_state_event is None:
            self._process_state_event = asyncio.Event()
            self._process_state_loop = asyncio.get_running_loop()
        return self._process_state_event

    def notify_process_status_changed(self) -> None:
        """Make the process watcher look again; callable from any thread."""
        event = self._process_state_event
        loop = self._process_state_loop
        if event is None or loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            # Called from a plain thread: hand over through the owner loop below.
            running = None
        if loop is running:
            event.set()
            return
        if loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            # The loop closed between the check and the call; nothing is left to wake.
            pass

    async def _run_on_owner_loop(self, coro: Awaitable[_T]) -> _T:
        owner_loop = self._owner_loop
        current_loop = asyncio.get_running_loop()
        owner_loop_running = getattr(owner_loop, "is_running", None)
        if (
            owner_loop is None
            or owner_loop.is_closed()
            or (callable(owner_loop_running) and not owner_loop_running())
        ):
            self._owner_loop = current_loop
            return await coro
        if owner_loop is current_loop:
            return await coro
        try:
            future = asyncio.run_coroutine_threadsafe(coro, owner_loop)
        except Exception:
            if asyncio.iscoroutine(coro):
                coro.close()
            raise
        return await asyncio.wrap_future(future)

    async def _start_local(self) -> None:
        self._closed = False
        if self._uplink_consumer_task is None or self._uplink_consumer_task.done():
            self._uplink_consumer_task = asyncio.create_task(self._consume_uplink())
            self.logger.debug("Started uplink consumer for plugin {}", self.plugin_id)
        if self._message_consumer_task is None or self._message_consumer_task.done():
            self._message_consumer_task = asyncio.create_task(
                self._consume_message_uplink()
            )
            self.logger.debug(
                "Started message uplink consumer for plugin {}",
                self.plugin_id,
            )
        if (
            callable(getattr(self.transport, "recv_image", None))
            and (self._image_consumer_task is None or self._image_consumer_task.done())
        ):
            self._image_consumer_task = asyncio.create_task(self._consume_images())
            self.logger.debug("Started image consumer for plugin {}", self.plugin_id)
        if self.process_status is not None and (self._process_watch_task is None or self._process_watch_task.done()):
            self._process_watch_task = asyncio.create_task(self._watch_process())

    async def _watch_process(self) -> None:
        self._ensure_shutdown_event()
        se = self._shutdown_event
        pse = self._ensure_process_state_event()
        while se is not None and not se.is_set():
            # Clear before reading the status so a change right after it is not lost.
            pse.clear()
            status = self.process_status() if self.process_status is not None else None
            if status is False:
                # A final result may already be in the control socket. Let its
                # independent consumer drain before failing the remaining calls.
                await asyncio.sleep(0.02)
                self._close_rpc_requests()
                if callable(self.on_process_exit):
                    try:
                        self.on_process_exit()
                    except Exception:
                        self.logger.debug("on_process_exit callback failed for plugin {}", self.plugin_id)
                self.logger.warning("Plugin process exited: plugin_id={}", self.plugin_id)
                return
            getter = self.process_getter
            if status is True and getter is not None:
                # A real process is awaited through its sentinel: no timer at all.
                await wait_for_process_exit(getter(), stop_event=pse, fallback_poll_interval=0.05)
            elif getter is not None or self.process_status_push_driven:
                # Not started yet, or the owner reports every change: sleep until told.
                await wait_two_events(pse, se)
            else:
                # A bare status callback cannot signal, so it keeps the timed look.
                await wait_two_events(pse, se, timeout=0.05)

    async def start(self) -> None:
        await self._run_on_owner_loop(self._start_local())

    async def _prepare_startup_wait_local(self) -> None:
        self._startup_cancelled = False
        self._startup_result = None
        self._startup_ready = asyncio.Event()

    def reject_startup_results(self) -> None:
        """Reject any subsequent late ``STARTUP_RESULT_REQ_ID`` frames (e.g. during abort/shutdown)."""
        self._startup_cancelled = True
        self._startup_result = None
        ev = self._startup_ready
        if ev is not None:
            owner_loop = self._owner_loop
            try:
                cur_loop = asyncio.get_running_loop()
            except RuntimeError:
                cur_loop = None
            if owner_loop is not None and owner_loop is not cur_loop and owner_loop.is_running() and not owner_loop.is_closed():
                owner_loop.call_soon_threadsafe(ev.set)
            else:
                ev.set()

    async def prepare_startup_wait(self) -> None:
        await self._run_on_owner_loop(self._prepare_startup_wait_local())

    async def _wait_for_startup_local(self, timeout: float, allow_startup_error: bool = False) -> Any:
        if self._startup_result is None:
            if self._startup_ready is None:
                self._startup_ready = asyncio.Event()
            async with asyncio.timeout(timeout):
                await self._startup_ready.wait()
        result, self._startup_result = self._startup_result, None
        self._startup_ready = None
        if not isinstance(result, dict):
            raise RuntimeError("Plugin connection closed during startup")
        data = result.get("data")
        if isinstance(data, dict) and data.get("startup_error"):
            if allow_startup_error:
                return data
            raise RuntimeError(str(data["startup_error"]))
        if result.get("success"):
            return data
        raise RuntimeError(str(result.get("error") or "plugin startup failed"))

    async def wait_for_startup(self, timeout: float, allow_startup_error: bool = False) -> Any:
        return await self._run_on_owner_loop(
            self._wait_for_startup_local(
                timeout=timeout,
                allow_startup_error=allow_startup_error,
            )
        )

    async def _shutdown_local(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        self.logger.debug("Shutting down communication for plugin {}", self.plugin_id)
        self._ensure_shutdown_event()
        se = self._shutdown_event
        if se is not None:
            se.set()
        self.notify_process_status_changed()

        # Let both independent consumers drain briefly, then cancel together.
        graceful = min(0.5, float(timeout)) if timeout is not None else 0.5
        # Each consumer is drained then cancelled individually, and a
        # cross-loop one is awaited to completion: the cleanup below must not
        # start while a consumer can still resolve a pending future or enqueue
        # another message.
        consumer_tasks = [
            self._uplink_consumer_task,
            self._message_consumer_task,
            self._image_consumer_task,
            self._process_watch_task,
        ]
        for consumer_task in consumer_tasks:
            if consumer_task is None or consumer_task.done():
                continue
            current_loop = asyncio.get_running_loop()
            task_loop = consumer_task.get_loop()
            if task_loop is current_loop:
                if consumer_task in self._polling_tasks:
                    # Parked in poll: wake it now rather than waiting up to
                    # QUEUE_GET_TIMEOUT. _poll_transport turns this into one
                    # non-blocking read, then the loop sees the event and
                    # exits; the graceful wait below still bounds that pass.
                    self._poll_wakeups.add(consumer_task)
                    consumer_task.cancel()
                try:
                    await asyncio.wait_for(consumer_task, timeout=graceful)
                except asyncio.TimeoutError:
                    consumer_task.cancel()
                    try:
                        await consumer_task
                    except asyncio.CancelledError:
                        pass
                finally:
                    self._poll_wakeups.discard(consumer_task)
            else:
                task = consumer_task
                if task_loop.is_closed():
                    pass
                elif task_loop.is_running():
                    cancel_coro = _cancel_and_wait(task)
                    try:
                        cancel_future = asyncio.run_coroutine_threadsafe(
                            cancel_coro,
                            task_loop,
                        )
                    except Exception:
                        cancel_coro.close()
                        raise
                    await asyncio.wait_for(
                        asyncio.wrap_future(cancel_future),
                        timeout=graceful,
                    )
                else:
                    task.cancel()

        self._close_rpc_requests()

        self._uplink_consumer_task = None
        self._message_consumer_task = None
        self._image_consumer_task = None
        self._shutdown_event = None
        self.logger.debug("Communication for plugin {} shutdown complete", self.plugin_id)

    async def shutdown(self, timeout: float = PLUGIN_SHUTDOWN_TIMEOUT) -> None:
        await self._run_on_owner_loop(self._shutdown_local(timeout=timeout))
        self._owner_loop = None
        if self._rpc_peer is not None:
            await self._rpc_peer.aclose()
        self._rpc_peer = None
        from plugin.server.application.plugins import capability_gate

        # Lost system-use counts still held for this plugin: no later batch.
        capability_gate.flush_system_use_loss(self.plugin_id)

    # ── pending futures ──────────────────────────────────────────

    def get_pending_requests_count(self) -> int:
        return self._rpc_peer.pending_count if self._rpc_peer else 0

    def _close_rpc_requests(self) -> None:
        was_closed = self._closed
        self._closed = True
        if self._rpc_peer is not None:
            self._rpc_peer.close()
        if self._startup_ready is not None:
            self._startup_ready.set()
        if not was_closed and self.process_status is not None:
            from plugin.core.state import state
            try:
                ingress = state.plugin_control_ingress
                if ingress is not None:
                    ingress.notify_disconnect({"type": "RPC_DISCONNECT", "from_plugin": self.plugin_id,
                        "_rpc_connection_id": self._connection_id})
            except RuntimeError:
                self.logger.warning("RPC disconnect owner is unavailable: plugin_id={}", self.plugin_id)

    # ── send commands (downlink) ─────────────────────────────────

    def _get_rpc_peer(self) -> RpcPeer:
        if self._closed:
            from plugin.core.rpc import RpcClosedError
            raise RpcClosedError("Plugin RPC connection closed")
        if self._rpc_peer is None:
            self._rpc_peer = RpcPeer(self._send_rpc_request, cancel=self._cancel_rpc_request, logger=self.logger)
        return self._rpc_peer

    async def _send_rpc_request(self, request: dict, timeout: float | None) -> None:
        command = dict(request)
        command["req_id"] = command.pop("request_id")
        await self.transport.send_command(command)

    async def _cancel_rpc_request(self, request: dict) -> None:
        operation = request.get("type")
        prefix = {"TRIGGER_CUSTOM": "custom", "TRIGGER": "trigger", "UI_CONTEXT": "ui_context"}.get(operation)
        if prefix is None:
            return
        args = request.get("args", {})
        context = args.get("_ctx", {}) if isinstance(args, Mapping) else {}
        raw_run_id = context.get("run_id") if operation == "TRIGGER" and isinstance(context, Mapping) else None
        run_id = raw_run_id.strip() if isinstance(raw_run_id, str) and raw_run_id.strip() else None
        await self.transport.send_command({"type": "CANCEL_RUN", "run_id": run_id or f"{prefix}:{request['request_id']}"})

    async def _send_command_and_wait_local(self, req_id: str, msg: dict, timeout: float | None, error_context: str) -> Any:
        try:
            return await self._get_rpc_peer().request(str(msg["type"]), msg, timeout=timeout, request_id=req_id)
        except RpcRemoteError as exc:
            raise PluginExecutionError(self.plugin_id, error_context, exc.message) from exc

    async def _send_command_and_wait(
        self,
        req_id: str,
        msg: dict,
        timeout: float | None,
        error_context: str,
    ) -> Any:
        return await self._run_on_owner_loop(
            self._send_command_and_wait_local(req_id, msg, timeout, error_context)
        )

    async def trigger(self, entry_id: str, args: dict, timeout: float | None = PLUGIN_TRIGGER_TIMEOUT) -> Any:
        # Read the call site's link on its own loop, then pass it explicitly.
        return await self._run_on_owner_loop(
            self._trigger_local(entry_id, args, timeout, call_link=current_delivery_link())
        )

    async def _trigger_local(
        self,
        entry_id: str,
        args: dict,
        timeout: float | None = PLUGIN_TRIGGER_TIMEOUT,
        *,
        call_link: CallLink | None = None,
    ) -> Any:
        req_id = str(uuid.uuid4())
        self.logger.debug(
            "[CommManager] TRIGGER plugin_id={}, entry_id={}, req_id={}",
            self.plugin_id, entry_id, req_id,
        )
        msg = {"type": "TRIGGER", "req_id": req_id, "entry_id": entry_id, "args": args, "timeout": timeout}
        return await self._send_delivery(
            req_id, msg, timeout, f"entry {entry_id}",
            event_type="plugin_entry", event_id=entry_id, call_link=call_link,
        )

    async def _send_delivery(
        self,
        req_id: str,
        msg: dict,
        timeout: float | None,
        error_context: str,
        *,
        event_type: str,
        event_id: str,
        call_link: CallLink | None,
    ) -> Any:
        """Send one TRIGGER / TRIGGER_CUSTOM, registered for the call chain."""
        from plugin.server.application.plugins import capability_gate

        record = capability_gate.begin_call(self.plugin_id, req_id, event_type, event_id, call_link)
        if record is None:
            return await self._send_command_and_wait_local(req_id, msg, timeout, error_context)
        # Next to args, never inside them: entry arguments and _ctx are unchanged.
        msg["_call_chain"] = capability_gate.chain_payload(record)
        started = time.monotonic()
        failure: BaseException | None = None
        try:
            return await self._send_command_and_wait_local(req_id, msg, timeout, error_context)
        except BaseException as exc:
            failure = exc
            raise
        finally:
            capability_gate.end_call(record, capability_gate.result_code(failure), started)

    async def trigger_custom_event(
        self,
        event_type: str,
        event_id: str,
        args: dict,
        timeout: float = PLUGIN_TRIGGER_TIMEOUT,
    ) -> Any:
        return await self._run_on_owner_loop(
            self._trigger_custom_event_local(
                event_type, event_id, args, timeout, call_link=current_delivery_link()
            )
        )

    async def get_ui_context(self, context_id: str = "main", timeout: float = 5.0) -> Any:
        req_id = str(uuid.uuid4())
        # Send our budget too: the child must stop and return degraded actions + context_error
        # before expiry, or the parent times out first and the degradation branch is useless.
        msg = {
            "type": "UI_CONTEXT",
            "req_id": req_id,
            "context_id": str(context_id or "main"),
            "timeout": float(timeout),
        }
        return await self._send_command_and_wait(req_id, msg, timeout, f"ui context {context_id}")

    async def _trigger_custom_event_local(
        self,
        event_type: str,
        event_id: str,
        args: dict,
        timeout: float = PLUGIN_TRIGGER_TIMEOUT,
        *,
        call_link: CallLink | None = None,
    ) -> Any:
        req_id = str(uuid.uuid4())
        self.logger.info(
            "[CommManager] TRIGGER_CUSTOM plugin_id={}, {}.{}, req_id={}",
            self.plugin_id, event_type, event_id, req_id,
        )
        msg = {
            "type": "TRIGGER_CUSTOM",
            "req_id": req_id,
            "event_type": event_type,
            "event_id": event_id,
            "args": args,
            "timeout": timeout,
        }
        return await self._send_delivery(
            req_id, msg, timeout, f"custom event {event_type}.{event_id}",
            event_type=event_type, event_id=event_id, call_link=call_link,
        )

    async def send_can_freeze_command(self, timeout: float = 5.0) -> Dict[str, Any]:
        return await self._run_on_owner_loop(self._send_can_freeze_command_local(timeout))

    async def _send_can_freeze_command_local(self, timeout: float = 5.0) -> Dict[str, Any]:
        req_id = str(uuid.uuid4())
        try:
            result = await self._send_command_and_wait_local(
                req_id,
                {"type": "CAN_FREEZE", "req_id": req_id, "timeout": float(timeout)},
                timeout,
                "can_freeze",
            )
        except Exception as e:
            return {"allow": False, "reason": str(e) or type(e).__name__, "wake_at": None}
        if isinstance(result, dict):
            if "allow" in result:
                return result
            nested = result.get("data")
            if isinstance(nested, dict) and "allow" in nested:
                return nested
            return result
        if isinstance(result, bool):
            return {"allow": result, "reason": None, "wake_at": None}
        return {"allow": False, "reason": "invalid can_freeze reply", "wake_at": None}

    async def send_freeze_command(self, timeout: float = PLUGIN_TRIGGER_TIMEOUT) -> Dict[str, Any]:
        return await self._run_on_owner_loop(self._send_freeze_command_local(timeout))

    async def _send_freeze_command_local(self, timeout: float = PLUGIN_TRIGGER_TIMEOUT) -> Dict[str, Any]:
        req_id = str(uuid.uuid4())
        self.logger.info("[CommManager] FREEZE plugin_id={}, req_id={}", self.plugin_id, req_id)
        try:
            result = await self._send_command_and_wait_local(
                req_id, {"type": "FREEZE", "req_id": req_id}, timeout, "freeze",
            )
        except Exception as e:
            return {"success": False, "data": None, "error": str(e)}
        if not isinstance(result, dict):
            return {"success": True, "data": result, "error": None}
        if "success" in result:
            return result
        if "error" in result:
            return {"success": False, "data": result.get("data"), "error": result.get("error")}
        return {"success": True, "data": result, "error": None}

    async def send_cancel_run(self, run_id: str) -> None:
        await self._run_on_owner_loop(self._send_cancel_run_local(run_id))

    async def _send_cancel_run_local(self, run_id: str) -> None:
        try:
            await self.transport.send_command({"type": "CANCEL_RUN", "run_id": str(run_id)})
            self.logger.debug("Sent CANCEL_RUN for run_id={} to plugin {}", run_id, self.plugin_id)
        except Exception as e:
            self.logger.warning("Failed to send CANCEL_RUN to plugin {}: {}", self.plugin_id, e)

    async def push_bus_change(
        self, *, sub_id: str, bus: str, op: str, delta: Dict[str, Any] | None = None,
    ) -> None:
        await self._run_on_owner_loop(
            self._push_bus_change_local(sub_id=sub_id, bus=bus, op=op, delta=delta)
        )

    async def _push_bus_change_local(
        self, *, sub_id: str, bus: str, op: str, delta: Dict[str, Any] | None = None,
    ) -> None:
        msg = {
            "type": "BUS_CHANGE",
            "sub_id": str(sub_id),
            "bus": str(bus),
            "op": str(op),
            "delta": dict(delta or {}),
        }
        try:
            await self.transport.send_command(msg)
        except Exception as e:
            raise RuntimeError(f"Failed to push BUS_CHANGE to plugin {self.plugin_id}: {e}") from e

    async def push_permissions(self, snapshot: Dict[str, Any]) -> None:
        await self._run_on_owner_loop(self._push_permissions_local(snapshot))

    async def _push_permissions_local(self, snapshot: Dict[str, Any]) -> None:
        msg = {
            "type": PERMISSIONS_UPDATE,
            "revision": snapshot.get("revision"),
            "states": dict(snapshot.get("states") or {}),
            "checks_disabled": bool(snapshot.get("checks_disabled")),
        }
        try:
            await self.transport.send_command(msg)
        except Exception as e:
            raise RuntimeError(f"Failed to push PERMISSIONS_UPDATE to plugin {self.plugin_id}: {e}") from e

    async def send_stop_command(self, timeout: float = 0.5) -> None:
        await self._run_on_owner_loop(self._send_stop_command_local(timeout))

    async def _send_stop_command_local(self, timeout: float = 0.5) -> None:
        # A timeout only stops waiting. Cancelling the send would withdraw a
        # STOP still queued behind a backlog; kept, it reaches a child that
        # catches up, and transport.close() settles it otherwise.
        stop_send = asyncio.ensure_future(self.transport.send_command({"type": "STOP"}))
        stop_send.add_done_callback(lambda task: task.cancelled() or task.exception())
        try:
            await asyncio.wait_for(asyncio.shield(stop_send), timeout=timeout)
            self.logger.debug("Sent STOP to plugin {}", self.plugin_id)
        except asyncio.TimeoutError:
            self.logger.warning("Sending STOP to plugin {} timed out after {}s", self.plugin_id, timeout)
        except Exception as e:
            self.logger.warning("Failed to send STOP to plugin {}: {}", self.plugin_id, e)

    async def send_plugin_response(self, msg: dict) -> None:
        await self._run_on_owner_loop(self._send_plugin_response_local(msg))

    async def _send_plugin_response_local(self, msg: dict) -> None:
        msg = dict(msg)
        bounded = msg.pop("_bounded_downlink", False) is True
        if bounded:
            await self.transport.send_response(msg, bounded=True)
        else:
            await self.transport.send_response(msg)

    # ── status drain (sync, called from routes) ──────────────────

    def get_status_messages(self, max_count: int | None = None) -> list[Dict[str, Any]]:
        from plugin.settings import STATUS_MESSAGE_DEFAULT_MAX_COUNT
        if max_count is None:
            max_count = STATUS_MESSAGE_DEFAULT_MAX_COUNT
        if not hasattr(self, "_status_buffer"):
            return []
        msgs: list[Dict[str, Any]] = []
        for _ in range(max_count):
            try:
                msgs.append(self._status_buffer.get_nowait())
            except asyncio.QueueEmpty:
                break
        return msgs

    # ── uplink consumer ──────────────────────────────────────────

    async def _poll_transport(self, recv: Any, poll_ms: int) -> Any:
        """Poll the transport, returning early when shutdown interrupts it.

        Shutdown cancels a consumer parked here instead of waiting out the
        poll. The interrupted poll has consumed nothing, so the cancel is
        turned into one non-blocking read: a frame that was already queued
        still gets the final pass it got when shutdown waited for the poll.
        """
        task = asyncio.current_task()
        self._polling_tasks.add(task)
        try:
            return await recv(timeout_ms=poll_ms)
        except asyncio.CancelledError:
            # Only the shutdown wake-up is absorbed; any other cancel,
            # including the one after the graceful wait, still stops the task.
            if task is None or task not in self._poll_wakeups:
                raise
            self._poll_wakeups.discard(task)
            # A cancel that overlaps the wake-up (shutdown(timeout=0)'s own
            # wait_for, or an external cancel) must still stop the task.
            if task.uncancel() > 0:
                raise
        finally:
            self._polling_tasks.discard(task)
        return await recv(timeout_ms=0)

    _MESSAGE_ROUTING: ClassVar[Dict[str, str]] = {
        "ENTRY_UPDATE": "_handle_entry_update",
        "STATIC_UI_REGISTER": "_handle_static_ui_register",
        "LIST_ACTIONS_UPDATE": "_handle_list_actions_update",
        # LLM tool registration messages — see
        # plugin/sdk/plugin/llm_tool.py for the producer side and
        # plugin/server/messaging/llm_tool_registry.py for the
        # main_server-side bookkeeping.
        "LLM_TOOL_REGISTER": "_handle_llm_tool_register",
        "LLM_TOOL_UNREGISTER": "_handle_llm_tool_unregister",
        # The plugin process's own system.* uses (plugin/core/system_audit.py).
        "SYSTEM_AUDIT": "_handle_system_audit",
        "SERVICE_PORT_UPDATE": "_handle_service_port_update",
    }

    async def _consume_uplink(self) -> None:
        """Consume lifecycle, tool, status, and plugin-communication traffic."""
        self._ensure_shutdown_event()
        se = self._shutdown_event
        if se is None:
            return

        poll_ms = int(QUEUE_GET_TIMEOUT * 1000)
        self._status_buffer: asyncio.Queue = asyncio.Queue(maxsize=512)

        while not se.is_set():
            try:
                result = await self._poll_transport(self.transport.recv, poll_ms)
                if result is None:
                    continue
                ch, payload = result

                if ch == CH_RES:
                    self._dispatch_result(payload)
                elif ch == CH_STS:
                    try:
                        self._status_buffer.put_nowait(payload)
                    except asyncio.QueueFull:
                        try:
                            self._status_buffer.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                        try:
                            self._status_buffer.put_nowait(payload)
                        except asyncio.QueueFull:
                            pass
                    notify_plugin_status_available()
                elif ch == CH_COMM:
                    await self._route_comm(payload)
                else:
                    self.logger.debug("Unknown uplink channel '{}' from plugin {}", ch, self.plugin_id)

            except asyncio.CancelledError:
                break
            except Exception:
                if not se.is_set():
                    self.logger.exception("Error in uplink consumer for plugin {}", self.plugin_id)
                await asyncio.sleep(MESSAGE_CONSUMER_SLEEP_INTERVAL)

    async def _consume_message_uplink(self) -> None:
        """Consume authenticated plugin messages independently of control RPCs."""
        self._ensure_shutdown_event()
        se = self._shutdown_event
        if se is None:
            return

        poll_ms = int(QUEUE_GET_TIMEOUT * 1000)
        while not se.is_set():
            try:
                result = await self._poll_transport(self.transport.recv_message, poll_ms)
                if result is None:
                    continue
                channel, payload = result
                if channel == CH_MSG:
                    await self._route_message(payload)
                elif channel == CH_MSG_BATCH:
                    items = payload.get("items")
                    if not isinstance(items, list):
                        raise ValueError("invalid authenticated message batch")
                    # The item limit matches the batch size assumed when deriving socket MAXMSGSIZE
                    # (see zmq_transport _message_uplink_max_bytes:
                    # payload_max * batch_max). Byte limits cannot stop many tiny items,
                    # each of which now writes to the message plane. A plugin bypassing the SDK batcher
                    # could otherwise trigger unbounded host work with one legally sized frame.
                    if len(items) > PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE:
                        raise ValueError(
                            "authenticated message batch over the item limit: "
                            f"{len(items)} > {PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE}"
                        )
                    for item in items:
                        if not isinstance(item, dict):
                            raise ValueError("invalid authenticated message item")
                        await self._route_message(item)
                else:
                    self.logger.debug(
                        "Unknown message uplink channel '{}' from plugin {}",
                        channel,
                        self.plugin_id,
                    )
            except asyncio.CancelledError:
                break
            except Exception:
                if not se.is_set():
                    self.logger.exception(
                        "Error in message uplink consumer for plugin {}",
                        self.plugin_id,
                    )
                await asyncio.sleep(MESSAGE_CONSUMER_SLEEP_INTERVAL)

    async def _consume_images(self) -> None:
        """Store isolated-media uploads and return a small URL response."""
        from plugin.core.image_store import get_image_store

        self._ensure_shutdown_event()
        se = self._shutdown_event
        if se is None:
            return
        poll_ms = int(QUEUE_GET_TIMEOUT * 1000)
        while not se.is_set():
            try:
                upload = await self._poll_transport(self.transport.recv_image, poll_ms)
                if upload is None:
                    continue
                metadata, data = upload
                request_id = metadata.get("request_id")
                if not isinstance(request_id, str) or not request_id:
                    self.logger.warning(
                        "Image upload without request_id from plugin {}",
                        self.plugin_id,
                    )
                    continue
                try:
                    if metadata.get("type") != "IMAGE_UPLOAD":
                        raise ValueError("unsupported image upload message")
                    if metadata.get("mime") != "image/jpeg":
                        raise ValueError(
                            "temporary image transport accepts normalized JPEG only"
                        )
                    image_id = await asyncio.to_thread(
                        get_image_store().put,
                        data,
                        mime="image/jpeg",
                    )
                    response = {
                        "type": "IMAGE_UPLOAD_RESULT",
                        "request_id": request_id,
                        "result": {
                            "type": "image",
                            "url": f"{_resolve_plugin_server_base_url()}/media/{image_id}",
                            "mime": "image/jpeg",
                        },
                    }
                except Exception as exc:
                    response = {
                        "type": "IMAGE_UPLOAD_RESULT",
                        "request_id": request_id,
                        "error": {
                            "code": "image_upload_failed",
                            "message": str(exc),
                        },
                    }
                await self.transport.send_response(response)
            except asyncio.CancelledError:
                break
            except Exception:
                if not se.is_set():
                    self.logger.exception(
                        "Error in image consumer for plugin {}",
                        self.plugin_id,
                    )
                await asyncio.sleep(MESSAGE_CONSUMER_SLEEP_INTERVAL)

    # ── result dispatch ──────────────────────────────────────────

    def _dispatch_result(self, res: dict) -> None:
        req_id = res.get("req_id")
        if req_id == STARTUP_RESULT_REQ_ID:
            if self._startup_cancelled or self._closed:
                return
            self._startup_result = res
            if self._startup_ready is not None:
                self._startup_ready.set()
            return
        if not isinstance(req_id, str) or not req_id:
            self.logger.warning("Result without req_id from plugin {}", self.plugin_id)
            return
        error = None if res.get("success") else res.get("error") or "Plugin execution failed"
        if self._rpc_peer is not None:
            self._rpc_peer.receive(req_id, result=res.get("data"), error=error)
        else:
            self.logger.debug("Result without an active RPC peer: plugin_id={}, req_id={}", self.plugin_id, req_id)

    # ── message routing ──────────────────────────────────────────

    async def _route_message(self, msg: dict) -> None:
        # The uplink is authenticated per plugin, so stamp the sender here on
        # a copy: a plugin must not be able to speak for another one by
        # putting someone else's id in the payload.
        msg = dict(msg)
        msg["plugin_id"] = self.plugin_id
        handler_name = self._MESSAGE_ROUTING.get(msg.get("type", ""))
        if handler_name:
            await getattr(self, handler_name)(msg)
            return
        se = self._shutdown_event
        if se and se.is_set():
            return
        if msg.get("type") == "MESSAGE_PUSH":
            # Internal field: never forwarded, whatever either side's setting.
            parent = msg.pop("_rpc_parent_request_id", None)
            from plugin.server.application.plugins import capability_gate

            capability_gate.check(self.plugin_id, parent, capability_gate.MESSAGES_PUSH, "MESSAGE_PUSH")
        await self._forward_message(msg)

    def _publish_message_to_plane(self, msg: Dict[str, Any]) -> bool:
        """Write one plugin message into the message plane. Best effort.

        This is the path that actually reaches the user: ``ProactiveBridge``
        subscribes to the plane's ``messages.`` topic and pushes what it sees to
        main_server. The control-plane store this method sits next to is a cache
        -- ``append_message_record``'s own comment forbids mirroring it into the
        plane -- so without this write ``push_message()`` answers
        ``submitted=True`` for a message nobody will ever hear.

        The host is the writer on purpose. A plugin writing the ingest socket
        directly (what this branch replaced) can put any ``plugin_id`` it likes
        in the envelope; by the time a record gets here ``_route_message`` has
        stamped the id bound to the authenticated transport it arrived on.

        Never raises into the uplink consumer: a plane that is down must not
        take the message loop with it.
        """
        try:
            from plugin.message_plane.stores import (
                MESSAGES_STORE_NAME,
                MESSAGES_TOPIC,
            )
            from plugin.server.messaging.plane_bridge import publish_record

            # ``_bus_stored`` is a control-plane marker: it says this process
            # already cached the record. It means nothing on the plane, and
            # shipping it makes the host's payload BIGGER than the one the SDK
            # size-checked -- so a push sized just under the ceiling is answered
            # ``submitted=True`` and then dropped at ingest as payload_too_big,
            # the exact silent non-delivery that check exists to prevent.
            wire = {k: v for k, v in msg.items() if k != "_bus_stored"}
            queued = publish_record(
                store=MESSAGES_STORE_NAME,
                record=wire,
                topic=MESSAGES_TOPIC,
            )
        except Exception:
            # WARNING, not DEBUG. This is the last hop between ``push_message()``
            # and the character actually speaking, the caller has already been
            # answered ``submitted=True``, and the ``[MESSAGE FORWARD]`` line
            # below prints either way -- so a drop here reads exactly like a
            # delivered message unless it says otherwise. (2026-09-10: a whole
            # session's alerts, the character's own death included, died here and
            # the only trace was the absence of the downstream lines.)
            self._warn_plane_drop("raised", "message plane write raised", exc_info=True)
            return False
        if not queued:
            # Refused, not crashed: the bridge is disabled or its queue is full.
            # Same reasoning as above -- the plugin was already told ``submitted``,
            # so the refusal has to be visible at the default level.
            self._warn_plane_drop(
                "refused",
                "refused by the message plane bridge (disabled, or queue full)",
            )
        return queued

    def _warn_plane_drop(self, reason: str, detail: str, *, exc_info: bool = False) -> None:
        """Warn that a message did not reach the plane, at most once a minute
        per reason.

        Unthrottled this floods: a plugin streaming screenshots and status pushes
        emits one warning -- with a traceback, on the exception branch -- per
        message for as long as the plane stays down, which buries the first and
        most informative one. Suppressed occurrences are counted and reported on
        the next emission, so a silent gap never means "it stopped happening".
        Mirrors ``plane_bridge._warn_frame_drop``.
        """
        now = time.time()
        last = float(self._plane_drop_warn_last.get(reason, 0.0))
        if last and (now - last) < _PLANE_DROP_WARN_THROTTLE_SECONDS:
            self._plane_drop_warn_suppressed[reason] = (
                int(self._plane_drop_warn_suppressed.get(reason, 0)) + 1
            )
            return
        suppressed = int(self._plane_drop_warn_suppressed.pop(reason, 0))
        self._plane_drop_warn_last[reason] = now
        self.logger.warning(
            "Plugin {} message NOT delivered: {}{}",
            self.plugin_id,
            detail,
            f" (+{suppressed} more since the last warning)" if suppressed else "",
            exc_info=exc_info,
        )

    async def _forward_message(self, msg: Dict[str, Any]) -> None:
        if isinstance(msg, dict) and not msg.get("_bus_stored"):
            try:
                from plugin.core.state import state
                msg = dict(msg)
                if not isinstance(msg.get("message_id"), str) or not msg.get("message_id"):
                    msg["message_id"] = str(uuid.uuid4())
                if not isinstance(msg.get("time"), str) or not msg.get("time"):
                    msg["time"] = now_iso()
                msg["_bus_stored"] = True
                state.append_message_record(msg)
            except Exception:
                self.logger.debug("Failed to store message for plugin {}", self.plugin_id, exc_info=True)
            # The plane is the delivery path. Gated on the same "not yet stored"
            # condition so a record replayed through here is not published twice.
            self._publish_message_to_plane(msg)

        if PLUGIN_LOG_MESSAGE_FORWARD:
            content = msg.get("content", "")
            content_length = len(content) if isinstance(content, str) else 0
            window = PLUGIN_MESSAGE_FORWARD_LOG_DEDUP_WINDOW_SECONDS
            if window and window > 0:
                now_ts = time.monotonic()
                key = (
                    self.plugin_id,
                    msg.get("source", "unknown"),
                    msg.get("priority", 0),
                    msg.get("description", ""),
                    _format_log_text(content),
                )
                last_key = self._last_forward_log_key
                last_ts = self._last_forward_log_time
                if last_key == key and last_ts > 0.0 and (now_ts - last_ts) <= window:
                    self._last_forward_log_repeat_count += 1
                    return
                if last_key is not None and self._last_forward_log_repeat_count > 0:
                    self.logger.info(
                        "[MESSAGE FORWARD] (suppressed {} duplicates for Plugin: {} | Source: {} | Priority: {})",
                        self._last_forward_log_repeat_count,
                        last_key[0], last_key[1], last_key[2],
                    )
                self._last_forward_log_key = key
                self._last_forward_log_time = now_ts
                self._last_forward_log_repeat_count = 0

            self.logger.info(
                "[MESSAGE FORWARD] Plugin: {} | Source: {} | Priority: {} | Message ID: {} | Content length: {}",
                self.plugin_id,
                msg.get("source", "unknown"),
                msg.get("priority", 0),
                msg.get("message_id", ""),
                content_length,
            )

    # ── plugin-to-plugin comm routing ────────────────────────────

    def _make_reply_sender(self) -> Callable[[dict], Any]:
        """Return a connection-bound reply sender without exposing manager repr."""
        from plugin.core.rpc import RpcClosedError

        async def _send_reply(response: dict) -> None:
            if self._closed:
                raise RpcClosedError(
                    f"Plugin {self.plugin_id} connection {self._connection_id} is closed"
                )
            await self.send_plugin_response(response)

        return _send_reply

    async def _route_comm(self, msg: dict) -> None:
        """Forward a plugin-to-plugin request to the central comm queue."""
        try:
            from plugin.core.state import state
            from plugin.core.rpc import RpcClosedError, rpc_reply
            trusted_msg = dict(msg)
            trusted_msg.pop("_rpc_reply_sender", None)
            trusted_msg["from_plugin"] = self.plugin_id
            trusted_msg["_rpc_connection_id"] = self._connection_id
            if trusted_msg.get("type") not in {"RPC_CANCEL", "RPC_DISCONNECT"}:
                trusted_msg["_rpc_reply_sender"] = self._make_reply_sender()
            try:
                ingress = state.plugin_control_ingress
                if ingress is None:
                    raise RpcClosedError("Plugin control router is not running")
                await ingress.enqueue(trusted_msg, is_current=lambda: not self._closed)
            except (asyncio.QueueFull, RpcClosedError, TimeoutError) as exc:
                if msg.get("type") not in {"RPC_CANCEL", "RPC_DISCONNECT"}:
                    code = "BUSY" if isinstance(exc, asyncio.QueueFull) else ("DEADLINE_EXCEEDED" if isinstance(exc, TimeoutError) else "CONNECTION_CLOSED")
                    await asyncio.wait_for(self.send_plugin_response(rpc_reply(trusted_msg, error={"code": code, "message": "Plugin control request was not admitted"})), timeout=0.25)
        except Exception as e:
            self.logger.warning("Failed to route comm message from plugin {}: {}", self.plugin_id, e)

    # ── ENTRY_UPDATE / STATIC_UI_REGISTER handlers ───────────────

    async def _handle_entry_update(self, msg: Dict[str, Any]) -> None:
        try:
            from plugin._types.events import EventHandler, EventMeta
            from plugin.core.state import state

            action = msg.get("action")
            entry_id = msg.get("entry_id")
            plugin_id = self.plugin_id
            incoming_pid = msg.get("plugin_id")
            if incoming_pid and incoming_pid != self.plugin_id:
                self.logger.warning(
                    "ENTRY_UPDATE plugin_id mismatch: expected={}, got={}",
                    self.plugin_id, incoming_pid,
                )
                return
            meta_dict = msg.get("meta")

            if not entry_id:
                self.logger.warning("ENTRY_UPDATE missing entry_id: {}", msg)
                return

            self.logger.info("Processing ENTRY_UPDATE: action={}, entry_id={}, plugin_id={}", action, entry_id, plugin_id)

            if action == "register":
                if not meta_dict:
                    self.logger.warning("ENTRY_UPDATE register missing meta: {}", msg)
                    return
                # Same bound the SDK enforces at registration: every later copy
                # or projection of the schema (GET /plugins, previews) recurses.
                if schema_depth_exceeds(meta_dict.get("output_schema")):
                    self.logger.warning(
                        "ENTRY_UPDATE register rejected: output_schema nests deeper than {} levels: entry_id={}, plugin_id={}",
                        MAX_SCHEMA_DEPTH, entry_id, plugin_id,
                    )
                    return
                ipc_metadata = {
                    **(meta_dict.get("metadata") if isinstance(meta_dict.get("metadata"), dict) else {}),
                    "_dynamic": True,
                    "_registered_via_ipc": True,
                }
                llm_fields = meta_dict.get("llm_result_fields")
                if isinstance(llm_fields, list):
                    ipc_metadata["llm_result_fields"] = llm_fields
                event_meta = EventMeta(
                    event_type="plugin_entry",
                    id=entry_id,
                    name=meta_dict.get("name", entry_id),
                    description=meta_dict.get("description", ""),
                    input_schema=meta_dict.get("input_schema"),
                    kind=meta_dict.get("kind", "action"),
                    auto_start=meta_dict.get("auto_start", False),
                    enabled=meta_dict.get("enabled", True),
                    dynamic=True,
                    metadata=ipc_metadata,
                )
                # Dynamic and static entries share one contract. Copying display fields alone makes /plugins report
                # timeout=null and no result schema for runtime entries, so Agent cuts long tasks at its default budget.
                # metadata is already synthesized above and dynamic is always true; do not overwrite either.
                for field_name, value in entry_contract_fields(meta_dict).items():
                    if field_name in ("metadata", "dynamic"):
                        continue
                    setattr(event_meta, field_name, value)
                handler = EventHandler(meta=event_meta, handler=lambda *args, **kwargs: None)
                state.register_event_handler(plugin_id, handler)
                self.logger.info("Dynamic entry registered: {} for plugin {}", entry_id, plugin_id)
            elif action == "unregister":
                state.unregister_event_handler(plugin_id, entry_id)
                self.logger.info("Dynamic entry unregistered: {} for plugin {}", entry_id, plugin_id)
            else:
                self.logger.warning("Unknown ENTRY_UPDATE action: {}", action)
        except Exception:
            self.logger.exception("Failed to handle ENTRY_UPDATE")

    async def _handle_static_ui_register(self, msg: Dict[str, Any]) -> None:
        try:
            from plugin.core.state import state
            plugin_id = self.plugin_id
            incoming_pid = msg.get("plugin_id")
            if incoming_pid and incoming_pid != plugin_id:
                self.logger.warning(
                    "STATIC_UI_REGISTER plugin_id mismatch: expected={}, got={}",
                    plugin_id,
                    incoming_pid,
                )
                return
            config = msg.get("config")
            if not isinstance(config, Mapping) or not config:
                self.logger.warning("STATIC_UI_REGISTER missing or invalid config from plugin {}", plugin_id)
                return
            directory_obj = config.get("directory")
            if not isinstance(directory_obj, str) or not directory_obj.strip():
                self.logger.warning(
                    "STATIC_UI_REGISTER rejected for plugin {}: missing or invalid directory {!r}",
                    plugin_id,
                    directory_obj,
                )
                return
            self.logger.info("Processing STATIC_UI_REGISTER: plugin_id={}", plugin_id)
            config_path_obj: Any = None
            with state.acquire_plugins_read_lock():
                plugin_meta_snapshot = state.plugins.get(plugin_id)
                if isinstance(plugin_meta_snapshot, Mapping):
                    config_path_obj = plugin_meta_snapshot.get("config_path")
            if config_path_obj is None:
                with state.acquire_plugin_hosts_read_lock():
                    host = state.plugin_hosts.get(plugin_id)
                    if host is not None:
                        config_path_obj = getattr(host, "config_path", None)

            resolved_dir = _resolve_contained_static_dir(
                directory_obj, config_path_obj, plugin_id=plugin_id
            )
            if resolved_dir is None:
                self.logger.warning(
                    "STATIC_UI_REGISTER rejected for plugin {}: directory {!r} is outside plugin directory or invalid (config_path={!r})",
                    plugin_id,
                    directory_obj,
                    config_path_obj,
                )
                return

            validated_config = dict(config)
            validated_config["directory"] = str(resolved_dir)

            updated = False
            with state.acquire_plugins_write_lock():
                plugin_meta = state.plugins.get(plugin_id)
                if isinstance(plugin_meta, dict):
                    current_config_path = plugin_meta.get("config_path")
                    if current_config_path is not None and current_config_path != config_path_obj:
                        revalidated_dir = _resolve_contained_static_dir(
                            directory_obj, current_config_path, plugin_id=plugin_id
                        )
                        if revalidated_dir is None:
                            self.logger.warning(
                                "STATIC_UI_REGISTER rejected for plugin {}: config_path changed during registration",
                                plugin_id,
                            )
                            return
                        validated_config["directory"] = str(revalidated_dir)
                    plugin_meta["static_ui_config"] = validated_config
                    state.plugins[plugin_id] = plugin_meta
                    updated = True
                    self.logger.info("Static UI registered for plugin {}: {}", plugin_id, validated_config.get("directory"))
                else:
                    self.logger.warning("Plugin {} not found in state.plugins", plugin_id)
                if updated:
                    state.invalidate_snapshot_cache("plugins")
        except Exception:
            self.logger.exception("Failed to handle STATIC_UI_REGISTER")

    async def _handle_service_port_update(self, msg: Dict[str, Any]) -> None:
        try:
            from plugin.core.service_proxy_registry import plugin_service_registry

            plugin_id = self.plugin_id
            token = msg.get("token")
            if not isinstance(token, str) or not token:
                self.logger.warning(
                    "Ignoring SERVICE_PORT_UPDATE without instance token for plugin {}",
                    plugin_id,
                )
                return
            port = msg.get("port")
            if port is None:
                if plugin_service_registry.unbind_port(plugin_id, token):
                    self._last_service_port_update_token = token
                    self.logger.info("Unbound local service port for plugin {}", plugin_id)
                return
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                self.logger.warning(
                    "Invalid port in SERVICE_PORT_UPDATE for plugin {}: {!r}",
                    plugin_id,
                    port,
                )
                return
            if plugin_service_registry.bind_port(plugin_id, token, port):
                self._last_service_port_update_token = token
                self.logger.info("Bound local service port {} for plugin {}", port, plugin_id)
            elif plugin_service_registry.is_current_token(plugin_id, token):
                # SDK `bind_port()` stops any previous managed server before emitting IPC;
                # clear the stale port binding so requests do not hit a released loopback port.
                if plugin_service_registry.unbind_port(plugin_id, token):
                    self._last_service_port_update_token = token
                self.logger.warning(
                    "Rejected SERVICE_PORT_UPDATE for plugin {} on reserved host port {}",
                    plugin_id,
                    port,
                )
            else:
                self.logger.debug(
                    "Ignoring stale SERVICE_PORT_UPDATE for plugin {} (port {})",
                    plugin_id,
                    port,
                )
        except Exception:
            self.logger.exception("Failed to handle SERVICE_PORT_UPDATE")

    async def _handle_llm_tool_register(self, msg: Dict[str, Any]) -> None:
        """Handle an LLM_TOOL_REGISTER IPC notification from a plugin.

        The plugin process emits this message after it has stored the
        handler locally as a dynamic entry (so ``host.trigger`` will hit
        it later). Our job is to register the same tool with
        ``main_server`` so the LLM can discover and call it. The actual
        dispatch path is plugin process ◄── ``host.trigger`` IPC ◄──
        ``/api/llm-tools/callback`` HTTP route ◄── ``main_server``.

        Errors are logged but never re-raised — the plugin already
        committed locally, and a transient ``main_server`` outage
        shouldn't crash the plugin's uplink consumer. Plugins that need
        the real outcome use ``register_llm_tool_async``, which goes
        through the request-response handler in
        ``plugin/server/messaging/handlers/llm_tools.py`` instead.
        """
        try:
            from plugin.server.messaging.llm_tool_registry import (
                RemoteToolError,
                parse_register_request,
                register_remote_tool,
            )

            incoming_pid = msg.get("plugin_id")
            if incoming_pid and incoming_pid != self.plugin_id:
                self.logger.warning(
                    "LLM_TOOL_REGISTER plugin_id mismatch: expected={}, got={}",
                    self.plugin_id, incoming_pid,
                )
                return

            fields = parse_register_request(msg)
            if fields is None:
                self.logger.warning("LLM_TOOL_REGISTER missing or invalid name: {}", msg.get("name"))
                return

            from plugin.server.application.plugins.project_sources import (
                plugin_in_development,
            )

            if await asyncio.to_thread(plugin_in_development, self.plugin_id):
                # A workbench project in development stays out of the main
                # dialogue; turning the state off reloads a running plugin,
                # which registers its tools again.
                self.logger.info(
                    "LLM tool not registered, the plugin is in development: plugin={} name={}",
                    self.plugin_id, fields["name"],
                )
                return

            try:
                await register_remote_tool(plugin_id=self.plugin_id, **fields)
            except RemoteToolError as exc:
                if exc.code != "plugin_stopped":
                    raise
                # Expected race with plugin stop; the message says whether
                # the host's withdrawal was confirmed.
                self.logger.info(
                    "LLM tool register dropped, plugin stopped meanwhile: plugin={} name={}: {}",
                    self.plugin_id, fields["name"], str(exc),
                )
                return
            self.logger.info(
                "LLM tool registered with main_server: plugin={} name={}",
                self.plugin_id, fields["name"],
            )
        except Exception:
            self.logger.exception("Failed to handle LLM_TOOL_REGISTER")

    async def _handle_llm_tool_unregister(self, msg: Dict[str, Any]) -> None:
        """Handle an LLM_TOOL_UNREGISTER IPC notification from a plugin."""
        try:
            from plugin.server.messaging.llm_tool_registry import (
                parse_unregister_request,
                unregister_remote_tool,
            )

            incoming_pid = msg.get("plugin_id")
            if incoming_pid and incoming_pid != self.plugin_id:
                self.logger.warning(
                    "LLM_TOOL_UNREGISTER plugin_id mismatch: expected={}, got={}",
                    self.plugin_id, incoming_pid,
                )
                return

            fields = parse_unregister_request(msg)
            if fields is None:
                self.logger.warning("LLM_TOOL_UNREGISTER missing or invalid name: {}", msg.get("name"))
                return

            await unregister_remote_tool(plugin_id=self.plugin_id, **fields)
            self.logger.info(
                "LLM tool unregistered from main_server: plugin={} name={}",
                self.plugin_id, fields["name"],
            )
        except Exception:
            self.logger.exception("Failed to handle LLM_TOOL_UNREGISTER")

    async def _handle_system_audit(self, msg: Dict[str, Any]) -> None:
        from plugin.server.application.plugins import capability_gate

        # plugin_id is the uplink's identity (stamped in _route_message).
        capability_gate.record_system_uses(self.plugin_id, msg)

    async def _handle_list_actions_update(self, msg: Dict[str, Any]) -> None:
        try:
            from plugin.core.state import state

            plugin_id = self.plugin_id
            actions = msg.get("actions")
            if not isinstance(actions, list):
                self.logger.warning("LIST_ACTIONS_UPDATE missing actions list from plugin {}", plugin_id)
                return

            updated = False
            with state.acquire_plugins_write_lock():
                plugin_meta = state.plugins.get(plugin_id)
                if isinstance(plugin_meta, dict):
                    plugin_meta["list_actions"] = [
                        dict(item) for item in actions if isinstance(item, dict)
                    ]
                    state.plugins[plugin_id] = plugin_meta
                    updated = True
                else:
                    self.logger.warning("Plugin {} not found in state.plugins", plugin_id)
                if updated:
                    state.invalidate_snapshot_cache("plugins")
            if updated:
                self.logger.info(
                    "List actions updated for plugin {}: {} actions",
                    plugin_id,
                    len(actions),
                )
        except Exception:
            self.logger.exception("Failed to handle LIST_ACTIONS_UPDATE")
