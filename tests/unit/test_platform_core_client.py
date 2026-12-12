"""Transport failure semantics without contacting Main or an actual provider."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from nekopower.host import platform_core_client as bridge

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def inputs():
    return dict(character="cat", platform="qq_official", sender_id="owner", chat_id="owner",
                batch=[{"id": 1, "event_id": "event1", "text": "hello"}])


async def test_core_client_stable_identity_and_success(monkeypatch):
    payload = {"ok": True, "started": True, "text": "reply", "reason": ""}
    post = AsyncMock(return_value=httpx.Response(200, json=payload,
                    request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    first = await bridge.run_owner_core_turn(**inputs())
    second = await bridge.run_owner_core_turn(**inputs())
    assert first.ok and second.text == "reply" and first.tool_used
    assert first.session_id == "core:cat"
    assert post.call_args_list[0].kwargs["json"] == post.call_args_list[1].kwargs["json"]
    assert post.call_args.kwargs["json"]["text"] == "hello"


@pytest.mark.parametrize("error,retry", [(httpx.ConnectError("secret"), True),
    (httpx.ConnectTimeout("secret"), True), (httpx.ReadTimeout("secret"), False),
    (httpx.RemoteProtocolError("secret"), False)])
async def test_transport_failure_retry_only_if_definitely_not_sent(monkeypatch, error, retry):
    post = AsyncMock(side_effect=error)
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    result = await bridge.run_owner_core_turn(**inputs())
    assert not result.ok and not result.fallback
    assert result.tool_used is (not retry)
    assert result.reason == ("session_busy" if retry else "core_delivery_unknown")
    assert "secret" not in result.reason


@pytest.mark.parametrize("text", ["", " ", "x" * 16001])
async def test_invalid_input_never_sent(monkeypatch, text):
    post = AsyncMock()
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    args = inputs()
    args["batch"][0]["text"] = text
    result = await bridge.run_owner_core_turn(**args)
    assert result.reason == "invalid_core_input" and not result.tool_used
    post.assert_not_awaited()


async def test_malformed_response_never_allows_fallback(monkeypatch):
    post = AsyncMock(return_value=httpx.Response(200, json={"ok": True},
                    request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    result = await bridge.run_owner_core_turn(**inputs())
    assert result.reason == "core_delivery_unknown" and result.tool_used and not result.ok


@pytest.fixture(autouse=True)
def isolated_instance_key(monkeypatch):
    from utils import instance_access
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")


@pytest.mark.parametrize("remote", [False, True])
async def test_real_client_signs_platform_hop_in_native_and_remote_mode(monkeypatch, remote):
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from utils import deployment
    from utils.http.internal_client import internal_service_event_hooks

    monkeypatch.setattr(deployment, "is_behind_proxy", lambda: remote)
    monkeypatch.setattr(deployment, "is_remote_backend_deployment", lambda: remote)
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    app = FastAPI()
    app.include_router(routes.router)
    submit = AsyncMock(return_value={"ok": True, "started": True, "text": "reply", "reason": ""})
    app.state.platform_dialogue_gateway = SimpleNamespace(submit=submit)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, event_hooks=internal_service_event_hooks()) as client:
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: client)
        result = await bridge.run_owner_core_turn(**inputs())
    assert result.ok, result.reason
    assert result.text == "reply"
    submit.assert_awaited_once()


async def test_signing_failure_does_not_send_or_consume_turn(monkeypatch, caplog):
    from utils import instance_access

    def unavailable_key():
        raise OSError("private-key-location")

    monkeypatch.setattr(instance_access, "instance_key", unavailable_key)
    post = AsyncMock()
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    result = await bridge.run_owner_core_turn(**inputs())
    assert not result.ok and not result.tool_used
    assert result.reason == "session_busy"
    post.assert_not_awaited()
    assert "private-key-location" not in caplog.text






































@pytest.mark.parametrize(("completion", "reason"), [
    ("ok", ""),
    ("pending", "core_result_pending"),
    ("connect_error", "core_delivery_unknown"),
    ("unstarted", "session_busy"),
    ("revoked", "owner_not_authorized"),
])
async def test_pending_result_collection_is_bounded_read_only_and_never_replayed(monkeypatch, completion, reason):
    pending = {"ok": False, "started": True, "text": "", "reason": "core_result_pending"}
    final = {
        "ok": {"ok": True, "started": True, "text": "cached reply", "reason": ""},
        "pending": pending,
        "unstarted": {"ok": False, "started": False, "text": "", "reason": "session_busy"},
        "revoked": {"ok": False, "started": True, "text": "", "reason": "owner_not_authorized"},
    }
    payloads = []

    async def post(url, *, json, **kwargs):
        payloads.append(dict(json))
        if len(payloads) > 1 and completion == "connect_error":
            raise httpx.ConnectError("offline")
        body = pending if len(payloads) == 1 else final[completion]
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(bridge.asyncio, "sleep", AsyncMock())
    result = await bridge.run_owner_core_turn(**inputs())
    assert len(payloads) == (4 if completion == "pending" else 2)
    assert all(p == {**payloads[0], "recover_only": True, "collect_only": True} for p in payloads[1:])
    assert result.tool_used and not result.fallback
    assert result.ok is (completion == "ok")
    assert result.text == ("cached reply" if completion == "ok" else "")
    assert result.reason == reason


@pytest.mark.parametrize("elapsed", [0, 61])
async def test_real_route_collects_completed_core_reply_without_second_generation(monkeypatch, elapsed):
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from main_logic.platform_gateway import OwnerDialogueGateway
    from tests.unit.test_platform_core_gateway import Manager
    from utils import instance_access
    import time
    now = [time.time()]
    monkeypatch.setattr(instance_access, "time", SimpleNamespace(
        time=lambda: now[0], monotonic=time.monotonic, sleep=time.sleep))
    manager = Manager()
    auth = AsyncMock(return_value=True)
    original = manager._process_stream_input
    collection_calls = []

    async def generate(message):
        await original(message)
        auth.return_value = None
        now[0] += elapsed

    manager._process_stream_input = generate
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    original_submit = gateway.submit

    async def submit(request):
        collection_calls.append(request)
        if request.collect_only:
            auth.return_value = True
        return await original_submit(request)

    gateway.submit = submit
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_dialogue_gateway = gateway
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))) as client:
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: client)
        result = await bridge.run_owner_core_turn(**inputs())
    assert result.ok and result.text == "desktop earlier / hello" and result.tool_used
    assert manager.calls == 1 and len(collection_calls) == 2
    assert not collection_calls[0].collect_only
    assert collection_calls[1].collect_only and collection_calls[1].recover_only
    assert collection_calls[0].request_id == collection_calls[1].request_id
