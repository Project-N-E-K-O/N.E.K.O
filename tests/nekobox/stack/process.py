"""Start, talk to and stop the stack under test from the orchestrator.

Parent side. Builds the child's environment, starts
``tests.nekobox.stack.child_main`` with the same interpreter, waits until both
servers answer their health check, and wraps the control channel.

The environment is where isolation starts:

- The storage root and anchor point at the run directory, telemetry is off and
  the real-data write guard is armed in the child: the same three things
  ``tests.process_isolation.child_process_env`` sets, set here directly so
  that this process imports no product module (see ``build_child_env``). The
  guard is armed in this process first (``arm_write_guard``): it works out
  this machine's real data directories and from then on refuses any write
  below them, here and in the child, and keeps what it refused for the run
  record.
- Every port the product reads from the environment is moved off the
  application's defaults, so a sandbox can run next to the real application.
- Cloud save is off, the community base URL points at a dead loopback port,
  and the event-loop stall watchdog is off (a clock jump looks like a stall).

One :class:`StackProcess` lives as long as its run and can start the stack
more than once: the application being closed and opened again is the child
stopped (in order, or killed) and started later in simulated time on the same
data root. Each start is a "boot" with its own number.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from tests.nekobox import filelock, paths
from tests.nekobox.stack.provision import RunPaths

READY_TIMEOUT_SECONDS = 300.0
STOP_TIMEOUT_SECONDS = 75.0
DEAD_LOOPBACK_URL = "http://127.0.0.1:9"

_PORT_ENV = {
    "main": "NEKO_MAIN_SERVER_PORT",
    "memory": "NEKO_MEMORY_SERVER_PORT",
    "monitor": "NEKO_MONITOR_SERVER_PORT",
    "commenter": "NEKO_COMMENTER_SERVER_PORT",
    "tool": "NEKO_TOOL_SERVER_PORT",
    "user_plugin": "NEKO_USER_PLUGIN_SERVER_PORT",
    "zmq_session_pub": "NEKO_ZMQ_SESSION_PUB_PORT",
    "zmq_agent_push": "NEKO_ZMQ_AGENT_PUSH_PORT",
    "zmq_analyze_push": "NEKO_ZMQ_ANALYZE_PUSH_PORT",
}
#: Ports the child binds itself; they must be free before it starts.
_BOUND_PORTS = ("main", "memory", "control", "zmq_session_pub", "zmq_agent_push", "zmq_analyze_push")
_DROPPED_ENV_PREFIXES = ("NEKO_STORAGE_",)
#: The variables the product takes its storage root from (selected root and
#: anchor). The names belong to ``utils/storage/layout.py``; they are spelled
#: out here so that this process does not have to import the product for them.
STORAGE_ROOT_ENV = ("NEKO_STORAGE_SELECTED_ROOT", "NEKO_STORAGE_ANCHOR_ROOT")
_DROPPED_ENV = ("_NEKO_MAIN_SERVER_INITIALIZED", "NEKO_MERGED", "NEKO_LAUNCH_MODE")


class StackError(RuntimeError):
    """The stack under test did not start, answered wrongly, or died."""


def arm_write_guard():
    """Arm the real-data write guard in this process; returns the guard module.

    From here on a create, change or delete below one of this machine's real
    N.E.K.O data directories raises ``PermissionError`` before the OS is asked,
    in this process and in every Python child that gets its environment from
    :func:`build_child_env`.
    """
    from tests import real_data_write_guard

    real_data_write_guard.install()
    return real_data_write_guard.core


def port_is_free(port: int) -> bool:
    if not 0 < port < 65536:
        return False  # a later block of a plan that started near the top of the range
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick_ports(plan_for_base, base: int, *, attempts: int = 8, step: int = 100) -> dict[str, int]:
    """The first port plan whose bound ports are all free, starting at ``base``."""
    for attempt in range(attempts):
        plan = plan_for_base(base + attempt * step)
        if all(port_is_free(plan[name]) for name in _BOUND_PORTS):
            return plan
    raise StackError(f"no free port block found from {base} in {attempts} attempts")


#: The product's own switch for "is this user in the Chinese content region"
#: (which sites proactive chat reads, which search engine). Unset, the product
#: goes by the machine's locale.
CONTENT_REGION_ENV = "NEKO_IS_CHINA_REGION"


class PortReservation:
    """The ports of one run, held so that no other run started meanwhile picks any of them.

    Whether a port is free can only be asked, not held: two orchestrators that
    ask in the same second both hear "free" and the second stack fails to
    bind; and while a run's application is closed (overnight, a day away) its
    ports are free for anybody who asks. So every port of a run's plan is
    reserved for as long as the run lasts, with the operating system's lock
    on a file named after the port (see :mod:`tests.nekobox.filelock`): one
    process has it at a time, and it is free again the moment that process
    is gone. By port, not by the block's base: two bases a few numbers apart
    give plans that share ports.
    """

    def __init__(self, locks: list[filelock.HeldLock]) -> None:
        self._locks = list(locks)
        self.paths = [lock.path for lock in self._locks]

    def release(self) -> None:
        for lock in self._locks:
            lock.release()


def _hold_ports(directory: Path, ports: list[int]) -> list[filelock.HeldLock] | None:
    """Reserve every one of ``ports``, or none of them: None when another run has any."""
    note = {"pid": os.getpid(), "since": time.strftime("%Y-%m-%dT%H:%M:%S")}
    held: list[filelock.HeldLock] = []
    try:
        for port in ports:
            try:
                lock = filelock.try_hold(directory / f"{port}.lock", note=note)
            except PermissionError:
                lock = None  # somebody else's file, in a place shared with other users: theirs
            if lock is None:
                break
            held.append(lock)
        else:
            return held
    except BaseException:
        for lock in held:
            lock.release()
        raise
    for lock in held:
        lock.release()
    return None


def reserve_ports(
    plan_for_base, base: int, *, attempts: int = 8, step: int = 100, lock_dir: Path | None = None
) -> tuple[dict[str, int], PortReservation]:
    """The first port plan from ``base`` none of whose ports another run holds and whose bound ports are free.

    Returns the plan and its reservation; release the reservation when the run is over.
    """
    directory = lock_dir or paths.port_locks_dir()
    for attempt in range(attempts):
        plan = plan_for_base(base + attempt * step)
        ports = sorted({int(port) for port in plan.values()})
        if not all(0 < port < 65536 for port in ports):
            continue  # a later block of a plan that started near the top of the range
        locks = _hold_ports(directory, ports)
        if locks is None:
            continue  # another run has one of these ports
        reservation = PortReservation(locks)
        try:
            free = all(port_is_free(plan[name]) for name in _BOUND_PORTS)
        except BaseException:
            reservation.release()
            raise
        if free:
            return plan, reservation
        reservation.release()
    raise StackError(f"no free port block found from {base} in {attempts} attempts")


def build_child_env(
    layout: RunPaths, ports: dict[str, int], *, language: str, instance_id: str, china_region: bool | None = None
) -> dict[str, str]:
    """The environment of the child process. Requires :func:`arm_write_guard` first.

    Sets what ``tests.process_isolation.child_process_env`` sets (storage root,
    telemetry off, the write guard) without calling it: that helper imports
    ``utils.storage.layout`` for the two variable names, which brings
    ``config`` and the product's logger module into this process. The
    orchestrator imports no product module; a unit test holds the two in step.
    """
    from tests import real_data_write_guard
    from tests.process_isolation import TELEMETRY_OPT_OUT_ENV

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_DROPPED_ENV_PREFIXES) and key not in _DROPPED_ENV
    }
    for name, variable in _PORT_ENV.items():
        env[variable] = str(ports[name])
    no_proxy = [item for item in env.get("NO_PROXY", env.get("no_proxy", "")).split(",") if item.strip()]
    for host in ("127.0.0.1", "localhost"):
        if host not in no_proxy:
            no_proxy.append(host)
    env.update(
        {
            "NEKO_INSTANCE_ID": instance_id,
            "NEKO_LANGUAGE": language,
            # Any non-empty value turns cloud save (and the Steam Auto-Cloud import) off.
            "NEKO_CLOUDSAVE_DISABLED": "nekobox",
            # Client registration and community calls go nowhere.
            "NEKO_SOCIAL_BASE_URL": DEAD_LOOPBACK_URL,
            "NEKO_PROACTIVE_FEEDBACK_UPLOAD_PAUSED": "1",
            # Voice is out of scope; this also keeps the child from reading the
            # user's wake-word preference under the real app-data directory.
            "NEKO_WAKE_WORD_ENABLED": "0",
            # The stall watchdog measures heartbeat gaps on the monotonic clock.
            "NEKO_LOOP_STALL_THRESHOLD_MS": "0",
            "NO_PROXY": ",".join(no_proxy),
            "no_proxy": ",".join(no_proxy),
            # A temp directory of the run's own: the product keeps lock files
            # (and other scratch files) under the temp directory, and a sandbox
            # should neither share those with the real application nor depend
            # on the permissions of a directory another process created.
            "TEMP": str(layout.tmp),
            "TMP": str(layout.tmp),
            "TMPDIR": str(layout.tmp),
            # The tokenizer's vocabulary file is downloaded once and shared by
            # all runs instead of once per run-local temp directory.
            "TIKTOKEN_CACHE_DIR": str(paths.data_dir() / "cache" / "tiktoken"),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if china_region is None:
        env.pop(CONTENT_REGION_ENV, None)
    else:
        env[CONTENT_REGION_ENV] = "1" if china_region else "0"
    for variable in STORAGE_ROOT_ENV:
        env[variable] = str(layout.root)
    env[TELEMETRY_OPT_OUT_ENV] = "1"
    env = real_data_write_guard.core.carry_into(env)
    if not env.get("NEKO_TEST_REAL_DATA_ROOTS"):
        raise StackError("the write guard is not armed; call arm_write_guard() before building the child environment")
    return env


class StackProcess:
    """One running stack under test and its control channel."""

    def __init__(
        self,
        layout: RunPaths,
        ports: dict[str, int],
        *,
        start_iso: str,
        language: str,
        wake_min_delay: float,
        coalesce_seconds: float = 1.0,
        record_prompts: bool,
        non_mainland: bool | None = None,
        china_region: bool | None = None,
    ) -> None:
        self.layout = layout
        self.ports = ports
        self.start_iso = start_iso
        self.language = language
        self.wake_min_delay = wake_min_delay
        self.coalesce_seconds = coalesce_seconds
        self.record_prompts = record_prompts
        #: The free tier's region override for the child: None, False or True.
        self.non_mainland = non_mainland
        #: The product's content-region switch for the child: None leaves it to the machine's locale.
        self.china_region = china_region
        self.instance_id = uuid.uuid4().hex
        self.process: subprocess.Popen | None = None
        #: How many times the stack has been started in this run.
        self.boot = 0
        #: The highest outbound-call number an earlier boot gave out; the next
        #: boot counts on from it, so a number names one call of the run.
        self.call_seq_base = 0
        self._log_handle = None
        self._client = self._new_client()

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.ports['control']}", timeout=httpx.Timeout(10.0), trust_env=False
        )

    @property
    def clock_journal(self) -> Path:
        return self.layout.record / "clock_journal.txt"

    @property
    def main_url(self) -> str:
        return f"http://127.0.0.1:{self.ports['main']}"

    @property
    def memory_url(self) -> str:
        return f"http://127.0.0.1:{self.ports['memory']}"

    @property
    def stdout_log(self) -> Path:
        return self.layout.logs / "child.log"

    # ---------------------------------------------------------------- lifecycle

    async def start(self, *, start_iso: str | None = None) -> dict[str, Any]:
        """Start the stack; ``start_iso`` is the simulated time it comes up at (default: the run's start).

        Can be called again after :meth:`stop` or :meth:`kill`: the same data
        root, the same ports, the next boot number.
        """
        if self.alive():
            raise StackError("stack already started")
        if self.process is not None:
            self._release_process()
        if start_iso is not None:
            self.start_iso = start_iso
        if self._client.is_closed:
            self._client = self._new_client()
        self.boot += 1
        env = build_child_env(
            self.layout, self.ports, language=self.language, instance_id=self.instance_id,
            china_region=self.china_region,
        )
        config = {
            "repo_root": str(paths.PROJECT_ROOT),
            "run_dir": str(self.layout.run_dir),
            "root": str(self.layout.root),
            "record_dir": str(self.layout.record),
            "start": self.start_iso,
            "boot": self.boot,
            "clock_journal": str(self.clock_journal),
            "call_seq_base": self.call_seq_base,
            "ports": self.ports,
            "wake_min_delay": self.wake_min_delay,
            "coalesce_seconds": self.coalesce_seconds,
            "record_prompts": self.record_prompts,
            "non_mainland": self.non_mainland,
            "instance_id": self.instance_id,
            "parent_pid": os.getpid(),
        }
        self.layout.child_config.write_bytes(json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8"))
        self.layout.logs.mkdir(parents=True, exist_ok=True)
        self.layout.tmp.mkdir(parents=True, exist_ok=True)
        self._spawn(env)
        return await self._wait_ready()

    def _spawn(self, env: dict[str, str]) -> None:
        self._log_handle = open(self.stdout_log, "ab")  # noqa: SIM115 - closed in stop()
        # Its own process group on Windows, so a Ctrl+C in the orchestrator's
        # console reaches the orchestrator only; the child is stopped in order.
        creation = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self.process = subprocess.Popen(  # noqa: S603 - our own interpreter and module
            [sys.executable, "-m", "tests.nekobox.stack.child_main", "--config", str(self.layout.child_config)],
            cwd=str(paths.PROJECT_ROOT),
            env=env,
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=creation,
        )

    async def _wait_ready(self) -> dict[str, Any]:
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while True:
            assert self.process is not None
            code = self.process.poll()
            if code is not None:
                raise StackError(f"stack exited with code {code} during startup:\n{self.log_tail()}")
            try:
                state = await self.state()
            except httpx.HTTPError:
                state = None
            if state:
                if state.get("failure"):
                    raise StackError(f"stack reported a startup failure: {state['failure']}\n{self.log_tail()}")
                if state.get("ready"):
                    return state
            if time.monotonic() > deadline:
                raise StackError(f"stack not ready after {READY_TIMEOUT_SECONDS:.0f}s:\n{self.log_tail()}")
            await asyncio.sleep(0.5)

    async def stop(self, *, reason: str = "orchestrator") -> int | None:
        process = self.process
        if process is None:
            return None
        if process.poll() is None:
            try:
                await self._client.post("/nekobox/shutdown", json={"reason": reason})
            except httpx.HTTPError:
                # The control channel is already gone (the child is exiting or
                # hung). Either way the wait below decides, and kills it if needed.
                pass
            deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
            while process.poll() is None and time.monotonic() < deadline:
                await asyncio.sleep(0.25)
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    # Killed and still there (stuck in the kernel, say). As in kill(): the handle is
                    # kept, so that it goes on counting as alive, and the caller is told in the one
                    # kind of error it expects from here.
                    raise StackError(
                        f"the stack (pid {process.pid}) was still running 10 s after it was killed"
                    ) from None
        return self._release_process()

    async def kill(self) -> int | None:
        """End the child at once: no shutdown request, no hooks. What a crash or a forced quit does."""
        process = self.process
        if process is None:
            return None
        if process.poll() is None:
            process.kill()
            deadline = time.monotonic() + 15.0
            while process.poll() is None and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            if process.poll() is None:
                # Still there: the handle is kept, so that it goes on counting as
                # alive and a second stack is not started on its ports and data root.
                raise StackError(f"the stack (pid {process.pid}) was still running 15 s after it was killed")
        return self._release_process()

    def _release_process(self) -> int | None:
        """Forget a child that has exited; its log handle is closed. Returns its exit code."""
        process, self.process = self.process, None
        if self._log_handle is not None:
            self._log_handle.close()
            self._log_handle = None
        return process.returncode if process is not None else None

    async def aclose(self) -> None:
        """The run is over: close the control channel's client."""
        if not self._client.is_closed:
            await self._client.aclose()

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def log_tail(self, lines: int = 40) -> str:
        try:
            data = self.stdout_log.read_bytes()
        except OSError:
            return "<no child log>"
        return "\n".join(data.decode("utf-8", errors="replace").splitlines()[-lines:])

    # ---------------------------------------------------------- control channel

    async def _get(self, path: str, **params: Any) -> dict[str, Any]:
        response = await self._client.get(path, params=params or None)
        response.raise_for_status()
        return response.json()

    async def state(self) -> dict[str, Any]:
        return await self._get("/nekobox/state")

    async def sim_epoch(self) -> float:
        return float((await self.state())["clock"]["sim_epoch"])

    async def advance(
        self, *, to_epoch: float | None = None, by_seconds: float | None = None, max_real_seconds: float = 1800.0,
        at_once: bool = False,
    ) -> dict[str, Any]:
        """Fast-forward simulated time. Returns the child's stats and clock.

        ``at_once``: in one jump, waking nobody on the way (see ``SimEventLoop.advance_to``).
        """
        body = {"to_epoch": to_epoch, "by_seconds": by_seconds, "max_real_seconds": max_real_seconds, "at_once": at_once}
        response = await self._client.post(
            "/nekobox/advance", json=body, timeout=httpx.Timeout(max_real_seconds + 60.0, connect=10.0)
        )
        response.raise_for_status()
        return response.json()

    async def wait_quiet(self, max_real_seconds: float = 30.0) -> dict[str, Any]:
        response = await self._client.post(
            "/nekobox/wait_quiet",
            json={"max_real_seconds": max_real_seconds},
            timeout=httpx.Timeout(max_real_seconds + 30.0, connect=10.0),
        )
        response.raise_for_status()
        return response.json()

    async def timers(self, *, product_only: bool = False, limit: int = 200) -> dict[str, Any]:
        return await self._get("/nekobox/timers", product_only=product_only, limit=limit)

    async def calls(self, since: int = 0) -> dict[str, Any]:
        return await self._get("/nekobox/calls", since=since)

    async def wakes(self, since: int = 0) -> dict[str, Any]:
        return await self._get("/nekobox/wakes", since=since)

    async def net(self) -> dict[str, Any]:
        return await self._get("/nekobox/net")

    async def desktop(self, **fields: Any) -> dict[str, Any]:
        """Set the simulated user's desktop; only the given fields change. Returns the desktop."""
        response = await self._client.post("/nekobox/desktop", json=fields)
        response.raise_for_status()
        return response.json()


__all__ = [
    "CONTENT_REGION_ENV",
    "DEAD_LOOPBACK_URL",
    "PortReservation",
    "StackError",
    "StackProcess",
    "arm_write_guard",
    "build_child_env",
    "pick_ports",
    "port_is_free",
    "reserve_ports",
]
