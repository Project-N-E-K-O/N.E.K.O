"""Transport coverage for the shared HTTP client, outside the history POST adapter."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi import FastAPI, Request
from starlette.responses import JSONResponse

from utils.http import internal_client
from utils.merged_runtime import bind_merged_runtime

pytestmark = pytest.mark.unit
_PORTS = {"Memory": 49812, "Agent": 49813, "Main": 49811}
_MEMORY = "http://127.0.0.1:49812"
_ROLE = ContextVar("calling_role", default="fresh")


@pytest.fixture
async def network(monkeypatch):
    """Only replace the network boundary. Keep HTTPX request building and hooks."""
    calls = []

    async def send(self, request):
        calls.append((request.method, str(request.url), await request.aread()))
        return httpx.Response(200, json={"via": "network"})

    for name in ("NEKO_MEMORY_TRANSPORT", "NEKO_INTERNAL_HTTP_TRANSPORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    try:
        yield calls
    finally:
        await internal_client.aclose_internal_http_client_current_loop()


@contextmanager
def _merged(apps, *, ready=True):
    servers = {
        name: SimpleNamespace(started=True, should_exit=False, server_state=SimpleNamespace(tasks=set()))
        for name in apps
    }
    bindings = [(app, _PORTS[name], name) for name, app in apps.items()]
    with bind_merged_runtime(bindings, servers, stopping=lambda: False) as runtime:
        if ready:
            runtime.mark_ready({name: asyncio.current_task() for name in apps})
        yield servers


@pytest.mark.asyncio
async def test_shared_client_dispatches_by_owner_with_original_wire_data(network, monkeypatch):
    async def sign(request):
        request.headers["x-test-proof"] = f"{request.method}:{request.url.port}:{request.url.raw_path.split(b'?')[0].decode()}"

    monkeypatch.setattr(internal_client, "attach_internal_service_proof", sign)
    client = internal_client.get_internal_http_client()  # Created before the launcher binds.
    apps = {name: FastAPI() for name in _PORTS}

    async def echo(request: Request):
        method, port = request.method, request.scope["server"][1]
        path = request.scope["raw_path"].decode()
        data = {
            "proof": request.headers.get("x-test-proof"),
            "expected": f"{method}:{port}:{path}",
            "query": request.query_params.getlist("subject"),
            "body": (await request.body()).decode(),
            "tag": request.headers.get("x-tag"),
            "role": _ROLE.get(),
            "path": request.url.path,
        }
        return JSONResponse(data, status_code=409 if method == "PUT" else 200, headers={"x-served": "app"})

    apps["Memory"].get("/new_dialog/{name}")(echo)
    apps["Memory"].put("/prompt-locale/{name}")(echo)
    apps["Agent"].post("/nekopower/query")(echo)
    apps["Main"].post("/internal/agent/side_answer")(echo)
    token = _ROLE.set("caller")
    try:
        with _merged(apps):
            responses = [
                await client.get(f"{_MEMORY}/new_dialog/猫", params=[("subject", "甲"), ("subject", "乙")]),
                await client.put(f"{_MEMORY}/prompt-locale/猫", json={"language": "ja"}),
                await client.post("http://127.0.0.1:49813/nekopower/query", json={"query": "话题"}),
                await client.post("http://127.0.0.1:49811/internal/agent/side_answer",
                                  content=b'{ "a": 1 }', headers={"x-tag": "raw"}),
            ]
            assert not network
            assert _ROLE.get() == "caller"
    finally:
        _ROLE.reset(token)
    assert [r.status_code for r in responses] == [200, 409, 200, 200]
    for response in responses:
        data = response.json()
        assert data["proof"] == data["expected"] and data["role"] == "fresh"
        assert response.headers["x-served"] == "app"
    assert responses[0].json()["path"] == "/new_dialog/猫"
    assert responses[0].json()["query"] == ["甲", "乙"]
    assert responses[1].json()["body"] == '{"language":"ja"}'
    assert responses[2].json()["body"] == '{"query":"话题"}'
    assert responses[3].json()["tag"] == "raw" and responses[3].json()["body"] == '{ "a": 1 }'


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "standalone", "starting", "stopping", "other_loop", "wrong_port", "remote", "health",
    "memory_http", "internal_http", "stream", "upload",
])
async def test_requests_requiring_network_use_it_exactly_once(network, monkeypatch, case):
    if case == "memory_http":
        monkeypatch.setenv("NEKO_MEMORY_TRANSPORT", "http")
    if case == "internal_http":
        monkeypatch.setenv("NEKO_INTERNAL_HTTP_TRANSPORT", "http")
    client = internal_client.get_internal_http_client()
    url = {
        "wrong_port": "http://127.0.0.1:49815/new_dialog/X",
        "remote": "http://unbound.invalid:49812/new_dialog/X",
        "health": f"{_MEMORY}/health",
        "internal_http": "http://127.0.0.1:49813/nekopower/query",
    }.get(case, f"{_MEMORY}/new_dialog/X")

    async def other_loop():
        try:
            await internal_client.get_internal_http_client().get(url)
        finally:
            await internal_client.aclose_internal_http_client_current_loop()

    async def upload():
        yield b"one"
        yield b"two"

    if case == "standalone":
        await client.get(url)
    else:
        with _merged({"Memory": FastAPI(), "Agent": FastAPI()}, ready=case != "starting") as servers:
            servers["Memory"].should_exit = case == "stopping"
            if case == "other_loop":
                await asyncio.to_thread(asyncio.run, other_loop())
            elif case == "stream":
                async with client.stream("GET", url) as response:
                    await response.aread()
            elif case == "upload":
                await client.post(url, content=upload())
            elif case == "internal_http":
                await client.post(url)
            else:
                await client.get(url)
    method = "POST" if case in ("upload", "internal_http") else "GET"
    assert network == [(method, url, b"onetwo" if case == "upload" else b"")]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_abandoned_write_remains_owned_by_the_service_without_replay(network, cancel):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    app = FastAPI()

    @app.post("/internal/agent/side_answer")
    async def write():
        calls.append("accepted")
        entered.set()
        await release.wait()
        calls.append("finished")
        return {"ok": True}

    client = internal_client.get_internal_http_client()
    with _merged({"Main": app}) as servers:
        tasks = servers["Main"].server_state.tasks
        caller = asyncio.create_task(client.post(
            "http://127.0.0.1:49811/internal/agent/side_answer", json={}, timeout=4.0 if cancel else 0.4,
        ))
        try:
            async with asyncio.timeout(3):
                await entered.wait()
                if cancel:
                    caller.cancel()
                with pytest.raises(asyncio.CancelledError if cancel else httpx.ReadTimeout):
                    await caller
                assert calls == ["accepted"] and not network and tasks
                release.set()
                await asyncio.gather(*tasks)
                assert calls == ["accepted", "finished"] and not network
        finally:
            release.set()
            await asyncio.gather(caller, *tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [True, False])
async def test_request_cannot_follow_a_new_launcher_while_its_hook_waits(network, monkeypatch, shared):
    preparing, resume = asyncio.Event(), asyncio.Event()
    attempts = []

    async def prepare(request):
        preparing.set()
        await resume.wait()

    async def service(scope, receive, send):
        attempts.append(scope["path"])
        await JSONResponse({})(scope, receive, send)

    monkeypatch.setattr(internal_client, "attach_internal_service_proof", prepare)
    client = internal_client.get_internal_http_client() if shared else httpx.AsyncClient(
        transport=internal_client.internal_service_transport(trust_env=False),
        event_hooks=internal_client.internal_service_event_hooks(),
        trust_env=False,
    )
    try:
        with _merged({"Memory": service}):
            caller = asyncio.create_task(client.post(f"{_MEMORY}/reload"))
            await asyncio.wait_for(preparing.wait(), 2)
        with _merged({"Memory": service}):
            resume.set()
            with pytest.raises(httpx.ConnectError, match="generation"):
                await caller
        assert not attempts and not network
    finally:
        resume.set()
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"too-long"])
async def test_direct_response_must_honor_the_declared_body_length(network, body):
    calls = []

    async def app(scope, receive, send):
        calls.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": body})

    with _merged({"Memory": app}), pytest.raises(httpx.RemoteProtocolError):
        await internal_client.get_internal_http_client().post(f"{_MEMORY}/reload")
    assert calls == ["/reload"]
    assert not network


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [False, True])
async def test_bound_http_default_port_reaches_the_app_as_port_80(network, monkeypatch, history):
    from main_logic.memory_transport import memory_history_transport

    seen = []

    async def service(scope, receive, send):
        seen.append(scope["server"])
        await JSONResponse({})(scope, receive, send)

    monkeypatch.setitem(_PORTS, "Memory", 80)
    with _merged({"Memory": service}):
        client = (memory_history_transport("cache", 80, internal_client.get_internal_http_client)
                  if history else internal_client.get_internal_http_client())
        response = await client.post("http://127.0.0.1:80/cache/test", json={}, timeout=2)
        assert response.status_code == 200
    assert not network
    assert seen == [("127.0.0.1", 80)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "status", "length", "chunks"), [
    ("HEAD", 200, b"12", [b""]),
    ("GET", 304, b"12", [b""]),
    ("POST", 204, None, [b""]),
    ("GET", 200, b"4", [b"ab", b"cd"]),
    ("GET", 200, None, [b"ab", b"cd"]),
])
async def test_valid_service_responses_preserve_http_body_semantics(network, method, status, length, chunks):
    async def app(scope, receive, send):
        headers = [] if length is None else [(b"content-length", length)]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        for index, chunk in enumerate(chunks):
            await send({"type": "http.response.body", "body": chunk, "more_body": index < len(chunks) - 1})

    with _merged({"Memory": app}):
        response = await internal_client.get_internal_http_client().request(method, f"{_MEMORY}/test")
    assert response.status_code == status and response.content == b"".join(chunks)
    assert not network


@pytest.mark.asyncio
async def test_unbound_plugin_request_keeps_its_http_route_during_launcher_restart(network, monkeypatch):
    preparing, resume = asyncio.Event(), asyncio.Event()

    async def prepare(request):
        preparing.set()
        await resume.wait()

    monkeypatch.setattr(internal_client, "attach_internal_service_proof", prepare)
    client = internal_client.get_internal_http_client()
    url = "http://127.0.0.1:49816/available"
    try:
        with _merged({"Memory": FastAPI()}):
            caller = asyncio.create_task(client.get(url))
            await asyncio.wait_for(preparing.wait(), 2)
        with _merged({"Memory": FastAPI()}):
            resume.set()
            response = await caller
        assert response.json() == {"via": "network"}
        assert network == [("GET", url, b"")]
    finally:
        resume.set()
        await asyncio.gather(caller, return_exceptions=True)


# ---------------------------------------------------------------------------
# Merged from test_internal_http_client.py
# ---------------------------------------------------------------------------

import asyncio


def test_internal_http_client_is_reused_per_event_loop():
    from utils.internal_http_client import (
        aclose_internal_http_client_current_loop,
        get_internal_http_client,
    )

    async def get_two_clients():
        first = get_internal_http_client()
        second = get_internal_http_client()
        return first, second

    loop_a = asyncio.new_event_loop()
    loop_b = asyncio.new_event_loop()
    try:
        client_a, client_a_again = loop_a.run_until_complete(get_two_clients())
        client_b, client_b_again = loop_b.run_until_complete(get_two_clients())

        assert client_a is client_a_again
        assert client_b is client_b_again
        assert client_a is not client_b

        loop_a.run_until_complete(aclose_internal_http_client_current_loop())
        loop_b.run_until_complete(aclose_internal_http_client_current_loop())
    finally:
        loop_a.close()
        loop_b.close()
