"""Launcher port conflict inspection, fallback strategy, and server readiness helpers."""

from __future__ import annotations

import itertools
import socket
import threading
from typing import Dict

def check_port(port: int, timeout: float = 0.5) -> bool:
    """Check whether the port is open"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        result = sock.connect_ex(('127.0.0.1', port))
        sock.close()
        return result == 0
    except: # noqa
        return False


def get_port_owners(port: int) -> list[int]:
    """Query the PIDs of processes listening on the given port (best-effort)."""
    from . import runtime as _lr
    pids: set[int] = set()
    try:
        if _lr.sys.platform == 'win32':
            result = _lr.subprocess.run(
                ["netstat", "-ano", "-p", "tcp"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            )
            needle = f":{port}"
            for raw in result.stdout.splitlines():
                line = raw.strip()
                if "LISTENING" not in line or needle not in line:
                    continue
                parts = line.split()
                if not parts:
                    continue
                pid_str = parts[-1]
                if pid_str.isdigit():
                    pids.add(int(pid_str))
        else:
            result = _lr.subprocess.run(
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            )
            for line in result.stdout.splitlines():
                s = line.strip()
                if s.isdigit():
                    pids.add(int(s))
    except Exception:
        pass
    return sorted(pids)


def _is_port_bindable(port: int) -> bool:
    from . import runtime as _lr
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        _lr.set_port_probe_reuse(sock)
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _pick_fallback_port(preferred_port: int, reserved: set[int]) -> int | None:
    # 1) Prefer nearby ports first
    from . import runtime as _lr
    for port in range(preferred_port + 1, min(preferred_port + 101, 65535)):
        if port in reserved or port in _lr.AVOID_FALLBACK_PORTS:
            continue
        if _lr._is_port_bindable(port):
            return port
    # 2) Fallback to any OS-assigned free port
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _lr.set_port_probe_reuse(sock)
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
        sock.close()
        if port not in reserved and port not in _lr.AVOID_FALLBACK_PORTS:
            return port
    except Exception:
        pass
    return None


def _classify_port_conflict(
    port: int,
    excluded_ranges: list[tuple[int, int]] | None = None,
) -> tuple[str, list]:
    """Classify why a port is unavailable.

    Returns ``(reason, owners)`` where reason is one of:
    - ``"neko"``            already taken by an existing N.E.K.O service
    - ``"hyperv_excluded"`` inside a Hyper-V / WSL reserved port range
    - ``"other_process"``   listened on by a non-N.E.K.O process
    - ``"unknown"``         cannot bind but the reason is unclear
    owners is the list of process IDs listening on the port.
    """
    from . import runtime as _lr
    health = _lr.probe_neko_health(port)
    if health is not None:
        return "neko", _lr.get_port_owners(port)
    # Parse excluded_ranges once, avoiding repeated netsh processes.
    ranges = excluded_ranges if excluded_ranges is not None else _lr.get_hyperv_excluded_ranges()
    if _lr.is_port_in_excluded_range(port, ranges):
        return "hyperv_excluded", []
    owners = _lr.get_port_owners(port)
    if owners:
        return "other_process", owners
    return "unknown", []


def _validated_existing_backend_instance(
    health_by_key: dict[str, dict],
) -> str | None:
    """Accept attach only for one complete, correctly routed backend instance."""
    expected_services = {
        "MAIN_SERVER_PORT": "main",
        "MEMORY_SERVER_PORT": "memory",
        "TOOL_SERVER_PORT": "agent",
    }
    if set(health_by_key) != set(expected_services):
        return None
    instance_ids: set[str] = set()
    for key, expected_service in expected_services.items():
        health = health_by_key[key]
        instance_id = str(health.get("instance_id") or "")
        if health.get("service") != expected_service or not instance_id:
            return None
        instance_ids.add(instance_id)
    return instance_ids.pop() if len(instance_ids) == 1 else None


def apply_port_strategy() -> bool | str:
    """Prefer the default ports, automatically dodging conflicts when necessary.

    Return value:
        ``True``      port planning done; server startup can proceed.
        ``False``     fatal error; startup must abort.
        ``"attach"`` the default ports are fully owned by an existing N.E.K.O backend.

    Strategy:
    1. Attach only when every default port belongs to the expected service in
       one existing N.E.K.O instance.
    2. Otherwise, move every conflict to fallback ports and start one complete,
       isolated topology.
    """
    from . import runtime as _lr
    _lr._partial_or_mixed_existing_backend = False
    chosen: dict[str, int] = {}
    chosen_internal: dict[str, int] = {}
    fallback_details: list[dict] = []
    internal_fallback_details: list[dict] = []
    existing_health_by_key: dict[str, dict] = {}
    existing_owners_by_key: dict[str, list] = {}
    reserved: set[int] = set()

    # Hyper-V/WSL reserved ranges matter only **after** bind fails. Querying requires
    # spawning `netsh interface ipv4 show excludedportrange`, measured locally at
    # 122 /49 /50ms. Previously unconditional before every bind probe,
    # normal conflict-free startup paid for an unused result.
    #
    # Query lazily when needed, still once via closure caching, retaining the original
    # no-repeated-subprocess guarantee. Move Detected logging after the actual query,
    # never reporting an unqueried number.
    _excluded_ranges_cache: list[list[tuple[int, int]]] = []

    def _excluded_ranges() -> list[tuple[int, int]]:
        if not _excluded_ranges_cache:
            ranges = _lr.get_hyperv_excluded_ranges()
            _excluded_ranges_cache.append(ranges)
            if ranges:
                print(
                    f"[Launcher] Detected {len(ranges)} Hyper-V/WSL excluded port range(s)",
                    flush=True,
                )
        return _excluded_ranges_cache[0]

    for key in ("MEMORY_SERVER_PORT", "TOOL_SERVER_PORT", "MAIN_SERVER_PORT"):
        preferred = int(_lr.DEFAULT_PORTS[key])
        if preferred not in reserved and _lr._is_port_bindable(preferred):
            chosen[key] = preferred
            reserved.add(preferred)
            continue

        # Diagnose unbindable ports, retrieving owners at once to avoid duplicate queries.
        reason, owners = _lr._classify_port_conflict(preferred, _excluded_ranges())

        if reason == "neko":
            # Defer the decision until all three public ports are inspected.
            # Only a complete, same-instance backend is safe to attach to.
            chosen[key] = preferred
            reserved.add(preferred)
            existing_health_by_key[key] = _lr.probe_neko_health(preferred) or {}
            existing_owners_by_key[key] = owners
            continue

        # Select fallback ports.
        fallback = _lr._pick_fallback_port(preferred, reserved)
        if fallback is None:
            _lr.report_startup_failure(
                f"Startup failed: no fallback port available for {key} "
                f"(preferred={preferred}, reason={reason}, owners={owners})"
            )
            return False

        chosen[key] = fallback
        reserved.add(fallback)
        fallback_details.append(
            {
                "port_key": key,
                "preferred": preferred,
                "selected": fallback,
                "reason": reason,
                "owners": owners,
            }
        )

    existing_instance = _lr._validated_existing_backend_instance(existing_health_by_key)
    if existing_instance is not None:
        _lr._existing_neko_services = set(_lr.DEFAULT_PORTS)
        for key, value in chosen.items():
            _lr.os.environ[f"NEKO_{key}"] = str(value)
        _lr._sync_runtime_config_globals(chosen, {})
        for server in _lr.SERVERS:
            port_key = _lr.MODULE_TO_PORT_KEY.get(server["module"])
            if port_key:
                server["port"] = chosen[port_key]
        _lr.emit_frontend_event(
            "port_plan",
            {
                "instance_id": existing_instance,
                "launcher_instance_id": _lr.INSTANCE_ID,
                "defaults": _lr.DEFAULT_PORTS,
                "selected": chosen,
                "internal_defaults": _lr.INTERNAL_DEFAULT_PORTS,
                "internal_selected": {},
                "fallbacks": [],
                "internal_fallbacks": [],
                "fallback_applied": False,
            },
        )
        _lr.emit_frontend_event(
            "attach_existing",
            {
                "instance_id": existing_instance,
                "launcher_instance_id": _lr.INSTANCE_ID,
                "selected": chosen,
                "existing_instance_id": existing_instance,
                "message": "Validated complete N.E.K.O backend on default ports",
            },
        )
        print(
            "[Launcher] Validated one complete N.E.K.O backend on all default ports; attaching.",
            flush=True,
        )
        return "attach"

    # A partial or mismatched N.E.K.O footprint must not be spliced into a new
    # runtime instance. Move the complete public port set off the defaults and
    # start one topology with a fresh INSTANCE_ID and IPC port plan.
    _lr._partial_or_mixed_existing_backend = bool(existing_health_by_key)
    _lr._existing_neko_services = set()
    for key in ("MEMORY_SERVER_PORT", "TOOL_SERVER_PORT", "MAIN_SERVER_PORT"):
        preferred = int(_lr.DEFAULT_PORTS[key])
        if not _lr._partial_or_mixed_existing_backend or chosen[key] != preferred:
            continue
        fallback = _lr._pick_fallback_port(preferred, reserved)
        if fallback is None:
            health = existing_health_by_key.get(key, {})
            _lr.report_startup_failure(
                f"Startup failed: no isolated fallback port available for {key} "
                f"(preferred={preferred}, existing_service={health.get('service')})"
            )
            return False
        chosen[key] = fallback
        reserved.add(fallback)
        fallback_details.append(
            {
                "port_key": key,
                "preferred": preferred,
                "selected": fallback,
                "reason": (
                    "existing_neko_conflict"
                    if key in existing_health_by_key
                    else "isolate_from_existing_neko_backend"
                ),
                "owners": existing_owners_by_key.get(key, []),
            }
        )

    _lr.MAIN_SERVER_PORT = chosen["MAIN_SERVER_PORT"]
    _lr.MEMORY_SERVER_PORT = chosen["MEMORY_SERVER_PORT"]
    _lr.TOOL_SERVER_PORT = chosen["TOOL_SERVER_PORT"]

    for key, preferred in _lr.INTERNAL_DEFAULT_PORTS.items():
        if preferred not in reserved and _lr._is_port_bindable(preferred):
            chosen_internal[key] = preferred
            reserved.add(preferred)
            continue

        owners = _lr.get_port_owners(preferred)
        fallback = _lr._pick_fallback_port(preferred, reserved)
        if fallback is None:
            _lr.report_startup_failure(
                f"Startup failed: no fallback port available for {key} (preferred={preferred}, owners={owners})"
            )
            return False

        chosen_internal[key] = fallback
        reserved.add(fallback)
        internal_fallback_details.append(
            {
                "port_key": key,
                "preferred": preferred,
                "selected": fallback,
                "owners": owners,
            }
        )

    for key, value in chosen.items():
        _lr.os.environ[f"NEKO_{key}"] = str(value)
    for key, value in chosen_internal.items():
        _lr.os.environ[f"NEKO_{key}"] = str(value)

    _lr._sync_runtime_config_globals(chosen, chosen_internal)

    for server in _lr.SERVERS:
        if server["module"] == "memory_server":
            server["port"] = _lr.MEMORY_SERVER_PORT
        elif server["module"] == "agent_server":
            server["port"] = _lr.TOOL_SERVER_PORT
        elif server["module"] == "main_server":
            server["port"] = _lr.MAIN_SERVER_PORT

    _lr.emit_frontend_event(
        "port_plan",
        {
            "instance_id": _lr.INSTANCE_ID,
            "defaults": _lr.DEFAULT_PORTS,
            "selected": chosen,
            "internal_defaults": _lr.INTERNAL_DEFAULT_PORTS,
            "internal_selected": chosen_internal,
            "fallbacks": fallback_details,
            "internal_fallbacks": internal_fallback_details,
            "fallback_applied": bool(fallback_details or internal_fallback_details),
        },
    )

    if fallback_details or internal_fallback_details:
        print(
            f"[Launcher] Port fallback applied: public={fallback_details}, internal={internal_fallback_details}",
            flush=True,
        )
    else:
        print("[Launcher] Preferred ports available; no fallback needed.", flush=True)
    return True

def show_spinner(stop_event: threading.Event, message: str = "正在启动服务器"):
    """Show a spinner animation"""
    from . import runtime as _lr
    spinner = itertools.cycle(['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏'])
    while not stop_event.is_set():
        _lr.sys.stdout.write(f'\r{message}... {next(spinner)} ')
        _lr.sys.stdout.flush()
        _lr.time.sleep(0.1)
    _lr.sys.stdout.write('\r' + ' ' * 60 + '\r')  # Clear animation line.
    _lr.sys.stdout.write('\n')  # Start a new line for subsequent output.
    _lr.sys.stdout.flush()

def _tool_registration_kwargs(module: str) -> dict[str, object]:
    """Hand the tool registration credential to the two servers that use it.

    Passed as a process argument so it never enters the environment that
    plugin processes inherit.
    """
    if module not in ('main_server', 'agent_server'):
        return {}
    from utils import tool_registration_credential

    return {'tool_registration_handoff': tool_registration_credential.child_handoff()}


def start_server(server: Dict) -> bool:
    """Start a single server"""
    from . import runtime as _lr
    try:
        port = server.get('port')

        if isinstance(port, int) and _lr.check_port(port):
            owner_pids = _lr.get_port_owners(port)
            owner_suffix = f", owner_pids={owner_pids}" if owner_pids else ""
            _lr.report_startup_failure(f"Start failed: {server['name']} port {port} already in use{owner_suffix}")
            return False

        # Select startup function by module name.
        if server['module'] == 'memory_server':
            target_func = _lr.run_memory_server
        elif server['module'] == 'agent_server':
            target_func = _lr.run_agent_server
        elif server['module'] == 'main_server':
            target_func = _lr.run_main_server
        else:
            _lr.report_startup_failure(f"Start failed: {server['name']} has unknown module")
            return False

        # Create interprocess synchronization event.
        server['ready_event'] = _lr.Event()
        server['import_event'] = _lr.Event()
        server['shutdown_event'] = _lr.Event()
        server['shutdown_complete_event'] = _lr.Event()

        # Start servers with multiprocessing.
        # Do not set daemon=True: main_server creates children itself.
        handoff_kwargs = _tool_registration_kwargs(server['module'])
        server['process'] = _lr.Process(
            target=target_func,
            args=(
                server['ready_event'],
                server['import_event'],
                server['shutdown_event'],
                server['shutdown_complete_event'],
            ),
            kwargs=handoff_kwargs,
            daemon=False,
        )
        try:
            server['process'].start()
        finally:
            # start() has handed the value over (fork copy or pickled spawn
            # payload); do not keep it on the Process object.
            for handoff in handoff_kwargs.values():
                handoff.clear()

        print(f"✓ {server['name']} 已启动 (PID: {server['process'].pid})", flush=True)
        return True
    except Exception as e:
        _lr.report_startup_failure(f"Start failed: {server['name']} exception: {e}")
        return False

def wait_for_servers(timeout: int = 180) -> bool | str:
    """Wait for all servers to finish starting"""
    from . import runtime as _lr
    print("\n等待服务器准备就绪...", flush=True)

    # Start animation thread.
    stop_spinner = _lr.threading.Event()
    spinner_thread = _lr.threading.Thread(target=_lr.show_spinner, args=(stop_spinner, "检查服务器状态"))
    spinner_thread.daemon = True
    spinner_thread.start()

    start_time = _lr.time.time()
    all_ready = False

    # Step 1: await all ports.
    while _lr.time.time() - start_time < timeout:
        # Servers can start plugin hosts while still getting ready, and a
        # storage restart may end Main at any point here: refresh before
        # checking for an exited server (snapshots accumulate, so a refresh
        # after Main is gone loses nothing).
        _lr._refresh_running_descendants()
        # Report early child exit immediately rather than waiting for timeout.
        for server in _lr.SERVERS:
            proc = server.get('process')
            if proc is not None and not proc.is_alive() and not _lr.check_port(server['port']):
                if (
                    server.get("module") == "main_server"
                    and _lr._is_pending_storage_restart_request()
                ):
                    _lr._mark_expected_launcher_shutdown()
                    print(
                        "\n[Launcher] Detected intentional main_server shutdown during startup for storage restart",
                        flush=True,
                    )
                    stop_spinner.set()
                    spinner_thread.join()
                    return _lr.STARTUP_WAIT_RESULT_STORAGE_RESTART
                _lr.report_startup_failure(
                    f"Startup failed: {server['name']} exited early (exitcode={proc.exitcode})"
                )
                stop_spinner.set()
                spinner_thread.join()
                return False

        ready_count = 0
        for server in _lr.SERVERS:
            if _lr.check_port(server['port']):
                ready_count += 1

        if ready_count == len(_lr.SERVERS):
            break

        _lr.time.sleep(0.5)

    # Step 2: await every ready_event for synchronous initialization completion.
    if ready_count == len(_lr.SERVERS):
        for server in _lr.SERVERS:
            remaining_time = timeout - (_lr.time.time() - start_time)
            if remaining_time > 0:
                if server['ready_event'].wait(timeout=remaining_time):
                    continue
                else:
                    # Timeout.
                    break
        else:
            # All servers ready.
            all_ready = True

    # Stop animation.
    stop_spinner.set()
    spinner_thread.join()

    if all_ready:
        print("\n", flush=True)
        print("=" * 60, flush=True)
        print("✓✓✓  所有服务器已准备就绪！  ✓✓✓", flush=True)
        print("=" * 60, flush=True)
        print("\n", flush=True)
        return True
    else:
        print("\n", flush=True)
        print("=" * 60, flush=True)
        print("✗ 服务器启动超时，请检查日志文件", flush=True)
        print("=" * 60, flush=True)
        print("\n", flush=True)
        _lr.report_startup_failure("Startup timeout: at least one service did not become ready")
        # Show unready servers.
        for server in _lr.SERVERS:
            if not server['ready_event'].is_set():
                print(f"  - {server['name']} 初始化未完成", flush=True)
            elif not _lr.check_port(server['port']):
                print(f"  - {server['name']} 端口 {server['port']} 未就绪", flush=True)
        return False
