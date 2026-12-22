"""Start or attach the N.E.K.O backend and decide when it is really ready.

Readiness is not "the port answers": the backend publishes a runtime record and
every service answers ``/health`` with an application signature plus the shared
instance id. A random process squatting on 48911 must not look like a success,
and neither must a *different* N.E.K.O instance that happened to win the ports.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from pathlib import Path

from dotenv.main import DotEnv

from launcher_core.frontend_bundles import DEV_BUNDLES_ENV, SKIP_CHECK_ENV, STRICT_CHECK_ENV
from utils.single_instance import legacy_state_dirs, record_path as official_record_path

from . import frontend as frontend_mod
from .config import LauncherConfig
from .logbus import LogBus

HEALTH_APP_SIGNATURE = "N.E.K.O"
HEALTH_PATHS = ("/health",)
_SERVICE_ROLES = {
    "MAIN_SERVER_PORT": "main",
    "MEMORY_SERVER_PORT": "memory",
    "TOOL_SERVER_PORT": "agent",
}
SERVICE_PORTS = tuple(_SERVICE_ROLES)
#: Bound the history and the pending lines independently of the speed of a log sink.
_LOG_BACKLOG = 600
_EVENT_HISTORY = 128
#: Key of the plugin server in ``port_plan.internal_selected``.
PLUGIN_SERVER_PORT_KEY = "USER_PLUGIN_SERVER_PORT"
#: Tells ``launcher.py`` that we will spawn the next generation ourselves after a
#: storage-location migration instead of letting it self-spawn under ``uv run``.
OWNER_RELAUNCH_ENV = "NEKO_OWNER_RELAUNCH"
#: Runtime state directory override shared with ``utils.single_instance``.
RUNTIME_STATE_DIR_ENV = "NEKO_RUNTIME_STATE_DIR"

#: Local probes must never go through a system/HTTP proxy.
_HEALTH_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_dotenv(path: Path) -> dict[str, str]:
    """Read values with launcher.py's load_dotenv(override=False) rules, without exporting them."""
    if os.environ.get("PYTHON_DOTENV_DISABLED", "").casefold() in {"1", "true", "t", "yes", "y"}:
        return {}
    try:
        values = DotEnv(path, encoding="utf-8", override=False).dict()
    except (OSError, UnicodeError):
        return {}
    return {key: value for key, value in values.items() if value is not None}


def _configured_state_dir(repo: Path | None) -> Path | None:
    """The runtime state directory the spawned backend will actually use.

    ``launcher.py`` loads the checkout's ``.env`` with ``override=False``, and
    ``utils.single_instance`` resolves a relative override against the process
    working directory — the target checkout, because ``Backend.spawn`` passes
    ``cwd=config.repo.path``. Mirror both rules here: a key present in the
    environment wins even when empty, and a relative value is rebased on the
    checkout rather than on the launcher's own working directory.
    """
    if RUNTIME_STATE_DIR_ENV in os.environ:
        value = os.environ.get(RUNTIME_STATE_DIR_ENV, "").strip()
    elif repo is not None:
        value = _read_dotenv(repo / ".env").get(RUNTIME_STATE_DIR_ENV, "").strip()
    else:
        value = ""
    if not value:
        return None
    state_dir = Path(value)
    if repo is not None and not state_dir.is_absolute():
        state_dir = repo / state_dir
    return state_dir


def repo_dotenv(repo: Path) -> dict[str, str]:
    """Values from the checkout's ``.env``, which ``launcher.py`` loads for the backend."""
    return _read_dotenv(repo / ".env")


def runtime_record_candidates(repo: Path | None = None) -> list[Path]:
    """Current record plus the legacy locations older builds may have written.

    When the backend is configured to use an isolated state directory, look only
    there so we never attach to an unrelated N.E.K.O instance in the default
    directory.
    """
    state_dir = _configured_state_dir(repo)
    if state_dir is not None:
        return [state_dir / "launcher.json"]
    paths = [official_record_path()]
    paths.extend(directory / "launcher.json" for directory in legacy_state_dirs())
    return paths


def runtime_record_path() -> Path:
    return official_record_path()


@dataclasses.dataclass(frozen=True)
class RuntimeRecord:
    instance_id: str
    state: str
    ports: dict[str, int]
    pid: int | None = None
    launch_mode: str = ""

    @property
    def alive_state(self) -> bool:
        return self.state in {"ready", "running", "starting"}


def _parse_record(path: Path) -> RuntimeRecord | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("app") != HEALTH_APP_SIGNATURE:
        return None
    ports_raw = raw.get("ports")
    ports = _int_ports(ports_raw) if isinstance(ports_raw, dict) else {}
    pid = raw.get("pid")
    return RuntimeRecord(
        instance_id=str(raw.get("instance_id") or ""),
        state=str(raw.get("state") or ""),
        ports=ports,
        pid=int(pid) if isinstance(pid, int) else None,
        launch_mode=str(raw.get("launch_mode") or ""),
    )


def read_runtime_record(path: Path | None = None, *, repo: Path | None = None) -> RuntimeRecord | None:
    candidates = [path] if path is not None else runtime_record_candidates(repo)
    for candidate in candidates:
        record = _parse_record(candidate)
        if record is not None:
            return record
    return None


def http_health(port: int, *, timeout: float = 1.5) -> dict | None:
    """GET /health directly (no proxy) and return it only when it really is N.E.K.O."""
    for path in HEALTH_PATHS:
        try:
            with _HEALTH_OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            continue
        if isinstance(payload, dict) and payload.get("app") == HEALTH_APP_SIGNATURE:
            return payload
    return None


@dataclasses.dataclass(frozen=True)
class HealthSnapshot:
    ready: bool
    instance_id: str
    services: dict[str, str]
    missing: tuple[str, ...]

    @property
    def summary(self) -> str:
        if self.ready:
            return f"三个服务就绪（实例 {self.instance_id[:8]}）"
        if self.services:
            return f"部分就绪：{', '.join(sorted(self.services))}"
        return "没有可用的服务"


def probe_services(ports: dict[str, int], *, timeout: float = 1.5) -> HealthSnapshot:
    """Require distinct ports with all three roles healthy for one instance."""
    services: dict[str, str] = {}
    instance_ids: set[str] = set()
    seen_ports: set[int] = set()
    missing: list[str] = []
    for key, role in _SERVICE_ROLES.items():
        port = ports.get(key)
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535 or port in seen_ports:
            missing.append(key)
            continue
        seen_ports.add(port)
        payload = http_health(port, timeout=timeout)
        if payload is None or payload.get("status") != "ok" or payload.get("service") != role:
            missing.append(key)
            continue
        instance_id = payload.get("instance_id")
        if not isinstance(instance_id, str) or not instance_id:
            missing.append(key)
            continue
        services[key] = role
        instance_ids.add(instance_id)
    ready = not missing and len(instance_ids) == 1
    return HealthSnapshot(
        ready=ready,
        instance_id=next(iter(instance_ids)) if len(instance_ids) == 1 else "",
        services=services,
        missing=tuple(missing),
    )


@dataclasses.dataclass
class LaunchEvent:
    name: str
    payload: dict


def _int_ports(raw: dict) -> dict[str, int]:
    return {
        str(key): value
        for key, value in raw.items()
        if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535
    }


def parse_event_line(line: str) -> LaunchEvent | None:
    """``NEKO_EVENT {json}`` lines are the launcher's structured progress channel."""
    if not line.startswith("NEKO_EVENT "):
        return None
    try:
        envelope = json.loads(line[len("NEKO_EVENT ") :])
    except ValueError:
        return None
    if not isinstance(envelope, dict):
        return None
    name = envelope.get("event")
    payload = envelope.get("payload")
    if not isinstance(name, str):
        return None
    return LaunchEvent(name=name, payload=payload if isinstance(payload, dict) else {})


class _LogBacklog:
    """Bounded handoff from the stdout reader to a single log writer."""

    def __init__(self) -> None:
        self._lines: deque[str] = deque(maxlen=_LOG_BACKLOG)
        self._dropped = 0
        self._closed = False
        self._condition = threading.Condition()

    def put(self, line: str) -> None:
        with self._condition:
            if len(self._lines) == self._lines.maxlen:
                self._dropped += 1
            self._lines.append(line)
            self._condition.notify()

    def get(self) -> tuple[str | None, int]:
        with self._condition:
            self._condition.wait_for(lambda: bool(self._lines) or self._closed)
            if not self._lines:
                return None, 0
            dropped, self._dropped = self._dropped, 0
            return self._lines.popleft(), dropped

    def close(self) -> None:
        with self._condition:
            # EOF is separate from the buffer, so it cannot be dropped or blocked.
            self._closed = True
            self._condition.notify()


class Backend:
    """One backend, either spawned by us or attached from the runtime record."""

    def __init__(self, config: LauncherConfig, bus: LogBus) -> None:
        self.config = config
        self.bus = bus
        self.process: subprocess.Popen | None = None
        self.attached = False
        self.skip_bundle_preflight = False
        self.instance_id = ""
        self.ports: dict[str, int] = {}
        self.internal_ports: dict[str, int] = {}
        self.events: deque[LaunchEvent] = deque(maxlen=_EVENT_HISTORY)
        self._ready_event = False
        self.failure_message = ""
        #: Set when the backend lost the single-instance lock to another runtime;
        #: holds that owner's record (possibly empty) from the event payload.
        self._duplicate_owner: dict | None = None
        #: Set when the backend emitted ``storage_migration_restart`` and expects
        #: us to spawn a fresh generation once it exits cleanly.
        self._relaunch_requested = False
        #: Set when the backend found a complete N.E.K.O already on the default
        #: ports and handed over to it (``attach_existing``) instead of starting.
        self._attach_existing = False
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        #: Log lines move through a queue so a slow sink cannot stall the reader
        #: thread and leave control events unread after the process exits.
        self._log_queue: _LogBacklog | None = None
        self._writer: threading.Thread | None = None

    # -- attach ---------------------------------------------------------- #

    def try_attach(self) -> HealthSnapshot | None:
        """Reuse a backend that is already running and healthy, never a stranger.

        Returns the verified snapshot so the caller does not have to probe a
        second time (a service can vanish between two probes).
        """
        if not self.config.startup.reuse_existing:
            return None
        state_dir = _configured_state_dir(self.config.repo.path)
        record = read_runtime_record(
            path=state_dir / "launcher.json" if state_dir is not None else None,
            repo=self.config.repo.path,
        )
        if record is None or not record.alive_state or (state_dir is not None and not record.instance_id):
            return None
        snapshot = probe_services(record.ports, timeout=1.0)
        if not snapshot.ready:
            return None
        if record.instance_id and snapshot.instance_id != record.instance_id:
            self.bus.write("运行记录与健康检查的实例标识不一致，不复用")
            return None
        self.attached = True
        self.instance_id = snapshot.instance_id
        self.ports = dict(record.ports)
        self.bus.write(f"复用已在运行的 N.E.K.O（实例 {self.instance_id[:8]}）")
        return snapshot

    # -- spawn ----------------------------------------------------------- #

    def _spawn_env(self) -> dict[str, str]:
        """Build child environment for ``launcher.py``, syncing dev-bundle and degraded settings."""
        env = {**os.environ, OWNER_RELAUNCH_ENV: "1"}
        env[DEV_BUNDLES_ENV] = ",".join(frontend_mod.excluded_dev_bundles(self.config))
        if self.config.frontend.on_build_failure == "warn" or self.skip_bundle_preflight:
            env[STRICT_CHECK_ENV] = "0"
            env[SKIP_CHECK_ENV] = "1"
        return env

    def spawn(self) -> None:
        repo = self.config.repo.path
        command = list(self.config.launch.command) + list(self.config.launch.extra_args)
        env = self._spawn_env()
        self.bus.write(f"启动：{' '.join(command)}")
        self.process = subprocess.Popen(
            command,
            cwd=str(repo),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding=self.config.launch.stdout_encoding,
            errors="replace",
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._ensure_log_pipeline()
        self._reader.start()

    def _ensure_log_pipeline(self) -> _LogBacklog:
        """Create the log buffer and its forwarding thread on first use."""
        if self._log_queue is None:
            self._log_queue = _LogBacklog()
        if self._writer is None:
            self._writer = threading.Thread(target=self._forward_logs, daemon=True)
            self._writer.start()
        return self._log_queue

    def _forward_logs(self) -> None:
        """Forward output to the bus off the reader thread.

        ``LogBus.write`` may block on a slow terminal or window. Keeping it on this
        thread means the reader always drains the pipe, so an exit event emitted
        just before the process dies is recorded before ``drain_events`` gives up.
        """
        assert self._log_queue is not None
        while True:
            line, dropped = self._log_queue.get()
            if line is None:
                return
            try:
                if dropped:
                    self.bus.write(f"后端日志积压，已略过 {dropped} 行旧日志")
                self.bus.write(line)
            except Exception:
                # A closed sink must not kill the forwarding thread; the next
                # launch will show the failure in its own log.
                pass

    def _pump(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        log_queue = self._ensure_log_pipeline()
        try:
            for raw in iter(self.process.stdout.readline, ""):
                if not raw:
                    break
                line = raw.rstrip("\n")
                # Record control events before forwarding logs so a slow sink cannot delay them.
                event = parse_event_line(line)
                if event is not None:
                    with self._lock:
                        self.events.append(event)
                        if event.name == "startup_ready":
                            self._ready_event = True
                        if self._duplicate_owner is None and (
                            event.name == "startup_in_progress"
                            or (
                                event.name == "single_instance"
                                and event.payload.get("role") == "duplicate"
                            )
                        ):
                            owner = event.payload.get("owner")
                            self._duplicate_owner = owner if isinstance(owner, dict) else {}
                        if event.name == "storage_migration_restart":
                            self._relaunch_requested = True
                        # ``port_plan`` already names the other instance (its
                        # ``instance_id`` differs from ``launcher_instance_id``) one
                        # line before ``attach_existing``; noting it here means a
                        # health probe landing between the two lines cannot mistake
                        # that instance for the one we spawned.
                        if event.name == "attach_existing" or (
                            event.name == "port_plan"
                            and isinstance(event.payload.get("launcher_instance_id"), str)
                            and event.payload.get("launcher_instance_id")
                            != event.payload.get("instance_id")
                        ):
                            self._attach_existing = True
                        if event.name == "startup_failure":
                            self.failure_message = str(
                                event.payload.get("message") or event.payload.get("reason") or ""
                            ) or "后端自报启动失败"
                        instance_id = event.payload.get("instance_id")
                        if isinstance(instance_id, str) and instance_id:
                            self.instance_id = instance_id
                        selected = event.payload.get("selected")
                        if isinstance(selected, dict):
                            self.ports.update(_int_ports(selected))
                        # ``port_plan`` also carries the negotiated internal ports (the
                        # plugin server among them); the dev server needs them to proxy.
                        internal = event.payload.get("internal_selected")
                        if isinstance(internal, dict):
                            self.internal_ports.update(_int_ports(internal))
                log_queue.put(line)
        finally:
            log_queue.close()

    def relaunch_requested(self) -> bool:
        """True when the backend asked the owner to spawn the next generation."""
        with self._lock:
            return self._relaunch_requested

    def attach_existing(self) -> bool:
        """True when the backend handed over to an instance that was already running."""
        with self._lock:
            return self._attach_existing

    def duplicate_owner(self) -> dict | None:
        """The other runtime's record when this backend exited as a duplicate."""
        with self._lock:
            return self._duplicate_owner

    def plugin_server_port(self) -> int | None:
        """The plugin-server port the backend negotiated, when it reported one."""
        with self._lock:
            return self.internal_ports.get(PLUGIN_SERVER_PORT_KEY)

    def healthy(self) -> HealthSnapshot:
        with self._lock:
            ports = dict(self.ports)
        if not ports:
            return HealthSnapshot(ready=False, instance_id="", services={}, missing=SERVICE_PORTS)
        return probe_services(ports, timeout=1.0)

    def saw_ready_event(self) -> bool:
        with self._lock:
            return self._ready_event

    def saw_failure_event(self) -> bool:
        with self._lock:
            return bool(self.failure_message)

    def exited(self) -> bool:
        return self.process is not None and self.process.poll() is not None

    def drain_events(self, timeout: float = 1.0) -> bool:
        """Wait briefly for the stdout reader thread after the process exits.

        Returns True when the reader reached end-of-stream, i.e. every line the
        backend wrote (control events included) has been parsed. False means the
        timeout expired first, so a missing event must not be read as "none was
        emitted".
        """
        if self._reader is None:
            return True
        if self._reader.is_alive():
            self._reader.join(timeout=timeout)
        return not self._reader.is_alive()

    @property
    def exit_code(self) -> int | None:
        if self.process is None:
            return None
        return self.process.returncode

    def stop(self, *, timeout: float = 15.0) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.bus.write("正在停止 N.E.K.O …")
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                capture_output=True,
                timeout=timeout,
            )
        else:
            self.process.terminate()
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.bus.write("已停止")
        self.process = None


@dataclasses.dataclass
class ReadyResult:
    ready: bool
    reason: str = ""
    instance_id: str = ""
    ports: dict[str, int] = dataclasses.field(default_factory=dict)
    exit_code: int | None = None
    #: Ready because another runtime that was already starting came up, not ours.
    attached: bool = False
    #: The backend exited cleanly after requesting an owner-driven relaunch.
    relaunch: bool = False


def _wait_for_existing_instance(
    owner: dict,
    *,
    repo: Path | None = None,
    isolated_state_dir: Path | None = None,
    deadline: float,
    on_progress: Callable[[str], None] | None,
    should_stop: Callable[[], bool] | None,
) -> ReadyResult:
    """Our backend stepped aside for a runtime that is still starting; wait for that one.

    The same readiness contract applies: the runtime record names the instance and
    its ports, and every service must answer ``/health`` with that instance id.
    """
    expected = str(owner.get("instance_id") or "")
    owner_ports = _int_ports(owner["ports"]) if isinstance(owner.get("ports"), dict) else {}
    if on_progress:
        on_progress("已有 N.E.K.O 实例正在启动，等待它就绪")
    while True:
        if should_stop is not None and should_stop():
            return ReadyResult(ready=False, reason="用户取消了启动")
        record = read_runtime_record(
            path=isolated_state_dir / "launcher.json" if isolated_state_dir is not None else None,
            repo=repo,
        )
        ports: dict[str, int] = {}
        record_id = ""
        if (
            record is not None
            and record.alive_state
            and (record.instance_id or isolated_state_dir is None)
            and (not expected or record.instance_id == expected)
        ):
            ports = record.ports
            record_id = record.instance_id
        if not ports and owner_ports and isolated_state_dir is None:
            ports = owner_ports
            record_id = expected
        if ports:
            snapshot = probe_services(ports, timeout=1.0)
            target_id = record_id or expected
            if snapshot.ready and (not target_id or snapshot.instance_id == target_id):
                return ReadyResult(
                    ready=True,
                    reason="existing",
                    instance_id=snapshot.instance_id,
                    ports=dict(ports),
                    attached=True,
                )
        if time.monotonic() >= deadline:
            return ReadyResult(
                ready=False,
                reason="已有 N.E.K.O 实例正在启动，等待超时仍未就绪，请稍后重试",
            )
        time.sleep(0.25)


def wait_until_ready(
    backend: Backend,
    config: LauncherConfig,
    *,
    on_progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ReadyResult:
    """Wait for one readiness contract: healthy services, one expected instance.

    ``startup_ready`` is a hint, not a substitute: the health probe must agree,
    exactly like the pure-health path. A launcher that only trusts the event would
    accept a backend whose services already died between the event and the probe.
    """
    started = time.monotonic()
    base_deadline = started + config.startup.timeout_seconds
    hard_deadline = started + max(config.startup.timeout_seconds, config.startup.slow_seconds)
    deadline = base_deadline
    isolated_state_dir = _configured_state_dir(config.repo.path)
    identity_warned = False
    event_warned = False

    def attaching() -> bool:
        seen = getattr(backend, "attach_existing", None)
        return callable(seen) and bool(seen())

    def attach_refusal(instance_id: str, ports: dict[str, int]) -> ReadyResult | None:
        if not config.startup.reuse_existing:
            reason = "默认端口上已有 N.E.K.O 实例在运行（reuse_existing = false，未复用）"
        elif isolated_state_dir is not None:
            record = read_runtime_record(path=isolated_state_dir / "launcher.json")
            if (
                record is not None
                and record.alive_state
                and instance_id
                and record.instance_id == instance_id
                and all(key in ports and record.ports.get(key) == ports[key] for key in SERVICE_PORTS)
            ):
                return None
            reason = "默认端口上的 N.E.K.O 实例无法由当前运行状态目录确认，未跨目录复用"
        else:
            return None
        return ReadyResult(ready=False, reason=reason, exit_code=backend.exit_code)

    while True:
        if should_stop is not None and should_stop():
            return ReadyResult(ready=False, reason="用户取消了启动")

        snapshot = backend.healthy()
        event_ready = backend.saw_ready_event()
        expected = getattr(backend, "instance_id", "")
        expected_matches = not expected or snapshot.instance_id == expected

        if snapshot.ready and expected_matches:
            if attaching():
                # The healthy services belong to the instance our backend handed
                # over to, not to a process we own: report it as reused.
                ports = dict(backend.ports)
                refusal = attach_refusal(snapshot.instance_id, ports)
                if refusal is not None:
                    return refusal
                return ReadyResult(
                    ready=True,
                    reason="attach_existing",
                    instance_id=snapshot.instance_id,
                    ports=ports,
                    attached=True,
                )
            if on_progress and not event_ready:
                on_progress("三个服务已就绪，正在确认实例标识")
            return ReadyResult(
                ready=True,
                reason="startup_ready" if event_ready else "health",
                instance_id=snapshot.instance_id,
                ports=dict(backend.ports),
            )

        if event_ready and not snapshot.ready and not event_warned:
            event_warned = True
            if on_progress:
                on_progress("已收到启动完成事件，等待健康检查确认")
            bus = getattr(backend, "bus", None)
            if bus is not None:
                bus.write("收到 startup_ready，但 /health 尚未全部就绪，继续等待")

        if snapshot.ready and not expected_matches and not identity_warned:
            # Another launcher won the same ports; keep waiting for our instance.
            identity_warned = True
            if on_progress:
                on_progress("端口上的实例标识与本进程不一致，继续等待")
            bus = getattr(backend, "bus", None)
            if bus is not None:
                bus.write(
                    f"端口上运行的是实例 {snapshot.instance_id[:8]}，"
                    f"本进程是 {expected[:8]}，继续等待"
                )

        if backend.saw_failure_event():
            return ReadyResult(ready=False, reason=backend.failure_message, exit_code=backend.exit_code)

        if backend.exited():
            drain = getattr(backend, "drain_events", None)
            drained = True
            if callable(drain):
                drained = bool(drain())
            if backend.saw_failure_event():
                return ReadyResult(
                    ready=False, reason=backend.failure_message, exit_code=backend.exit_code
                )
            relaunch = getattr(backend, "relaunch_requested", None)
            if callable(relaunch) and relaunch() and backend.exit_code == 0:
                # A storage-location migration finished during startup and asked
                # us to spawn the next generation cleanly.
                return ReadyResult(
                    ready=False,
                    reason="storage_migration_restart",
                    exit_code=0,
                    relaunch=True,
                )
            if not drained:
                # The pipe may still hold the event that explains the exit; never
                # turn a read timeout into "it just exited normally".
                return ReadyResult(
                    ready=False,
                    reason="后端已退出，但输出未读完，无法确认退出原因",
                    exit_code=backend.exit_code,
                )
            if attaching() and backend.exit_code == 0:
                # Handed over to an instance already on the default ports, but our
                # probe has not confirmed it yet: wait for that instance instead of
                # calling the clean exit a crash.
                instance_id = getattr(backend, "instance_id", "")
                ports = dict(getattr(backend, "ports", {}))
                refusal = attach_refusal(instance_id, ports)
                if refusal is not None:
                    return refusal
                return _wait_for_existing_instance(
                    {"instance_id": instance_id, "ports": ports},
                    repo=config.repo.path,
                    isolated_state_dir=isolated_state_dir,
                    deadline=hard_deadline,
                    on_progress=on_progress,
                    should_stop=should_stop,
                )
            owner_of = getattr(backend, "duplicate_owner", None)
            owner = owner_of() if callable(owner_of) else None
            if owner is not None:
                if not config.startup.reuse_existing:
                    return ReadyResult(
                        ready=False,
                        reason="已有 N.E.K.O 实例占用单实例锁（reuse_existing = false，未复用）",
                        exit_code=backend.exit_code,
                    )
                # Another runtime already held the single-instance lock and is still
                # starting; ours exited on purpose. That is not a startup failure.
                return _wait_for_existing_instance(
                    owner,
                    repo=config.repo.path,
                    isolated_state_dir=isolated_state_dir,
                    deadline=hard_deadline,
                    on_progress=on_progress,
                    should_stop=should_stop,
                )
            return ReadyResult(
                ready=False,
                reason="后端进程提前退出",
                exit_code=backend.exit_code,
            )

        now = time.monotonic()
        if now >= deadline:
            if deadline < hard_deadline and not backend.exited():
                deadline = hard_deadline
                if on_progress:
                    on_progress("首次启动可能较慢，继续等待")
            else:
                return ReadyResult(
                    ready=False,
                    reason=f"等待超过 {int(now - started)} 秒仍未就绪",
                    exit_code=backend.exit_code,
                )
        time.sleep(0.25)
