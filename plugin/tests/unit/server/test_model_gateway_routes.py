from __future__ import annotations

import asyncio
import copy
import json
import threading
from contextlib import nullcontext, suppress
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi import FastAPI, Request
from openai import APIError, APIStatusError, AsyncOpenAI
from starlette.requests import ClientDisconnect

from plugin.config.schema import PluginModelRequirementSchema
from plugin.core.model_gateway_access import ModelGatewayAccessRegistry
from plugin.sdk.shared.core.context import SdkContext
from plugin.server.application.model_gateway_service import ModelGatewayService
from plugin.server.domain.model_config import ModelSlot, PluginModelsConfig
from plugin.server.infrastructure.model_usage_store import (
    USAGE_FILENAME,
    ModelUsageRecorder,
)
from plugin.server.model_gateway.execution import ModelExecutor
from plugin.server.routes import model_gateway as routes
from plugin.server.routes import model_usage as usage_routes
from utils.file_utils import atomic_write_json


pytestmark = pytest.mark.plugin_unit

PREFIX = "/api/models/v1"
SLOT_ID = "slot_" + "a" * 32
SECRET = "only-the-host-knows-this-provider-key"


def reply():
    return {
        "id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": "real-model",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }


def chunk(content="", finish=None):
    return {
        "id": "chatcmpl-test", "object": "chat.completion.chunk", "created": 1, "model": "real-model",
        "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}],
    }


def event(data):
    return ("data: " + json.dumps(data) + "\n\n").encode()


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data
        self.closed = asyncio.Event()

    async def __aiter__(self):
        yield self.data

    async def aclose(self):
        self.closed.set()


@pytest.fixture
def setup_gateway(monkeypatch):
    registry = ModelGatewayAccessRegistry()
    alive = {"alpha": True, "beta": True}
    tokens = {name: registry.issue(name, lambda name=name: alive[name]) for name in alive}
    config = PluginModelsConfig(slots={SLOT_ID: ModelSlot(
        name="Private model", protocol="openai_chat", base_url="https://upstream.test/v1", model="real-model",
        api_key=SECRET, capabilities=["text", "image_input", "streaming"],
    )}, bindings={"alpha": {"analysis": SLOT_ID}, "beta": {"beta_only": SLOT_ID}})
    loop_thread = threading.get_ident()
    calls = []
    clients = []

    def requirements(plugin_id):
        assert threading.get_ident() != loop_thread
        return {"beta_only" if plugin_id == "beta" else "analysis": PluginModelRequirementSchema(label="Analysis")}

    def read_config():
        assert threading.get_ident() != loop_thread
        return config.model_copy(deep=True)

    async def upstream(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer " + SECRET
        assert all(token not in str(request.headers) for token in tokens.values())
        payload = json.loads(request.content)
        assert payload["model"] == "real-model"
        if payload.get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=BytesStream(event(chunk("hello")) + event(chunk(finish="stop")) + b"data: [DONE]\n\n"))
        return httpx.Response(200, json=reply())

    state = SimpleNamespace(handler=upstream)

    async def dispatch(request):
        return await state.handler(request)

    def client_factory(_slot):
        client = httpx.AsyncClient(transport=httpx.MockTransport(dispatch), trust_env=False)
        clients.append(client)
        return client

    monkeypatch.setattr(routes, "model_gateway_access", registry)
    monkeypatch.setattr(routes, "config_store", SimpleNamespace(read=read_config))
    monkeypatch.setattr(routes, "load_model_requirements", requirements)
    monkeypatch.setattr(routes, "gateway_service", ModelGatewayService(client_factory))
    app = FastAPI()
    app.include_router(routes.router)
    records = []

    class Recorder:
        async def record_request(self, record):
            records.append(copy.deepcopy(record))

        async def aclose(self):
            pass

    app.state.model_executor = ModelExecutor(routes.gateway_service, Recorder())
    yield SimpleNamespace(app=app, registry=registry, tokens=tokens, alive=alive,
                          config=config, calls=calls, clients=clients, upstream=state, records=records)
    registry.revoke_all()


@pytest.fixture
async def http_client(setup_gateway):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_gateway.app), base_url="http://gateway.test") as client:
        yield client


def body(**updates):
    return {"model": "analysis", "messages": [{"role": "user", "content": "hello"}], **updates}


def auth(state, plugin="alpha"):
    return {"Authorization": "Bearer " + state.tokens[plugin]}


@pytest.mark.parametrize("authorization", [None, "", "Basic secret", "Bearer unknown", "Bearer " + "x" * 300])
async def test_access_denied_before_parsing_body(http_client, setup_gateway, authorization):
    response = await http_client.post(PREFIX + "/chat/completions", content=b"invalid secret body",
                                      headers={} if authorization is None else {"Authorization": authorization})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "plugin_model_access_denied"
    assert "secret" not in response.text
    assert not setup_gateway.calls


@pytest.mark.parametrize("payload", [body(model=SLOT_ID), body(model="beta_only"), body(plugin_id="beta")])
async def test_plugin_cannot_select_another_identity_or_arbitrary_slot(http_client, setup_gateway, payload):
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=payload)
    assert response.status_code in (400, 403)
    assert not setup_gateway.calls


async def test_unbound_usage_and_updated_requirement_fail_without_upstream(http_client, setup_gateway, monkeypatch):
    setup_gateway.config.bindings["alpha"].clear()
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "model_usage_not_bound"
    setup_gateway.config.bindings["alpha"]["analysis"] = SLOT_ID
    monkeypatch.setattr(routes, "load_model_requirements", lambda plugin_id: {
        "analysis": PluginModelRequirementSchema(label="Analysis", capabilities=["tool_calling"]),
    })
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 409
    assert not setup_gateway.calls


async def test_restarted_and_dead_instances_lose_access(http_client, setup_gateway):
    old_token = setup_gateway.tokens["alpha"]
    new_token = setup_gateway.registry.issue("alpha", lambda: setup_gateway.alive["alpha"])
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 401
    setup_gateway.registry.revoke(old_token)
    setup_gateway.tokens["alpha"] = new_token
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    setup_gateway.alive["alpha"] = False
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 401
    assert len(setup_gateway.calls) == 1


@pytest.mark.parametrize("protocol", ["openai_chat", "anthropic_messages"])
async def test_public_sdk_client_calls_authenticated_gateway(setup_gateway, monkeypatch, protocol):
    from plugin.sdk.shared.core import models as sdk_models

    if protocol == "anthropic_messages":
        setup_gateway.config.slots[SLOT_ID].protocol = protocol

        async def anthropic(request):
            setup_gateway.calls.append(request)
            assert request.headers["x-api-key"] == SECRET
            assert "authorization" not in request.headers
            payload = json.loads(request.content)
            assert payload["model"] == "real-model"
            result = {"id": "msg-test", "type": "message", "role": "assistant", "model": "real-model",
                      "content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn",
                      "usage": {"input_tokens": 3, "output_tokens": 1}}
            if not payload.get("stream"):
                return httpx.Response(200, json=result)
            events = [
                {"type": "message_start", "message": {**result, "content": [], "stop_reason": None}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hello"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
                {"type": "message_stop"},
            ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=BytesStream(b"".join(event(item) for item in events)))

        setup_gateway.upstream.handler = anthropic

    original = sdk_models._GatewayHttpClient

    class TestHttpClient(original):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.ASGITransport(app=setup_gateway.app), **kwargs)

    monkeypatch.setattr(sdk_models, "_GatewayHttpClient", TestHttpClient)
    ctx = SdkContext(SimpleNamespace(
        _model_gateway_base_url="http://gateway.test" + PREFIX,
        _model_gateway_token=setup_gateway.tokens["alpha"],
    ))
    client = await ctx.models.get_client()
    try:
        result = await client.chat.completions.create(**body())
        assert result.model == "analysis"
        assert result.choices[0].message.content == "hello"
        stream = await client.chat.completions.create(**body(stream=True))
        pieces = [item async for item in stream]
        assert "".join(item.choices[0].delta.content or "" for item in pieces) == "hello"
        assert pieces[-1].choices[0].finish_reason == "stop"
        with pytest.raises(APIStatusError) as error:
            await client.chat.completions.create(**body(model="beta_only"))
        assert error.value.status_code == 403

        async def broken(request):
            data = event(chunk("partial")) if protocol == "openai_chat" else event({
                "type": "message_start", "message": {"id": "msg-test", "role": "assistant", "type": "message", "content": []},
            })
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=BytesStream(data + b"data: not-json-secret\n\n"))

        setup_gateway.upstream.handler = broken
        broken_stream = await client.chat.completions.create(**body(stream=True))
        with pytest.raises(APIError) as error:
            _ = [item async for item in broken_stream]
        assert "not-json-secret" not in str(error.value)
    finally:
        await ctx.models.aclose()
    assert all(item.is_closed for item in setup_gateway.clients)


@pytest.mark.parametrize("payload", [[{"api_key": SECRET}], "secret", {}, body(model=12)])
async def test_invalid_json_shape_does_not_echo_input(http_client, setup_gateway, payload):
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=payload)
    assert response.status_code == 400
    assert SECRET not in response.text
    assert not setup_gateway.calls


async def test_body_limit_and_json_error(http_client, setup_gateway, monkeypatch):
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), content='{"key":"' + SECRET)
    assert response.status_code == 400 and SECRET not in response.text
    monkeypatch.setattr(routes, "MAX_REQUEST_BYTES", 32)
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), content="x" * 100)
    assert response.status_code == 413
    assert not setup_gateway.calls


async def test_stream_error_before_headers_is_http_error(http_client, setup_gateway):
    async def rejected(request):
        return httpx.Response(401, text=SECRET)

    setup_gateway.upstream.handler = rejected
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True))
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_authentication_failed"
    assert SECRET not in response.text
    assert all(item.is_closed for item in setup_gateway.clients)


async def test_stream_error_after_headers_has_no_done(http_client, setup_gateway):
    async def broken(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=BytesStream(event(chunk("partial")) + b"data: not-json-secret\n\n"))

    setup_gateway.upstream.handler = broken
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True))
    assert response.status_code == 200
    assert '"error"' in response.text
    assert "[DONE]" not in response.text
    assert "not-json-secret" not in response.text
    assert all(item.is_closed for item in setup_gateway.clients)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("stop_kind", ["revoke", "process_death"])
async def test_stopping_plugin_cancels_active_upstream(http_client, setup_gateway, monkeypatch, streaming, stop_kind):
    started = asyncio.Event()
    closed = asyncio.Event()
    monkeypatch.setattr(routes, "_LIVENESS_INTERVAL", 0.01)

    class HangingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk("partial"))
            started.set()
            await asyncio.Event().wait()

        async def aclose(self):
            closed.set()

    async def hanging(request):
        if streaming:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=HangingStream())
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    setup_gateway.upstream.handler = hanging
    task = asyncio.create_task(http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=streaming)))
    await asyncio.wait_for(started.wait(), timeout=2)
    if stop_kind == "revoke":
        setup_gateway.registry.revoke(setup_gateway.tokens["alpha"])
    else:
        setup_gateway.alive["alpha"] = False
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert closed.is_set()
    assert all(item.is_closed for item in setup_gateway.clients)


async def test_prefetch_handoff_revocation_closes_stream(setup_gateway):
    closed = asyncio.Event()

    async def upstream():
        try:
            yield event(chunk("partial"))
            await asyncio.Event().wait()
        finally:
            closed.set()

    stream = upstream()
    first = await anext(stream)
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    response = routes._ModelStreamResponse(first, stream, request, setup_gateway.tokens["alpha"])
    setup_gateway.registry.revoke(setup_gateway.tokens["alpha"])
    sent = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    assert sent[0]["status"] == 401
    assert closed.is_set()


async def test_response_send_failure_closes_prefetched_upstream(setup_gateway):
    closed = asyncio.Event()

    async def upstream():
        try:
            yield event(chunk("partial"))
        finally:
            closed.set()

    stream = upstream()
    first = await anext(stream)
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    response = routes._ModelStreamResponse(first, stream, request, setup_gateway.tokens["alpha"])

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        raise OSError("client disconnected")

    with pytest.raises((OSError, ExceptionGroup)) as error:
        await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    if isinstance(error.value, ExceptionGroup):
        assert error.value.subgroup(OSError) is not None
    assert closed.is_set()


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_asgi_disconnect_cancels_call_and_finishes_async_close(setup_gateway, monkeypatch, streaming, spec_version):
    started = asyncio.Event()
    closed = asyncio.Event()
    monkeypatch.setattr(routes, "_LIVENESS_INTERVAL", 0.01)

    class HangingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk("partial"))
            started.set()
            await asyncio.Event().wait()

        async def aclose(self):
            # Requires protection from StreamingResponse's AnyIO cancel scope.
            await asyncio.sleep(0)
            closed.set()

    async def hanging(request):
        if streaming:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=HangingStream())
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            closed.set()

    setup_gateway.upstream.handler = hanging
    incoming = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": json.dumps(body(stream=streaming)).encode(), "more_body": False})
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1", "method": "POST", "scheme": "http", "path": PREFIX + "/chat/completions",
        "query_string": b"", "headers": [(b"authorization", ("Bearer " + setup_gateway.tokens["alpha"]).encode()),
                                           (b"content-type", b"application/json")],
        "server": ("127.0.0.1", 48916), "client": ("127.0.0.1", 43210),
    }
    sent = []

    async def send(message):
        sent.append(message)

    task = asyncio.create_task(setup_gateway.app(scope, incoming.get, send))
    await asyncio.wait_for(started.wait(), timeout=2)
    incoming.put_nowait({"type": "http.disconnect"})
    with suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert closed.is_set()
    assert all(client.is_closed for client in setup_gateway.clients)
    assert b"[DONE]" not in b"".join(message.get("body", b"") for message in sent)


@pytest.mark.parametrize("disconnected", [False, True])
async def test_guard_exit_handles_disconnect_probe_consuming_cancel(setup_gateway, monkeypatch, disconnected):
    probing = asyncio.Event()
    monkeypatch.setattr(routes, "_LIVENESS_INTERVAL", 0.001)

    async def is_disconnected():
        probing.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Mirrors the race with Request.is_disconnected's cancelled scope.
            return disconnected

    async def finish_request():
        request = SimpleNamespace(is_disconnected=is_disconnected)
        async with routes._RequestGuard(request, setup_gateway.tokens["alpha"]) as guard:
            guard.watch_disconnect = True
            await probing.wait()
        return "finished"

    assert await asyncio.wait_for(finish_request(), timeout=2) == "finished"


@pytest.fixture
async def policy_usage(setup_gateway, tmp_path, monkeypatch):
    from utils import cloudsave_runtime

    class LocalConfig:
        def get_runtime_config_path(self, name):
            assert name == USAGE_FILENAME
            return tmp_path / name

        def save_json_config(self, name, data):
            atomic_write_json(self.get_runtime_config_path(name), data)

    tracker_calls = []
    tracker = SimpleNamespace(record=lambda **kwargs: tracker_calls.append(kwargs),
                              _save_task=SimpleNamespace(done=lambda: False))
    monkeypatch.setattr(cloudsave_runtime, "cloudsave_writable_transaction", lambda *args, **kwargs: nullcontext())
    recorder = ModelUsageRecorder(LocalConfig(), tracker_getter=lambda: tracker)
    executor = ModelExecutor(routes.gateway_service, recorder, max_active=1, max_waiting=1)
    setup_gateway.app.state.model_executor = executor
    setup_gateway.app.include_router(usage_routes.router)
    monkeypatch.setattr(usage_routes, "recorder", recorder)
    yield SimpleNamespace(recorder=recorder, executor=executor, tracker_calls=tracker_calls,
                          path=tmp_path / USAGE_FILENAME)
    await executor.aclose()
    await recorder.aclose()


async def test_successful_http_call_is_persisted_and_counted_once(http_client, setup_gateway, policy_usage):
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    await policy_usage.executor.aclose()
    stats = (await http_client.get("/api/model-config/usage")).json()
    assert stats["summary"]["logical_request_count"] == 1
    assert stats["summary"]["upstream_attempt_count"] == 1
    assert stats["summary"]["tokens"]["total_tokens"] == 4
    record = stats["requests"][0]
    assert record["plugin_id"] == "alpha" and record["usage_id"] == "analysis"
    assert record["attempts"][0]["usage_status"] == "reported"
    await policy_usage.recorder.record_request(record)
    assert len(policy_usage.tracker_calls) == 1
    assert policy_usage.tracker_calls[0]["call_type"] == "plugin_model"
    raw = policy_usage.path.read_text(encoding="utf-8")
    assert SECRET not in raw and setup_gateway.tokens["alpha"] not in raw
    assert "messages" not in raw and "https://" not in raw


def add_fallback(setup_gateway):
    fallback_id = "slot_" + "b" * 32
    setup_gateway.config.slots[fallback_id] = ModelSlot(
        name="Fallback", protocol="openai_chat", base_url="https://fallback.test/v1", model="fallback-model",
        api_key="fallback-private-key", capabilities=["text", "image_input", "streaming"], timeout_seconds=5,
    )
    setup_gateway.config.slots[SLOT_ID].fallback_slot_id = fallback_id
    return fallback_id


async def test_http_fallback_uses_one_snapshot_and_records_both_attempts(http_client, setup_gateway, policy_usage):
    fallback_id = add_fallback(setup_gateway)
    seen = []

    async def upstream(request):
        seen.append(request)
        if request.url.host == "upstream.test":
            # Editing saved settings during this call affects only new calls.
            setup_gateway.config.slots[fallback_id].api_key = "updated-private-key"
            return httpx.Response(500, json={"error": {"message": SECRET}, "usage": {
                "prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3,
            }})
        assert request.headers["authorization"] == "Bearer fallback-private-key"
        assert json.loads(request.content)["model"] == "fallback-model"
        return httpx.Response(200, json=reply())

    setup_gateway.upstream.handler = upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200 and response.json()["model"] == "analysis"
    assert len(seen) == 2
    await policy_usage.executor.aclose()
    stats = (await http_client.get("/api/model-config/usage")).json()
    assert stats["summary"]["logical_request_count"] == 1
    assert stats["summary"]["upstream_attempt_count"] == 2
    assert stats["summary"]["tokens"]["total_tokens"] == 7
    assert [item["status"] for item in stats["requests"][0]["attempts"]] == ["error", "success"]
    assert len(policy_usage.tracker_calls) == 2
    fallback_stats = (await http_client.get("/api/model-config/usage", params={"slot_id": fallback_id})).json()
    assert fallback_stats["summary"]["upstream_attempt_count"] == 1
    assert fallback_stats["summary"]["tokens"]["total_tokens"] == 4


@pytest.mark.parametrize("upstream_status", [400, 401, 307])
async def test_nonretryable_http_failures_do_not_use_fallback(http_client, setup_gateway, policy_usage, upstream_status):
    add_fallback(setup_gateway)
    seen = []

    async def upstream(request):
        seen.append(request)
        return httpx.Response(upstream_status, text=SECRET)

    setup_gateway.upstream.handler = upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code in (400, 502)
    assert len(seen) == 1
    await policy_usage.executor.aclose()
    record = (await policy_usage.recorder.get_usage())["requests"][0]
    assert len(record["attempts"]) == 1
    assert record["attempts"][0]["usage"] is None
    assert not policy_usage.tracker_calls


async def test_busy_and_queue_timeout_do_not_start_extra_upstreams(http_client, setup_gateway, policy_usage):
    started, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def upstream(request):
        seen.append(request)
        started.set()
        await release.wait()
        return httpx.Response(200, json=reply())

    setup_gateway.upstream.handler = upstream
    first = asyncio.create_task(http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body()))
    second = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        setup_gateway.config.slots[SLOT_ID].timeout_seconds = 0.1
        second = asyncio.create_task(http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body()))
        async with asyncio.timeout(2):
            while policy_usage.executor._admitted != 2:
                await asyncio.sleep(0)
        busy = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
        assert busy.status_code == 429
        assert busy.json()["error"]["code"] == "model_gateway_busy"
        queued = await asyncio.wait_for(second, 2)
        assert queued.status_code == 504
        assert queued.json()["error"]["code"] == "gateway_timeout"
        assert len(seen) == 1
    finally:
        release.set()
        await asyncio.gather(first, *( [second] if second is not None else []), return_exceptions=True)
    await policy_usage.executor.aclose()
    stats = await policy_usage.recorder.get_usage()
    assert stats["summary"]["logical_request_count"] == 3
    assert stats["summary"]["upstream_attempt_count"] == 1
    assert next(row for row in stats["requests"] if row["status"] == "timeout")["attempts"] == []


async def test_http_fallback_keeps_primary_total_deadline(http_client, setup_gateway, policy_usage):
    add_fallback(setup_gateway)
    # Give primary enough budget (2/3 share ~= 167 ms) for the in-process HTTP 500
    # and off-loop JSON decode under CI load, while staying well below fallback's 5 s timeout.
    setup_gateway.config.slots[SLOT_ID].timeout_seconds = 0.25
    closed = asyncio.Event()

    async def upstream(request):
        if request.url.host == "upstream.test":
            return httpx.Response(500, json={"error": {"message": "retryable"}})
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    setup_gateway.upstream.handler = upstream
    response = await asyncio.wait_for(http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body()), 2)
    assert response.status_code == 504 and closed.is_set()
    await policy_usage.executor.aclose()
    record = (await policy_usage.recorder.get_usage())["requests"][0]
    assert record["status"] == "timeout"
    assert [attempt["status"] for attempt in record["attempts"]] == ["error", "timeout"]


async def test_stream_deadline_preserves_partial_usage_and_sends_error(http_client, setup_gateway, policy_usage):
    setup_gateway.config.slots[SLOT_ID].protocol = "anthropic_messages"
    setup_gateway.config.slots[SLOT_ID].timeout_seconds = 0.05
    closed = asyncio.Event()

    class NativeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event({"type": "message_start", "message": {
                "id": "msg-partial", "role": "assistant", "content": [], "usage": {"input_tokens": 3, "output_tokens": 0},
            }})
            await asyncio.Event().wait()

        async def aclose(self):
            closed.set()

    async def upstream(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=NativeStream())

    setup_gateway.upstream.handler = upstream
    response = await asyncio.wait_for(http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True)), 2)
    assert response.status_code == 200
    assert '"code":"gateway_timeout"' in response.text and "[DONE]" not in response.text
    assert closed.is_set()
    await policy_usage.executor.aclose()
    stats = await policy_usage.recorder.get_usage()
    assert stats["requests"][0]["status"] == "timeout"
    assert stats["summary"]["usage_counts"]["partial"] == 1
    assert stats["summary"]["tokens"]["prompt_tokens"] == 3
    assert not policy_usage.tracker_calls


async def test_usage_hidden_from_stream_is_still_recorded(http_client, setup_gateway, policy_usage):
    async def upstream(request):
        assert json.loads(request.content)["stream_options"]["include_usage"] is True
        usage = {**chunk(), "choices": [], "usage": reply()["usage"]}
        data = event(chunk("hello")) + event(chunk(finish="stop")) + event(usage) + b"data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=BytesStream(data))

    setup_gateway.upstream.handler = upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True))
    assert response.status_code == 200 and "[DONE]" in response.text
    assert '"usage"' not in response.text
    await policy_usage.executor.aclose()
    record = (await policy_usage.recorder.get_usage())["requests"][0]
    assert record["status"] == "success" and record["attempts"][0]["usage_status"] == "reported"
    assert len(policy_usage.tracker_calls) == 1


class _AsyncioProxy:
    def __init__(self, **overrides):
        self._overrides = overrides

    def __getattr__(self, name):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(asyncio, name)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_stalled_http_send_uses_the_same_deadline(setup_gateway, monkeypatch, streaming, spec_version):
    from plugin.server.model_gateway import execution

    # Give mock upstream and off-thread decoding ample budget so busy runners
    # cannot turn setup into an early 504, then verify that the stalled HTTP
    # send arms the exact same model deadline (without _ERROR_FLUSH_SECONDS)
    # and aborts when that real asyncio.timeout_at scope expires.
    setup_gateway.config.slots[SLOT_ID].timeout_seconds = 30.0
    monkeypatch.setattr(routes, "_ERROR_FLUSH_SECONDS", 5.0)
    loop = asyncio.get_running_loop()
    sending = asyncio.Event()
    statuses = []
    call_deadlines: list[float | None] = []
    exec_deadlines: list[float] = []
    send_timeouts: list[tuple[float | None, asyncio.Timeout]] = []
    real_timeout_at = asyncio.timeout_at

    executor = setup_gateway.app.state.model_executor
    real_complete = executor.complete
    real_stream = executor.stream

    async def record_complete(call, payload):
        call_deadlines.append(call.deadline)
        return await real_complete(call, payload)

    def record_stream(call, payload):
        call_deadlines.append(call.deadline)
        return real_stream(call, payload)

    def record_exec_timeout_at(when):
        if when is not None:
            exec_deadlines.append(when)
        return real_timeout_at(when)

    def record_send_timeout_at(when):
        cm = real_timeout_at(when)
        send_timeouts.append((when, cm))
        return cm

    monkeypatch.setattr(executor, "complete", record_complete)
    monkeypatch.setattr(executor, "stream", record_stream)
    monkeypatch.setattr(execution, "asyncio", _AsyncioProxy(timeout_at=record_exec_timeout_at))
    monkeypatch.setattr(routes, "asyncio", _AsyncioProxy(timeout_at=record_send_timeout_at))

    async def upstream(request):
        # Advance the monotonic loop clock past at least one tick (including
        # Windows' ~15.6 ms timer granularity) so a fresh send deadline cannot
        # accidentally alias the shared model_deadline.
        started = loop.time()
        while loop.time() == started:
            await asyncio.sleep(0.005)
        if not streaming:
            return httpx.Response(200, json=reply())
        data = b"".join(event(chunk("chunk")) for _ in range(20))
        data += event(chunk(finish="stop")) + b"data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=BytesStream(data))

    setup_gateway.upstream.handler = upstream
    incoming = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": json.dumps(body(stream=streaming)).encode(), "more_body": False})
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1", "method": "POST", "scheme": "http", "path": PREFIX + "/chat/completions",
        "query_string": b"", "headers": [(b"authorization", ("Bearer " + setup_gateway.tokens["alpha"]).encode()),
                                           (b"content-type", b"application/json")],
        "server": ("127.0.0.1", 48916), "client": ("127.0.0.1", 43210),
    }

    async def send(message):
        if message["type"] == "http.response.start":
            statuses.append(message["status"])
        elif message["type"] == "http.response.body":
            sending.set()
            await asyncio.Event().wait()  # Connected peer that never reads.

    task = asyncio.create_task(setup_gateway.app(scope, incoming.get, send))
    try:
        sending_waiter = asyncio.create_task(sending.wait())
        try:
            done, _ = await asyncio.wait(
                {sending_waiter, task}, timeout=5, return_when=asyncio.FIRST_COMPLETED,
            )
            if sending_waiter not in done:
                if task.done():
                    if task.cancelled():
                        detail = "cancelled"
                    elif (exc := task.exception()) is not None:
                        detail = repr(exc)
                    else:
                        detail = f"returned cleanly (statuses={statuses!r})"
                    pytest.fail(f"Request finished before stalled body send: {detail}")
                pytest.fail("Timed out waiting for stalled HTTP body send")
        finally:
            if not sending_waiter.done():
                sending_waiter.cancel()
            await asyncio.gather(sending_waiter, return_exceptions=True)

        assert statuses == [200]
        assert len(call_deadlines) == 1 and call_deadlines[0] is not None
        model_deadline = call_deadlines[0]
        assert len(exec_deadlines) == 1 and abs(exec_deadlines[0] - model_deadline) < 1e-6
        assert len(send_timeouts) == 2
        assert all(
            when is not None and abs(when - model_deadline) < 1e-6
            for when, _ in send_timeouts
        )
        assert not task.done()
        _, active_send_timeout = send_timeouts[-1]
        active_send_timeout.reschedule(loop.time())
        done, pending = await asyncio.wait({task}, timeout=2)
        assert task in done and not pending, "Response send outlived the model deadline"
        with pytest.raises((TimeoutError, ClientDisconnect, ExceptionGroup)) as error:
            await task
        if isinstance(error.value, ExceptionGroup):
            assert error.value.subgroup((TimeoutError, ClientDisconnect)) is not None
        assert executor._admitted == 0
        assert len(setup_gateway.records) == 1
        assert all(client.is_closed for client in setup_gateway.clients)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await executor.aclose()


async def test_stream_timeout_error_survives_http_middleware(http_client, setup_gateway):
    @setup_gateway.app.middleware("http")
    async def pass_through(request, call_next):
        return await call_next(request)

    setup_gateway.config.slots[SLOT_ID].timeout_seconds = 0.05

    class WaitingStream(BytesStream):
        async def __aiter__(self):
            yield event(chunk("partial"))
            await asyncio.Event().wait()

    async def upstream(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=WaitingStream(b""))

    setup_gateway.upstream.handler = upstream
    response = await asyncio.wait_for(http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True)), 2)
    assert response.status_code == 200
    assert '"code":"gateway_timeout"' in response.text
    assert "[DONE]" not in response.text


async def test_final_error_flush_window_is_bounded(setup_gateway):
    from plugin.server.model_gateway.errors import ModelGatewayError

    async def upstream():
        yield event(chunk("partial"))
        raise ModelGatewayError("gateway_timeout", "Request expired", 504)

    iterator = upstream()
    first = await anext(iterator)
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    response = routes._ModelStreamResponse(first, iterator, request, setup_gateway.tokens["alpha"],
                                          asyncio.get_running_loop().time() + 0.02)

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        if b'"error"' in message.get("body", b""):
            await asyncio.Event().wait()

    task = asyncio.create_task(response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send))
    try:
        done, pending = await asyncio.wait({task}, timeout=0.5)
        assert task in done and not pending
        with pytest.raises((TimeoutError, ExceptionGroup)):
            await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("streaming", [False, True])
async def test_sdk_response_does_not_wait_for_usage_persistence(setup_gateway, monkeypatch, streaming):
    @setup_gateway.app.middleware("http")
    async def pass_through(request, call_next):
        return await call_next(request)

    setup_gateway.config.slots[SLOT_ID].timeout_seconds = 0.2
    executor = setup_gateway.app.state.model_executor
    recording, release_recording = asyncio.Event(), asyncio.Event()
    records = []

    async def delayed_record(record):
        recording.set()
        await release_recording.wait()
        records.append(copy.deepcopy(record))

    monkeypatch.setattr(executor.recorder, "record_request", delayed_record)
    client = AsyncOpenAI(
        api_key=setup_gateway.tokens["alpha"], base_url="http://gateway.test" + PREFIX,
        max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=setup_gateway.app), trust_env=False,
        ),
    )

    async def request():
        if streaming:
            # High-level SDK iteration can also end at EOF. Check the actual
            # completion marker so truncated output cannot satisfy this test.
            async with client.chat.completions.with_streaming_response.create(**body(stream=True)) as response:
                return [line async for line in response.iter_lines()]
        return await client.chat.completions.create(**body())

    task = asyncio.create_task(request())
    try:
        await asyncio.wait_for(recording.wait(), 2)
        done, pending = await asyncio.wait({task}, timeout=0.5)
        assert task in done and not pending, "Usage persistence blocked a successful model response"
        result = task.result()
        if streaming:
            assert "data: [DONE]" in result
            assert any('"hello"' in line for line in result)
            assert not any('"error"' in line for line in result)
        else:
            assert result.choices[0].message.content == "hello"
        assert not release_recording.is_set() and not records
        assert all(upstream.is_closed for upstream in setup_gateway.clients)
    finally:
        release_recording.set()
        await asyncio.gather(task, return_exceptions=True)
        await executor.aclose()
        await client.close()
    assert len(records) == 1 and records[0]["status"] == "success"


async def test_sdk_cancellation_does_not_wait_for_usage_persistence(setup_gateway, monkeypatch):
    @setup_gateway.app.middleware("http")
    async def pass_through(request, call_next):
        return await call_next(request)

    upstream_started, upstream_closed = asyncio.Event(), asyncio.Event()
    recording, release_recording = asyncio.Event(), asyncio.Event()
    executor = setup_gateway.app.state.model_executor
    records = []

    async def waiting_upstream(request):
        upstream_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            upstream_closed.set()

    async def delayed_record(record):
        recording.set()
        await release_recording.wait()
        records.append(copy.deepcopy(record))

    setup_gateway.upstream.handler = waiting_upstream
    monkeypatch.setattr(executor.recorder, "record_request", delayed_record)
    client = AsyncOpenAI(
        api_key=setup_gateway.tokens["alpha"], base_url="http://gateway.test" + PREFIX,
        max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=setup_gateway.app), trust_env=False,
        ),
    )
    task = asyncio.create_task(client.chat.completions.create(**body()))
    try:
        await asyncio.wait_for(upstream_started.wait(), 2)
        task.cancel()
        await asyncio.wait_for(recording.wait(), 2)
        done, pending = await asyncio.wait({task}, timeout=0.5)
        assert task in done and not pending, "Usage persistence prevented request cancellation"
        assert task.cancelled()
        assert upstream_closed.is_set()
        assert all(upstream.is_closed for upstream in setup_gateway.clients)
        assert not release_recording.is_set() and not records
    finally:
        release_recording.set()
        await asyncio.gather(task, return_exceptions=True)
        await executor.aclose()
        await client.close()
    assert len(records) == 1 and records[0]["status"] == "cancelled"


async def test_gateway_shutdown_bounds_blocked_usage_flush(setup_gateway, monkeypatch):
    recording, release_recording, recording_stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()
    recorder = setup_gateway.app.state.model_executor.recorder

    async def delayed_record(record):
        recording.set()
        try:
            await release_recording.wait()
        finally:
            recording_stopped.set()

    monkeypatch.setattr(recorder, "record_request", delayed_record)
    executor = ModelExecutor(routes.gateway_service, recorder, accounting_flush_timeout_seconds=0.05)
    setup_gateway.app.state.model_executor = executor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=setup_gateway.app), base_url="http://gateway.test",
    ) as client:
        request = asyncio.create_task(client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body()))
        closing = None
        try:
            await asyncio.wait_for(recording.wait(), 2)
            closing = asyncio.create_task(routes.close_model_executor(setup_gateway.app))
            done, pending = await asyncio.wait({closing}, timeout=0.5)
            assert closing in done and not pending, "Shutdown waited indefinitely for the usage recorder"
            closing.result()
            assert not release_recording.is_set()
            assert recording_stopped.is_set()
            assert (await request).status_code == 200
        finally:
            release_recording.set()
            await asyncio.gather(request, *([closing] if closing is not None else []), return_exceptions=True)
            await executor.aclose()


HOST_SLOT_ID = "slot_" + "b" * 32


def bind_host_slot(setup_gateway, **slot_updates):
    fields = {
        "name": "Host assist", "source": "host_follow", "host_api": "agent",
        "capabilities": ["text", "streaming"],
    }
    fields.update(slot_updates)
    setup_gateway.config.slots[HOST_SLOT_ID] = ModelSlot(**fields)
    setup_gateway.config.bindings["alpha"]["analysis"] = HOST_SLOT_ID


def patch_host_config(monkeypatch, config):
    import utils.config_manager as config_manager

    consumed = []

    class Manager:
        def get_model_api_config(self, model_type):
            assert model_type == "agent"
            return dict(config)

        async def aget_model_api_config(self, model_type):
            return self.get_model_api_config(model_type)

        async def aconsume_free_daily_quota(self, source="", units=1):
            consumed.append(source)
            return True, {"used": len(consumed), "limit": 500}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    return consumed


async def test_host_follow_slot_resolves_main_app_credentials(http_client, setup_gateway, monkeypatch):
    bind_host_slot(setup_gateway)
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1",
        "api_key": SECRET, "provider_type": "openai_compatible",
    })
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "hello"
    assert consumed == []  # a paid main-app key is not metered
    assert setup_gateway.config.slots[HOST_SLOT_ID].api_key == ""  # nothing copied into plugin storage


async def test_host_follow_free_tier_consumes_agent_quota(http_client, setup_gateway, monkeypatch):
    bind_host_slot(setup_gateway)
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access",
    })

    async def free_upstream(request):
        assert request.headers["authorization"] == "Bearer free-access"
        return httpx.Response(200, json=reply())

    setup_gateway.upstream.handler = free_upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    assert consumed == ["plugin:alpha:analysis"]


async def test_manual_slot_holding_the_free_key_is_metered_too(http_client, setup_gateway, monkeypatch):
    # Metering follows the credential actually sent, not the slot's source.
    setup_gateway.config.slots[SLOT_ID] = setup_gateway.config.slots[SLOT_ID].model_copy(
        update={"api_key": "free-access"},
    )
    consumed = patch_host_config(monkeypatch, {})

    async def free_upstream(request):
        assert request.headers["authorization"] == "Bearer free-access"
        return httpx.Response(200, json=reply())

    setup_gateway.upstream.handler = free_upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    assert consumed == ["plugin:alpha:analysis"]


async def test_manual_slot_with_its_own_key_is_not_metered(http_client, setup_gateway, monkeypatch):
    consumed = patch_host_config(monkeypatch, {})
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    assert consumed == []


async def test_host_follow_free_quota_exhaustion_rejects_before_upstream(http_client, setup_gateway, monkeypatch):
    bind_host_slot(setup_gateway)
    patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access",
    })
    import utils.config_manager as config_manager

    class ExhaustedManager:
        def get_model_api_config(self, model_type):
            return {"model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access"}

        async def aget_model_api_config(self, model_type):
            return self.get_model_api_config(model_type)

        async def aconsume_free_daily_quota(self, source="", units=1):
            return False, {"used": 500, "limit": 500}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: ExhaustedManager())
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "agent_quota_exceeded"
    assert response.json()["error"]["message"] == "Free agent daily quota exceeded"
    assert setup_gateway.calls == []


async def test_host_follow_unconfigured_main_api_fails_without_upstream(http_client, setup_gateway, monkeypatch):
    bind_host_slot(setup_gateway)
    patch_host_config(monkeypatch, {"model": "", "base_url": "", "api_key": ""})
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "host_api_not_configured"
    assert setup_gateway.calls == []


async def test_host_follow_websocket_core_is_rejected(http_client, setup_gateway, monkeypatch):
    bind_host_slot(setup_gateway, host_api="agent")
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            assert model_type == "agent"
            return {"model": "real-model", "base_url": "wss://realtime.test/core", "api_key": "k"}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "host_api_unsupported"
    assert setup_gateway.calls == []


async def test_unusable_host_fallback_does_not_reject_healthy_primary(http_client, setup_gateway, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            assert model_type == "agent"
            return {"model": "real-model", "base_url": "wss://realtime.test/core", "api_key": "k"}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    unusable = "slot_" + "c" * 32
    setup_gateway.config.slots[unusable] = ModelSlot(
        name="Familiar model", source="host_follow", host_api="agent",
        capabilities=["text", "image_input", "streaming"],
    )
    setup_gateway.config.slots[SLOT_ID].fallback_slot_id = unusable
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    # The wss backup is never resolved because the manual primary succeeds.
    assert response.status_code == 200
    assert len(setup_gateway.calls) == 1


async def test_free_host_fallback_consumes_quota_after_paid_primary_fails(http_client, setup_gateway, monkeypatch):
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access",
    })
    # Keep the binding on the paid manual primary; the free host slot is only
    # its fallback (bind_host_slot would rebind the usage to the host slot).
    setup_gateway.config.slots[HOST_SLOT_ID] = ModelSlot(
        name="Host assist", source="host_follow", host_api="agent",
        capabilities=["text", "image_input", "streaming"],
    )
    setup_gateway.config.slots[SLOT_ID].fallback_slot_id = HOST_SLOT_ID
    seen_auth = []

    async def failing_primary(request):
        seen_auth.append(request.headers["authorization"])
        if request.headers["authorization"] == "Bearer " + SECRET:
            return httpx.Response(500, json={"error": "boom"})
        assert request.headers["authorization"] == "Bearer free-access"
        return httpx.Response(200, json=reply())

    setup_gateway.upstream.handler = failing_primary
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200
    # The paid primary ran (and failed) first; only the free fallback is metered.
    assert seen_auth[0] == "Bearer " + SECRET
    assert "Bearer free-access" in seen_auth
    assert consumed == ["plugin:alpha:analysis"]
    assert [a["slot_id"] for a in setup_gateway.records[0]["attempts"]][-1] == HOST_SLOT_ID


async def test_free_host_fallback_quota_exhaustion_is_final(http_client, setup_gateway, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            return {"model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access"}

        async def aconsume_free_daily_quota(self, source="", units=1):
            return False, {"used": 500, "limit": 500}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    # Binding stays on the paid manual primary; the free host slot is its fallback.
    setup_gateway.config.slots[HOST_SLOT_ID] = ModelSlot(
        name="Host assist", source="host_follow", host_api="agent",
        capabilities=["text", "image_input", "streaming"],
    )
    setup_gateway.config.slots[SLOT_ID].fallback_slot_id = HOST_SLOT_ID
    seen_auth = []

    async def failing_primary(request):
        seen_auth.append(request.headers["authorization"])
        if request.headers["authorization"] == "Bearer " + SECRET:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json=reply())

    setup_gateway.upstream.handler = failing_primary
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "agent_quota_exceeded"
    # The paid primary ran upstream (and failed); the exhausted free fallback
    # was rejected before any request of its own.
    assert seen_auth and set(seen_auth) == {"Bearer " + SECRET}
    attempts = setup_gateway.records[0]["attempts"]
    assert attempts[0]["slot_id"] == SLOT_ID
    assert attempts[0]["upstream_started"] is True
    assert attempts[-1]["slot_id"] == HOST_SLOT_ID
    assert attempts[-1]["upstream_started"] is False
    assert attempts[-1]["error_code"] == "agent_quota_exceeded"


@pytest.mark.parametrize("sent", [None, 0.5, 1.5])
async def test_anthropic_host_never_receives_a_temperature(http_client, setup_gateway, monkeypatch, sent):
    # Whatever the plugin sends (even above Anthropic's limit of 1, once
    # rejected with model_defaults_incompatible) is dropped, so the call
    # succeeds and nothing reaches the upstream body.
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1",
        "api_key": "free-access", "provider_type": "anthropic",
    })
    bind_host_slot(setup_gateway)

    async def anthropic_upstream(request):
        assert "temperature" not in json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg-1", "type": "message", "role": "assistant", "model": "real-model",
            "content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 6, "output_tokens": 1},
        })

    setup_gateway.upstream.handler = anthropic_upstream
    request_body = body() if sent is None else body(temperature=sent)
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=request_body)
    assert response.status_code == 200, response.text
    assert consumed == ["plugin:alpha:analysis"]


@pytest.mark.parametrize("stream", [False, True])
async def test_free_host_invalid_request_does_not_consume_quota(http_client, setup_gateway, monkeypatch, stream):
    bind_host_slot(setup_gateway)
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access",
    })
    # Declared usage alias, but an empty message list fails request validation.
    response = await http_client.post(
        PREFIX + "/chat/completions", headers=auth(setup_gateway),
        json=body(messages=[], stream=stream),
    )
    assert response.status_code == 400
    assert setup_gateway.calls == []
    assert consumed == []


async def test_saved_default_temperature_is_not_sent(http_client, setup_gateway, monkeypatch):
    # A slot saved with a default temperature before it was retired: the value
    # is dropped when the slot is loaded and never reaches the upstream body.
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1",
        "api_key": "free-access", "provider_type": "anthropic",
    })
    bind_host_slot(setup_gateway, defaults={"temperature": 1.5})
    assert setup_gateway.config.slots[HOST_SLOT_ID].defaults.model_dump() == {"max_output_tokens": None}

    async def anthropic_upstream(request):
        assert "temperature" not in json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg-1", "type": "message", "role": "assistant", "model": "real-model",
            "content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 6, "output_tokens": 1},
        })

    setup_gateway.upstream.handler = anthropic_upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200, response.text
    assert consumed == ["plugin:alpha:analysis"]


async def test_exhausted_free_primary_falls_back_to_paid_manual_backup(http_client, setup_gateway, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            return {"model": "real-model", "base_url": "https://upstream.test/v1", "api_key": "free-access"}

        async def aconsume_free_daily_quota(self, source="", units=1):
            return False, {"used": 500, "limit": 500}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    # The default auto-bind shape: usage bound to the free host slot, with the
    # user's paid manual slot configured as its backup for exactly this case.
    bind_host_slot(setup_gateway)
    setup_gateway.config.slots[HOST_SLOT_ID].fallback_slot_id = SLOT_ID
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert response.status_code == 200, response.text
    # Only the paid backup reached upstream; the exhausted primary sent nothing.
    assert len(setup_gateway.calls) == 1
    attempts = setup_gateway.records[0]["attempts"]
    assert attempts[0]["slot_id"] == HOST_SLOT_ID
    assert attempts[0]["upstream_started"] is False
    assert attempts[0]["error_code"] == "agent_quota_exceeded"
    assert attempts[-1]["slot_id"] == SLOT_ID
    assert attempts[-1]["status"] == "success"


async def test_saved_default_on_disk_reads_through_real_store_and_is_not_sent(
    http_client, setup_gateway, monkeypatch, tmp_path,
):
    # Full path: a document on disk that still has a default temperature ->
    # real ModelConfigStore.read() (whole-document validation) -> gateway call
    # with a plugin-sent temperature. Neither value reaches the upstream body.
    from contextlib import contextmanager

    import utils.cloudsave_runtime as cloudsave
    from plugin.server.infrastructure.model_config_store import CONFIG_FILENAME, ModelConfigStore
    from utils.file_utils import atomic_write_json

    class DiskConfigManager:
        def get_runtime_config_path(self, filename):
            return tmp_path / filename

        def save_json_config(self, filename, data):
            atomic_write_json(tmp_path / filename, data)

    atomic_write_json(tmp_path / CONFIG_FILENAME, {
        "schema_version": 1, "seed_version": 1,
        "slots": {
            HOST_SLOT_ID: {
                "name": "Legacy host", "source": "host_follow", "host_api": "agent",
                "capabilities": ["text", "streaming"],
                "defaults": {"temperature": 1.5},
            },
        },
        "bindings": {"alpha": {"analysis": HOST_SLOT_ID}},
        "binding_versions": {"alpha": {"analysis": 1}},
    })

    @contextmanager
    def writable(*_args, **_kwargs):
        yield

    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", writable)
    store = ModelConfigStore(DiskConfigManager())
    monkeypatch.setattr(routes, "config_store", store)
    consumed = patch_host_config(monkeypatch, {
        "model": "real-model", "base_url": "https://upstream.test/v1",
        "api_key": "free-access", "provider_type": "anthropic",
    })

    async def anthropic_upstream(request):
        assert "temperature" not in json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg-1", "type": "message", "role": "assistant", "model": "real-model",
            "content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 6, "output_tokens": 1},
        })

    setup_gateway.upstream.handler = anthropic_upstream
    response = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(temperature=0.5))
    assert response.status_code == 200, response.text
    assert consumed == ["plugin:alpha:analysis"]
    # Reading neither exposes nor rewrites it; the next save removes it.
    assert store.read().slots[HOST_SLOT_ID].defaults.model_dump() == {"max_output_tokens": None}
    on_disk = json.loads((tmp_path / CONFIG_FILENAME).read_text(encoding="utf-8"))
    assert "temperature" in on_disk["slots"][HOST_SLOT_ID]["defaults"]


def _make_real_quota_cm(tmp_path, monkeypatch, host_config):
    import utils.config_manager as config_manager

    cm = config_manager.ConfigManager.__new__(config_manager.ConfigManager)
    cm.config_dir = tmp_path
    cm.project_config_dir = tmp_path
    cm.app_name = "N.E.K.O"
    cm._verbose = False
    monkeypatch.setattr(cm, "get_model_api_config", lambda model_type: dict(host_config))
    monkeypatch.setattr(cm, "ensure_config_directory", lambda: None)
    return cm


async def test_free_plugin_gateway_nonstream_and_stream_record_tokens_excluding_cache_and_enforce_cap(
    http_client, setup_gateway, monkeypatch, tmp_path,
):
    import utils.config_manager as config_manager

    host_cfg = {
        "model": "free-agent-model",
        "base_url": "https://upstream.test/v1",
        "api_key": "free-access",
    }
    cm = _make_real_quota_cm(tmp_path, monkeypatch, host_cfg)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_input_token_limit", 1_500)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_output_token_limit", 1_000)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *a, **kw: cm)
    bind_host_slot(setup_gateway)

    # 1) Non-streaming OpenAI response with StepFun top-level cached_tokens (4,200 cached out of 5,000 prompt => 800 billable).
    async def nonstream_handler(request):
        setup_gateway.calls.append(request)
        return httpx.Response(
            200,
            json={
                **reply(),
                "usage": {
                    "prompt_tokens": 5_000,
                    "cached_tokens": 4_200,
                    "completion_tokens": 200,
                    "total_tokens": 5_200,
                },
            },
        )

    setup_gateway.upstream.handler = nonstream_handler
    resp1 = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert resp1.status_code == 200, resp1.text
    assert len(setup_gateway.calls) == 1
    status1 = cm.get_agent_quota_status()
    assert (status1["used"], status1["input_tokens"], status1["output_tokens"]) == (1, 800, 200)

    # 2) Streaming OpenAI SSE with prompt_tokens_details.cached_tokens (3,000 cached out of 3,900 => 900 billable; cumulative 1,700 >= 1,500 cap).
    sse_payload = (
        'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","created":1,"model":"free-agent-model",'
        '"choices":[{"index":0,"delta":{"role":"assistant","content":"hi"},"finish_reason":null}]}\n\n'
        'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","created":1,"model":"free-agent-model",'
        '"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","created":1,"model":"free-agent-model",'
        '"choices":[],"usage":{"prompt_tokens":3900,"completion_tokens":150,"total_tokens":4050,'
        '"prompt_tokens_details":{"cached_tokens":3000}}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    async def stream_handler(request):
        setup_gateway.calls.append(request)
        return httpx.Response(200, content=sse_payload, headers={"content-type": "text/event-stream"})

    setup_gateway.upstream.handler = stream_handler
    resp2 = await http_client.post(
        PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True),
    )
    assert resp2.status_code == 200, resp2.text
    assert "data: [DONE]" in resp2.text
    assert len(setup_gateway.calls) == 2
    status2 = cm.get_agent_quota_status()
    assert (status2["used"], status2["input_tokens"], status2["output_tokens"]) == (2, 1_700, 350)
    assert status2["exceeded_reason"] == "input_tokens"

    # 3) Next free call is rejected BEFORE upstream with unified 429 agent_quota_exceeded
    # (never exposing quota dimension or counts).
    resp3 = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert resp3.status_code == 429
    assert resp3.json()["error"]["code"] == "agent_quota_exceeded"
    assert resp3.json()["error"]["message"] == "Free agent daily quota exceeded"
    assert len(setup_gateway.calls) == 2

    # 4) Output-token exhaustion produces the exact same unified 429 message as input-token and request exhaustion.
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_input_token_limit", 100_000)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_output_token_limit", 100)
    resp4 = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert resp4.status_code == 429
    assert resp4.json()["error"]["code"] == "agent_quota_exceeded"
    assert resp4.json()["error"]["message"] == "Free agent daily quota exceeded"
    assert len(setup_gateway.calls) == 2


async def test_free_plugin_gateway_anthropic_stream_and_nonstream_exclude_cache_read(
    http_client, setup_gateway, monkeypatch, tmp_path,
):
    import utils.config_manager as config_manager

    host_cfg = {
        "model": "free-agent-model",
        "base_url": "https://upstream.test/v1",
        "api_key": "free-access",
        "provider_type": "anthropic",
    }
    cm = _make_real_quota_cm(tmp_path, monkeypatch, host_cfg)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_input_token_limit", 2_000_000)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_output_token_limit", 1_000_000)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *a, **kw: cm)
    bind_host_slot(setup_gateway)

    # 1) Non-streaming Anthropic: input_tokens=300 + cache_creation=200 = 500 billable; cache_read=9000 excluded.
    async def anthropic_nonstream(request):
        return httpx.Response(
            200,
            json={
                "id": "msg-1",
                "type": "message",
                "role": "assistant",
                "model": "free-agent-model",
                "content": [{"type": "text", "text": "hello"}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 300,
                    "cache_creation_input_tokens": 200,
                    "cache_read_input_tokens": 9_000,
                    "output_tokens": 80,
                },
            },
        )

    setup_gateway.upstream.handler = anthropic_nonstream
    resp1 = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert resp1.status_code == 200, resp1.text
    status1 = cm.get_agent_quota_status()
    assert (status1["used"], status1["input_tokens"], status1["output_tokens"]) == (1, 500, 80)

    # 2) Streaming Anthropic SSE: input_tokens=400 + cache_creation=100 = 500 billable; cache_read=12000 excluded.
    anthropic_sse = (
        'event: message_start\n'
        'data: {"type":"message_start","message":{"id":"msg-2","type":"message","role":"assistant",'
        '"model":"free-agent-model","content":[],"stop_reason":null,"usage":{'
        '"input_tokens":400,"cache_creation_input_tokens":100,"cache_read_input_tokens":12000,"output_tokens":0}}}\n\n'
        'event: content_block_start\n'
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
        'event: content_block_delta\n'
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"ok"}}\n\n'
        'event: content_block_stop\n'
        'data: {"type":"content_block_stop","index":0}\n\n'
        'event: message_delta\n'
        'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":70}}\n\n'
        'event: message_stop\n'
        'data: {"type":"message_stop"}\n\n'
    ).encode("utf-8")

    async def anthropic_stream(request):
        return httpx.Response(200, content=anthropic_sse, headers={"content-type": "text/event-stream"})

    setup_gateway.upstream.handler = anthropic_stream
    resp2 = await http_client.post(
        PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=True),
    )
    assert resp2.status_code == 200, resp2.text
    status2 = cm.get_agent_quota_status()
    assert (status2["used"], status2["input_tokens"], status2["output_tokens"]) == (2, 1_000, 150)


async def test_free_plugin_token_exhaustion_falls_back_to_paid_manual_without_metering_paid(
    http_client, setup_gateway, monkeypatch, tmp_path,
):
    import utils.config_manager as config_manager

    host_cfg = {
        "model": "free-agent-model",
        "base_url": "https://upstream.test/v1",
        "api_key": "free-access",
    }
    cm = _make_real_quota_cm(tmp_path, monkeypatch, host_cfg)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_output_token_limit", 100)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *a, **kw: cm)
    cm.record_free_daily_tokens(input_tokens=10, output_tokens=150, source="seed")

    bind_host_slot(setup_gateway)
    setup_gateway.config.slots[HOST_SLOT_ID].fallback_slot_id = SLOT_ID

    async def paid_handler(request):
        assert request.headers["authorization"] == "Bearer " + SECRET
        return httpx.Response(
            200,
            json={
                **reply(),
                "usage": {"prompt_tokens": 9_000, "completion_tokens": 900, "total_tokens": 9_900},
            },
        )

    setup_gateway.upstream.handler = paid_handler
    resp = await http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body())
    assert resp.status_code == 200, resp.text
    # Paid backup usage must NOT be added to free quota counters.
    status = cm.get_agent_quota_status()
    assert (status["used"], status["input_tokens"], status["output_tokens"]) == (0, 10, 150)


@pytest.mark.parametrize("streaming", [False, True])
async def test_free_plugin_quota_accounting_past_model_deadline_still_returns_200_and_records_tokens(
    setup_gateway, monkeypatch, tmp_path, streaming,
):
    """Completed upstream responses must never become 504 when post-attempt quota accounting outlives the model deadline."""
    import utils.config_manager as config_manager

    host_cfg = {
        "model": "free-agent-model",
        "base_url": "https://upstream.test/v1",
        "api_key": "free-access",
    }
    cm = _make_real_quota_cm(tmp_path, monkeypatch, host_cfg)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_input_token_limit", 2_000_000)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_output_token_limit", 1_000_000)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *a, **kw: cm)

    # Quota admission performs real file I/O. Only post-response accounting
    # should cross the model deadline, even on a busy runner.
    model_timeout = 1.0
    real_arecord = cm.arecord_free_daily_tokens

    async def slow_arecord(*args, **kwargs):
        # Let the stream send its headers while metering is pending.
        await asyncio.sleep(model_timeout + 0.05)
        return await real_arecord(*args, **kwargs)

    monkeypatch.setattr(cm, "arecord_free_daily_tokens", slow_arecord)
    bind_host_slot(setup_gateway)
    setup_gateway.config.slots[HOST_SLOT_ID].timeout_seconds = model_timeout

    sse_payload = (
        'data: {"id":"chatcmpl-dl","object":"chat.completion.chunk","created":1,"model":"free-agent-model",'
        '"choices":[{"index":0,"delta":{"role":"assistant","content":"ok"},"finish_reason":null}]}\n\n'
        'data: {"id":"chatcmpl-dl","object":"chat.completion.chunk","created":1,"model":"free-agent-model",'
        '"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"chatcmpl-dl","object":"chat.completion.chunk","created":1,"model":"free-agent-model",'
        '"choices":[],"usage":{"prompt_tokens":1500,"completion_tokens":250,"total_tokens":1750,'
        '"prompt_tokens_details":{"cached_tokens":500}}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    async def successful_upstream(_request):
        if streaming:
            return httpx.Response(200, content=sse_payload, headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200,
            json={
                **reply(),
                "usage": {
                    "prompt_tokens": 1_500,
                    "prompt_tokens_details": {"cached_tokens": 500},
                    "completion_tokens": 250,
                    "total_tokens": 1_750,
                },
            },
        )

    async def yielding_app(scope, receive, send):
        # ASGITransport sends in memory without suspending. Give an expired
        # asyncio.timeout_at a chance to cancel the actual response write.
        async def yielding_send(message):
            await asyncio.sleep(0)
            await send(message)

        await setup_gateway.app(scope, receive, yielding_send)

    setup_gateway.upstream.handler = successful_upstream
    transport = httpx.ASGITransport(app=yielding_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway.test") as client:
        resp = await client.post(
            PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body(stream=streaming),
        )
    assert resp.status_code == 200, resp.text
    if streaming:
        assert "data: [DONE]" in resp.text
    else:
        assert resp.json()["choices"][0]["message"]["content"] == "hello"
    status = cm.get_agent_quota_status()
    assert (status["used"], status["input_tokens"], status["output_tokens"]) == (1, 1_000, 250)


async def test_free_plugin_after_attempt_has_independent_bounded_timeout(
    http_client, setup_gateway, monkeypatch, tmp_path,
):
    """A wedged quota hook hits its own bounded timeout without failing or hanging the completed 200 response."""
    import utils.config_manager as config_manager

    host_cfg = {
        "model": "free-agent-model",
        "base_url": "https://upstream.test/v1",
        "api_key": "free-access",
    }
    cm = _make_real_quota_cm(tmp_path, monkeypatch, host_cfg)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *a, **kw: cm)
    monkeypatch.setattr("plugin.server.model_gateway.execution._AFTER_ATTEMPT_TIMEOUT_SECONDS", 0.05)

    async def hung_arecord(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(cm, "arecord_free_daily_tokens", hung_arecord)
    bind_host_slot(setup_gateway)

    async def ok_upstream(_request):
        return httpx.Response(
            200,
            json={**reply(), "usage": {"prompt_tokens": 400, "completion_tokens": 60, "total_tokens": 460}},
        )

    setup_gateway.upstream.handler = ok_upstream
    resp = await asyncio.wait_for(
        http_client.post(PREFIX + "/chat/completions", headers=auth(setup_gateway), json=body()),
        timeout=2.0,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["content"] == "hello"
