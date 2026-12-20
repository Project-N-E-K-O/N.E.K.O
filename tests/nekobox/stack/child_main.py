"""Entry point of the stack under test: ``python -m tests.nekobox.stack.child_main``.

Runs the real memory server and the real main server in one process on one
event loop, the way the packaged application does in merged mode
(``launcher_core/_runtime_servers.py:run_merged_servers``), minus the agent
server, plus the nekobox control app. The order below matters:

1. Simulated clock, before any product import, so module-level
   ``datetime.now()`` calls already read simulated time.
2. Outbound-call tracking and the network audit hook.
3. Isolation that has no switch in the product (legacy data sweep, Steam,
   file modification times, which entry of the free tier).
4. Import the two server packages, hand the product's desktop probes the
   simulated user's desktop, then serve on a
   :class:`~tests.nekobox.clock.sim_loop.SimEventLoop`.

A run may start this process more than once (the application is closed for a
while and opened again). Each start gets the simulated time to begin at, its
number within the run (``boot``), and the run's clock journal, so that files
written by an earlier start are still dated correctly.

Differences from the packaged launcher, all deliberate:

- No agent server (plugins, NekoClaw); nothing in a text conversation or in
  the memory pipeline needs it.
- The main server's websocket keep-alive ping is off: its timeout is measured
  on the loop clock, and one jump of more than 20 seconds with a ping in
  flight would close the orchestrator's connection.
- No single-instance lock, port arbitration, job object or owner-death
  monitor: the parent picked the ports and stops the child itself, and a
  watchdog thread exits the child if the parent disappears.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

READY_TIMEOUT_SECONDS = 180.0
SHUTDOWN_TIMEOUTS = {"Main": 20.0, "Memory": 12.0}
PARENT_POLL_SECONDS = 2.0
#: Tries (half a second apart) at the stack's lock. The stack before this one in the same
#: orchestrator has ended by now, and its lock may be a moment behind its process.
STACK_LOCK_ATTEMPTS = 10

_real_sleep = time.sleep


def _log(message: str) -> None:
    print(f"[nekobox-child] {message}", flush=True)


def _watch_parent(parent_pid: int, on_gone) -> None:
    """Exit when the orchestrator is gone, so no stack is left holding ports."""

    def watch() -> None:
        while True:
            _real_sleep(PARENT_POLL_SECONDS)
            if not _is_there(parent_pid):
                _log(f"parent {parent_pid} is gone; shutting down")
                on_gone()
                _real_sleep(40.0)
                os._exit(3)

    threading.Thread(target=watch, name="nekobox-parent-watch", daemon=True).start()


def _is_there(pid: int) -> bool:
    import psutil

    return psutil.pid_exists(pid)


def _hold_stack(run_dir: Path, parent_pid: int = 0):
    """Be the one stack in the run directory until this process is gone, or do not start.

    Whoever takes the run up again asks for the same lock before putting the
    data root back to a snapshot, so as not to do it under a stack that is
    still winding down after its orchestrator was killed.

    With the lock had, the orchestrator that started this process has to be
    there still. Killed while this process was coming up, it may have been
    followed by another that found the lock free, put the run back and let
    go: this stack would then start writing into a run it is no part of.
    """
    from tests.nekobox import runctl

    for attempt in range(STACK_LOCK_ATTEMPTS):
        held = runctl.hold_stack(run_dir)
        if held is not None:
            if parent_pid and not _is_there(parent_pid):
                held.release()
                raise SystemExit(
                    f"the orchestrator that started this stack (process {parent_pid}) is gone; it does not start"
                )
            return held
        if attempt + 1 < STACK_LOCK_ATTEMPTS:
            _real_sleep(0.5)
    raise SystemExit(
        f"another stack (process {runctl.stack_holder(run_dir).get('pid')}) is still running in {run_dir}; "
        "this one does not start"
    )


def _require_isolated_environment(root: Path) -> None:
    """Refuse to start unless the storage root and the write guard are in place."""
    selected = os.environ.get("NEKO_STORAGE_SELECTED_ROOT", "")
    anchor = os.environ.get("NEKO_STORAGE_ANCHOR_ROOT", "")
    for name, value in (("NEKO_STORAGE_SELECTED_ROOT", selected), ("NEKO_STORAGE_ANCHOR_ROOT", anchor)):
        if not value or Path(value).resolve() != root.resolve():
            raise SystemExit(f"{name} must point at the run root {root}, got {value!r}")
    if not os.environ.get("NEKO_TEST_REAL_DATA_ROOTS"):
        raise SystemExit("the real-data write guard is not armed (NEKO_TEST_REAL_DATA_ROOTS is empty)")
    if "neko_real_data_write_hook" not in sys.modules:
        raise SystemExit("the real-data write guard did not load (sitecustomize was not run)")
    if os.environ.get("NEKO_DO_NOT_TRACK") != "1":
        raise SystemExit("telemetry must be off (NEKO_DO_NOT_TRACK=1)")
    if os.environ.get("_NEKO_MAIN_SERVER_INITIALIZED"):
        raise SystemExit("_NEKO_MAIN_SERVER_INITIALIZED must not be inherited")


async def _wait_for_health(ports: dict[str, int], tasks: dict[str, asyncio.Task], instance_id: str) -> None:
    import httpx2 as httpx

    deadline = time.perf_counter() + READY_TIMEOUT_SECONDS
    expected = {"memory": ports["memory"], "main": ports["main"]}
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
        while True:
            for name, task in tasks.items():
                if task.done():
                    error = task.exception() if not task.cancelled() else None
                    raise RuntimeError(f"{name} server stopped during startup: {error!r}")
            pending = []
            for service, port in expected.items():
                try:
                    response = await client.get(f"http://127.0.0.1:{port}/health")
                    payload = response.json() if response.status_code == 200 else {}
                except Exception:  # noqa: BLE001 - not listening yet
                    payload = {}
                if payload.get("service") != service:
                    pending.append(f"{service}:{port}")
                elif instance_id and payload.get("instance_id") not in (None, instance_id):
                    raise RuntimeError(f"port {port} answers for another instance")
            if not pending:
                return
            if time.perf_counter() > deadline:
                raise TimeoutError("servers not healthy in time: " + ", ".join(pending))
            await asyncio.sleep(0.25)


async def _serve(config: dict, state, apps: dict) -> None:
    import uvicorn

    from tests.nekobox.stack.control import build_control_app
    from utils.deployment import uvicorn_proxy_options
    from utils.http.pool_utils import defer_loop_pool_cleanup, release_deferred_loop_pool_cleanup

    loop = asyncio.get_running_loop()
    state.shutdown_requested = asyncio.Event()
    ports = state.ports
    proxy_options = uvicorn_proxy_options()
    main_server = apps["main_module"]

    # The same arguments merged mode passes, plus the keep-alive ping off on Main.
    servers = {
        "Memory": uvicorn.Server(
            uvicorn.Config(
                app=apps["memory"], host="127.0.0.1", port=ports["memory"],
                timeout_graceful_shutdown=1.0, log_level="error", **proxy_options,
            )
        ),
        "Main": uvicorn.Server(
            uvicorn.Config(
                app=apps["main"], host="127.0.0.1", port=ports["main"],
                timeout_graceful_shutdown=1.0, log_level="error", ws_ping_interval=None, **proxy_options,
            )
        ),
    }
    control_server = uvicorn.Server(
        uvicorn.Config(app=build_control_app(state), host="127.0.0.1", port=ports["control"], log_level="warning")
    )
    for server in (*servers.values(), control_server):
        server.install_signal_handlers = lambda: None
        if hasattr(server, "capture_signals"):
            from contextlib import contextmanager

            @contextmanager
            def _no_signals():
                yield

            server.capture_signals = _no_signals

    main_server.set_start_config(
        {
            "browser_mode_enabled": False,
            "browser_page": "",
            "shutdown_memory_server_on_exit": False,
            "request_runtime_shutdown": lambda *, reason="application_request": state.request_shutdown(reason),
            "server": None,
        }
    )

    defer_loop_pool_cleanup(loop)
    control_task = asyncio.create_task(control_server.serve(), name="nekobox-control")
    tasks = {name: asyncio.create_task(server.serve(), name=f"nekobox-{name.lower()}") for name, server in servers.items()}
    try:
        try:
            await _wait_for_health(ports, tasks, config.get("instance_id", ""))
        except Exception as exc:  # noqa: BLE001 - reported through the control channel, then shut down
            state.failure = f"{type(exc).__name__}: {exc}"
            _log(f"startup failed: {state.failure}")
            state.request_shutdown("startup_failure")
        else:
            state.ready = True
            _log(
                "READY "
                + json.dumps({"ports": ports, "pid": os.getpid(), "sim_now": state.clock.now().isoformat(timespec="seconds")})
            )
        waiter = asyncio.create_task(state.shutdown_requested.wait())
        await asyncio.wait([waiter, *tasks.values()], return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        if not state.shutdown_reason:
            state.request_shutdown("server_exit")
        _log(f"shutting down (reason={state.shutdown_reason})")
        # Main first: it releases its character handles in the memory server.
        for name in ("Main", "Memory"):
            server, task = servers[name], tasks[name]
            if not task.done():
                server.should_exit = True
                done, _pending = await asyncio.wait({task}, timeout=SHUTDOWN_TIMEOUTS[name])
                if not done:
                    _log(f"{name} did not stop in {SHUTDOWN_TIMEOUTS[name]}s; cancelling")
                    task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        control_server.should_exit = True
        await asyncio.wait({control_task}, timeout=5.0)
        release_deferred_loop_pool_cleanup(loop)
        try:
            from utils.llm_client.warm_pool import close_warm_chat_llms

            await asyncio.wait_for(close_warm_chat_llms(), timeout=2.0)
        except Exception as exc:  # noqa: BLE001 - best effort at exit
            _log(f"closing warm LLM pool failed: {exc}")
        try:
            from utils.decision_client.adapters import aclose_decision_http_clients

            await asyncio.wait_for(aclose_decision_http_clients(), timeout=2.0)
        except Exception as exc:  # noqa: BLE001 - best effort at exit
            _log(f"closing decision clients failed: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="nekobox stack under test (child process)")
    parser.add_argument("--config", required=True, help="path of the child config JSON the orchestrator wrote")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_bytes().decode("utf-8"))

    repo_root = Path(config["repo_root"]).resolve()
    root = Path(config["root"]).resolve()
    os.chdir(repo_root)
    if sys.path[0:1] != [str(repo_root)]:
        sys.path.insert(0, str(repo_root))
    _require_isolated_environment(root)
    stack_lock = _hold_stack(Path(config["run_dir"]), int(config.get("parent_pid") or 0))

    # 1. Clock first.
    from tests.nekobox.clock.sim_clock import SimClock
    from tests.nekobox.clock.sim_loop import SimEventLoop

    clock = SimClock()
    boot = int(config.get("boot") or 1)
    if config.get("clock_journal"):
        earlier = clock.attach_journal(Path(config["clock_journal"]))
        _log(f"boot {boot}: clock journal holds {earlier} earlier shift(s)")
    clock.install(dt.datetime.fromisoformat(config["start"]))
    _log(f"simulated time starts at {clock.now().isoformat(timespec='seconds')}")

    # 2. Outbound tracking.
    from tests.nekobox.stack import instrument, isolation

    ports = {key: int(value) for key, value in config["ports"].items()}
    tracker, audit = instrument.install(
        own_ports={ports["main"], ports["memory"]},
        record_dir=config.get("record_dir"),
        record_prompts=bool(config.get("record_prompts")),
        boot=boot,
        seq_base=int(config.get("call_seq_base") or 0),
    )

    # 3. Isolation without a product switch.
    isolation.disable_log_retention_sweep()
    isolation.isolate_config_manager(Path(config["run_dir"]) / "appdata")
    isolation.disable_steam()
    forced = isolation.force_free_route(config.get("non_mainland"))
    _log(f"free route: {'forced, non-mainland=' + str(config.get('non_mainland')) if forced else 'left to the product'}")
    shims = isolation.install_mtime_shims(clock)

    # 4. The servers, imported with no loop running, as the launcher does.
    started = time.perf_counter()
    _log("importing memory_server")
    from app import memory_server

    _log("importing main_server")
    from app import main_server

    _log(f"servers imported in {time.perf_counter() - started:.1f}s")

    # The product's desktop probes answer for the simulated user from here on.
    from tests.nekobox.stack import desktop as desktop_shims

    sim_desktop = desktop_shims.SimDesktop()
    shims.extend(desktop_shims.install(sim_desktop))

    from tests.nekobox.stack.control import ChildState

    loop = SimEventLoop(
        clock,
        repo_root=str(repo_root),
        wake_min_delay=float(config.get("wake_min_delay", 30.0)),
        coalesce_seconds=float(config.get("coalesce_seconds", 1.0)),
        busy_probe=tracker.busy_reason,
    )
    asyncio.set_event_loop(loop)
    tracker.on_change = loop.nb_poke
    state = ChildState(
        clock=clock, loop=loop, tracker=tracker, audit=audit, ports=ports, shims=shims, desktop=sim_desktop, boot=boot
    )

    def request_stop(reason: str) -> None:
        loop.call_soon_threadsafe(state.request_shutdown, reason)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, lambda _sig, _frame, _name=name: request_stop(f"signal:{_name}"))
    parent_pid = int(config.get("parent_pid") or 0)
    if parent_pid:
        _watch_parent(parent_pid, lambda: request_stop("parent_gone"))

    apps = {"memory": memory_server.app, "main": main_server.app, "main_module": main_server}
    try:
        loop.run_until_complete(_serve(config, state, apps))
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()
            clock.flush_journal()
    _log("stopped")
    stack_lock.release()
    return 1 if state.failure else 0


if __name__ == "__main__":
    sys.exit(main())
