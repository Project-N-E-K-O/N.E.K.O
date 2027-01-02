"""Lean pre-warmed standby shell subprocess pool for dedicated on-demand plugins.

Keeps ``0`` shells by default (zero memory overhead when no dedicated on-demand
plugin is enabled) and at most ``1`` clean shell when enabled. Each shell loads
only ``plugin.core.child_runner`` (no plugin code, no credentials) and blocks on
a single ``BIND_PLUGIN`` handover before calling ``_plugin_process_runner``.

Any claim error, timeout, or dead shell gracefully returns ``None`` so
``PluginHost.start()`` transparently falls back to a standard process spawn.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import multiprocessing
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

from utils import process_creation
from plugin.core.child_runner import _standby_shell_runner
from plugin.logging_config import get_logger

logger = get_logger("core.standby_pool")

ENV_STANDBY_POOL_ENABLED = "NEKO_PLUGIN_STANDBY_POOL_ENABLED"
DEFAULT_MAX_SHELLS = 1
DEFAULT_READY_TIMEOUT_SECONDS = 10.0
DEFAULT_BIND_TIMEOUT_SECONDS = 2.0
DEFAULT_SHELL_TTL_SECONDS = 1800.0


def is_standby_pool_env_enabled() -> bool:
    """Return False only when explicitly disabled via ``NEKO_PLUGIN_STANDBY_POOL_ENABLED``."""
    raw = os.getenv(ENV_STANDBY_POOL_ENABLED, "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    return True


def _select_mp_context() -> Any:
    context: Any = multiprocessing
    if sys.platform == "darwin" and multiprocessing.get_start_method() == "fork":
        context = multiprocessing.get_context("spawn")
    return context


@dataclass
class _StandbyShell:
    process: Any
    parent_conn: Any
    stop_event: Any
    created_at: float
    pid: int | None
    terminated: bool = False
    _term_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)


def _terminate_shell_sync(
    shell: _StandbyShell,
    *,
    timeout: float = 2.0,
    graceful: bool = True,
) -> None:
    """Idempotent bounded stop and termination of one unclaimed standby shell.

    Always sets ``stop_event`` first and never blocks indefinitely on a full
    pipe: when ``graceful=False`` (e.g. cancelled/timed-out bind), skips pipe
    writes and terminates the process immediately so any stalled pipe sender
    unblocks with BrokenPipe/EOF.
    """
    with shell._term_lock:
        if shell.terminated:
            return
        shell.terminated = True

    try:
        shell.stop_event.set()
    except Exception:
        pass

    graceful_sent = False
    if graceful:
        send_done = threading.Event()

        def _send_stop() -> None:
            try:
                shell.parent_conn.send({"type": "STOP"})
            except Exception:
                pass
            finally:
                send_done.set()

        sender = threading.Thread(
            target=_send_stop,
            name="standby-shell-stop",
            daemon=True,
        )
        sender.start()
        graceful_sent = send_done.wait(timeout=min(0.25, max(0.05, float(timeout) / 4.0)))
        if graceful_sent:
            try:
                shell.parent_conn.close()
            except Exception:
                pass

    proc = shell.process
    if proc is not None:
        try:
            if graceful and graceful_sent and proc.is_alive():
                proc.join(timeout=max(0.1, float(timeout)))
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=min(1.0, max(0.1, float(timeout))))
            if proc.is_alive() and hasattr(proc, "kill"):
                proc.kill()
                proc.join(timeout=0.5)
        except Exception:
            pass

    if not graceful_sent:
        try:
            shell.parent_conn.close()
        except Exception:
            pass


class StandbyShellPool:
    """Bounded 0..1 pre-warmed clean child-process pool for dedicated on-demand plugins."""

    def __init__(
        self,
        *,
        max_size: int = DEFAULT_MAX_SHELLS,
        ready_timeout: float = DEFAULT_READY_TIMEOUT_SECONDS,
        bind_timeout: float = DEFAULT_BIND_TIMEOUT_SECONDS,
        shell_ttl_seconds: float = DEFAULT_SHELL_TTL_SECONDS,
    ) -> None:
        self._max_size = max(0, int(max_size))
        self._ready_timeout = max(0.5, float(ready_timeout))
        self._bind_timeout = max(0.2, float(bind_timeout))
        self._shell_ttl_seconds = max(30.0, float(shell_ttl_seconds))

        self._lock = threading.Lock()
        self._shells: deque[_StandbyShell] = deque()
        self._in_flight_parent_conns: set[Any] = set()
        self._warming: int = 0
        self._target_size: int = self._max_size
        self._warm_tasks: set[asyncio.Task[Any]] = set()
        self._closed: bool = False
        self._claimed_count: int = 0
        self._fallback_count: int = 0
        self._spawned_count: int = 0

    def has_ready_shell(self) -> bool:
        """Fast lock-protected check whether at least one live shell is ready to claim."""
        now = time.monotonic()
        with self._lock:
            if self._closed:
                return False
            for shell in self._shells:
                if shell.process.is_alive() and (now - shell.created_at) < self._shell_ttl_seconds:
                    return True
            return False

    def snapshot(self) -> dict[str, Any]:
        """Return lightweight pool telemetry for ``GET /plugin/runtime/overview``."""
        now = time.monotonic()
        with self._lock:
            alive_pids = [
                int(shell.pid)
                for shell in self._shells
                if shell.pid is not None
                and shell.process.is_alive()
                and (now - shell.created_at) < self._shell_ttl_seconds
            ]
            return {
                "enabled": is_standby_pool_env_enabled() and self._max_size > 0,
                "max_size": self._max_size,
                "ready_count": len(alive_pids),
                "ready_pids": alive_pids,
                "warming_count": self._warming,
                "spawned_total": self._spawned_count,
                "claimed_total": self._claimed_count,
                "fallback_total": self._fallback_count,
                "closed": self._closed,
            }

    def clear_inherited_references_after_fork(self) -> None:
        """Drop parent shell references in a forked child without stopping parent shells."""
        # Reinitialize the lock before touching pool state: a parent thread may
        # have held it across fork(), leaving the inherited copy permanently
        # locked in the child.
        self._lock = threading.Lock()
        shells = list(self._shells)
        in_flight_conns = list(self._in_flight_parent_conns)
        self._shells = deque()
        self._in_flight_parent_conns = set()
        self._warming = 0
        self._warm_tasks = set()
        for shell in shells:
            try:
                shell.parent_conn.close()
            except Exception:
                pass
        for conn in in_flight_conns:
            try:
                conn.close()
            except Exception:
                pass

    def _spawn_one_shell_sync(self) -> _StandbyShell | None:
        context = _select_mp_context()
        parent_conn, child_conn = context.Pipe(duplex=True)
        stop_event = context.Event()
        # Only pass os.getpid() as parent_pid under fork; under forkserver the
        # child's actual ppid is the forkserver daemon, not this caller, and
        # spawn/forkserver children do not inherit parent_conn so pipe EOF
        # already detects parent death cleanly.
        start_method = ""
        try:
            start_method = str(context.get_start_method() or "")
        except Exception:
            start_method = ""
        parent_pid = os.getpid() if start_method == "fork" else None
        proc = context.Process(
            target=_standby_shell_runner,
            args=(child_conn, stop_event, parent_pid),
            daemon=False,
        )
        # Track parent_conn across process start so Linux fork children close
        # the inherited parent pipe end in clear_inherited_references_after_fork(),
        # guaranteeing child_conn observes EOF if the parent dies unexpectedly.
        with self._lock:
            self._in_flight_parent_conns.add(parent_conn)
        try:
            process_creation.start(proc, deadline=time.monotonic() + self._ready_timeout)
        except Exception as exc:
            logger.debug("Standby shell process start failed: {}", exc)
            for conn in (parent_conn, child_conn):
                try:
                    conn.close()
                except Exception:
                    pass
            return None
        finally:
            with self._lock:
                self._in_flight_parent_conns.discard(parent_conn)
            # Close child end in parent so EOF is observed cleanly across fork/spawn.
            try:
                child_conn.close()
            except Exception:
                pass

        shell = _StandbyShell(
            process=proc,
            parent_conn=parent_conn,
            stop_event=stop_event,
            created_at=time.monotonic(),
            pid=proc.pid,
        )
        deadline = time.monotonic() + self._ready_timeout
        try:
            while time.monotonic() < deadline:
                if not proc.is_alive():
                    _terminate_shell_sync(shell, timeout=0.5)
                    return None
                wait_slice = min(0.2, max(0.01, deadline - time.monotonic()))
                if parent_conn.poll(wait_slice):
                    reply = parent_conn.recv()
                    if isinstance(reply, dict) and reply.get("type") == "STANDBY_READY":
                        shell.pid = proc.pid
                        with self._lock:
                            closed = self._closed
                        if closed:
                            _terminate_shell_sync(shell, timeout=0.5, graceful=False)
                            return None
                        return shell
                    break
        except Exception as exc:
            logger.debug("Standby shell ready handshake failed: {}", exc)
        _terminate_shell_sync(shell, timeout=0.5, graceful=False)
        return None

    async def ensure_warm(self, *, target_size: int = 1) -> int:
        """Ensure up to ``min(target_size, max_size)`` clean shells are ready.

        Passing ``target_size=0`` retires all idle standby shells (both expired
        and unneeded live shells) while keeping the pool open for future use.
        """
        env_enabled = is_standby_pool_env_enabled() and self._max_size > 0
        desired = min(max(0, int(target_size)), self._max_size) if env_enabled else 0

        # Phase 1: prune expired/dead shells and retire any surplus above
        # desired before reserving warming slots so cancellation during cleanup
        # can never leak self._warming.
        stale: list[_StandbyShell] = []
        now = time.monotonic()
        with self._lock:
            if self._closed:
                return 0
            self._target_size = desired
            live: deque[_StandbyShell] = deque()
            while self._shells:
                shell = self._shells.popleft()
                if (
                    len(live) < desired
                    and shell.process.is_alive()
                    and (now - shell.created_at) < self._shell_ttl_seconds
                ):
                    live.append(shell)
                else:
                    stale.append(shell)
            self._shells = live

        for dead_shell in stale:
            await asyncio.to_thread(_terminate_shell_sync, dead_shell, timeout=0.5)

        if desired == 0:
            return 0

        to_spawn = 0
        with self._lock:
            if self._closed:
                return 0
            deficit = desired - (len(self._shells) + self._warming)
            if deficit > 0:
                to_spawn = deficit
                self._warming += to_spawn

        if to_spawn <= 0:
            with self._lock:
                return len(self._shells)

        remaining_reserved = to_spawn
        try:
            for _ in range(to_spawn):
                shell: _StandbyShell | None = None
                spawn_task: asyncio.Task[_StandbyShell | None] = asyncio.create_task(
                    asyncio.to_thread(self._spawn_one_shell_sync)
                )
                with self._lock:
                    self._warm_tasks.add(spawn_task)
                remaining_reserved -= 1

                def _detach_warm_task(t: asyncio.Task[Any]) -> None:
                    with self._lock:
                        self._warm_tasks.discard(t)

                spawn_task.add_done_callback(_detach_warm_task)
                try:
                    shell = await asyncio.shield(spawn_task)
                except asyncio.CancelledError:
                    def _cleanup_cancelled_spawn(done_task: asyncio.Task[_StandbyShell | None]) -> None:
                        with self._lock:
                            self._warming = max(0, self._warming - 1)
                        if done_task.cancelled():
                            return
                        try:
                            late_shell = done_task.result()
                        except Exception:
                            late_shell = None
                        if late_shell is not None:
                            threading.Thread(
                                target=_terminate_shell_sync,
                                args=(late_shell,),
                                kwargs={"timeout": 0.5},
                                daemon=True,
                            ).start()

                    spawn_task.add_done_callback(_cleanup_cancelled_spawn)
                    raise
                except Exception as exc:
                    logger.debug("Standby shell warm failed: {}", exc)
                    shell = None

                discard_shell: _StandbyShell | None = None
                with self._lock:
                    self._warming = max(0, self._warming - 1)
                    if shell is not None:
                        self._spawned_count += 1
                        if self._closed or len(self._shells) >= min(self._max_size, self._target_size):
                            discard_shell = shell
                        else:
                            self._shells.append(shell)
                if discard_shell is not None:
                    await asyncio.to_thread(_terminate_shell_sync, discard_shell, timeout=0.5)
        finally:
            if remaining_reserved > 0:
                with self._lock:
                    self._warming = max(0, self._warming - remaining_reserved)

        with self._lock:
            return len(self._shells)

    def _pop_candidate_sync(self) -> tuple[_StandbyShell | None, list[_StandbyShell]]:
        now = time.monotonic()
        stale: list[_StandbyShell] = []
        with self._lock:
            if self._closed:
                return None, stale
            while self._shells:
                shell = self._shells.popleft()
                if shell.process.is_alive() and (now - shell.created_at) < self._shell_ttl_seconds:
                    return shell, stale
                stale.append(shell)
            return None, stale

    def _bind_shell_sync(
        self,
        shell: _StandbyShell,
        payload: dict[str, Any],
        timeout: float,
    ) -> bool:
        try:
            shell.parent_conn.send(payload)
            if shell.parent_conn.poll(max(0.1, float(timeout))):
                reply = shell.parent_conn.recv()
                if isinstance(reply, dict) and reply.get("type") == "BIND_ACK":
                    try:
                        shell.parent_conn.close()
                    except Exception:
                        pass
                    return bool(shell.process.is_alive())
        except Exception as exc:
            logger.debug("Standby shell bind failed: {}", exc)
        _terminate_shell_sync(shell, timeout=0.5, graceful=False)
        return False

    async def try_claim(
        self,
        *,
        plugin_id: str,
        entry_point: str,
        config_path: Path,
        downlink_endpoint: str,
        uplink_endpoint: str,
        uplink_token: str,
        startup_options: dict[str, Any],
        message_uplink_endpoint: str,
        image_uplink_endpoint: str | None = None,
        video_endpoint: str | None = None,
        model_gateway_options: dict[str, str] | None = None,
        service_options: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[Any, Any] | None:
        """Attempt to claim a ready standby shell and bind it to ``plugin_id``.

        Returns ``(process, stop_event)`` on success, or ``None`` on any miss or
        failure so the caller cleanly falls back to spawning a fresh process.
        """
        shell, stale = self._pop_candidate_sync()
        for dead_shell in stale:
            await asyncio.to_thread(_terminate_shell_sync, dead_shell, timeout=0.5)
        if shell is None:
            return None

        bind_payload: dict[str, Any] = {
            "type": "BIND_PLUGIN",
            "plugin_id": plugin_id,
            "entry_point": entry_point,
            "config_path": str(config_path),
            "downlink_endpoint": downlink_endpoint,
            "uplink_endpoint": uplink_endpoint,
            "uplink_token": uplink_token,
            "startup_options": dict(startup_options),
            "message_uplink_endpoint": message_uplink_endpoint,
            "image_uplink_endpoint": image_uplink_endpoint,
            "video_endpoint": video_endpoint,
            "model_gateway_options": dict(model_gateway_options or {}),
            "service_options": dict(service_options or {}),
            "neko_env": {
                k: v for k, v in os.environ.items() if k.startswith("NEKO_")
            },
        }
        effective_timeout = (
            min(float(timeout), self._bind_timeout)
            if timeout is not None and timeout > 0
            else self._bind_timeout
        )
        bind_task = asyncio.create_task(
            asyncio.to_thread(self._bind_shell_sync, shell, bind_payload, effective_timeout)
        )
        try:
            # Enforce one unified deadline across both send() and ACK polling.
            bound = await asyncio.wait_for(asyncio.shield(bind_task), timeout=effective_timeout)
        except asyncio.CancelledError:
            cleanup_task = asyncio.create_task(self._cleanup_cancelled_claim(bind_task, shell))
            while not cleanup_task.done():
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    continue
            raise
        except (asyncio.TimeoutError, TimeoutError):
            await self._cleanup_cancelled_claim(bind_task, shell)
            with self._lock:
                self._fallback_count += 1
            return None
        except Exception:
            await self._cleanup_cancelled_claim(bind_task, shell)
            with self._lock:
                self._fallback_count += 1
            return None

        if not bound:
            with self._lock:
                self._fallback_count += 1
            return None

        with self._lock:
            self._claimed_count += 1
        logger.info(
            "Claimed pre-warmed standby shell (pid={}) for plugin '{}'",
            shell.process.pid,
            plugin_id,
        )
        return shell.process, shell.stop_event

    async def _cleanup_cancelled_claim(
        self,
        bind_task: asyncio.Task[bool],
        shell: _StandbyShell,
    ) -> None:
        # Force-terminate shell without writing to the potentially full pipe so
        # any blocked send() in bind_task unblocks immediately with BrokenPipe/EOF.
        await asyncio.to_thread(_terminate_shell_sync, shell, timeout=0.5, graceful=False)
        try:
            await asyncio.wait_for(asyncio.shield(bind_task), timeout=1.0)
        except Exception:
            pass

    async def shutdown(self, *, timeout: float = 2.0) -> None:
        """Stop and discard every unclaimed and in-flight warming standby shell."""
        with self._lock:
            self._closed = True
            shells = list(self._shells)
            self._shells.clear()
            warm_tasks = [t for t in self._warm_tasks if not t.done()]
        for shell in shells:
            await asyncio.to_thread(_terminate_shell_sync, shell, timeout=timeout)
        if warm_tasks:
            # Wait without cancelling in-flight spawn tasks so late-returning
            # worker threads still have an owner to reap their shell process.
            done, pending = await asyncio.wait(
                warm_tasks,
                timeout=max(0.5, float(timeout)),
            )
            for task in done:
                if not task.cancelled():
                    try:
                        late_shell = task.result()
                    except Exception:
                        late_shell = None
                    if isinstance(late_shell, _StandbyShell):
                        await asyncio.to_thread(
                            _terminate_shell_sync,
                            late_shell,
                            timeout=0.5,
                            graceful=False,
                        )
            for task in pending:
                def _reap_late_warm_shell(done_task: asyncio.Task[Any]) -> None:
                    if done_task.cancelled():
                        return
                    try:
                        late_shell = done_task.result()
                    except Exception:
                        late_shell = None
                    if isinstance(late_shell, _StandbyShell):
                        threading.Thread(
                            target=_terminate_shell_sync,
                            args=(late_shell,),
                            kwargs={"timeout": 0.5, "graceful": False},
                            daemon=True,
                        ).start()

                task.add_done_callback(_reap_late_warm_shell)
        # Drain any shells appended concurrently before warm tasks observed _closed.
        with self._lock:
            extra_shells = list(self._shells)
            self._shells.clear()
        for shell in extra_shells:
            await asyncio.to_thread(_terminate_shell_sync, shell, timeout=0.5, graceful=False)

    def reopen(self) -> None:
        """Reopen the process-wide pool after lifecycle shutdown/restart."""
        with self._lock:
            self._closed = False

    def reopen_for_tests(self) -> None:
        """Reset closed latch and counters after test teardown."""
        with self._lock:
            self._closed = False
            self._claimed_count = 0
            self._fallback_count = 0
            self._spawned_count = 0


_standby_shell_pool = StandbyShellPool()


def get_standby_shell_pool() -> StandbyShellPool:
    """Return the process-wide ``StandbyShellPool`` singleton."""
    return _standby_shell_pool


def clear_inherited_standby_pool_after_fork() -> None:
    """Fork hook clearing inherited standby-shell handles in child processes."""
    _standby_shell_pool.clear_inherited_references_after_fork()


__all__ = [
    "DEFAULT_MAX_SHELLS",
    "ENV_STANDBY_POOL_ENABLED",
    "StandbyShellPool",
    "clear_inherited_standby_pool_after_fork",
    "get_standby_shell_pool",
    "is_standby_pool_env_enabled",
]
