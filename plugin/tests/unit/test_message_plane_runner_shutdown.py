"""Regression tests for PythonMessagePlaneRunner shutdown and TCP port release."""

from __future__ import annotations

import socket
import sys
import threading

import pytest

from plugin.message_plane.runner import MessagePlaneEndpoints, PythonMessagePlaneRunner


def _reserve_free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def _assert_ports_rebindable(ports: list[int]) -> None:
    for port in ports:
        sock = socket.socket()
        try:
            # Mirror test_conversation_observations: on Windows SO_REUSEADDR can
            # bind over an active listener, so only set it on non-Windows.
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
        finally:
            sock.close()


@pytest.mark.plugin_unit
def test_runner_stop_synchronously_releases_tcp_listeners() -> None:
    """stop() must terminate its owned ZMQ context so TCP listeners close before returning."""
    for _ in range(8):
        ports = _reserve_free_ports(3)
        endpoints = MessagePlaneEndpoints(*(f"tcp://127.0.0.1:{p}" for p in ports))
        runner = PythonMessagePlaneRunner(
            endpoints=endpoints,
            auth_token="shutdown-test-token",
        )
        runner.start()
        owned_ctx = runner._owned_ctx
        assert owned_ctx is not None
        try:
            assert runner.is_alive()
        finally:
            runner.stop()
        assert owned_ctx.closed
        assert not runner.is_alive()
        assert runner._owned_ctx is None
        _assert_ports_rebindable(ports)


@pytest.mark.plugin_unit
def test_runner_stop_joins_worker_threads_before_closing_sockets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cleanup must wait for worker threads to exit before closing ZMQ sockets."""
    from plugin.message_plane import ingest_server as ingest_mod
    from plugin.message_plane import pub_server as pub_mod
    from plugin.message_plane import rpc_server as rpc_mod

    events: list[str] = []
    events_lock = threading.Lock()
    ingest_started = threading.Event()
    rpc_started = threading.Event()

    def record(name: str) -> None:
        with events_lock:
            events.append(name)

    class _RecordingServer:
        role: str = ""

        def __init__(self, *args, **kwargs) -> None:
            self._stop_ev = threading.Event()
            self._closed_on_worker = False

        def serve_forever(self) -> None:
            if self.role == "ingest":
                ingest_started.set()
            elif self.role == "rpc":
                rpc_started.set()
            self._stop_ev.wait(timeout=5.0)
            record(f"{self.role}.loop_exit")
            if self.role == "ingest":
                self.close()

        def stop(self) -> None:
            record(f"{self.role}.stop")
            self._stop_ev.set()

        def close(self) -> None:
            is_worker = threading.current_thread().name.startswith("message-plane-")
            record(f"{self.role}.close.{'worker' if is_worker else 'caller'}")

    class _PubStub(_RecordingServer):
        role = "pub"

    class _IngestStub(_RecordingServer):
        role = "ingest"

    class _RpcStub(_RecordingServer):
        role = "rpc"

    monkeypatch.setattr(pub_mod, "MessagePlanePubServer", _PubStub)
    monkeypatch.setattr(ingest_mod, "MessagePlaneIngestServer", _IngestStub)
    monkeypatch.setattr(rpc_mod, "MessagePlaneRpcServer", _RpcStub)

    runner = PythonMessagePlaneRunner(
        endpoints=MessagePlaneEndpoints(
            rpc="inproc://order-test-rpc",
            pub="inproc://order-test-pub",
            ingest="inproc://order-test-ingest",
        ),
        auth_token="order-test-token",
    )
    runner.start()
    try:
        assert ingest_started.wait(timeout=5.0)
        assert rpc_started.wait(timeout=5.0)
    finally:
        runner.stop()

    assert events.index("ingest.loop_exit") < events.index("ingest.close.caller")
    assert events.index("rpc.loop_exit") < events.index("rpc.close.caller")
    assert events.index("ingest.loop_exit") < events.index("pub.close.caller")
    assert events.index("rpc.loop_exit") < events.index("pub.close.caller")


@pytest.mark.plugin_unit
def test_runner_start_failure_terminates_owned_context_and_releases_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial startup failure must close bound sockets and terminate the owned context."""
    from plugin.message_plane import ingest_server as ingest_mod

    ports = _reserve_free_ports(3)
    endpoints = MessagePlaneEndpoints(*(f"tcp://127.0.0.1:{p}" for p in ports))

    def _boom(*args, **kwargs):
        raise RuntimeError("ingest bind boom")

    monkeypatch.setattr(ingest_mod, "MessagePlaneIngestServer", _boom)

    runner = PythonMessagePlaneRunner(
        endpoints=endpoints,
        auth_token="partial-fail-token",
    )
    with pytest.raises(RuntimeError, match="ingest bind boom"):
        runner.start()

    assert runner._owned_ctx is None
    _assert_ports_rebindable(ports)


@pytest.mark.plugin_unit
def test_runner_real_bind_collision_does_not_hang_and_releases_prior_ports() -> None:
    """A real ZMQ bind() failure on a later socket must not hang context teardown."""
    import zmq

    ports = _reserve_free_ports(3)
    # Occupy the RPC port with a real ZMQ ROUTER socket on a separate context so
    # pub_srv and ingest_srv succeed while rpc_srv.bind() fails with ZMQError.
    blocker_ctx = zmq.Context()
    blocker_sock = blocker_ctx.socket(zmq.ROUTER)
    blocker_sock.linger = 0
    try:
        blocker_sock.bind(f"tcp://127.0.0.1:{ports[0]}")
        endpoints = MessagePlaneEndpoints(
            rpc=f"tcp://127.0.0.1:{ports[0]}",
            pub=f"tcp://127.0.0.1:{ports[1]}",
            ingest=f"tcp://127.0.0.1:{ports[2]}",
        )
        runner = PythonMessagePlaneRunner(
            endpoints=endpoints,
            auth_token="bind-collision-token",
        )
        with pytest.raises(zmq.ZMQError):
            runner.start()
        assert runner._owned_ctx is None
        _assert_ports_rebindable([ports[1], ports[2]])
    finally:
        blocker_sock.close(linger=0)
        blocker_ctx.destroy(linger=0)


@pytest.mark.plugin_unit
def test_runner_stop_retains_pending_cleanup_until_blocked_thread_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If ingest outlives join budget, keep pub/context handles so a later stop() cleans them up."""
    from plugin.message_plane import ingest_server as ingest_mod
    from plugin.message_plane import runner as runner_mod

    monkeypatch.setattr(runner_mod, "_EMBEDDED_JOIN_TIMEOUT_S", 0.05)

    ingest_entered = threading.Event()
    release_ingest = threading.Event()

    def _blocked_serve_forever(self) -> None:
        ingest_entered.set()
        release_ingest.wait(timeout=5.0)
        self.close()

    monkeypatch.setattr(ingest_mod.MessagePlaneIngestServer, "serve_forever", _blocked_serve_forever)

    ports = _reserve_free_ports(3)
    endpoints = MessagePlaneEndpoints(*(f"tcp://127.0.0.1:{p}" for p in ports))
    runner = PythonMessagePlaneRunner(
        endpoints=endpoints,
        auth_token="deferred-cleanup-token",
    )
    runner.start()
    owned_ctx = runner._owned_ctx
    assert owned_ctx is not None
    try:
        assert ingest_entered.wait(timeout=5.0)

        # First stop times out waiting for the blocked ingest thread: it must NOT
        # destroy the context while any worker is alive, and must retain handles.
        runner.stop()
        assert not runner.is_alive()
        assert runner._ingest_thread is not None and runner._ingest_thread.is_alive()
        assert runner._pub is not None
        assert runner._owned_ctx is owned_ctx
        assert not owned_ctx.closed

        # Refusing start() while previous worker is still alive prevents port/context clobbering.
        with pytest.raises(RuntimeError, match="still shutting down"):
            runner.start()
        assert runner._owned_ctx is owned_ctx
    finally:
        release_ingest.set()

    # Wait for any surviving worker threads to exit, then retry stop().
    for thread in (runner._ingest_thread, runner._thread):
        if thread is not None:
            thread.join(timeout=5.0)
            assert not thread.is_alive()

    runner.stop()
    assert owned_ctx.closed
    assert runner._thread is None
    assert runner._ingest_thread is None
    assert runner._pub is None
    assert runner._owned_ctx is None
    _assert_ports_rebindable(ports)


@pytest.mark.plugin_unit
def test_runner_uses_shared_context_for_inproc_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """inproc:// endpoints must keep using zmq.Context.instance() so bridges can connect."""
    from plugin.message_plane import ingest_server as ingest_mod
    from plugin.message_plane import pub_server as pub_mod
    from plugin.message_plane import rpc_server as rpc_mod

    seen_kwargs: list[dict] = []

    class _InspectStub:
        def __init__(self, *args, **kwargs) -> None:
            seen_kwargs.append(dict(kwargs))

        def serve_forever(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def close(self) -> None:
            return None

    monkeypatch.setattr(pub_mod, "MessagePlanePubServer", _InspectStub)
    monkeypatch.setattr(ingest_mod, "MessagePlaneIngestServer", _InspectStub)
    monkeypatch.setattr(rpc_mod, "MessagePlaneRpcServer", _InspectStub)

    runner = PythonMessagePlaneRunner(
        endpoints=MessagePlaneEndpoints(
            rpc="inproc://shared-ctx-rpc",
            pub="inproc://shared-ctx-pub",
            ingest="inproc://shared-ctx-ingest",
        ),
        auth_token="shared-ctx-token",
    )
    try:
        runner.start()
        assert runner._owned_ctx is None
        assert len(seen_kwargs) == 3
        assert all("ctx" not in kw for kw in seen_kwargs)
    finally:
        runner.stop()
