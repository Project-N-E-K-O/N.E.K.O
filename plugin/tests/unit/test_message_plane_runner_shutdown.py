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


def _start_runner_with_fresh_ports(
    auth_token: str,
    *,
    max_attempts: int = 3,
) -> tuple[PythonMessagePlaneRunner, list[int]]:
    """Reserve ephemeral TCP ports and retry if another parallel worker steals one pre-start."""
    import zmq

    last_exc: Exception | None = None
    for _ in range(max_attempts):
        ports = _reserve_free_ports(3)
        endpoints = MessagePlaneEndpoints(*(f"tcp://127.0.0.1:{p}" for p in ports))
        runner = PythonMessagePlaneRunner(
            endpoints=endpoints,
            auth_token=auth_token,
        )
        try:
            runner.start()
            return runner, ports
        except zmq.ZMQError as exc:
            if exc.errno != zmq.EADDRINUSE:
                raise
            last_exc = exc
    raise AssertionError(f"failed to bind fresh ephemeral ports after {max_attempts} attempts: {last_exc}")


@pytest.mark.plugin_unit
def test_runner_stop_synchronously_releases_tcp_listeners() -> None:
    """stop() must terminate its owned ZMQ context so TCP listeners close before returning."""
    for _ in range(8):
        runner, ports = _start_runner_with_fresh_ports("shutdown-test-token")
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

        # First stop times out waiting for the blocked ingest thread: PUB is
        # closed immediately under its lock, while owned_ctx and surviving
        # worker handles are retained until the thread exits.
        runner.stop()
        assert not runner.is_alive()
        assert runner._ingest_thread is not None and runner._ingest_thread.is_alive()
        assert runner._pub is None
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
def test_pub_server_publish_and_close_are_thread_safe() -> None:
    """Concurrent publish() calls from ingest/RPC threads and close() must be serialized."""
    from plugin.message_plane.pub_server import MessagePlanePubServer

    state_lock = threading.Lock()
    events: list[str] = []
    active_sends = 0
    max_concurrent_sends = 0
    close_during_send = False
    send_entered = {1: threading.Event(), 2: threading.Event()}
    release_send = {1: threading.Event(), 2: threading.Event()}
    socket_closed = threading.Event()

    class _ControlledPubSocket:
        def __init__(self) -> None:
            self.linger = 0
            self.bound: str | None = None
            self.send_count = 0

        def bind(self, endpoint: str) -> None:
            self.bound = endpoint

        def send_multipart(self, parts: list[bytes]) -> None:
            nonlocal active_sends, max_concurrent_sends
            del parts
            with state_lock:
                self.send_count += 1
                seq = self.send_count
                active_sends += 1
                max_concurrent_sends = max(max_concurrent_sends, active_sends)
                events.append(f"send.{seq}.enter")
            try:
                if seq in send_entered:
                    send_entered[seq].set()
                    assert release_send[seq].wait(timeout=5.0)
            finally:
                with state_lock:
                    active_sends -= 1
                    events.append(f"send.{seq}.exit")

        def close(self, linger: int = 0) -> None:
            nonlocal close_during_send
            del linger
            with state_lock:
                if active_sends > 0:
                    close_during_send = True
                events.append("close")
            socket_closed.set()

    sock = _ControlledPubSocket()

    class _ControlledCtx:
        def socket(self, _sock_type: int) -> _ControlledPubSocket:
            return sock

    pub = MessagePlanePubServer(endpoint="inproc://pub-thread-safe-test", ctx=_ControlledCtx())  # type: ignore[arg-type]
    errors: list[BaseException] = []
    second_pub_ready = threading.Event()
    close_ready = threading.Event()

    def _run_guarded(fn) -> None:
        try:
            fn()
        except BaseException as exc:  # pragma: no cover - asserted empty below
            errors.append(exc)

    def _second_publish() -> None:
        second_pub_ready.set()
        pub.publish("topic.2", {"seq": 2})

    def _close_pub() -> None:
        close_ready.set()
        pub.close()

    t_pub1 = threading.Thread(target=_run_guarded, args=(lambda: pub.publish("topic.1", {"seq": 1}),))
    t_pub2 = threading.Thread(target=_run_guarded, args=(_second_publish,))
    t_close = threading.Thread(target=_run_guarded, args=(_close_pub,))

    try:
        # Phase 1: publisher 2 must block until publisher 1 exits send_multipart().
        t_pub1.start()
        assert send_entered[1].wait(timeout=5.0)
        t_pub2.start()
        assert second_pub_ready.wait(timeout=5.0)
        assert not send_entered[2].wait(timeout=0.05)

        release_send[1].set()
        assert send_entered[2].wait(timeout=5.0)

        # Phase 2: close() must block until publisher 2 exits send_multipart().
        t_close.start()
        assert close_ready.wait(timeout=5.0)
        assert not socket_closed.wait(timeout=0.05)
    finally:
        release_send[1].set()
        release_send[2].set()

    for t in (t_pub1, t_pub2, t_close):
        t.join(timeout=5.0)
        assert not t.is_alive()

    assert errors == []
    assert socket_closed.is_set()
    assert max_concurrent_sends == 1
    assert not close_during_send
    assert events == ["send.1.enter", "send.1.exit", "send.2.enter", "send.2.exit", "close"]

    # Publishing after close must cleanly no-op without touching the socket.
    pub.publish("topic.after_close", {"seq": -1})
    assert sock.send_count == 2


@pytest.mark.plugin_unit
def test_stop_before_serve_forever_enters_exits_immediately() -> None:
    """stop() called before a newly started thread enters serve_forever() must not be overwritten."""
    import zmq
    from plugin.message_plane.ingest_server import MessagePlaneIngestServer
    from plugin.message_plane.rpc_server import MessagePlaneRpcServer
    from plugin.message_plane.stores import build_default_store_registry

    ctx = zmq.Context()
    stores = build_default_store_registry(maxlen=16, frames_maxlen=16)
    rpc_srv = MessagePlaneRpcServer(endpoint="inproc://early-stop-rpc", stores=stores, ctx=ctx)
    ingest_srv = MessagePlaneIngestServer(
        endpoint="inproc://early-stop-ingest",
        stores=stores,
        pub_server=None,
        auth_token="early-stop-token",
        ctx=ctx,
    )
    try:
        rpc_srv.stop()
        ingest_srv.stop()
        # Both serve_forever() calls must observe the already-set stop event and return immediately.
        rpc_srv.serve_forever()
        ingest_srv.serve_forever()
    finally:
        rpc_srv.close()
        ingest_srv.close()
        ctx.destroy(linger=0)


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
