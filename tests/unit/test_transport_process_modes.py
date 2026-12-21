"""Exercise the same Memory write, Agent request and external subscription across topologies."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
import uvicorn
import zmq

from launcher_core._runtime_servers import _disable_uvicorn_signal_handlers
from main_logic import agent_event_bus as bus
from tests.process_isolation import child_process_env
from utils.merged_runtime import bind_merged_runtime


@asynccontextmanager
async def _memory():
    saved = []

    async def app(scope, receive, send):
        if scope["method"] == "POST":
            assert scope["path"] == "/cache/Lan"
            payload = await Request(scope, receive).json()
            saved.extend(json.loads(payload["input_history"]))
        else:
            assert (scope["method"], scope["path"]) == ("GET", "/new_dialog/Lan")
        await JSONResponse({"pid": os.getpid(), "history": saved})(scope, receive, send)

    # A real HTTP listener is available even in the merged case: a silent
    # fallback would work but would increment the server's request counter.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_config=None, access_log=False))
        _disable_uvicorn_signal_handlers(server)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("Uvicorn stopped before the listener was ready")
                    await asyncio.sleep(0.01)
            yield sock.getsockname()[1], server, task
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


@asynccontextmanager
async def _agent(port):
    stopped = asyncio.Event()
    observed = 0

    async def receive(event):
        nonlocal observed
        kind = event["event_type"]
        if kind == "stop":
            stopped.set()
        elif kind == "conversation_turn_observed":
            observed += 1
        elif kind == "barrier":
            await agent.emit_to_main({"event_type": "barrier", "observed": observed})
        elif kind in {"warmup", "request"}:
            await agent.emit_to_main({
                "event_type": kind, "pid": os.getpid(), "port": port,
                "direct": agent.analyze_pull is None and agent.push is None and agent.sub is None,
            })

    agent = bus.AgentServerEventBridge(receive)
    try:
        await agent.start()
        yield stopped
    finally:
        await agent.stop()


async def _serve_peer():
    async with _memory() as (port, _, _), _agent(port) as stopped:
        await asyncio.wait_for(stopped.wait(), 30)


@asynccontextmanager
async def _child(tmp_path, addresses, main):
    base = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]), PYTHONUTF8="1")
    env = child_process_env(tmp_path / "peer", base)
    for key, addr in addresses.items():
        env[key] = addr.rsplit(":", 1)[1]
    # Selector loops on Windows have no asyncio subprocess transport.
    child = await asyncio.to_thread(subprocess.Popen, [sys.executable, __file__, "--peer"], env=env)
    with child:
        try:
            yield child
        finally:
            if child.poll() is None:
                await main.publish_session_event({"event_type": "stop"})
                try:
                    await asyncio.to_thread(child.wait, 8)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    raise
        assert child.returncode == 0


@pytest.mark.unit
@pytest.mark.integration_serial
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["separate", "merged", "rollback"])
async def test_transport_process_modes(mode, tmp_path, monkeypatch):
    from main_logic import cross_server
    from utils.http.internal_client import aclose_internal_http_client_current_loop, get_internal_http_client

    for key in (
        "NEKO_MERGED", "NEKO_LAUNCH_MODE", "NEKO_AGENT_EVENT_TRANSPORT",
        "NEKO_MEMORY_TRANSPORT", "NEKO_INTERNAL_HTTP_TRANSPORT",
    ):
        monkeypatch.delenv(key, raising=False)
    if mode == "rollback":
        monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "zmq")
        monkeypatch.setenv("NEKO_MEMORY_TRANSPORT", "http")

    sockets = {
        "SESSION_PUB_ADDR": ("pub", "NEKO_ZMQ_SESSION_PUB_PORT"),
        "AGENT_PUSH_ADDR": ("pull", "NEKO_ZMQ_AGENT_PUSH_PORT"),
        "ANALYZE_PUSH_ADDR": ("analyze_push", "NEKO_ZMQ_ANALYZE_PUSH_PORT"),
    }
    for name in sockets:
        monkeypatch.setattr(bus, name, "tcp://127.0.0.1:*")

    replies = asyncio.Queue()
    subscribed = asyncio.Event()

    async def receive(event):
        if event["event_type"] == "warmup":
            subscribed.set()
        else:
            replies.put_nowait(event)

    async with AsyncExitStack() as stack:
        if mode != "separate":
            port, server, task = await stack.enter_async_context(_memory())
            # Only Memory receives HTTP. The two event bridges share the test server's drain.
            services = dict.fromkeys(("Main", "Agent", "Memory"), server)
            apps = [(object(), 1, "Main"), (object(), 2, "Agent"), (server.config.app, port, "Memory")]
            owner = stack.enter_context(bind_merged_runtime(apps, services, stopping=lambda: False))

        main = bus.MainServerAgentBridge(receive)
        stack.push_async_callback(main.stop)
        await main.start()
        addresses = {}
        for name, (attr, key) in sockets.items():
            sock = getattr(main, attr)
            if sock is not None:
                addr = sock.getsockopt_string(zmq.LAST_ENDPOINT)
                monkeypatch.setattr(bus, name, addr)
                addresses[key] = addr

        if mode == "separate":
            # Never let the child connect to an application's default port,
            # even if a regression removes one of Main's expected sockets.
            assert len(addresses) == len(sockets)
            process = await stack.enter_async_context(_child(tmp_path, addresses, main))
        else:
            await stack.enter_async_context(_agent(port))
            # The real launcher starts the bridges before publishing readiness.
            owner.mark_ready(dict.fromkeys(services, task))

        context = stack.enter_context(zmq.Context())
        external = stack.enter_context(context.socket(zmq.SUB))
        external.setsockopt(zmq.SUBSCRIBE, b"")
        external.connect(bus.SESSION_PUB_ADDR)
        # Wait for acknowledgements from both subscribers.
        async with asyncio.timeout(20):
            external_ready = False
            while not (subscribed.is_set() and external_ready):
                if mode == "separate":
                    assert process.poll() is None
                assert await main.publish_session_event({"event_type": "warmup"})
                if external.poll(0):
                    assert external.recv_json(zmq.NOBLOCK)["event_type"] == "warmup"
                    external_ready = True
                await asyncio.sleep(0.02)
            while not await main.publish_analyze_request({"event_type": "request"}):
                await asyncio.sleep(0.01)
            reply = await replies.get()
            assert reply["event_type"] == "request"
            # The Windows venv shim can own the Popen PID instead of the interpreter.
            peer_pid = reply["pid"]
            assert (peer_pid != os.getpid()) == (mode == "separate")

            monkeypatch.setattr(cross_server, "MEMORY_SERVER_PORT", reply["port"])
            stack.push_async_callback(aclose_internal_http_client_current_loop)
            history = [{"role": "user", "content": "synthetic"}]
            result = await cross_server._post_memory_server("cache", "Lan", history, timeout_s=4)
            assert result == (True, "", {"pid": peer_pid, "history": history})
            cached = await get_internal_http_client().get(f"http://127.0.0.1:{reply['port']}/new_dialog/Lan")
            assert cached.status_code == 200 and cached.json() == result[2]
            direct = mode == "merged"
            assert reply["direct"] is direct
            assert (main.analyze_push is None) is direct
            if mode != "separate":
                assert server.server_state.total_requests == (0 if direct else 2)

            for kind in ("conversation_turn_observed", "barrier"):
                assert await main.publish_session_event({"event_type": kind})
            seen = []
            while "barrier" not in seen:
                if external.poll(0):
                    seen.append(external.recv_json(zmq.NOBLOCK)["event_type"])
                else:
                    await asyncio.sleep(0.01)
            assert seen.count("conversation_turn_observed") == 1
            assert await replies.get() == {"event_type": "barrier", "observed": 1}


if __name__ == "__main__" and sys.argv[1:] == ["--peer"]:
    asyncio.run(_serve_peer())
