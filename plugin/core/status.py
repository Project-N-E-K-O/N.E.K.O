from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import os
import threading
import weakref
from typing import Any, Dict, Optional

from plugin.logging_config import logger

from plugin.settings import (
    STATUS_CONSUMER_SHUTDOWN_TIMEOUT,
    STATUS_MESSAGE_DEFAULT_MAX_COUNT,
    STATUS_CONSUMER_SLEEP_INTERVAL,
)
from plugin.utils.time_utils import now_iso

_ACTIVE_STATUS_MANAGERS_LOCK = threading.Lock()
# Keyed by ``id`` because the manager is a (non-hashable) dataclass. Storing
# explicit ``weakref.ref`` entries in a plain dict guarantees every mutation
# happens strictly under ``_ACTIVE_STATUS_MANAGERS_LOCK`` (no hidden GC callback
# mutating the dict during iteration).
_ACTIVE_STATUS_MANAGERS: "dict[int, weakref.ref[PluginStatusManager]]" = {}


def _reset_active_status_managers_after_fork() -> None:
    """Reinitialize module-level status manager registry state in a forked child."""
    global _ACTIVE_STATUS_MANAGERS_LOCK, _ACTIVE_STATUS_MANAGERS
    # Reinitialize lock and map without acquiring a potentially held parent lock.
    _ACTIVE_STATUS_MANAGERS_LOCK = threading.Lock()
    _ACTIVE_STATUS_MANAGERS = {}


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_active_status_managers_after_fork)


def _register_active_status_manager(manager: "PluginStatusManager") -> None:
    with _ACTIVE_STATUS_MANAGERS_LOCK:
        _ACTIVE_STATUS_MANAGERS[id(manager)] = weakref.ref(manager)


def _unregister_active_status_manager(manager: "PluginStatusManager") -> None:
    with _ACTIVE_STATUS_MANAGERS_LOCK:
        ref = _ACTIVE_STATUS_MANAGERS.get(id(manager))
        if ref is not None and (ref() is manager or ref() is None):
            _ACTIVE_STATUS_MANAGERS.pop(id(manager), None)


def notify_plugin_status_available() -> None:
    """Wake every running status consumer; safe to call from any thread or loop."""
    with _ACTIVE_STATUS_MANAGERS_LOCK:
        managers = []
        dead_ids = []
        for manager_id, ref in _ACTIVE_STATUS_MANAGERS.items():
            manager = ref()
            if manager is None:
                dead_ids.append(manager_id)
            else:
                managers.append(manager)
        for manager_id in dead_ids:
            _ACTIVE_STATUS_MANAGERS.pop(manager_id, None)
    for manager in managers:
        manager.notify_status_available()


@dataclass
class PluginStatusManager:
    """
    Plugin status manager.
    
    Responsibilities:
    - Status storage and queries
    - Status-consumer background task management
    """
    logger: Any = field(default_factory=lambda: logger.bind(component="status"))
    _plugin_status: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    
    # Status-consumer task resources.
    _status_consumer_task: Optional[asyncio.Task] = field(default=None, init=False)
    _shutdown_event: Optional[asyncio.Event] = field(default=None, init=False)
    _wake_target: Optional[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(
        default=None, init=False
    )
    _plugin_hosts_getter: Optional[callable] = field(default=None, init=False)

    @property
    def _status_event(self) -> Optional[asyncio.Event]:
        """Current consumer wake event, or ``None`` when no consumer is bound."""
        target = self._wake_target
        return target[1] if target is not None else None
    
    def __post_init__(self):
        """Initialize async resources lazily, creating Event on the correct event loop."""
        # Create on first use, avoiding Event creation during module import.
        pass
    
    def _ensure_shutdown_event(self) -> None:
        """Ensure shutdown_event exists (lazy initialization)."""
        if self._shutdown_event is None:
            self._shutdown_event = asyncio.Event()

    def _ensure_status_event(self) -> asyncio.Event:
        target = self._wake_target
        if target is None:
            event = asyncio.Event()
            self._wake_target = (asyncio.get_running_loop(), event)
            return event
        return target[1]

    def notify_status_available(self) -> None:
        """Wake the status consumer; callable from any thread."""
        target = self._wake_target
        if target is None:
            return
        loop, event = target
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            # Called from a plain thread: hand over through the owner loop below.
            running = None
        if running is loop:
            event.set()
            return
        if loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            # The loop closed between the check and the call; nothing is left to wake.
            pass

    def apply_status_update(self, plugin_id: str, status: Dict[str, Any], source: str) -> None:
        """Internal helper to apply plugin status consistently."""
        if not plugin_id:
            return
        with self._lock:
            self._plugin_status[plugin_id] = {
                "plugin_id": plugin_id,
                "status": status,
                "updated_at": now_iso(),
                "source": source,
            }
        self.logger.debug("插件id:%s  插件状态已更新 (来源: %s)", plugin_id, source)

    def update_plugin_status(self, plugin_id: str, status: Dict[str, Any]) -> None:
        """Called by in-process code to update status directly in the main process."""
        self.apply_status_update(plugin_id, status, source="main_process_direct")

    def get_plugin_status(self, plugin_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Get current in-process plugin status.
        - plugin_id=None: return {plugin_id: status, ...}
        - Otherwise return this plugin's status only (possibly empty dict)
        """
        from plugin.core.state import state
        with self._lock:
            cached = {pid: s.copy() for pid, s in self._plugin_status.items()}

        # Use cached snapshots to avoid lock contention.
        plugins_snapshot = state.get_plugins_snapshot_cached(timeout=1.0)
        hosts_snapshot = state.get_plugin_hosts_snapshot_cached(timeout=1.0)
        registered_plugin_ids = list(plugins_snapshot.keys())
        plugin_hosts_snapshot = hosts_snapshot

        def _build_synthetic(pid: str, status: str) -> Dict[str, Any]:
            return {
                "plugin_id": pid,
                "status": {"status": status},
                "updated_at": now_iso(),
                "source": "main_process_synthetic",
            }

        for pid in registered_plugin_ids:
            cached.setdefault(pid, _build_synthetic(pid, "stopped"))

        for pid, host in plugin_hosts_snapshot.items():
            alive = False
            try:
                is_alive = getattr(host, "is_alive", None)
                if callable(is_alive):
                    alive = bool(is_alive())
            except Exception as e:
                self.logger.debug("检查插件 %s 存活状态时出错: %s", pid, e)
                alive = False

            existing = cached.get(pid)
            if existing is None or existing.get("source") == "main_process_synthetic":
                if alive:
                    plugin_state = "running"
                else:
                    plugin_state = "crashed"
                    try:
                        proc = getattr(host, "process", None)
                        exitcode = getattr(proc, "exitcode", None) if proc is not None else None
                        if exitcode == 0:
                            plugin_state = "stopped"
                    except Exception:
                        plugin_state = "crashed"
                cached[pid] = _build_synthetic(pid, plugin_state)

        if plugin_id is None:
            return cached
        return cached.get(plugin_id, _build_synthetic(plugin_id, "stopped"))

    async def start_status_consumer(self, plugin_hosts_getter: callable) -> None:
        """
        Start status-consumer task.
        
        Args:
            plugin_hosts_getter: Callback returning plugin_hosts dictionary
        """
        self._plugin_hosts_getter = plugin_hosts_getter
        if self._status_consumer_task is not None and not self._status_consumer_task.done():
            # A running consumer keeps waiting on the events it already holds; replacing
            # them would leave it asleep on an event nobody signals any more. Wake it so
            # it inspects the updated getter right away.
            self.notify_status_available()
            return
        # Recreate each startup; reusing a set event would exit tasks immediately.
        self._shutdown_event = asyncio.Event()
        self._wake_target = (asyncio.get_running_loop(), asyncio.Event())
        self._status_consumer_task = asyncio.create_task(self._consume_status())
        self.logger.debug("Started status consumer task")

    async def shutdown_status_consumer(self, timeout: float = STATUS_CONSUMER_SHUTDOWN_TIMEOUT) -> None:
        """
        Stop status-consumer task.
        
        Args:
            timeout: Timeout waiting for task exit
        """
        self.logger.debug("Shutting down status consumer")
        
        if self._status_consumer_task and not self._status_consumer_task.done():
            self._ensure_shutdown_event()
            self._shutdown_event.set()
            self.notify_status_available()
            try:
                await asyncio.wait_for(self._status_consumer_task, timeout=timeout)
            except asyncio.TimeoutError:
                self.logger.warning("Status consumer didn't stop in time, cancelling")
                self._status_consumer_task.cancel()
                try:
                    await self._status_consumer_task
                except asyncio.CancelledError:
                    pass
        
        self.logger.debug("Status consumer shutdown complete")
    
    async def _wait_status_event(self, status_event: asyncio.Event, timeout: float | None) -> None:
        if timeout is None:
            await status_event.wait()
            return
        try:
            async with asyncio.timeout(timeout):
                await status_event.wait()
        except TimeoutError:
            # Timed fallback expired for a host that does not push wake signals.
            pass

    async def _consume_status(self) -> None:
        """
        Background status-consumer task.
        
        Consume status-update messages from all plugin status queues. The task sleeps
        until a plugin communication manager reports a status frame (or shutdown).
        """
        self._ensure_shutdown_event()
        status_event = self._ensure_status_event()
        _register_active_status_manager(self)
        try:
            await self._consume_status_loop(status_event)
        finally:
            _unregister_active_status_manager(self)
            target = self._wake_target
            if target is not None and target[1] is status_event:
                self._wake_target = None

    async def _consume_status_loop(self, status_event: asyncio.Event) -> None:
        while not self._shutdown_event.is_set():
            try:
                # Clear before looking: a frame arriving after this point sets the event
                # again, so the wait below cannot miss it.
                status_event.clear()
                if not self._plugin_hosts_getter:
                    await self._wait_status_event(status_event, 1.0)
                    continue
                
                plugin_hosts = self._plugin_hosts_getter()
                if not plugin_hosts:
                    # Registering via production paths wakes immediately via
                    # notify_plugin_status_available(); keep a 1s fallback so custom
                    # getters that populate hosts later still recover promptly.
                    await self._wait_status_event(status_event, 1.0)
                    continue
                
                has_more = False
                saw_comm_manager = False
                all_push_capable = True
                # Iterate all plugins, consuming status messages.
                for plugin_id, host in plugin_hosts.items():
                    try:
                        # Get communication resource manager.
                        comm_manager = getattr(host, "comm_manager", None)
                        if not comm_manager:
                            continue
                        saw_comm_manager = True
                        if getattr(comm_manager, "_notifies_status_manager", False) is not True:
                            all_push_capable = False
                        
                        # Retrieve status messages in batches.
                        messages = comm_manager.get_status_messages(max_count=STATUS_MESSAGE_DEFAULT_MAX_COUNT)
                        if isinstance(messages, list) and len(messages) >= STATUS_MESSAGE_DEFAULT_MAX_COUNT:
                            has_more = True
                        for msg in messages:
                            if msg.get("type") == "STATUS_UPDATE":
                                # Call status-update method directly.
                                self.apply_status_update(
                                    plugin_id=msg.get("plugin_id"),
                                    status=msg.get("data", {}),
                                    source="child_process"
                                )
                    except (AttributeError, KeyError) as e:
                        self.logger.warning(f"Invalid status message format for plugin {plugin_id}: {e}")
                    except Exception as e:
                        self.logger.exception(f"Error consuming status for plugin {plugin_id}: {e}")
                
                if self._shutdown_event.is_set():
                    break
                if has_more:
                    # A full batch means more is probably queued: keep draining.
                    await asyncio.sleep(0)
                elif not saw_comm_manager:
                    # Registered hosts may not have attached comm_manager yet; keep a 1s
                    # timed fallback so later attachment without a wake signal still recovers.
                    await self._wait_status_event(status_event, 1.0)
                elif all_push_capable:
                    await self._wait_status_event(status_event, None)
                else:
                    # A host that cannot signal new frames still needs the timed look.
                    await self._wait_status_event(status_event, STATUS_CONSUMER_SLEEP_INTERVAL)
                
            except (OSError, RuntimeError) as e:
                # System-level error.
                if not self._shutdown_event.is_set():
                    self.logger.error(f"System error in status consumer: {e}")
                await asyncio.sleep(1)
            except Exception as e:
                # Other unknown exceptions.
                if not self._shutdown_event.is_set():
                    self.logger.exception(f"Unexpected error in status consumer: {e}")
                await asyncio.sleep(1)


status_manager = PluginStatusManager()
