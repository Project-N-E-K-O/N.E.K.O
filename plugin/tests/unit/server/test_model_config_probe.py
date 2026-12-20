from __future__ import annotations

import asyncio
import json
import threading

import httpx2 as httpx
import pytest
from fastapi import FastAPI, HTTPException

from plugin.server.application.model_config_service import ModelConfigService
from plugin.server.application.model_gateway_service import ModelGatewayService
from plugin.server.domain.model_config import ModelSlot, PluginModelsConfig
from plugin.server.infrastructure.auth import verify_admin_code
from plugin.server.model_gateway.execution import ModelExecutor
from plugin.server.routes import model_config

pytestmark = pytest.mark.plugin_unit
SLOT_ID = "slot_" + "a" * 32
FALLBACK_ID = "slot_" + "b" * 32
SECRET = "sk-private-probe-credential"
USAGE = {"prompt_tokens": 6, "completion_tokens": 1, "total_tokens": 7}


class ReadOnlyStore:
    def __init__(self, protocol="openai_chat", timeout_seconds=60.0, host_follow=False):
        if host_follow:
            primary = ModelSlot(
                name="Host assist", source="host_follow", host_api="agent",
                timeout_seconds=timeout_seconds,
            )
            backup = None
        else:
            primary = ModelSlot(
                name="Saved model", protocol=protocol, base_url="https://saved.test/v1",
                model="saved-model", api_key=SECRET, timeout_seconds=timeout_seconds,
                fallback_slot_id=FALLBACK_ID,
            )
            backup = primary.model_copy(update={"model": "backup", "fallback_slot_id": None})
        slots = {SLOT_ID: primary}
        if backup is not None:
            slots[FALLBACK_ID] = backup
        self.config = PluginModelsConfig(slots=slots)
        self.threads = []

    def read(self):
        self.threads.append(threading.get_ident())
        return self.config.model_copy(deep=True)


class Recorder:
    def __init__(self):
        self.requests = []

    async def record_request(self, value):
        self.requests.append(value)


def response_for(protocol, include_usage=True):
    if protocol == "anthropic_messages":
        return {
            "id": "msg-test", "type": "message", "role": "assistant", "model": "saved-model",
            "content": [{"type": "text", "text": "OK"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 6, "output_tokens": 1},
        }
    response = {
        "id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": "saved-model",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
    }
    if include_usage:
        response["usage"] = USAGE
    return response


@pytest.fixture
async def setup_probe(monkeypatch):
    executors = []

    def setup(handler=None, *, protocol="openai_chat", timeout_seconds=60.0, host_follow=False):
        store = ReadOnlyStore(protocol, timeout_seconds, host_follow=host_follow)
        recorder = Recorder()
        seen = []
        clients = []

        async def upstream(request):
            seen.append(request)
            if handler is not None:
                return await handler(request)
            return httpx.Response(200, json=response_for(protocol))

        def make_client(slot):
            client = httpx.AsyncClient(transport=httpx.MockTransport(upstream), timeout=slot.timeout_seconds)
            clients.append(client)
            return client

        executor = ModelExecutor(ModelGatewayService(make_client), recorder, max_active=1, max_waiting=0)
        executors.append(executor)
        app = FastAPI()
        app.state.model_executor = executor
        app.include_router(model_config.router)
        monkeypatch.setattr(model_config, "service", ModelConfigService(store))
        return app, store, recorder, seen, clients

    yield setup
    for executor in executors:
        await executor.aclose()


async def test_probe_rejects_foreign_origin_before_upstream(setup_probe):
    app, _, _, seen, _ = setup_probe()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
        headers={"Origin": "https://evil.example"},
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 403
    assert response.headers["X-Error-Code"] == "csrf_validation_failed"
    assert not seen


@pytest.mark.parametrize("protocol", ["openai_chat", "anthropic_messages"])
async def test_probe_uses_saved_credentials_and_shared_accounting(setup_probe, protocol):
    app, store, recorder, seen, clients = setup_probe(protocol=protocol)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["slot_id"] == SLOT_ID
    assert result["status"] == "success"
    assert result["duration_ms"] >= 0
    assert result["usage_status"] == "reported"
    assert {key: result["usage"][key] for key in USAGE} == USAGE
    assert SECRET not in response.text
    assert len(seen) == 1
    sent = json.loads(seen[0].content)
    assert sent["model"] == "saved-model"
    if protocol == "openai_chat":
        assert sent["max_completion_tokens"] == 16
        assert "max_tokens" not in sent
        assert sent["messages"] == [{"role": "user", "content": "Reply with OK."}]
        assert seen[0].headers["Authorization"] == "Bearer " + SECRET
    else:
        assert sent["max_tokens"] == 16
        assert "max_completion_tokens" not in sent
        assert sent["messages"][0]["content"] == [{"type": "text", "text": "Reply with OK."}]
        assert seen[0].headers["x-api-key"] == SECRET
    assert clients[0].is_closed
    assert len(recorder.requests) == 1
    record = recorder.requests[0]
    assert record["plugin_id"] == model_config.PROBE_IDENTITY
    assert record["usage_id"] == model_config.PROBE_USAGE
    assert record["slot_id"] == SLOT_ID
    assert len(record["attempts"]) == 1
    assert record["attempts"][0]["usage_status"] == "reported"
    assert store.config.slots[SLOT_ID].timeout_seconds == 60
    assert store.config.slots[SLOT_ID].fallback_slot_id == FALLBACK_ID
    assert store.threads and threading.get_ident() not in store.threads


async def test_probe_cannot_override_saved_target_in_request_body(setup_probe):
    app, _, _, seen, _ = setup_probe()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test", json={
            "base_url": "https://untrusted.test", "api_key": "different", "model": "different", "max_tokens": 999,
        })
    assert response.status_code == 200
    assert seen[0].url.host == "saved.test"
    sent = json.loads(seen[0].content)
    assert sent["model"] == "saved-model" and sent["max_completion_tokens"] == 16


async def test_probe_supports_openai_models_rejecting_legacy_max_tokens(setup_probe):
    async def upstream(request):
        sent = json.loads(request.content)
        if "max_tokens" in sent:
            return httpx.Response(400, json={"error": {"message": "Use max_completion_tokens"}})
        assert sent["max_completion_tokens"] == 16
        return httpx.Response(200, json=response_for("openai_chat"))

    app, _, recorder, seen, _ = setup_probe(upstream)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert len(seen) == 1
    assert recorder.requests[0]["status"] == "success"


async def test_probe_without_usage_does_not_invent_zero_counters(setup_probe):
    async def upstream(_request):
        return httpx.Response(200, json=response_for("openai_chat", include_usage=False))

    app, _, recorder, _, _ = setup_probe(upstream)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.json()["usage_status"] == "unknown"
    assert response.json()["usage"] is None
    assert recorder.requests[0]["attempts"][0]["usage_status"] == "unknown"


async def test_probe_obeys_admin_dependency_before_reading_config(setup_probe):
    app, store, recorder, seen, _ = setup_probe()

    async def deny():
        raise HTTPException(403, "Denied")

    app.dependency_overrides[verify_admin_code] = deny
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 403
    assert not store.threads and not recorder.requests and not seen


async def test_missing_slot_fails_without_creating_a_request(setup_probe):
    app, _, recorder, seen, _ = setup_probe()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post("/api/model-config/slots/missing/test")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "MODEL_SLOT_NOT_FOUND"
    assert not recorder.requests and not seen


async def test_probe_reports_provider_failure_without_fallback_or_secret(setup_probe):
    async def upstream(_request):
        return httpx.Response(503, json={"error": {"message": SECRET}})

    app, _, recorder, seen, clients = setup_probe(upstream)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "upstream_error"
    assert SECRET not in response.text
    assert len(seen) == 1
    assert clients[0].is_closed
    assert recorder.requests[0]["status"] == "error"
    assert len(recorder.requests[0]["attempts"]) == 1


@pytest.mark.parametrize("slot_timeout, cap", [(0.04, 15.0), (60.0, 0.04)])
async def test_probe_uses_shorter_slot_or_probe_deadline(setup_probe, monkeypatch, slot_timeout, cap):
    async def upstream(_request):
        await asyncio.Event().wait()

    monkeypatch.setattr(model_config, "PROBE_MAX_SECONDS", cap)
    app, _, recorder, _, clients = setup_probe(upstream, timeout_seconds=slot_timeout)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 504
    assert response.json()["detail"]["code"] == "gateway_timeout"
    assert recorder.requests[0]["status"] == "timeout"
    assert recorder.requests[0]["duration_ms"] < 500
    assert clients[0].is_closed


async def test_probe_shares_capacity_with_other_model_requests(setup_probe):
    started = asyncio.Event()

    async def upstream(_request):
        started.set()
        await asyncio.Event().wait()

    app, _, recorder, seen, _ = setup_probe(upstream)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        first = asyncio.create_task(client.post(f"/api/model-config/slots/{SLOT_ID}/test"))
        await started.wait()
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
        assert response.status_code == 429
        assert response.json()["detail"]["code"] == "model_gateway_busy"
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    assert len(seen) == 1
    assert len(recorder.requests) == 2
    assert sorted(record["status"] for record in recorder.requests) == ["cancelled", "error"]


async def test_browser_disconnect_cancels_probe_and_closes_upstream(setup_probe):
    started = asyncio.Event()
    disconnected = asyncio.Event()

    async def upstream(_request):
        started.set()
        await asyncio.Event().wait()

    app, _, recorder, _, clients = setup_probe(upstream)
    body_sent = False

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(_message):
        pass

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": f"/api/model-config/slots/{SLOT_ID}/test", "query_string": b"",
        "headers": [], "server": ("127.0.0.1", 48916), "client": ("127.0.0.1", 1234), "root_path": "",
    }
    request = asyncio.create_task(app(scope, receive, send))
    await started.wait()
    disconnected.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(request, 1)
    assert clients[0].is_closed
    assert recorder.requests[0]["status"] == "cancelled"


async def test_probe_resolves_host_follow_slot_from_main_app(setup_probe, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            assert model_type == "agent"
            return {"model": "saved-model", "base_url": "https://saved.test/v1", "api_key": SECRET}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    app, store, recorder, seen, _ = setup_probe(host_follow=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 200, response.text
    assert seen[0].headers["authorization"] == "Bearer " + SECRET
    assert json.loads(seen[0].content)["model"] == "saved-model"
    assert store.config.slots[SLOT_ID].api_key == ""
    assert recorder.requests[0]["plugin_id"] == model_config.PROBE_IDENTITY


async def test_probe_reports_unconfigured_host_follow_slot(setup_probe, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            return {"model": "", "base_url": "", "api_key": ""}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    app, _, _, seen, _ = setup_probe(host_follow=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 409
    assert response.headers["X-Error-Code"] == "host_api_not_configured"
    assert not seen


async def test_free_host_probe_consumes_shared_quota(setup_probe, monkeypatch):
    import utils.config_manager as config_manager

    consumed = []

    class Manager:
        def get_model_api_config(self, model_type):
            return {"model": "saved-model", "base_url": "https://saved.test/v1", "api_key": "free-access"}

        async def aconsume_free_daily_quota(self, source="", units=1):
            consumed.append(source)
            return True, {"used": len(consumed), "limit": 500}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())

    async def free_upstream(request):
        assert request.headers["authorization"] == "Bearer free-access"
        return httpx.Response(200, json=response_for("openai_chat"))

    app, store, _, seen, _ = setup_probe(free_upstream, host_follow=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 200, response.text
    assert consumed == [f"plugin:{model_config.PROBE_IDENTITY}:{model_config.PROBE_USAGE}"]
    assert store.config.slots[SLOT_ID].api_key == ""


async def test_free_host_probe_quota_exhaustion_rejects_before_upstream(setup_probe, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            return {"model": "saved-model", "base_url": "https://saved.test/v1", "api_key": "free-access"}

        async def aconsume_free_daily_quota(self, source="", units=1):
            return False, {"used": 500, "limit": 500}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    app, _, _, seen, _ = setup_probe(host_follow=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        response = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
    assert response.status_code == 429
    assert response.headers["X-Error-Code"] == "agent_quota_exceeded"
    assert response.json()["detail"] == {
        "code": "agent_quota_exceeded",
        "message": "Free agent daily quota exceeded",
    }
    assert not seen


async def test_free_host_probe_records_billable_tokens_and_blocks_when_token_quota_exhausted(
    setup_probe, monkeypatch, tmp_path,
):
    import utils.config_manager as config_manager

    cm = config_manager.ConfigManager.__new__(config_manager.ConfigManager)
    cm.config_dir = tmp_path
    cm.project_config_dir = tmp_path
    cm.app_name = "N.E.K.O"
    cm._verbose = False
    monkeypatch.setattr(
        cm,
        "get_model_api_config",
        lambda model_type: {"model": "saved-model", "base_url": "https://saved.test/v1", "api_key": "free-access"},
    )
    monkeypatch.setattr(cm, "ensure_config_directory", lambda: None)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_input_token_limit", 5)
    monkeypatch.setattr(config_manager.ConfigManager, "_free_agent_daily_output_token_limit", 100)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *a, **kw: cm)

    async def free_upstream(request):
        return httpx.Response(200, json=response_for("openai_chat"))

    app, _, _, seen, _ = setup_probe(free_upstream, host_follow=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        first = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
        assert first.status_code == 200, first.text
        status = cm.get_agent_quota_status(metered=True)
        assert status["used"] == 1
        assert (status["input_tokens"], status["output_tokens"]) == (6, 1)
        assert status["exceeded_reason"] == "input_tokens"

        second = await client.post(f"/api/model-config/slots/{SLOT_ID}/test")
        assert second.status_code == 429
        assert second.headers["X-Error-Code"] == "agent_quota_exceeded"
        assert second.json()["detail"] == {
            "code": "agent_quota_exceeded",
            "message": "Free agent daily quota exceeded",
        }
        assert len(seen) == 1
