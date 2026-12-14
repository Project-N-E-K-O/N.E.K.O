from __future__ import annotations

import base64
import hashlib
import json

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nekopower.host.messenger_settings import SettingsConflict
from app.agent_server.platforms.qq_qr_login import QQQrLogin
from tests.unit.nekopower.test_builtin_qq import configured, Connection, until, qq_host

pytestmark = pytest.mark.unit


def mock_qr(service, *, status=2, malformed=False, user_openid="qr-owner"):
    requests = []
    clock = [100.0]
    key = None

    def respond(request):
        nonlocal key
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path.endswith("create_bind_task"):
            key = base64.b64decode(body["key"])
            data = {"task_id": "official-task"}
        else:
            nonce = b"0123456789ab"
            encrypted = nonce + AESGCM(key).encrypt(nonce, b"qr-only-secret", None)
            data = {"status": status, "bot_appid": "987654", "user_openid": user_openid,
                    "bot_encrypt_secret": "bad" if malformed else base64.b64encode(encrypted).decode()}
        return httpx.Response(200, json={"retcode": 0, "data": data})

    transport = httpx.MockTransport(respond)
    service.qr_login = QQQrLogin(client_factory=lambda **kw: httpx.AsyncClient(transport=transport, **kw),
                               clock=lambda: clock[0])
    return requests, clock


async def test_qr_roundtrip_saves_redacted_credentials_and_connects(tmp_path):
    service = await configured(tmp_path)
    requests, _ = mock_qr(service)
    qr = await service.qr_start(revision=1)
    assert qr["image"].startswith("data:image/svg+xml;base64,")
    assert "key" not in qr and "task_id" not in qr
    result = await service.qr_poll(session_id=qr["session_id"])
    assert result["state"] == "completed"
    assert result["owner_binding"] == "bound"
    service.bridge.bind_qq_qr_owner.assert_awaited_once_with("qr-owner")
    assert result["status"]["config"] == {"app_id": "987654", "sandbox": False, "auto_connect": False, "revision": 4}
    assert "qr-only-secret" not in json.dumps(result)
    config = await service.store.get()
    assert config["client_secret"] == "qr-only-secret"
    assert "user_openid" not in config
    assert result["status"]["state"] in {"connecting", "connected"}
    assert service.task is not None and service.qr_login.session is None
    await until(lambda: service.state == "connected")
    original_task = service.task
    with pytest.raises(ValueError, match="stop_before_configuring"):
        await service.qr_poll(session_id=qr["session_id"])
    assert service.task is original_task
    await service.close()
    assert len(requests) == 2


async def test_pending_rate_limit_and_local_expiry(tmp_path):
    service = await configured(tmp_path)
    requests, clock = mock_qr(service, status=1)
    qr = await service.qr_start(revision=1)
    for _ in range(3):
        assert (await service.qr_poll(session_id=qr["session_id"]))["state"] == "pending"
    assert len(requests) == 2
    clock[0] += 301
    assert (await service.qr_poll(session_id=qr["session_id"]))["state"] == "expired"
    assert service.qr_login.session is None
    assert (await service.store.get())["revision"] == 1


async def test_remote_expiry_and_cancellation_do_not_save(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service, status=3)
    qr = await service.qr_start(revision=1)
    assert (await service.qr_poll(session_id=qr["session_id"]))["state"] == "expired"
    qr = await service.qr_start(revision=1)
    await service.qr_cancel(session_id=qr["session_id"])
    with pytest.raises(ValueError, match="qq_qr_session_missing"):
        await service.qr_poll(session_id=qr["session_id"])
    assert (await service.store.get())["revision"] == 1


async def test_qr_refresh_and_old_cancel_do_not_affect_new_session(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service)
    first = await service.qr_start(revision=1)
    second = await service.qr_start(revision=1)
    await service.qr_cancel(session_id=first["session_id"])
    with pytest.raises(ValueError, match="qq_qr_session_missing"):
        await service.qr_poll(session_id=first["session_id"])
    assert (await service.qr_poll(session_id=second["session_id"]))["state"] == "completed"
    await service.close()


async def test_qr_conflict_preserves_newer_config(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service)
    with pytest.raises(SettingsConflict):
        await service.qr_start(revision=0)
    qr = await service.qr_start(revision=1)
    await service.store.update({"app_id": "333"}, 1)
    with pytest.raises(SettingsConflict):
        await service.qr_poll(session_id=qr["session_id"])
    assert (await service.store.get())["app_id"] == "333"
    assert (await service.store.get())["client_secret"] == "test-private-secret"
    assert service.qr_login.session is None


async def test_invalid_encrypted_result_never_saved(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service, malformed=True)
    qr = await service.qr_start(revision=1)
    with pytest.raises(ValueError, match="qq_qr_invalid_result"):
        await service.qr_poll(session_id=qr["session_id"])
    assert (await service.store.get())["revision"] == 1


async def test_network_errors_are_redacted(tmp_path):
    service = await configured(tmp_path)
    def fail(request):
        raise RuntimeError("upstream-private-secret")
    service.qr_login = QQQrLogin(client_factory=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(fail), **kw))
    with pytest.raises(ValueError, match="^qq_qr_unavailable$"):
        await service.qr_start(revision=1)


async def test_manual_save_cancels_qr_and_running_connection_blocks_qr(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service)
    qr = await service.qr_start(revision=1)
    await service.configure(app_id="123456", client_secret=None, sandbox=True, revision=1)
    with pytest.raises(ValueError, match="qq_qr_session_missing"):
        await service.qr_poll(session_id=qr["session_id"])
    await service.start()
    try:
        with pytest.raises(ValueError, match="stop_before_configuring"):
            await service.qr_start(revision=2)
    finally:
        await service.close()


async def test_expiry_erases_key_even_without_browser_polling(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service)
    qr = await service.qr_start(revision=1)
    timer = service.qr_login._expiry_timer
    timer.cancel()
    service.qr_login._expire(qr["session_id"])
    assert "key" not in service.qr_login.session
    assert "task_id" not in service.qr_login.session
    assert (await service.qr_poll(session_id=qr["session_id"]))["state"] == "expired"


def test_console_qr_contract_is_authenticated_and_redacted(tmp_path):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.agent_server.api_console import TOKEN_HEADER, build_console_router
    from app.agent_server.platforms.builtin_qq import BuiltinQQ
    from tests.unit.nekopower.test_builtin_qq import bridge

    service = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection)
    mock_qr(service)
    async def get_host():
        return qq_host(service)
    app = FastAPI()
    app.include_router(build_console_router(get_host, token=lambda: "test-token"))
    headers = {TOKEN_HEADER: "test-token"}
    with TestClient(app) as client:
        prefix = "/console/adapters/qq-official/qr"
        assert client.post(prefix + "/start", json={"revision": 0}).status_code == 403
        assert client.post(prefix + "/start", json={"revision": "0"}, headers=headers).status_code == 422
        for invalid in (False, True, "true", 1, None):
            assert client.post(prefix + "/start", json={"revision": 0, "bind_owner": invalid}, headers=headers).status_code == 422
        assert client.post(prefix + "/start", json={"revision": 0, "bind_owner": True, "user_openid": "injected"}, headers=headers).status_code == 422
        qr = client.post(prefix + "/start", json={"revision": 0}, headers=headers)
        assert qr.status_code == 200
        assert client.post(prefix + "/poll", json={"session_id": qr.json()["session_id"], "bind_owner": True}, headers=headers).status_code == 422
        assert client.post(prefix + "/poll", json={"session_id": qr.json()["session_id"], "user_openid": "injected"}, headers=headers).status_code == 422
        result = client.post(prefix + "/poll", json={"session_id": qr.json()["session_id"]}, headers=headers)
        assert result.status_code == 200 and result.json()["state"] == "completed"
        assert result.json()["status"]["state"] in {"connecting", "connected"}
        assert "qr-only-secret" not in result.text
        assert "key" not in result.json() and "credentials" not in result.json()
        assert client.post(prefix + "/poll", json={"session_id": "非合法标识"}, headers=headers).status_code == 422
        assert client.post(prefix + "/cancel", json={"session_id": qr.json()["session_id"]}, headers=headers).status_code == 200
        assert client.post("/console/adapters/qq-official/stop", headers=headers).status_code == 200
        assert result.json()["owner_binding"] == "bound"
        service.bridge.bind_qq_qr_owner.assert_awaited_once_with("qr-owner")
        service.bridge.bind_qq_qr_owner.reset_mock()
        qr = client.post(prefix + "/start", json={"revision": result.json()["status"]["config"]["revision"]}, headers=headers)
        assert qr.status_code == 200
        result = client.post(prefix + "/poll", json={"session_id": qr.json()["session_id"]}, headers=headers)
        assert result.json()["owner_binding"] == "bound"
        service.bridge.bind_qq_qr_owner.assert_awaited_once_with("qr-owner")
        assert "qr-owner" not in result.text
        assert client.post("/console/adapters/qq-official/stop", headers=headers).status_code == 200


@pytest.mark.parametrize("failure", ["nekopower_disabled", "platform_already_bound", "transport"])
async def test_qr_auto_connect_failure_keeps_credentials_and_allows_retry(tmp_path, failure):
    service = await configured(tmp_path)
    mock_qr(service)
    qr = await service.qr_start(revision=1)
    if failure == "nekopower_disabled":
        service.enabled = lambda: False
    elif failure == "platform_already_bound":
        def reject_start(*args, **kwargs):
            if kwargs.get("enabled") is not False:
                raise ValueError(failure)
        service.bridge.bind_plugin_platform.side_effect = reject_start
    else:
        def broken(**kwargs):
            raise RuntimeError("private-secret-must-not-leak")
        service.factory = broken
    try:
        result = await service.qr_poll(session_id=qr["session_id"])
        assert result["state"] == "completed"
        assert result["status"]["secret_configured"]
        await until(lambda: service.state == "error")
        assert "private-secret" not in json.dumps(await service.snapshot())
        service.enabled = lambda: True
        service.bridge.bind_plugin_platform.side_effect = None
        service.factory = Connection
        await service.start()
        await until(lambda: service.state == "connected")
    finally:
        await service.close()


async def test_auto_connect_switch_does_not_invalidate_pending_qr(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service)
    qr = await service.qr_start(revision=1)
    with pytest.raises(ValueError, match="qq_qr_in_progress"):
        await service.set_auto_connect(auto_connect=True, revision=1)
    assert (await service.store.get())["revision"] == 1
    await service.qr_cancel(session_id=qr["session_id"])
    await service.set_auto_connect(auto_connect=True, revision=1)
    qr = await service.qr_start(revision=2)
    try:
        result = await service.qr_poll(session_id=qr["session_id"])
        assert result["status"]["config"]["auto_connect"] is True
    finally:
        await service.close()


@pytest.mark.parametrize("outcome", ["bound", "failed", "unknown", "identity_unavailable", "exception"])
async def test_automatic_qr_owner_binding_before_connect_and_redacted(tmp_path, outcome):
    service = await configured(tmp_path)
    mock_qr(service)
    async def bind(openid):
        assert openid == "qr-owner"
        assert service.task is None  # No inbound worker before the owner write.
        assert (await service.store.get())["app_id"] == "987654"
        if outcome == "exception":
            raise RuntimeError("private-upstream-identity")
        return outcome
    service.bridge.bind_qq_qr_owner.side_effect = bind
    try:
        qr = await service.qr_start(revision=1)
        result = await service.qr_poll(session_id=qr["session_id"])
        assert result["owner_binding"] == ("unknown" if outcome == "exception" else outcome)
        service.bridge.bind_qq_qr_owner.assert_awaited_once_with("qr-owner")
        await until(lambda: service.state == "connected")
        for data in (result, await service.store.get(), await service.snapshot()):
            assert "qr-owner" not in json.dumps(data)
            assert "user_openid" not in data and "bind_owner" not in data
            assert "private-upstream-identity" not in json.dumps(data)
    finally:
        await service.close()


@pytest.mark.parametrize("failure", ["expired", "cancelled", "conflict", "invalid_secret"])
async def test_invalid_qr_task_cannot_bind_owner(tmp_path, failure):
    service = await configured(tmp_path)
    _, clock = mock_qr(service, malformed=failure == "invalid_secret")
    qr = await service.qr_start(revision=1)
    try:
        if failure == "expired":
            clock[0] += 301
            assert (await service.qr_poll(session_id=qr["session_id"]))["state"] == "expired"
        else:
            if failure == "cancelled":
                await service.qr_cancel(session_id=qr["session_id"])
            elif failure == "conflict":
                await service.store.update({"app_id": "444"}, 1)
            with pytest.raises((ValueError, SettingsConflict)):
                await service.qr_poll(session_id=qr["session_id"])
        service.bridge.bind_qq_qr_owner.assert_not_awaited()
    finally:
        await service.close()


async def test_only_replacement_qr_can_bind_owner(tmp_path):
    service = await configured(tmp_path)
    mock_qr(service)
    try:
        old = await service.qr_start(revision=1)
        new = await service.qr_start(revision=1)
        with pytest.raises(ValueError, match="qq_qr_session_missing"):
            await service.qr_poll(session_id=old["session_id"])
        service.bridge.bind_qq_qr_owner.assert_not_awaited()
        assert (await service.qr_poll(session_id=new["session_id"]))["owner_binding"] == "bound"
        service.bridge.bind_qq_qr_owner.assert_awaited_once_with("qr-owner")
    finally:
        await service.close()


@pytest.mark.parametrize("openid", [None, "", 123, {}, "bad identity", "qq:other", "x" * 97, "bad\n", "非ASCII"])
async def test_qr_owner_invalid_identity_never_mutates_trust(openid):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    memory = SimpleNamespace(bind_qq_qr_owner_account=AsyncMock())
    adapter = SimpleNamespace(_memory_bridge=memory)
    assert await ExternalChannelAdapter.bind_qq_qr_owner(adapter, openid) == "identity_unavailable"
    memory.bind_qq_qr_owner_account.assert_not_awaited()


@pytest.mark.parametrize("response,expected", [
    ({"persisted": True, "is_owner_dm": True}, "bound"),
    ({"persisted": True}, "unknown"),
    ({"persisted": False, "status_code": 409}, "failed"),
    ({"persisted": False, "status_code": 503}, "unknown"),
    ({"persisted": False, "reason": "unavailable"}, "unknown"),
    ({"persisted": "true"}, "unknown"), (None, "unknown"),
])
async def test_qr_owner_requires_persistence_confirmation(response, expected):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    memory = SimpleNamespace(bind_qq_qr_owner_account=AsyncMock(return_value=response))
    adapter = SimpleNamespace(_memory_bridge=memory)
    assert await ExternalChannelAdapter.bind_qq_qr_owner(adapter, "qr-owner") == expected
    memory.bind_qq_qr_owner_account.assert_awaited_once_with("qq_official:qr-owner")


async def test_qr_owner_real_trust_persistence_and_dm_reply(tmp_path, monkeypatch):
    from memory import trust_store
    from app.agent_server.platforms.builtin_qq import BuiltinQQ, PLATFORM
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    replies = _FakeChannelService(host.ledger, reply_fn=lambda record: "owner reply")
    memory = _InMemoryScopedBridge()
    adapter = ExternalChannelAdapter(
        ledger=host.ledger, paths=host.paths, channels=replies,
        memory_bridge=memory, debounce_seconds=0, default_lanlan_provider=lambda: "Xiao8",
    )
    service = BuiltinQQ(host.paths.root, adapter, factory=Connection)
    mock_qr(service)
    try:
        assert (await memory.bind_qq_qr_owner_account("qq_official:existing-owner"))["persisted"]
        qr = await service.qr_start(revision=0)
        result = await service.qr_poll(session_id=qr["session_id"])
        assert result["owner_binding"] == "bound"
        trust_store.reset_for_tests()  # Force a fresh read from persisted identity pool.
        await trust_store.aload_pool()
        assert await adapter._is_live_owner(PLATFORM, "qr-owner")
        assert await adapter._is_live_owner(PLATFORM, "existing-owner")
        assert not await adapter._is_live_owner(PLATFORM, "qr-owner", chat_type="group")
        assert not trust_store.trust_snapshot().is_owner_account("qq_official:qr-owner")
        assert trust_store.trust_snapshot().platform_identity_scope(PLATFORM).get("actor_scope") != "global"
        await until(lambda: service.state == "connected")
        conn = service.connection
        inbound = {"message_type": "private", "user_id": "qr-owner", "content": "hello", "message_id": "msg-qr-owner!"}
        await conn.messages.put(inbound)
        await until(lambda: service.sent == 1)
        assert len(replies.calls) == 1
        assert replies.calls[0]["owner_private_access"] is True
        assert conn.send_private_message_segments.call_args.args[0] == "qr-owner"
        assert await adapter.get_channel_policy(PLATFORM, "qr-owner") is None
        service.last_inbound = ""
        await conn.messages.put({**inbound, "user_id": "other-person", "message_id": "other-msg"})
        await until(lambda: service.last_inbound == "unauthorized_dm")
        await adapter.set_channel_policy(platform=PLATFORM, external_chat_id="qr-owner", chat_type="dm",
                                         lanlan_name="Xiao8", authorized=False)
        await conn.messages.put({**inbound, "message_id": "disabled-msg"})
        await until(lambda: service.last_inbound == "channel_disabled")
        assert len(replies.calls) == 1
    finally:
        await service.close()
        await adapter.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def test_qr_owner_source_is_dm_only_revocable_and_no_linked_elevation(tmp_path, monkeypatch):
    from memory import trust_store
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    try:
        linked = await trust_store.aensure_account("qq_official:linked-a")
        await trust_store.abind_account("qq_official:linked-b", linked, bound_by="test_setup")
        with pytest.raises(trust_store.TrustIdentityError) as refused:
            await trust_store.abind_owner_account("qq_official:linked-a", bound_by="user_qq_qr", require_unlinked=False)
        assert refused.value.status_code == 409
        with pytest.raises(trust_store.TrustIdentityError):
            await trust_store.abind_owner_account("qq:ordinary-qq", bound_by="user_qq_qr")
        assert not trust_store.trust_snapshot().is_owner_dm_account("qq_official:linked-b")
        await trust_store.abind_verified_qq_owner("qq_official:qr-owner")
        await trust_store.abind_owner_account("qq_official:ordinary-bind", bound_by="user_ui")
        snap = trust_store.trust_snapshot()
        assert snap.profile("qq_official:qr-owner")["is_owner_dm"] is True
        assert snap.profile("qq_official:qr-owner")["is_owner"] is False
        assert not snap.is_owner_dm_account("qq_official:ordinary-bind")
        assert not snap.is_owner_dm_account("qq_official:QR-OWNER")
        await trust_store.aunbind_owner_account("qq_official:qr-owner")
        snap = trust_store.trust_snapshot()
        assert not snap.is_owner_dm_account("qq_official:qr-owner")
        assert not snap.profile("qq_official:qr-owner")["is_owner_dm"]
    finally:
        trust_store.reset_for_tests()


async def test_generic_qr_tag_cannot_attest_and_pairing_preserves_real_proof(tmp_path, monkeypatch):
    from memory import trust_store
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    try:
        await trust_store.abind_owner_account("qq_official:spoof", bound_by="user_qq_qr")
        assert not trust_store.trust_snapshot().is_owner_dm_account("qq_official:spoof")
        await trust_store.abind_verified_qq_owner("qq_official:verified")
        await trust_store.abind_owner_account("qq_official:verified", bound_by="user_pairing_code")
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
        assert trust_store.trust_snapshot().is_owner_dm_account("qq_official:verified")
        assert not trust_store.trust_snapshot().is_owner_dm_account("qq_official:spoof")
        await trust_store.aunbind_owner_account("qq_official:verified")
        await trust_store.abind_owner_account("qq_official:verified", bound_by="user_qq_qr")
        assert not trust_store.trust_snapshot().is_owner_dm_account("qq_official:verified")
    finally:
        trust_store.reset_for_tests()


async def test_qr_attestation_endpoint_requires_service_signature(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from app.memory_server.trust_identity_routes import bind_verified_qq_owner
    from memory import trust_store
    from utils import instance_access
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    await trust_store.aload_pool()
    app = FastAPI()
    path = "/internal/identity/owner/qq-qr-bind"
    app.add_api_route(path, bind_verified_qq_owner, methods=["POST"])
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48912") as client:
            body = {"account_id": "qq_official:qr-owner"}
            assert (await client.post(path, json=body)).status_code == 403
            proof = instance_access.internal_service_proof("test-key", "POST", path, port=48912)
            response = await client.post(path, json=body, headers={instance_access.INTERNAL_SERVICE_HEADER: proof})
            assert response.status_code == 200, response.text
            assert response.json()["is_owner_dm"] is True
    finally:
        trust_store.reset_for_tests()


async def test_qr_account_retirement_failure_preserves_intent_and_recovers_before_connect(tmp_path):
    from app.agent_server.platforms.builtin_qq import PLATFORM, PLUGIN_ID

    service = await configured(tmp_path)
    mock_qr(service)
    qr = await service.qr_start(revision=1)
    service.bridge.bind_plugin_platform.side_effect = RuntimeError("retirement failed")
    events = []

    async def bind(plugin_id, platform, **kwargs):
        config = await service.store.get()
        events.append(("bind", plugin_id, platform, kwargs, config["account_switch_pending"]))

    class CheckedConnection(Connection):
        async def connect(self):
            config = await service.store.get()
            events.append(("connect", config["app_id"], config["account_switch_pending"]))
            await super().connect()

    service.factory = CheckedConnection
    try:
        result = await service.qr_poll(session_id=qr["session_id"])
        assert result["state"] == "partial" and result["credentials_saved"]
        assert result["owner_binding"] == "rescan_required" and result["rescan_required"]
        assert result["status"]["owner_binding_required"]
        assert "retirement failed" not in str(result)
        config = await service.store.get()
        assert config["app_id"] == "987654"
        assert config["client_secret"] == "qr-only-secret"
        assert config["account_switch_pending"] is True
        assert service.task is None and events == []
        # Keep QR ownership fail-closed: incomplete retirement does not bind it;
        # connecting later is not a substitute for a fresh verified QR identity.
        service.bridge.bind_qq_qr_owner.assert_not_awaited()
        assert "user_openid" not in config
        service.bridge.bind_plugin_platform.side_effect = bind
        await service.start()
        await until(lambda: service.state == "connected")
        assert events == [
            ("bind", PLUGIN_ID, PLATFORM, {"enabled": False, "retire_inbound": True}, True),
            ("bind", PLUGIN_ID, PLATFORM, {}, False),
            ("connect", "987654", False),
        ]
        assert (await service.store.get())["account_switch_pending"] is False
        assert (await service.snapshot())["owner_binding_required"] is True
        service.bridge.bind_qq_qr_owner.assert_not_awaited()
        await service.stop()
        fresh = await service.qr_start(revision=(await service.store.get())["revision"])
        rebound = await service.qr_poll(session_id=fresh["session_id"])
        assert rebound["owner_binding"] == "bound"
        assert rebound["status"]["owner_binding_required"] is False
        assert (await service.store.get())["qr_owner_binding_pending"] is False
    finally:
        await service.close()

@pytest.mark.parametrize("restart", [False, True])
async def test_bound_qr_marker_write_failure_retries_without_rescan(tmp_path, monkeypatch, restart):
    from unittest.mock import AsyncMock
    from app.agent_server.platforms.builtin_qq import BuiltinQQ
    service = await configured(tmp_path)
    mock_qr(service)
    qr = await service.qr_start(revision=1)
    update = service.store.update
    async def fail_clear(changes, revision):
        if changes.get('qr_owner_binding_pending') is False:
            raise OSError('private write error')
        return await update(changes, revision)
    monkeypatch.setattr(service.store, 'update', fail_clear)
    result = await service.qr_poll(session_id=qr['session_id'])
    assert result['state'] == 'partial' and result['owner_binding'] == 'bound'
    assert result['owner_binding_cleanup_pending'] and not result['rescan_required']
    assert 'qr-owner' not in json.dumps(result) and 'private write error' not in json.dumps(result)
    assert service.qr_login.session is None
    service.bridge.qq_qr_owner_binding_confirmed = AsyncMock(return_value=True)
    original_bridge = service.bridge
    if restart:
        await service.close()
        service = BuiltinQQ(lambda: tmp_path, original_bridge, factory=Connection)
    else:
        monkeypatch.setattr(service.store, 'update', update)
    try:
        state = await service.start()
        assert not state['owner_binding_required']
        assert (await service.store.get())['qr_owner_binding_candidate_hash'] == ''
        original_bridge.qq_qr_owner_binding_confirmed.assert_awaited_once_with(hashlib.sha256(b'qq_official:qr-owner').hexdigest())
        original_bridge.bind_qq_qr_owner.assert_awaited_once_with('qr-owner')
    finally:
        await service.close()


async def test_saved_qr_candidate_does_not_rebind_revoked_owner(tmp_path):
    service = await configured(tmp_path)
    await service.store.update({'qr_owner_binding_pending': True,
                                'qr_owner_binding_candidate_hash': 'revoked'}, 1)
    try:
        state = await service.start()
        assert state['owner_binding_required']
        service.bridge.qq_qr_owner_binding_confirmed.assert_awaited_once_with('revoked')
        service.bridge.bind_qq_qr_owner.assert_not_awaited()
    finally:
        await service.close()


@pytest.mark.parametrize("switching", [False, True])
async def test_manual_configuration_notifies_final_revision(tmp_path, switching):
    from unittest.mock import Mock
    service = await configured(tmp_path)
    changed = Mock()
    unsubscribe = service.subscribe_changes(changed)
    async def retire(*args, **kwargs):
        assert changed.call_count == 1
        assert (await service.snapshot())["config"]["revision"] == 2
    service.bridge.bind_plugin_platform.side_effect = retire
    try:
        result = await service.configure(app_id="654321" if switching else "123456",
            client_secret="new-secret", sandbox=True, revision=1)
        assert result["config"]["revision"] == (3 if switching else 2)
        assert changed.call_count == (2 if switching else 1)
    finally:
        unsubscribe()
        await service.close()


async def test_bound_qr_cleanup_write_failure_does_not_block_start(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    service = await configured(tmp_path)
    await service.store.update({"qr_owner_binding_pending": True,
        "qr_owner_binding_candidate_hash": "confirmed"}, 1)
    service.bridge.qq_qr_owner_binding_confirmed = AsyncMock(return_value=True)
    original = service.store.update
    async def fail_clear(changes, revision):
        if changes.get("qr_owner_binding_pending") is False:
            raise OSError("read-only directory")
        return await original(changes, revision)
    monkeypatch.setattr(service.store, "update", fail_clear)
    try:
        state = await service.start()
        await until(lambda: service.state == "connected")
        assert state["owner_binding_required"]
        assert (await service.store.get())["qr_owner_binding_candidate_hash"] == "confirmed"
        service.bridge.bind_qq_qr_owner.assert_not_awaited()
        await service.stop()
        monkeypatch.setattr(service.store, "update", original)
        assert not (await service.start())["owner_binding_required"]
    finally:
        await service.close()
