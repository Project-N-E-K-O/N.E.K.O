"""Launcher merged-mode and standalone server runner entrypoints."""

from __future__ import annotations

import signal
from datetime import datetime
from multiprocessing.synchronize import Event

# A crashed server is noticed at once, so this only bounds a slow start: right
# after a Windows boot, disk and network are busy and 30s was not enough. Keep it
# below the desktop shell's 300s limit for a backend process that is still alive.
MERGED_SERVER_READY_TIMEOUT = 180.0
MERGED_SERVER_READY_POLL_INTERVAL = 0.25


def _merged_health_issues(
    apps: list[tuple[object, int, str]],
    health_by_port: dict[int, dict | None],
) -> list[str]:
    """Return sanitized signed-health mismatches for merged startup."""
    from . import runtime as _lr
    issues: list[str] = []
    for _app, port, name in apps:
        health = health_by_port.get(port)
        expected_service = name.lower()
        if not health:
            issues.append(f"{name}:{port}:unreachable")
            continue
        if health.get("service") != expected_service:
            issues.append(f"{name}:{port}:wrong_service")
            continue
        if _lr.INSTANCE_ID and health.get("instance_id") != _lr.INSTANCE_ID:
            issues.append(f"{name}:{port}:wrong_instance")
    return issues


def _completed_merged_server(tasks: dict[str, object]) -> str | None:
    """Describe the first uvicorn task that exited, without exposing internals."""
    for name, task in tasks.items():
        if not task.done():
            continue
        if task.cancelled():
            return f"{name} server task was cancelled"
        exc = task.exception()
        if exc is not None:
            return f"{name} server task failed: {type(exc).__name__}: {exc}"
        return f"{name} server task exited"
    return None


async def _wait_for_merged_servers_ready(
    apps: list[tuple[object, int, str]],
    tasks: dict[str, object],
    *,
    timeout: float = MERGED_SERVER_READY_TIMEOUT,
    poll_interval: float = MERGED_SERVER_READY_POLL_INTERVAL,
) -> None:
    """Wait for all three signed health endpoints from the current instance."""
    from . import runtime as _lr
    import asyncio

    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        if completed := _lr._completed_merged_server(tasks):
            raise RuntimeError(f"Merged startup failed: {completed}")

        health_results = await asyncio.gather(
            *(
                asyncio.to_thread(_lr.probe_neko_health, port, timeout=0.25)
                for _app, port, _name in apps
            )
        )
        health_by_port = {
            port: health
            for (_app, port, _name), health in zip(apps, health_results)
        }
        last_issues = _lr._merged_health_issues(apps, health_by_port)
        if not last_issues:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(
                "Merged startup timed out before signed health was ready: "
                + ", ".join(last_issues)
            )
        await asyncio.sleep(poll_interval)


async def _shutdown_merged_servers_in_order(
    servers: dict[str, object],
    tasks: dict[str, object],
    *,
    timeouts: dict[str, float] | None = None,
) -> list[str]:
    """Preserve the multi-process main -> memory -> agent shutdown contract."""
    from . import runtime as _lr
    import asyncio

    failures: list[str] = []
    timeout_by_name = timeouts or _lr.MERGED_SERVER_SHUTDOWN_TIMEOUTS
    for name in _lr.MERGED_SERVER_SHUTDOWN_ORDER:
        server = servers[name]
        task = tasks[name]
        if not task.done():
            server.should_exit = True
            done, _pending = await asyncio.wait(
                {task},
                timeout=timeout_by_name[name],
            )
            if not done:
                failures.append(f"{name}:shutdown_timeout")
                task.cancel()
                # Do not let one stuck service prevent the remaining services
                # from receiving their shutdown request.
                await asyncio.sleep(0)
                continue
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        if isinstance(result, BaseException):
            failures.append(f"{name}:{type(result).__name__}:{result}")
    return failures


def _disable_uvicorn_signal_handlers(server: object) -> None:
    """Keep one launcher-owned signal handler across supported Uvicorn APIs."""
    from contextlib import contextmanager

    server.install_signal_handlers = lambda: None
    if hasattr(server, "capture_signals"):
        @contextmanager
        def _capture_no_signals():
            yield

        server.capture_signals = _capture_no_signals


async def _serve_merged_server(server: object, name: str) -> None:
    """Convert Uvicorn's bind-time SystemExit into a launcher failure."""
    try:
        await server.serve()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        raise RuntimeError(
            f"{name} server exited during startup/runtime (code={code})"
        ) from exc

def run_merged_servers() -> int:
    """Single-process merged mode: 3 uvicorn.Server instances share one asyncio event loop."""
    from . import runtime as _lr
    import asyncio
    import uvicorn

    _lr._reload_runtime_config_from_env()

    # Common frozen-environment settings.
    if _lr.IS_FROZEN:
        if hasattr(_lr.sys, '_MEIPASS'):
            _lr.os.chdir(_lr.sys._MEIPASS)
        else:
            _lr.os.chdir(_lr.os.path.dirname(_lr.os.path.abspath(_lr.__file__)))
        try:
            import typeguard
            _dummy = lambda func=None, **kw: func if func else (lambda f: f)
            typeguard.typechecked = _dummy
            if hasattr(typeguard, '_decorators'):
                typeguard._decorators.typechecked = _dummy
        except Exception:
            pass

    _proxy_kw = _lr.uvicorn_proxy_options()

    # Stage and time imports to control memory peaks and show progress: all three serial imports
    # sit on the port-readiness critical path. An unnoticed regression (openai 2.x silently consuming
    # #1496's gains 3.6-fold) makes logged timings essential for diagnosing startup reports.
    _t_import = _lr.time.perf_counter()
    print("[Merged] Importing memory_server...", flush=True)
    from app import memory_server
    _t_memory = _lr.time.perf_counter()
    print(f"[Merged] memory_server imported in {(_t_memory - _t_import) * 1000:.0f} ms", flush=True)
    print("[Merged] Importing agent_server...", flush=True)
    from app import agent_server
    _t_agent = _lr.time.perf_counter()
    print(f"[Merged] agent_server imported in {(_t_agent - _t_memory) * 1000:.0f} ms", flush=True)
    print("[Merged] Importing main_server...", flush=True)
    from app import main_server
    _t_main = _lr.time.perf_counter()
    print(
        f"[Merged] main_server imported in {(_t_main - _t_agent) * 1000:.0f} ms "
        f"(total import {(_t_main - _t_import) * 1000:.0f} ms)",
        flush=True,
    )

    _apps = [
        (memory_server.app, _lr.MEMORY_SERVER_PORT, "Memory"),
        (agent_server.app,  _lr.TOOL_SERVER_PORT,   "Agent"),
        (main_server.app,   _lr.MAIN_SERVER_PORT,   "Main"),
    ]

    servers: list[uvicorn.Server] = []
    for _app, _port, _name in _apps:
        cfg = uvicorn.Config(
            app=_app, host="127.0.0.1", port=_port,
            timeout_graceful_shutdown=_lr.MERGED_CONNECTION_DRAIN_TIMEOUT,
            log_level="error", **_proxy_kw,
        )
        servers.append(uvicorn.Server(cfg))
    servers_by_name = {
        name: server
        for (_app, _port, name), server in zip(_apps, servers)
    }

    # ── Signal handling ──
    # Three uvicorn.Server install_signal_handlers() overwrite one another
    # (last wins), so Ctrl+C stops only one and hangs others.
    # Disable individual handlers and install one global handler.
    for s in servers:
        _lr._disable_uvicorn_signal_handlers(s)

    _exiting = False
    _shutdown_watchdog_started = False
    _merged_loop = None
    _shutdown_wakeup = None

    def _begin_merged_shutdown(*, reason: str = "signal") -> bool:
        nonlocal _exiting, _shutdown_watchdog_started
        if _exiting:
            return False
        _exiting = True
        _lr._mark_expected_launcher_shutdown()
        # Ordered shutdown can legitimately consume the same 20 + 12 + 8 second
        # budgets as multi-process cleanup. Keep the watchdog as a final escape,
        # not as a shorter competing deadline.
        watchdog_timeout = 60 if reason == "storage_location_restart" else 45
        _lr._teardown_print(
            f"\n[Merged] Shutting down... (reason={reason}, watchdog={watchdog_timeout}s)"
        )
        # Main must finish release/cloudsave work while Memory is still alive.
        # The async coordinator advances Memory and Agent in order afterwards.
        for name in _lr.MERGED_SERVER_SHUTDOWN_ORDER:
            server = servers_by_name[name]
            if not server.should_exit:
                server.should_exit = True
                break
        if not _shutdown_watchdog_started:
            def _watchdog(timeout=watchdog_timeout):
                _lr.time.sleep(timeout)
                # The owner-death teardown waits on this same budget, so on a hung
                # merged shutdown this fires first and used to exit without ever
                # reaching the group escalation. Run it here before leaving.
                _lr._escalate_own_process_group()
                _lr.os._exit(1)

            _lr.threading.Thread(
                target=_watchdog, daemon=True, name="merged-shutdown-watchdog",
            ).start()
            _shutdown_watchdog_started = True
        # Owner-death requests may arrive on the monitor thread. Wake the
        # coordinator even if no server has finished yet, so its ordered
        # deadlines also cover a stuck first service. Pre-loop requests are
        # picked up by _serve_all below.
        if _merged_loop is not None:
            _merged_loop.call_soon_threadsafe(_shutdown_wakeup.set)
        return True

    def _on_exit_signal(_sig, _frame):
        nonlocal _exiting
        if _exiting:
            # Second Ctrl+C forces exit, matching multiprocess mode.
            print("\n[Merged] Force exit!", flush=True)
            _lr.os._exit(1)
        _begin_merged_shutdown(reason=f"signal:{_sig}")

    try:
        main_server.set_start_config(
            {
                "browser_mode_enabled": False,
                "browser_page": "",
                "shutdown_memory_server_on_exit": False,
                "request_runtime_shutdown": lambda *, reason="application_request": _begin_merged_shutdown(
                    reason=reason
                ),
                "server": None,
            }
        )
    except Exception as exc:
        print(f"[Merged] Warning: failed to install merged shutdown bridge: {exc}", flush=True)

    _prev_sigint = signal.getsignal(signal.SIGINT)
    _prev_sigterm = signal.getsignal(signal.SIGTERM)
    _prev_sigbreak = (
        signal.getsignal(signal.SIGBREAK)
        if hasattr(signal, "SIGBREAK")
        else None
    )
    signal.signal(signal.SIGINT, _on_exit_signal)
    signal.signal(signal.SIGTERM, _on_exit_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _on_exit_signal)

    # Owner death has to reach the same ordered shutdown. In merged mode the
    # three servers live in *this* process, so SERVERS carries no child handles
    # and cleanup_servers() has nothing to act on — without this hand-off,
    # _handle_owner_death would run straight to os._exit(0) and take Main's
    # release/cloudsave sequence with it.
    _lr._merged_shutdown_complete.clear()
    _lr._merged_shutdown_request = _begin_merged_shutdown

    async def _serve_all() -> None:
        from utils.merged_runtime import bind_merged_runtime

        with bind_merged_runtime(_apps, servers_by_name, stopping=lambda: _exiting) as services:
            await _serve_registered(services)

    async def _serve_registered(services) -> None:
        nonlocal _merged_loop, _shutdown_wakeup
        _shutdown_wakeup = asyncio.Event()
        _merged_loop = asyncio.get_running_loop()
        from utils.http.pool_utils import (
            defer_loop_pool_cleanup,
            release_deferred_loop_pool_cleanup,
        )
        defer_loop_pool_cleanup(_merged_loop)
        if _exiting:
            _shutdown_wakeup.set()
        shutdown_waiter = asyncio.create_task(
            _shutdown_wakeup.wait(), name="merged-shutdown-request",
        )
        # Start all uvicorn.Server instances concurrently.
        tasks = {
            name: asyncio.create_task(
                _lr._serve_merged_server(server, name),
                name=f"merged-{name.lower()}",
            )
            for name, server in servers_by_name.items()
        }
        startup_error: Exception | None = None
        unexpected_exit: str | None = None
        try:
            try:
                await _lr._wait_for_merged_servers_ready(_apps, tasks)
            except Exception as exc:
                if not _exiting:
                    startup_error = exc
                    _begin_merged_shutdown(reason="startup_failure")

            if startup_error is None and not _exiting:
                services.mark_ready(tasks)
                print(f"[Merged] All servers ready "
                      f"(ports {_lr.MEMORY_SERVER_PORT}/{_lr.TOOL_SERVER_PORT}/{_lr.MAIN_SERVER_PORT})",
                      flush=True)
                try:
                    _config_manager = _lr.get_config_manager(_lr.APP_NAME)
                    _lr._persist_post_startup_root_state(_config_manager)
                except Exception as e:
                    print(f"[Merged] Warning: failed to persist root_state boot success: {e}", flush=True)
                _lr._publish_ready_runtime_record("merged")
                _lr.emit_frontend_event("startup_ready", {
                    "instance_id": _lr.INSTANCE_ID,
                    "selected": {
                        "MAIN_SERVER_PORT": _lr.MAIN_SERVER_PORT,
                        "MEMORY_SERVER_PORT": _lr.MEMORY_SERVER_PORT,
                        "TOOL_SERVER_PORT": _lr.TOOL_SERVER_PORT,
                    },
                })

                # A single service returning is either an intentional coordinated
                # shutdown or a topology-wide failure. Never leave two ports alive.
                await asyncio.wait(
                    [*tasks.values(), shutdown_waiter],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not _exiting:
                    unexpected_exit = _lr._completed_merged_server(tasks) or "unknown server exit"
                    _begin_merged_shutdown(reason="server_exit")

            # The plugin hosts are still running here; the ordered shutdown
            # below stops them before cleanup_servers is ever reached.
            _lr._take_teardown_snapshot_once()
            failures = await _lr._shutdown_merged_servers_in_order(servers_by_name, tasks)
            if startup_error is not None:
                raise startup_error
            if unexpected_exit is not None:
                raise RuntimeError(f"Merged runtime stopped unexpectedly: {unexpected_exit}")
            if failures:
                raise RuntimeError("Merged shutdown failures: " + ", ".join(failures))
        finally:
            shutdown_waiter.cancel()
            await asyncio.gather(shutdown_waiter, return_exceptions=True)
            for server in servers:
                server.should_exit = True
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.wait(tasks.values(), timeout=1.0)
            release_deferred_loop_pool_cleanup(_merged_loop)
            try:
                from utils.llm_client.warm_pool import close_warm_chat_llms

                async with asyncio.timeout(2.0):
                    await close_warm_chat_llms()
            except Exception as exc:
                _lr._teardown_print(f"[Merged] Warning: failed to close llm_warm_pool: {exc}")
            try:
                from utils.decision_client.adapters import aclose_decision_http_clients

                async with asyncio.timeout(2.0):
                    await aclose_decision_http_clients()
            except Exception as exc:
                _lr._teardown_print(f"[Merged] Warning: failed to close decision_http_client: {exc}")

    try:
        asyncio.run(_serve_all())
    except KeyboardInterrupt:
        # Fallback if custom signal handlers miss the signal; theoretically unreachable.
        if not _exiting:
            for s in servers:
                s.should_exit = True
    finally:
        signal.signal(signal.SIGINT, _prev_sigint)
        signal.signal(signal.SIGTERM, _prev_sigterm)
        if hasattr(signal, "SIGBREAK") and _prev_sigbreak is not None:
            signal.signal(signal.SIGBREAK, _prev_sigbreak)
        # The servers are down; anyone waiting on the ordered shutdown (an
        # owner-death teardown) may proceed.
        _lr._merged_shutdown_request = None
        _lr._merged_shutdown_complete.set()

    return 0


def run_memory_server(
    ready_event: Event,
    import_event: Event | None = None,
    shutdown_event: Event | None = None,
    shutdown_complete_event: Event | None = None,
):
    """Run the Memory Server"""
    from . import runtime as _lr
    try:
        _lr._apply_child_process_signal_policy()
        _lr._reload_runtime_config_from_env()
        # Ensure correct working directory.
        if _lr.IS_FROZEN:
            if hasattr(_lr.sys, '_MEIPASS'):
                # PyInstaller
                _lr.os.chdir(_lr.sys._MEIPASS)
            else:
                # Nuitka
                _lr.os.chdir(_lr.os.path.dirname(_lr.os.path.abspath(_lr.__file__)))
            # Disable typeguard again in child processes.
            try:
                import typeguard
                def dummy_typechecked(func=None, **kwargs):
                    return func if func else (lambda f: f)
                typeguard.typechecked = dummy_typechecked
                if hasattr(typeguard, '_decorators'):
                    typeguard._decorators.typechecked = dummy_typechecked
            except: # noqa
                pass

        from app import memory_server
        import uvicorn
        if import_event:
            import_event.set()

        print(f"[Memory Server] Starting on port {_lr.MEMORY_SERVER_PORT}")

        # Use Server objects and notify parents after startup.
        config = uvicorn.Config(
            app=memory_server.app,
            host="127.0.0.1",
            port=_lr.MEMORY_SERVER_PORT,
            log_level="error",
            **_lr.uvicorn_proxy_options(),
        )
        server = uvicorn.Server(config)
        # uvicorn in the main thread overrides _apply_child_process_signal_policy,
        # restoring per-service Ctrl+C exits. Disable it, retaining the launcher's single
        # signal policy, as in merged mode.
        _lr._disable_uvicorn_signal_handlers(server)

        if shutdown_complete_event is not None:
            async def _notify_shutdown_complete() -> None:
                # Same ordering rule as _watch_shutdown: this is the event
                # cleanup_servers actually waits on, so it must not be gated
                # behind a write to a pipe whose reader has gone.
                shutdown_complete_event.set()
                _lr._teardown_print("[Memory Server] Shutdown lifecycle complete")

            memory_server.app.router.add_event_handler("shutdown", _notify_shutdown_complete)

        # Group signals (owner death / forced fallback) bypass ordered launcher shutdown;
        # let this process drive graceful uvicorn exit, preserving release/cleanup order.
        _lr.register_child_graceful_stop_hook(lambda: setattr(server, "should_exit", True))

        if shutdown_event is not None:
            _lr.register_launcher_shutdown_event(shutdown_event)

            def _watch_shutdown() -> None:
                shutdown_event.wait()
                # Set first, log second. The owner is gone by the time this fires,
                # so the pipe is usually broken and a print here would kill this
                # thread before should_exit was ever set — the launcher would then
                # wait out the full graceful budget for a request it never made.
                server.should_exit = True
                _lr._teardown_print("[Memory Server] Shutdown requested by launcher")

            _lr.threading.Thread(target=_watch_shutdown, name="memory-shutdown-watch", daemon=True).start()

        # Run the server in a background thread.
        import asyncio

        async def run_with_notify():
            # Start the server.
            await server.serve()

        # Start the server thread and notify after startup.
        def run_server():
            # Create event loop.
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            # Add startup-complete callback.
            async def startup():
                print(f"[Memory Server] Running on port {_lr.MEMORY_SERVER_PORT}")
                ready_event.set()

            # Attach startup to server startup events.
            server.config.app.router.add_event_handler("startup", startup)

            # Run server.
            loop.run_until_complete(server.serve())

        run_server()

    except Exception as e:
        print(f"Memory Server error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if shutdown_complete_event is not None:
            shutdown_complete_event.set()

def run_agent_server(
    ready_event: Event,
    import_event: Event | None = None,
    shutdown_event: Event | None = None,
    shutdown_complete_event: Event | None = None,
    *,
    tool_registration_handoff: list[str] | None = None,
):
    """Run the Agent Server (no need to wait for initialization)"""
    from . import runtime as _lr
    try:
        _lr._apply_child_process_signal_policy()
        from utils import tool_registration_credential
        tool_registration_credential.install_from_handoff(tool_registration_handoff)
        _lr._reload_runtime_config_from_env()
        # Ensure correct working directory.
        if _lr.IS_FROZEN:
            if hasattr(_lr.sys, '_MEIPASS'):
                # PyInstaller
                _lr.os.chdir(_lr.sys._MEIPASS)
            else:
                # Nuitka
                _lr.os.chdir(_lr.os.path.dirname(_lr.os.path.abspath(_lr.__file__)))
            # Disable typeguard again in child processes.
            try:
                import typeguard
                def dummy_typechecked(func=None, **kwargs):
                    return func if func else (lambda f: f)
                typeguard.typechecked = dummy_typechecked
                if hasattr(typeguard, '_decorators'):
                    typeguard._decorators.typechecked = dummy_typechecked
            except: # noqa
                pass

        from app import agent_server
        import uvicorn
        if import_event:
            import_event.set()

        print(f"[Agent Server] Starting on port {_lr.TOOL_SERVER_PORT}")

        # Agent Server needs no wait; notify readiness immediately.
        ready_event.set()

        from config.nekopower_settings import AGENT_CONNECTION_DRAIN_SECONDS

        config = uvicorn.Config(
            app=agent_server.app,
            host="127.0.0.1",
            port=_lr.TOOL_SERVER_PORT,
            timeout_graceful_shutdown=AGENT_CONNECTION_DRAIN_SECONDS,
            log_level="error",
            **_lr.uvicorn_proxy_options(),
        )
        server = uvicorn.Server(config)
        # uvicorn in the main thread overrides _apply_child_process_signal_policy,
        # restoring per-service Ctrl+C exits. Disable it, retaining the launcher's single
        # signal policy, as in merged mode.
        _lr._disable_uvicorn_signal_handlers(server)

        if shutdown_complete_event is not None:
            async def _notify_shutdown_complete() -> None:
                # Same ordering rule as _watch_shutdown: this is the event
                # cleanup_servers actually waits on, so it must not be gated
                # behind a write to a pipe whose reader has gone.
                shutdown_complete_event.set()
                _lr._teardown_print("[Agent Server] Shutdown lifecycle complete")

            agent_server.app.router.add_event_handler("shutdown", _notify_shutdown_complete)

        # Group signals (owner death / forced fallback) bypass ordered launcher shutdown;
        # let this process drive graceful uvicorn exit, preserving release/cleanup order.
        _lr.register_child_graceful_stop_hook(lambda: setattr(server, "should_exit", True))

        if shutdown_event is not None:
            _lr.register_launcher_shutdown_event(shutdown_event)

            def _watch_shutdown() -> None:
                shutdown_event.wait()
                # Set first, log second. The owner is gone by the time this fires,
                # so the pipe is usually broken and a print here would kill this
                # thread before should_exit was ever set — the launcher would then
                # wait out the full graceful budget for a request it never made.
                server.should_exit = True
                _lr._teardown_print("[Agent Server] Shutdown requested by launcher")

            _lr.threading.Thread(target=_watch_shutdown, name="agent-shutdown-watch", daemon=True).start()

        server.run()
    except Exception as e:
        print(f"Agent Server error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if shutdown_complete_event is not None:
            shutdown_complete_event.set()

def run_main_server(
    ready_event: Event,
    import_event: Event | None = None,
    shutdown_event: Event | None = None,
    shutdown_complete_event: Event | None = None,
    *,
    tool_registration_handoff: list[str] | None = None,
):
    """Run the Main Server"""
    from . import runtime as _lr
    try:
        _lr._apply_child_process_signal_policy()
        from utils import tool_registration_credential
        tool_registration_credential.install_from_handoff(tool_registration_handoff)
        _lr._reload_runtime_config_from_env()
        # Ensure correct working directory.
        if _lr.IS_FROZEN:
            if hasattr(_lr.sys, '_MEIPASS'):
                # PyInstaller
                _lr.os.chdir(_lr.sys._MEIPASS)
            else:
                # Nuitka
                _lr.os.chdir(_lr.os.path.dirname(_lr.os.path.abspath(_lr.__file__)))

        print("[Main Server] Importing main_server module...")
        from app import main_server
        import uvicorn
        if import_event:
            import_event.set()

        print(f"[Main Server] Starting on port {_lr.MAIN_SERVER_PORT}")

        # Run FastAPI app directly, independent of main_server __main__.
        config = uvicorn.Config(
            app=main_server.app,
            host="127.0.0.1",
            port=_lr.MAIN_SERVER_PORT,
            log_level="error",
            loop="asyncio",
            reload=False,
            **_lr.uvicorn_proxy_options(),
        )
        server = uvicorn.Server(config)
        # uvicorn in the main thread overrides _apply_child_process_signal_policy,
        # restoring per-service Ctrl+C exits. Disable it, retaining the launcher's single
        # signal policy, as in merged mode.
        _lr._disable_uvicorn_signal_handlers(server)
        try:
            main_server.set_start_config(
                {
                    "browser_mode_enabled": False,
                    "browser_page": "",
                    "shutdown_memory_server_on_exit": False,
                    "request_runtime_shutdown": None,
                    "server": server,
                }
            )
        except Exception as exc:
            print(f"[Main Server] Warning: failed to install launcher shutdown bridge: {exc}", flush=True)

        if shutdown_complete_event is not None:
            async def _notify_shutdown_complete() -> None:
                # Same ordering rule as _watch_shutdown: this is the event
                # cleanup_servers actually waits on, so it must not be gated
                # behind a write to a pipe whose reader has gone.
                shutdown_complete_event.set()
                _lr._teardown_print("[Main Server] Shutdown lifecycle complete")

            main_server.app.router.add_event_handler("shutdown", _notify_shutdown_complete)

        # Group signals (owner death / forced fallback) bypass ordered launcher shutdown;
        # let this process drive graceful uvicorn exit, preserving release/cleanup order.
        _lr.register_child_graceful_stop_hook(lambda: setattr(server, "should_exit", True))

        if shutdown_event is not None:
            _lr.register_launcher_shutdown_event(shutdown_event)

            def _watch_shutdown() -> None:
                shutdown_event.wait()
                # Set first, log second. The owner is gone by the time this fires,
                # so the pipe is usually broken and a print here would kill this
                # thread before should_exit was ever set — the launcher would then
                # wait out the full graceful budget for a request it never made.
                server.should_exit = True
                _lr._teardown_print("[Main Server] Shutdown requested by launcher")

            _lr.threading.Thread(target=_watch_shutdown, name="main-shutdown-watch", daemon=True).start()

        # Add startup-complete callback.
        async def startup():
            print(f"[Main Server] Running on port {_lr.MAIN_SERVER_PORT}")
            ready_event.set()

        # Attach startup to server startup events.
        main_server.app.router.add_event_handler("startup", startup)

        # Run server.
        server.run()
    except Exception as e:
        # Fallback crash log retains the first exception even before logging initializes.
        try:
            import traceback
            crash_file = _lr.os.path.join(_lr.os.getcwd(), "main_server_bootstrap_crash.log")
            with open(crash_file, "a", encoding="utf-8") as f:
                f.write("\n" + "=" * 80 + "\n")
                f.write(f"[{datetime.now().isoformat()}] Main Server bootstrap error: {e}\n")
                f.write(traceback.format_exc())
                f.write("\n")
        except Exception:
            pass
        print(f"Main Server error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if shutdown_complete_event is not None:
            shutdown_complete_event.set()
