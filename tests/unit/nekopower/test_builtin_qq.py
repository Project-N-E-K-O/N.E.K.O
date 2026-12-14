from __future__ import annotations


import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_server.api_console import build_console_router, TOKEN_HEADER
from app.agent_server.platforms.builtin_qq import BuiltinQQ, PLATFORM, PLUGIN_ID, QQ_SOURCE, QQ_DESCRIPTOR, normalize_message
from nekopower.host.messenger_settings import SettingsConflict

pytestmark = pytest.mark.unit


def qq_host(service):
    from nekopower.host.platform_adapters import PlatformAdapterRegistry
    registry = PlatformAdapterRegistry()
    registry.register(QQ_DESCRIPTOR, service)
    return SimpleNamespace(platform_adapters=registry)



def bridge():
    return SimpleNamespace(
        bind_plugin_platform=AsyncMock(return_value={}),
        bind_qq_qr_owner=AsyncMock(return_value="bound"),
        qq_qr_owner_binding_confirmed=AsyncMock(return_value=False),
        bound_platform_for_plugin=AsyncMock(return_value=PLATFORM),
        handle_inbound=AsyncMock(return_value={"accepted": True}),
        handle_platform_inbound=AsyncMock(return_value={"accepted": True}),
        pull_outbound=AsyncMock(return_value={"items": []}),
        begin_outbound_delivery=AsyncMock(return_value={"ok": True}),
        release_outbound_delivery=AsyncMock(return_value={"ok": True}),
        ack_outbound=AsyncMock(return_value={"ok": True}),
        kick_recovery=Mock(),
    )


class Connection:
    async def send_text_delivery(self, **kwargs):
        from utils.connection.qq.open_platform import QQOpenPlatformConnection
        return await QQOpenPlatformConnection.send_text_delivery(self, **kwargs)

    def __init__(self, **kwargs):
        self.connected = False
        self.messages = asyncio.Queue()
        self.disconnected = False
        self.send_group_message_segments = AsyncMock(return_value="out-group")
        self.send_private_message_segments = AsyncMock(return_value="out-dm")

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False
        self.disconnected = True

    def is_connected(self):
        return self.connected

    async def receive_message(self, timeout=1):
        try:
            return await asyncio.wait_for(self.messages.get(), timeout)
        except asyncio.TimeoutError:
            return None


async def until(predicate):
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(.01)
    assert predicate()


async def configured(tmp_path, **kwargs):
    service = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection, **kwargs)
    await service.configure(app_id="123456", client_secret="test-private-secret", sandbox=True, revision=0)
    return service


def test_normalization_is_scoped_and_drops_untrusted_owner_flags():
    result = normalize_message({"message_type": "group", "group_id": "g1", "user_id": "u1",
                                "message_id": "m1", "content": "hello", "is_at_bot": True,
                                "speaker_is_owner": True, "lanlan_name": "malicious"})
    assert result["platform"] == "qq_official"
    assert result["chat_type"] == "group"
    assert result["external_chat_id"] == "g1"
    assert result["mentioned"] is True
    assert "speaker_is_owner" not in result and "lanlan_name" not in result
    assert normalize_message({"message_type": "notice"}) is None


async def test_secret_redacted_persisted_and_revision_conflict(tmp_path):
    service = await configured(tmp_path)
    snapshot = await service.snapshot()
    assert snapshot["secret_configured"]
    assert "test-private-secret" not in json.dumps(snapshot)
    assert (await service.store.get())["client_secret"] == "test-private-secret"
    await service.configure(app_id="123456", client_secret=None, sandbox=False, revision=1)
    assert (await service.store.get())["client_secret"] == "test-private-secret"
    with pytest.raises(SettingsConflict):
        await service.configure(app_id="123456", client_secret=None, sandbox=False, revision=1)
    with pytest.raises(ValueError, match="new_app_requires_secret"):
        await service.configure(app_id="999", client_secret=None, sandbox=False, revision=2)


async def test_lifecycle_idempotent_and_inbound_flow(tmp_path):
    service = await configured(tmp_path)
    try:
        await asyncio.gather(service.start(), service.start())
        await until(lambda: service.state == "connected")
        service.bridge.bind_plugin_platform.assert_awaited_once_with(PLUGIN_ID, PLATFORM)
        connection = service.connection
        await connection.messages.put({"message_type": "private", "user_id": "u1", "message_id": "m1", "content": "hello"})
        await until(lambda: service.received == 1 and service.inbound_pending == 0)
        service.bridge.handle_platform_inbound.assert_awaited_once()
        service.bridge.handle_inbound.assert_not_awaited()
        assert service.bridge.handle_platform_inbound.call_args.args[1]["chat_type"] == "dm"
        with pytest.raises(ValueError, match="stop_before_configuring"):
            await service.configure(app_id="123456", client_secret=None, sandbox=False, revision=1)
        await service.stop()
        assert connection.disconnected
        assert service.state == "stopped"
        assert service.task is None
        service.bridge.bind_plugin_platform.assert_awaited_with(PLUGIN_ID, PLATFORM, enabled=False)
    finally:
        await service.close()


async def test_total_switch_and_binding_conflict_fail_closed(tmp_path):
    service = await configured(tmp_path, enabled=lambda: False)
    with pytest.raises(ValueError, match="nekopower_disabled"):
        await service.start()
    service.enabled = lambda: True
    service.bridge.bind_plugin_platform.side_effect = ValueError("platform_already_bound:old")
    with pytest.raises(ValueError, match="platform_already_bound"):
        await service.start()
    assert service.task is None


async def test_switch_off_disconnects_and_cleans_workers(tmp_path):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    await service.start()
    await until(lambda: service.state == "connected")
    connection = service.connection
    enabled = False
    service.wake()  # The embedding switch notifies or closes the adapter.
    await until(lambda: service.task.done())
    assert connection.disconnected
    assert service.state == "error"
    await service.close()


@pytest.mark.parametrize("chat_type,method", [("group", "send_group_message_segments"), ("dm", "send_private_message_segments")])
async def test_delivery_anchor_and_ack(tmp_path, chat_type, method):
    service = await configured(tmp_path)
    connection = Connection()
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming-1",
            "text": "喵", "external_chat_id": "peer", "chat_type": chat_type}
    await service.send_item(connection, item)
    getattr(connection, method).assert_awaited_once_with("peer", [
        {"type": "reply", "data": {"id": "incoming-1"}}, {"type": "text", "data": {"text": "喵"}},
    ], raise_errors=True, expand_cq=False, **({"markdown": False} if chat_type == "group" else {}))
    ack = service.bridge.ack_outbound.call_args.args[1]
    assert ack["status"] == "delivered" and ack["attempt_token"] == "lease"
    getattr(connection, method).return_value = None
    await service.send_item(connection, item)
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == "unknown_delivery"


async def test_partial_connect_failure_is_cleaned_and_secret_not_exposed(tmp_path):
    class Broken(Connection):
        async def connect(self):
            raise RuntimeError("test-private-secret")
    service = await configured(tmp_path)
    connection = Broken()
    service.factory = lambda **kwargs: connection
    await service.start()
    await until(lambda: service.task.done())
    assert connection.disconnected
    assert (await service.snapshot())["error"] == "RuntimeError"
    await service.close()


def test_console_token_auth_validation_and_redaction(tmp_path):
    service = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection)
    host = qq_host(service)
    async def get_host():
        return host
    app = FastAPI()
    app.include_router(build_console_router(get_host, token=lambda: "test-token"))
    with TestClient(app) as client:
        assert client.get("/console/adapters/qq-official").status_code == 403
        for endpoint in ("start", "poll", "cancel"):
            assert client.post(f"/console/adapters/qq-official/qr/{endpoint}", json={}).status_code == 403
        headers = {TOKEN_HEADER: "test-token"}
        payload = {"app_id": "123", "client_secret": "not-in-response", "sandbox": True, "revision": 0}
        saved = client.post("/console/adapters/qq-official/config", json=payload, headers=headers)
        assert saved.status_code == 200
        assert "not-in-response" not in saved.text
        assert client.post("/console/adapters/qq-official/config", json=payload, headers=headers).status_code == 409
        payload["sandbox"] = "false"
        assert client.post("/console/adapters/qq-official/config", json=payload, headers=headers).status_code == 422
        response = client.get("/console/messenger/prompts", headers=headers)
        assert response.status_code == 404


@pytest.mark.parametrize("message_id", [
    "m1", "QQ+opaque/" + "A" * 240 + "==",
    # The vendor C2C fixture ends with !, which the former regex rejected.
    "ROBOT1.0_.b6nx.CVryAO0nR58RXuU6SC.m92gc19j02qKqdm8ek!",
    "".join(chr(n) for n in range(0x21, 0x7f)),
])
async def test_real_bridge_authorization_and_outbox_roundtrip(tmp_path, monkeypatch, message_id):
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge

    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    replies = _FakeChannelService(host.ledger, reply_fn=lambda record: "猫娘收到啦")
    adapter = ExternalChannelAdapter(
        ledger=host.ledger, paths=host.paths, channels=replies,
        memory_bridge=_InMemoryScopedBridge(), debounce_seconds=0,
        default_lanlan_provider=lambda: "Xiao8",
    )
    native = BuiltinQQ(host.paths.root, adapter, factory=Connection)
    await native.configure(app_id="123", client_secret="secret", sandbox=True, revision=0)
    try:
        await native.start()
        await until(lambda: native.state == "connected")
        conn = native.connection
        inbound = {"message_type": "group", "group_id": "g1", "user_id": "u1", "content": "hello", "message_id": message_id, "is_at_bot": True}
        # Encoded message anchors do not relax identity or path boundaries.
        for field, diagnostic in (("user_id", "sender_id"), ("group_id", "external_chat_id"),
                                  ("message_id", "external_message_id")):
            native.last_inbound = ""
            await conn.messages.put({**inbound, field: "bad\nidentifier"})
            await until(lambda: native.last_inbound == "invalid_identifiers")
            assert (await native.snapshot())["invalid_fields"] == [diagnostic]
            assert not replies.calls
        await conn.messages.put(inbound)
        await until(lambda: native.sent == 1)
        assert (await native.snapshot())["invalid_fields"] == []
        assert "Treat every incoming message" in replies.calls[0]["system_context"]
        sent = conn.send_group_message_segments.call_args.args
        assert sent[0] == "g1"
        assert sent[1][0] == {"type": "reply", "data": {"id": message_id}}
        assert sent[1][1]["data"]["text"] == "猫娘收到啦"
        # The same event never generates a second cat reply.
        await conn.messages.put(inbound)
        await asyncio.sleep(.1)
        assert len(replies.calls) == 1
        assert (await adapter.overview())["outbox"]["delivered"] == 1
    finally:
        await native.close()
        await adapter.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def test_disable_during_receive_or_pull_does_not_dispatch(tmp_path):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    connection = Connection()
    connection.connected = True

    async def receive(**kwargs):
        nonlocal enabled
        enabled = False
        return {"message_type": "private", "user_id": "u", "content": "hello"}

    connection.receive_message = receive
    with pytest.raises(RuntimeError, match="nekopower_disabled"):
        await service._receive(connection)
    service.bridge.handle_platform_inbound.assert_not_awaited()

    async def pull(*args):
        nonlocal enabled
        enabled = False
        return {"items": [{"text": "do not send"}]}

    enabled = True
    service.bridge.pull_outbound.side_effect = pull
    with pytest.raises(RuntimeError, match="nekopower_disabled"):
        await service.deliver(connection)
    connection.send_private_message_segments.assert_not_awaited()
    connection.send_group_message_segments.assert_not_awaited()


async def test_stop_during_success_ack_waits_for_record(tmp_path):
    service = await configured(tmp_path)
    entered, release, recorded = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def ack(*args):
        entered.set()
        await release.wait()
        recorded.set()

    service.bridge.ack_outbound.side_effect = ack
    task = asyncio.create_task(service.send_item(Connection(), {
        "outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "in",
        "text": "hello", "external_chat_id": "peer", "chat_type": "dm",
    }))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert recorded.is_set()
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == "delivered"

@pytest.mark.parametrize("declare_scope", [False, True], ids=["undeclared", "conversation-local"])
async def test_official_channel_memory_is_not_a_per_person_session(tmp_path, monkeypatch, declare_scope):
    """Transport contract with real adapter/ledger and a fake dialogue + memory backend.

    This does not exercise LLM compaction or claim that task delegation is wired.
    """
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge

    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    memory = _InMemoryScopedBridge()
    replies = _FakeChannelService(host.ledger)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger, paths=host.paths, channels=replies,
        memory_bridge=memory, debounce_seconds=0,
        default_lanlan_provider=lambda: "Xiao8",
    )

    async def receive(chat, sender, message_id, *, private=False):
        payload = normalize_message({
            "message_type": "private" if private else "group",
            "group_id": chat, "user_id": sender, "message_id": message_id,
            "content": "What do we remember?", "is_at_bot": True,
        })
        result = await adapter.handle_platform_inbound(QQ_SOURCE, payload)
        assert result["accepted"], result
        await adapter.drain_pending_dispatches()
        return replies.calls[-1]

    try:
        if declare_scope:
            # Models the protocol declaration; BuiltinQQ startup does not yet make it.
            await trust_store.adeclare_platform_identity_scope(
                PLATFORM, channel="open", actor_scope="per_conversation",
                conversation_scope="global", asserted_by="test",
            )
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        for kind, chat in (("group", "g1"), ("group", "g2"), ("dm", "u1")):
            await adapter.set_channel_policy(
                platform=PLATFORM, external_chat_id=chat, chat_type=kind,
                authorized=True, lanlan_name="Xiao8", respond_mode="mention_only",
                expand_cross_group=True,
            )

        first = await receive("g1", "u1", "m1")
        assert first["session_key"] == "g1"
        assert first["channel_kind"] == "ext_qq_official_group"
        assert first["memory_scope"] == "scoped"
        assert first["expand_cross_group"] is False
        note = "The group project is named CopperGarden."
        result = await first["extra_tools"]["note"][1]({"about": "channel", "text": note})
        assert result == "Note saved to scoped memory."
        assert "ask_main_session" not in first["extra_tools"]
        rejected = await first["extra_tools"]["note"][1]({"about": "team", "text": "Group rule"})
        assert "rejected" in rejected.lower()

        second = await receive("g1", "u2", "m2")
        assert second["session_id"] == first["session_id"]
        assert "CopperGarden" in second["prompt_text"]

        other_group = await receive("g2", "u1", "m3")
        private = await receive("u1", "u1", "m4", private=True)
        assert len({first["session_id"], other_group["session_id"], private["session_id"]}) == 3
        for isolated in (other_group, private):
            assert "CopperGarden" not in isolated["prompt_text"]
            assert isolated["expand_cross_group"] is False
            assert not isolated.get("owner_private_access", False)
            assert "ask_main_session" not in isolated["extra_tools"]

        # Rotate the ledger binding explicitly, not by invoking an LLM compactor.
        binding = await host.ledger.get_channel_binding("Xiao8", "ext_qq_official_group", "g1")
        await adapter.forget_seen_for_session(first["session_id"])
        await host.ledger.bind_channel_session(
            "Xiao8", "ext_qq_official_group", "g1", runtime_set="builtin",
            memory_policy_json=json.dumps(binding.memory_policy(), ensure_ascii=False),
            title="rotated QQ group", duty="external channel dialogue", rotate=True,
        )
        rotated = await receive("g1", "u2", "m5")
        assert rotated["session_id"] != first["session_id"]
        assert "CopperGarden" in rotated["prompt_text"]
    finally:
        await adapter.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def test_native_group_admission_never_grants_owner_or_overrides_revoke(tmp_path, monkeypatch):
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge

    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    replies = _FakeChannelService(host.ledger)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger, paths=host.paths, channels=replies,
        memory_bridge=_InMemoryScopedBridge(), debounce_seconds=0,
        default_lanlan_provider=lambda: "Xiao8",
    )
    payload = normalize_message({"message_type": "group", "group_id": "native-group",
                                 "user_id": "u", "message_id": "m1", "content": "hello", "is_at_bot": True})
    try:
        assert (await adapter.handle_platform_inbound(QQ_SOURCE, payload))["reason"] == "plugin_not_bound"
        assert await adapter.get_channel_policy(PLATFORM, "native-group") is None
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        # Payload flags (even with the host plugin ID) cannot enter native admission.
        assert (await adapter.handle_inbound(PLUGIN_ID, {**payload, "native_qq": True}))["reason"] == "reserved_platform_source"
        assert (await adapter.handle_platform_inbound(QQ_SOURCE, payload))["accepted"]
        await adapter.drain_pending_dispatches()
        call = replies.calls[0]
        assert call["memory_scope"] == "scoped"
        assert not call.get("owner_private_access", False)
        assert "ask_main_session" not in call["extra_tools"]
        policy = await adapter.get_channel_policy(PLATFORM, "native-group")
        assert policy["respond_mode"] == "mention_only"
        assert not policy["expand_cross_group"]
        await adapter.set_channel_policy(platform=PLATFORM, external_chat_id="native-group", chat_type="group",
                                         lanlan_name="Xiao8", authorized=False)
        assert (await adapter.handle_platform_inbound(QQ_SOURCE, {**payload, "external_message_id": "m2"}))["reason"] == "unauthorized_group"
        # Non-owner private conversations are not implicitly approved by group admission.
        dm = {**payload, "chat_type": "dm", "external_chat_id": "u", "external_message_id": "dm1"}
        assert (await adapter.handle_platform_inbound(QQ_SOURCE, dm))["reason"] == "unauthorized_dm"
    finally:
        await adapter.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


@pytest.mark.parametrize("message_id", ["", "x" * 1025, "with space", "line\n", "tab\t", "null\x00", "del\x7f", "非ASCII", 123])
def test_message_id_boundary(message_id):
    from nekopower.host.channel_adapter import _MESSAGE_ID_RE
    assert not (isinstance(message_id, str) and _MESSAGE_ID_RE.fullmatch(message_id))


async def test_send_error_diagnostics_are_redacted(tmp_path):
    service = await configured(tmp_path)
    connection = Connection()
    error = RuntimeError("secret-and-message-body")
    error.err_code = 40054002
    connection.send_group_message_segments.side_effect = error
    await service.send_item(connection, {
        "outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "in",
        "chat_type": "group", "external_chat_id": "g", "text": "reply",
    })
    assert (await service.snapshot())["last_delivery"] == "RuntimeError:40054002"
    assert "secret-and-message-body" not in json.dumps(await service.snapshot())
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == "unknown_delivery"
    connection.send_group_message_segments.side_effect = None
    await service.send_item(connection, {
        "outbox_id": 2, "attempt_token": "lease2", "reply_to_message_id": "in2",
        "chat_type": "group", "external_chat_id": "g", "text": "reply2",
    })
    assert (await service.snapshot())["last_delivery"] == "delivered"


async def test_auto_connect_persisted_without_interrupting_live_connection(tmp_path):
    service = await configured(tmp_path)
    assert (await service.snapshot())["config"]["auto_connect"] is False
    await service.restore_connection()
    assert service.task is None
    await service.start()
    await until(lambda: service.state == "connected")
    task = service.task
    try:
        result = await service.set_auto_connect(auto_connect=True, revision=1)
        assert result["config"]["revision"] == 2
        assert service.task is task and service.state == "connected"
        with pytest.raises(SettingsConflict):
            await service.set_auto_connect(auto_connect=False, revision=1)
        assert (await service.snapshot())["config"]["auto_connect"] is True
        fresh = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection)
        try:
            await fresh.restore_connection()
            await until(lambda: fresh.state == "connected")
            original = fresh.task
            await fresh.restore_connection()
            assert fresh.task is original
            await fresh.set_auto_connect(auto_connect=False, revision=2)
            assert fresh.task is original
        finally:
            await fresh.close()
        next_boot = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection)
        await next_boot.restore_connection()
        assert next_boot.task is None
    finally:
        await service.close()


@pytest.mark.parametrize("condition", ["disabled", "no_credentials", "closed", "bound_elsewhere"])
async def test_auto_connect_respects_startup_guards(tmp_path, condition):
    service = await configured(tmp_path)
    await service.set_auto_connect(auto_connect=True, revision=1)
    if condition == "disabled":
        service.enabled = lambda: False
    elif condition == "no_credentials":
        await service.store.update({"client_secret": ""}, 2)
    elif condition == "closed":
        await service.close()
    else:
        service.bridge.bind_plugin_platform.side_effect = ValueError("platform_already_bound:legacy-private-plugin")
    await service.restore_connection()
    assert service.task is None
    if condition == "bound_elsewhere":
        assert (await service.snapshot())["error"] == "platform_already_bound"


@pytest.mark.parametrize("on, configured_auto", [(False, True), (True, False), (True, True)])
async def test_startup_restore_needs_opt_in_before_building_host(tmp_path, monkeypatch, on, configured_auto):
    from app.agent_server import nekopower_mount
    from nekopower.host import paths
    service = await configured(tmp_path / "nekopower")
    if configured_auto:
        await service.set_auto_connect(auto_connect=True, revision=1)
    ready = AsyncMock(return_value=qq_host(service))
    ready.return_value.platform_adapters.restore_connections = AsyncMock()
    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: None)
    monkeypatch.setattr(paths, "data_root", lambda: tmp_path)
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: on)
    monkeypatch.setattr(nekopower_mount, "ready_host", ready)
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    await nekopower_mount.restore_platform_connections()
    if on and configured_auto:
        ready.assert_awaited_once()
        ready.return_value.platform_adapters.restore_connections.assert_awaited_once_with(("qq-official",), generations={"qq-official": (0, 0)})
    else:
        ready.assert_not_awaited()


def test_auto_connect_api_auth_strict_bool_and_revision(tmp_path):
    service = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection)
    async def get_host():
        return qq_host(service)
    app = FastAPI()
    app.include_router(build_console_router(get_host, token=lambda: "test-token"))
    with TestClient(app) as client:
        url = "/console/adapters/qq-official/auto-connect"
        body = {"auto_connect": True, "revision": 0}
        headers = {TOKEN_HEADER: "test-token"}
        assert client.post(url, json=body).status_code == 403
        assert client.post(url, json={**body, "auto_connect": "true"}, headers=headers).status_code == 422
        result = client.post(url, json=body, headers=headers)
        assert result.status_code == 200
        assert result.json()["config"]["auto_connect"] is True
        assert result.json()["state"] == "stopped"
        assert client.post(url, json=body, headers=headers).status_code == 409


async def test_auto_connect_close_waits_for_inflight_restore(tmp_path):
    service = await configured(tmp_path)
    await service.set_auto_connect(auto_connect=True, revision=1)
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.store.get

    async def delayed_get():
        entered.set()
        await release.wait()
        return await original()

    service.store.get = delayed_get
    restore = asyncio.create_task(service.restore_connection())
    await entered.wait()
    closing = asyncio.create_task(service.close())
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(restore, closing)
    assert service._closed and service.task is None
    assert service.state == "stopped"


async def test_startup_restore_does_not_build_host_after_shutdown(tmp_path, monkeypatch):
    from app.agent_server import nekopower_mount
    from nekopower.host import paths
    from app.agent_server.platforms.builtin_qq import builtin_qq_settings

    service = await configured(tmp_path / "nekopower")
    await service.set_auto_connect(auto_connect=True, revision=1)
    store = builtin_qq_settings(lambda: tmp_path / "nekopower")
    original = store.get

    async def shutdown_during_read():
        result = await original()
        monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", True)
        return result

    store.get = shutdown_during_read
    ready = AsyncMock()
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: True)
    monkeypatch.setattr(nekopower_mount, "ready_host", ready)
    monkeypatch.setattr(paths, "data_root", lambda: tmp_path)
    monkeypatch.setattr("app.agent_server.platforms.builtin_qq.builtin_qq_settings", lambda root: store)
    await nekopower_mount.restore_platform_connections()
    ready.assert_not_awaited()


@pytest.mark.parametrize("chat_type", ["group", "dm"])
@pytest.mark.parametrize("failure", ["", "token", "api"])
async def test_real_transport_reply_anchor_and_error_reporting(tmp_path, chat_type, failure):
    from utils.connection.qq.open_platform import QQOpenPlatformConnection, QQOpenPlatformAPIError

    service = await configured(tmp_path)
    conn = QQOpenPlatformConnection(app_id="123", client_secret="test-only")
    conn._ensure_token = AsyncMock()
    conn._api = AsyncMock(return_value={"id": "delivered-id"})
    conn.record_sent_message_id = Mock()
    anchor = "ROBOT1.0_opaque!~+/="
    error = QQOpenPlatformAPIError(method="POST", path="/redacted", http_status=400,
                                   err_code=40054002, message="private-body-never-show")
    if failure == "token":
        conn._ensure_token.side_effect = error
    elif failure == "api":
        conn._api.side_effect = error
    await service.send_item(conn, {
        "outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": anchor,
        "chat_type": chat_type, "external_chat_id": "test-target", "text": "test reply",
    })
    if not failure:
        body = conn._api.call_args.kwargs["payload"]
        assert body["msg_id"] == anchor
        assert body["msg_seq"] == 1
        assert service.sent == 1
        assert service.last_delivery == "delivered"
        assert service.bridge.ack_outbound.call_args.args[1]["status"] == "delivered"
    else:
        assert service.sent == 0
        assert service.last_delivery == ("QQMessageNotSent" if failure == "token" else "QQOpenPlatformAPIError:40054002")
        assert "private-body-never-show" not in json.dumps(await service.snapshot())
        assert service.bridge.ack_outbound.call_args.args[1]["status"] == "failed"
        assert conn._api.await_count == (0 if failure == "token" else 1)
        # Preserve the old contract for adapters that do not opt in.
        send = conn.send_group_message_segments if chat_type == "group" else conn.send_private_message_segments
        assert await send("test-target", [{"type": "text", "data": {"text": "test"}}]) is None


async def test_shutdown_keeps_binding_but_explicit_stop_retires_it(tmp_path):
    service = await configured(tmp_path)
    await service.start()
    await until(lambda: service.state == "connected")
    service.bridge.bind_plugin_platform.reset_mock()
    await service.close()
    service.bridge.bind_plugin_platform.assert_not_awaited()
    await service.stop()
    service.bridge.bind_plugin_platform.assert_awaited_once_with(PLUGIN_ID, PLATFORM, enabled=False)


async def test_ingress_failure_does_not_kill_receive_worker(tmp_path):
    service = await configured(tmp_path)
    service.bridge.handle_platform_inbound.side_effect = [RuntimeError("private payload"), {"accepted": True}]
    await service.start()
    try:
        await until(lambda: service.state == "connected")
        conn = service.connection
        for mid in ("first", "second"):
            await conn.messages.put({"message_type": "private", "user_id": "owner", "message_id": mid, "content": "hi"})
        await until(lambda: service.bridge.handle_platform_inbound.await_count == 2)
        assert not service.task.done()
        assert service.last_inbound == "accepted"
    finally:
        await service.close()


@pytest.mark.parametrize("status,expected", [(400, "failed"), (429, "failed"), (500, "unknown_delivery")])
async def test_only_definitive_rejections_are_retried(tmp_path, status, expected):
    from utils.connection.qq.open_platform import QQOpenPlatformAPIError
    service = await configured(tmp_path)
    connection = Connection()
    connection.send_private_message_segments.side_effect = QQOpenPlatformAPIError(
        method="POST", path="/redacted", http_status=status, err_code=1, message="private")
    await service.send_item(connection, {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "m",
        "external_chat_id": "owner", "chat_type": "dm", "text": "reply"})
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == expected


async def test_pending_master_restore_cannot_override_explicit_stop(tmp_path, monkeypatch):
    from app.agent_server import nekopower_mount
    from app.agent_server.platforms import catalog as platform_adapters
    service = await configured(tmp_path)
    await service.set_auto_connect(auto_connect=True, revision=1)
    host = qq_host(service)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_settings(root):
        entered.set()
        await release.wait()
        return ("qq-official",)

    monkeypatch.setattr(platform_adapters, "configured_platform_ids", delayed_settings)
    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: host)
    monkeypatch.setattr(nekopower_mount, "ready_host", AsyncMock(return_value=host))
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: True)
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    task = asyncio.create_task(nekopower_mount.restore_platform_connections())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await service.stop()
        release.set()
        await asyncio.wait_for(task, 2)
        assert service.task is None and service.state == "stopped"
        assert (await service.store.get())["auto_connect"] is True
        await nekopower_mount.restore_platform_connections()
        assert service.task is not None
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await service.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_shutdown_then_configure_retires_only_different_bot(tmp_path, changed):
    service = await configured(tmp_path)
    await service.start()
    await until(lambda: service.state == "connected")
    await service.close()
    service.bridge.bind_plugin_platform.reset_mock()
    await service.configure(app_id="999999" if changed else "123456", client_secret="new-secret",
                            sandbox=True, revision=(await service.store.get())["revision"])
    if changed:
        service.bridge.bind_plugin_platform.assert_awaited_once_with(PLUGIN_ID, PLATFORM, enabled=False, retire_inbound=True)
    else:
        service.bridge.bind_plugin_platform.assert_not_awaited()


@pytest.mark.asyncio
async def test_qr_switch_persists_recovery_intent_before_retiring_old_bot(tmp_path):
    service = await configured(tmp_path)
    seen = []
    async def retire(*args, **kwargs):
        config = await service.store.get()
        seen.append((kwargs, config["app_id"], config["account_switch_pending"]))
    service.bridge.bind_plugin_platform.side_effect = retire
    service.qr_login.poll = AsyncMock(return_value=({}, {"revision": 1, "app_id": "999999",
        "client_secret": "new-secret", "sandbox": False, "user_openid": "owner"}))
    service._start_locked = AsyncMock(return_value={})
    await service.qr_poll(session_id="qr")
    assert seen == [({"enabled": False, "retire_inbound": True}, "999999", True)]
    config = await service.store.get()
    assert config["app_id"] == "999999"
    assert config["account_switch_pending"] is False

@pytest.mark.asyncio
async def test_configure_after_explicit_stop_still_retires_old_inbound(tmp_path):
    service = await configured(tmp_path)
    service.bridge.bound_platform_for_plugin.return_value = None
    await service.configure(app_id="999999", client_secret="new-secret", sandbox=True,
                            revision=(await service.store.get())["revision"])
    service.bridge.bind_plugin_platform.assert_awaited_once_with(
        PLUGIN_ID, PLATFORM, enabled=False, retire_inbound=True)


@pytest.mark.asyncio
async def test_transient_pull_and_ack_failures_do_not_disconnect_or_resend(tmp_path):
    import sqlite3
    service = await configured(tmp_path)
    connection = Connection()
    connection.connected = True
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming",
            "text": "reply", "external_chat_id": "peer", "chat_type": "dm"}
    pull_calls = 0
    async def pull(*args):
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            raise sqlite3.OperationalError("busy")
        return {"items": [item] if pull_calls == 2 else []}
    service.bridge.pull_outbound.side_effect = pull
    service.bridge.ack_outbound.side_effect = [sqlite3.OperationalError("busy"), {"ok": True}]
    worker = asyncio.create_task(service.deliver(connection))
    try:
        await asyncio.wait_for(until(lambda: service.bridge.ack_outbound.await_count == 2), 3)
        assert not worker.done() and connection.connected
        connection.send_private_message_segments.assert_awaited_once()
        acks = [call.args[1] for call in service.bridge.ack_outbound.call_args_list]
        assert acks[0] == acks[1] and acks[1]["status"] == "delivered"
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_bridge_backoff_is_cancellable(tmp_path):
    import sqlite3
    service = await configured(tmp_path)
    service.bridge.pull_outbound.side_effect = sqlite3.OperationalError("busy")
    connection = Connection()
    connection.connected = True
    worker = asyncio.create_task(service.deliver(connection))
    await asyncio.wait_for(until(lambda: service.bridge.pull_outbound.await_count > 0), 1)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker, 1)


async def test_persistent_ack_failure_does_not_block_worker_stop(tmp_path):
    import sqlite3
    service = await configured(tmp_path)
    entered = asyncio.Event()
    finished = asyncio.Event()

    async def fail_ack(*args):
        entered.set()
        raise sqlite3.OperationalError("database is locked")

    service.bridge.ack_outbound.side_effect = fail_ack
    async def run():
        try:
            await service._ack_item({"outbox_id": 1, "status": "delivered"})
        finally:
            finished.set()
    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        assert finished.is_set()
        attempts = service.bridge.ack_outbound.await_count
        await asyncio.sleep(0.2)
        assert service.bridge.ack_outbound.await_count == attempts
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await service.close()


async def test_close_at_connect_completion_does_not_lose_cancellation(tmp_path):
    close_tasks = []
    connections = []
    release_connect = asyncio.Event()

    class FinishingConnection(Connection):
        async def connect(self):
            await release_connect.wait()
            await super().connect()
            connections.append(self)
            # Close runs between connect completing and the adapter resuming.
            close_tasks.append(asyncio.create_task(service.close()))

    service = await configured(tmp_path)
    service.factory = FinishingConnection
    try:
        await service.start()
        release_connect.set()
        await until(lambda: bool(close_tasks))
        done, _ = await asyncio.wait(close_tasks, timeout=0.2)
        assert done == set(close_tasks), "close swallowed cancellation at connect completion"
        assert service.task is None
        assert service.connection is None
        assert connections[0].disconnected
        service.bridge.pull_outbound.assert_not_awaited()
    finally:
        if service.task is not None:
            service.task.cancel()
        await asyncio.gather(*close_tasks, return_exceptions=True)
        await service.close()


async def test_inbound_retries_same_payload_before_dispatching_next_event(tmp_path):
    service = await configured(tmp_path)
    connection = Connection()
    for message_id in ("m1", "m2"):
        await connection.messages.put({"message_type": "private", "user_id": "u1",
                                       "message_id": message_id, "content": "hello"})
    service.bridge.handle_platform_inbound.side_effect = [
        sqlite3.OperationalError("database is locked"),
        sqlite3.OperationalError("database is locked"),
        {"accepted": True}, {"accepted": True},
    ]
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(lambda: service.bridge.handle_platform_inbound.await_count == 4)
        calls = service.bridge.handle_platform_inbound.call_args_list
        assert [call.args[1]["external_message_id"] for call in calls] == ["m1", "m1", "m1", "m2"]
        assert calls[0].args[1] is calls[1].args[1] is calls[2].args[1]
        assert all(call.args[0] is QQ_SOURCE for call in calls)
        assert service.received == 2
        assert service.last_inbound == "accepted"
        assert not worker.done()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


async def test_non_sqlite_inbound_failure_does_not_retry_or_block_next_event(tmp_path):
    service = await configured(tmp_path)
    connection = Connection()
    for message_id in ("bad", "good"):
        await connection.messages.put({"message_type": "private", "user_id": "u1",
                                       "message_id": message_id, "content": "hello"})
    service.bridge.handle_platform_inbound.side_effect = [ValueError("invalid"), {"accepted": True}]
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(lambda: service.bridge.handle_platform_inbound.await_count == 2)
        calls = service.bridge.handle_platform_inbound.call_args_list
        assert [call.args[1]["external_message_id"] for call in calls] == ["bad", "good"]
        assert service.received == 2
        assert service.last_inbound == "accepted"
        assert not worker.done()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("stop_mode", ["cancel", "disable"])
async def test_inbound_retry_stops_without_dispatching_next_event(tmp_path, stop_mode):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    connection = Connection()
    entered = asyncio.Event()

    async def fail(*args):
        entered.set()
        raise sqlite3.OperationalError("database is locked")

    service.bridge.handle_platform_inbound.side_effect = fail
    for message_id in ("first", "next"):
        await connection.messages.put({"message_type": "private", "user_id": "u1",
                                       "message_id": message_id, "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await until(lambda: service.received == 2)
        if stop_mode == "cancel":
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(worker, 2)
        else:
            enabled = False
            connection.messages.put_nowait(None)  # Explicit transport event, not idle polling.
            with pytest.raises(RuntimeError, match="nekopower_disabled"):
                await asyncio.wait_for(worker, 2)
        assert service.received == 2
        service.bridge.handle_platform_inbound.assert_awaited_once()
        assert connection.messages.qsize() == 0
        assert service.inbound_pending == 0
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("failure_point", ["admit_official_group", "insert_message"])
async def test_real_inbound_retry_rolls_back_once_and_preserves_rate_limit(tmp_path, monkeypatch, failure_point):
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from config import nekopower_settings as settings
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge

    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    monkeypatch.setattr(settings, "MESSENGER_RATE_LIMIT_PER_MIN", 2)
    trust_store.reset_for_tests()
    now = [1000.0]
    host = make_host(tmp_path)
    adapter = ExternalChannelAdapter(
        ledger=host.ledger, paths=host.paths, channels=_FakeChannelService(host.ledger),
        memory_bridge=_InMemoryScopedBridge(), default_lanlan_provider=lambda: "Xiao8",
        clock=lambda: now[0],
    )
    # Exercise real ingress and transactions without starting reply workers.
    kick = Mock()
    monkeypatch.setattr(adapter, "_kick_channel", kick)
    native = BuiltinQQ(host.paths.root, adapter, factory=Connection)
    connection = Connection()
    worker = None
    original_run = host.ledger.run
    attempts = 0

    async def flaky_run(operation):
        nonlocal attempts
        if operation.__name__ == failure_point:
            attempts += 1
            if attempts <= 3:
                def fail_transaction(conn):
                    operation(conn)
                    raise sqlite3.OperationalError("database is locked")
                return await original_run(fail_transaction)
        return await original_run(operation)

    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        # Another admitted event has already spent one slot. Only the failed
        # attempt's reservation may be refunded, not the entire channel window.
        adapter._rate_windows[f"{PLATFORM}:g1"].append(now[0] - 10)
        monkeypatch.setattr(host.ledger, "run", flaky_run)
        inbound = {"message_type": "group", "group_id": "g1", "user_id": "u1",
                   "message_id": "m1", "content": "hello", "is_at_bot": True}
        await connection.messages.put(inbound)
        worker = asyncio.create_task(native._receive(connection))
        await until(lambda: native.last_inbound == "accepted")
        assert attempts == 4
        assert native.received == 1
        assert list(adapter._rate_windows[f"{PLATFORM}:g1"]) == [990.0, 1000.0]
        kick.assert_called_once()

        # Successful ingress still spends quota; a different event is limited.
        await connection.messages.put({**inbound, "message_id": "m2"})
        await until(lambda: native.last_inbound == "rate_limited")
        # A later transport duplicate must not insert or dispatch a second row.
        now[0] += 61
        await connection.messages.put(inbound)
        await until(lambda: native.last_inbound == "accepted" and native.received == 3)
        rows = await original_run(lambda conn: [dict(row) for row in conn.execute(
            "SELECT external_message_id, text, status FROM channel_messages WHERE direction = 'in'"
        ).fetchall()])
        assert rows == [{"external_message_id": "m1", "text": "hello", "status": "pending"}]
        kick.assert_called_once()
        assert adapter._inflight_inbound == 0 and adapter._inbound_idle.is_set()
    finally:
        if worker is not None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        await native.close()
        await adapter.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def test_inbound_retry_isolates_chats_and_preserves_each_fifo(tmp_path):
    service = await configured(tmp_path)
    connection = Connection()
    release = asyncio.Event()
    calls = []

    async def ingest(source, payload):
        mid = payload["external_message_id"]
        calls.append(mid)
        if mid == "dm-first" and not release.is_set():
            raise sqlite3.OperationalError("busy")
        return {"accepted": True}

    service.bridge.handle_platform_inbound.side_effect = ingest
    # Same external ID but different chat types must not share a retry lane.
    for mid, kind in [("dm-first", "private"), ("dm-next", "private"), ("group-first", "group")]:
        await connection.messages.put({"message_type": kind, "user_id": "peer", "group_id": "peer",
                                       "message_id": mid, "content": "hi", "is_at_bot": True})
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(lambda: "group-first" in calls)
        assert "dm-first" in calls and "dm-next" not in calls
        assert connection.messages.empty()
        assert (await service.snapshot())["inbound_pending"] == 2
        release.set()
        await until(lambda: "dm-next" in calls)
        assert calls.index("group-first") < calls.index("dm-next")
        assert service.inbound_pending == 0
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("limit_kind", ["chat", "global"])
async def test_inbound_capacity_rejects_newest_without_evicting_accepted(tmp_path, monkeypatch, limit_kind):
    from app.agent_server.platforms import builtin_qq
    monkeypatch.setattr(builtin_qq, "INBOUND_PENDING_LIMIT", 3)
    monkeypatch.setattr(builtin_qq, "INBOUND_CHAT_LIMIT", 2)
    service = await configured(tmp_path)
    connection = Connection()
    release = asyncio.Event()
    delivered = []

    async def ingest(source, payload):
        await release.wait()
        delivered.append(payload["external_message_id"])
        return {"accepted": True}

    service.bridge.handle_platform_inbound.side_effect = ingest
    peers = ["a", "a", "a", "b"] if limit_kind == "chat" else ["a", "b", "c", "d"]
    for index, peer in enumerate(peers):
        await connection.messages.put({"message_type": "private", "user_id": peer,
                                       "message_id": str(index), "content": "hi"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(lambda: service.inbound_overloaded == 1 and service.received == 3)
        assert service.inbound_pending == 3 and service.received == 3
        assert (await service.snapshot())["inbound_overloaded"] == 1
        assert connection.messages.empty()
        release.set()
        await until(lambda: service.inbound_pending == 0)
        assert set(delivered) == ({"0", "1", "3"} if limit_kind == "chat" else {"0", "1", "2"})
        if limit_kind == "chat":
            assert delivered.index("0") < delivered.index("1")
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        assert service.inbound_pending == 0
        await service.close()


@pytest.mark.parametrize("permanent", [False, True])
async def test_master_disable_finishes_existing_ack_without_resending(tmp_path, permanent):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming",
            "text": "reply", "external_chat_id": "peer", "chat_type": "dm"}
    service.bridge.pull_outbound.side_effect = [{"items": [item]}, {"items": []}]
    entered = asyncio.Event()

    async def ack(*args):
        if not entered.is_set() or permanent:
            entered.set()
            raise sqlite3.OperationalError("busy")
        return {"ok": True}

    service.bridge.ack_outbound.side_effect = ack
    await service.start()
    try:
        await asyncio.wait_for(entered.wait(), 2)
        connection = service.connection
        enabled = False
        await asyncio.wait_for(service.task, 4)
        connection.send_private_message_segments.assert_awaited_once()
        assert connection.disconnected
        acks = service.bridge.ack_outbound.call_args_list
        assert len(acks) >= 2
        assert all(call.args[1] is acks[0].args[1] for call in acks)
        assert acks[-1].args[1]["status"] == "delivered"
        assert acks[-1].args[1]["external_msg_id"] == "out-dm"
        assert service.bridge.pull_outbound.await_count == 1
        count = len(acks)
        await asyncio.sleep(.15)
        assert service.bridge.ack_outbound.await_count == count
    finally:
        await service.close()


@pytest.mark.parametrize("stage", ["probe", "ready"])
@pytest.mark.parametrize("control", ["direct", "registry"])
async def test_cold_restore_cannot_override_stop_on_new_host(tmp_path, monkeypatch, stage, control):
    from app.agent_server import nekopower_mount
    from app.agent_server.platforms import catalog as platform_adapters
    service = await configured(tmp_path)
    await service.set_auto_connect(auto_connect=True, revision=1)
    host = qq_host(service)
    visible = [None]
    entered, release = asyncio.Event(), asyncio.Event()

    async def probe(root):
        if stage == "probe":
            entered.set()
            await release.wait()
        return ("qq-official",)

    async def ready():
        visible[0] = host
        if stage == "ready":
            entered.set()
            await release.wait()
        return host

    monkeypatch.setattr(platform_adapters, "configured_platform_ids", probe)
    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: visible[0])
    monkeypatch.setattr(nekopower_mount, "ready_host", ready)
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: True)
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    task = asyncio.create_task(nekopower_mount.restore_platform_connections())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        visible[0] = host
        if control == "direct":
            await service.stop()
        else:
            await host.platform_adapters.control("qq-official", "stop")
        service.bridge.bind_plugin_platform.reset_mock()
        release.set()
        await asyncio.wait_for(task, 2)
        assert service.task is None and service.state == "stopped"
        service.bridge.bind_plugin_platform.assert_not_awaited()
        # A later, independent enable still restores saved opt-in normally.
        await nekopower_mount.restore_platform_connections()
        assert service.task is not None
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await service.close()


async def test_pairing_rolled_back_fifth_attempt_is_refunded_but_wrong_guess_counts(tmp_path):
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge
    host = make_host(tmp_path)
    now = [1000.0]
    adapter = ExternalChannelAdapter(ledger=host.ledger, paths=host.paths,
        channels=_FakeChannelService(host.ledger), memory_bridge=_InMemoryScopedBridge(),
        default_lanlan_provider=lambda: "Xiao8", clock=lambda: now[0])
    try:
        pairing = await adapter.start_pairing_code()
        wrong = "000000" if pairing["code"] != "000000" else "111111"
        async def claim(code, sender="owner"):
            now[0] += 1
            return await adapter._try_claim_pairing_code(code, platform=PLATFORM, sender_id=sender, sender_name="Owner")
        for _ in range(4):
            assert not await claim(wrong)
        before = list(adapter._pairing_fail_windows[f"{PLATFORM}:owner"])
        run = host.ledger.run
        async def rollback(work):
            def fail(conn):
                assert work(conn) is True
                raise sqlite3.OperationalError("database is locked")
            return await run(fail)
        host.ledger.run = rollback
        with pytest.raises(sqlite3.OperationalError):
            await claim(pairing["code"])
        host.ledger.run = run
        assert list(adapter._pairing_fail_windows[f"{PLATFORM}:owner"]) == before
        assert (await adapter.list_pairing_codes())[0]["status"] == "open"
        assert await claim(pairing["code"])
        assert (await adapter.list_pairing_codes())[0]["status"] == "claimed"
        assert f"{PLATFORM}:owner" not in adapter._pairing_fail_windows
        for _ in range(5):
            assert not await claim(wrong, "guesser")
        counted = list(adapter._pairing_fail_windows[f"{PLATFORM}:guesser"])
        fresh = await adapter.start_pairing_code()
        assert not await claim(fresh["code"], "guesser")
        assert list(adapter._pairing_fail_windows[f"{PLATFORM}:guesser"]) == counted
    finally:
        await adapter.shutdown()
        await host.shutdown()


async def test_receive_honors_cancellation_even_if_transport_swallows_it(tmp_path):
    service = await configured(tmp_path)
    class RacingConnection(Connection):
        async def receive_message(self, timeout=1):
            asyncio.current_task().cancel()
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                return {"message_type": "private", "user_id": "peer", "message_id": "late", "content": "hi"}
    worker = asyncio.create_task(service._receive(RacingConnection()))
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(worker, 1)
        service.bridge.handle_platform_inbound.assert_not_awaited()
        assert service.received == 0 and service.inbound_pending == 0
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


async def test_cold_restore_starts_untouched_new_host(tmp_path, monkeypatch):
    from app.agent_server import nekopower_mount
    from app.agent_server.platforms import catalog as platform_adapters
    service = await configured(tmp_path)
    await service.set_auto_connect(auto_connect=True, revision=1)
    host = qq_host(service)
    monkeypatch.setattr(platform_adapters, "configured_platform_ids", AsyncMock(return_value=("qq-official",)))
    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: None)
    monkeypatch.setattr(nekopower_mount, "ready_host", AsyncMock(return_value=host))
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: True)
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    try:
        await nekopower_mount.restore_platform_connections()
        await until(lambda: service.state == "connected")
        service.bridge.bind_plugin_platform.assert_awaited_once()
    finally:
        await service.close()


@pytest.mark.parametrize("permanent", [False, True])
async def test_close_joins_ack_once_before_disconnect(tmp_path, monkeypatch, permanent):
    service = await configured(tmp_path)
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming",
            "text": "reply", "external_chat_id": "peer", "chat_type": "dm"}
    service.bridge.pull_outbound.side_effect = [{"items": [item]}, {"items": []}]
    entered, completed, receiver_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    ack_tasks = []

    async def receive(connection):
        receiver_started.set()
        await asyncio.Event().wait()

    async def ack(*args):
        ack_tasks.append(asyncio.current_task())
        if not entered.is_set() or permanent:
            entered.set()
            raise sqlite3.OperationalError("busy")
        assert not service.connection.disconnected
        completed.set()
        return {"ok": True}

    monkeypatch.setattr(service, "_receive", receive)
    service.bridge.ack_outbound.side_effect = ack
    await service.start()
    try:
        await asyncio.wait_for(receiver_started.wait(), 2)
        await asyncio.wait_for(entered.wait(), 2)
        connection = service.connection
        await asyncio.wait_for(service.close(), 4)
        assert completed.is_set() is not permanent
        assert len(ack_tasks) >= 2
        assert len(set(ack_tasks)) == 1 and ack_tasks[0].done()
        assert ack_tasks[0].cancelled() is permanent
        connection.send_private_message_segments.assert_awaited_once()
        assert connection.disconnected
        service.bridge.pull_outbound.assert_awaited_once()
        acks = service.bridge.ack_outbound.call_args_list
        assert all(call.args[1] is acks[0].args[1] for call in acks)
        assert acks[-1].args[1]["status"] == "delivered"
        assert acks[-1].args[1]["external_msg_id"] == "out-dm"
        # Host shutdown preserves the binding; explicit stop alone retires it.
        assert service.bridge.bind_plugin_platform.await_count == 1
        count = len(acks)
        await asyncio.sleep(.15)
        assert service.bridge.ack_outbound.await_count == count
    finally:
        await service.close()


@pytest.mark.parametrize("failed_worker", ["_receive", "deliver"])
async def test_worker_failure_cancels_and_joins_its_peer(tmp_path, monkeypatch, failed_worker):
    service = await configured(tmp_path)
    started, cleaned = asyncio.Event(), asyncio.Event()
    peers = []
    connections = []

    async def peer(connection):
        peers.append(asyncio.current_task())
        connections.append(connection)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(.02)
            assert not connection.disconnected
            cleaned.set()

    async def fail(connection):
        await started.wait()
        raise RuntimeError("worker failed")

    monkeypatch.setattr(service, failed_worker, fail)
    monkeypatch.setattr(service, "deliver" if failed_worker == "_receive" else "_receive", peer)
    await service.start()
    try:
        await asyncio.wait_for(service.task, 2)
        assert cleaned.is_set() and peers[0].done() and peers[0].cancelling() == 1
        assert connections[0].disconnected and service.state == "error"
    finally:
        await service.close()


@pytest.mark.parametrize("blocked_chat", [False, True])
async def test_buffered_transport_gives_ingest_a_turn_before_overload(tmp_path, blocked_chat):
    from app.agent_server.platforms import builtin_qq
    service = await configured(tmp_path)
    release = asyncio.Event()
    seen = []

    class BufferedConnection(Connection):
        async def receive_message(self, timeout=1):
            # Mirrors a populated transport queue: no implicit event-loop yield.
            return await self.messages.get()

    connection = BufferedConnection()
    size = builtin_qq.INBOUND_CHAT_LIMIT + 16

    async def ingest(source, payload):
        if payload["external_chat_id"] == "blocked" and not release.is_set():
            raise sqlite3.OperationalError("busy")
        seen.append(payload["external_message_id"])
        return {"accepted": True}

    service.bridge.handle_platform_inbound.side_effect = ingest
    for chat in (["blocked", "healthy"] if blocked_chat else ["healthy"]):
        for index in range(size):
            connection.messages.put_nowait({"message_type": "private", "user_id": chat,
                "message_id": f"{chat}-{index}", "content": "hi"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(lambda: connection.messages.empty() and service.inbound_pending == (builtin_qq.INBOUND_CHAT_LIMIT if blocked_chat else 0))
        assert seen == [f"healthy-{i}" for i in range(size)]
        assert service.inbound_overloaded == (16 if blocked_chat else 0)
        assert service.received == size + (builtin_qq.INBOUND_CHAT_LIMIT if blocked_chat else 0)
        release.set()
        await until(lambda: service.inbound_pending == 0)
        if blocked_chat:
            assert seen[size:] == [f"blocked-{i}" for i in range(builtin_qq.INBOUND_CHAT_LIMIT)]
    finally:
        release.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("permanent", [False, True])
async def test_stop_racing_confirmed_send_acks_then_exits(tmp_path, monkeypatch, permanent):
    service = await configured(tmp_path)
    stops, workers, acknowledgers = [], [], []
    ready = asyncio.Event()
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming",
            "text": "reply", "external_chat_id": "peer", "chat_type": "dm"}
    async def pull(*args):
        return {"items": [item] if service.bridge.pull_outbound.await_count == 1 else []}
    service.bridge.pull_outbound.side_effect = pull
    original = service.deliver
    async def deliver(connection):
        workers.append(asyncio.current_task())
        await original(connection)
    monkeypatch.setattr(service, "deliver", deliver)
    connection = Connection()
    service.factory = lambda **kwargs: connection
    async def send(*args, **kwargs):
        await ready.wait()
        # stop cancels the waiting parent as the wait_for child returns its ID.
        stops.append(asyncio.create_task(service.stop()))
        return "confirmed-id"
    connection.send_private_message_segments.side_effect = send
    async def ack(*args):
        acknowledgers.append(asyncio.current_task())
        assert workers[0].cancelling() == 1
        assert not connection.disconnected
        if len(acknowledgers) == 1 or permanent:
            raise sqlite3.OperationalError("busy")
        return {"ok": True}
    service.bridge.ack_outbound.side_effect = ack
    await service.start()
    ready.set()
    try:
        await until(lambda: bool(stops))
        done, pending = await asyncio.wait(stops, timeout=3)
        assert not pending, "confirmed send swallowed cancellation and stop did not finish"
        await asyncio.gather(*done)
        assert workers[0].done() and workers[0].cancelled()
        assert len(acknowledgers) >= 2 and all(t.done() for t in acknowledgers)
        assert acknowledgers[0].cancelled() is permanent
        assert service.sent == 1 and service.last_delivery == "delivered"
        ack_calls = service.bridge.ack_outbound.call_args_list
        assert all(c.args[1] is ack_calls[0].args[1] for c in ack_calls)
        assert ack_calls[0].args[1]["external_msg_id"] == "confirmed-id"
        assert ack_calls[0].args[1]["status"] == "delivered"
        connection.send_private_message_segments.assert_awaited_once()
        service.bridge.pull_outbound.assert_awaited_once()
        assert connection.disconnected and service.task is None
    finally:
        for worker in workers:
            if not worker.done():
                worker.cancel()
        await asyncio.gather(*stops, return_exceptions=True)
        await service.close()


async def test_close_with_locked_confirmed_ack_never_resends_after_reconnect(tmp_path, monkeypatch):
    import sqlite3
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge

    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    adapter = ExternalChannelAdapter(ledger=host.ledger, paths=host.paths,
        channels=_FakeChannelService(host.ledger), memory_bridge=_InMemoryScopedBridge(),
        default_lanlan_provider=lambda: "Cat")
    monkeypatch.setattr(adapter, "kick_recovery", Mock())
    service = BuiltinQQ(lambda: tmp_path, adapter, factory=Connection)
    replacement = None
    lock = None
    close_tasks = []
    release_tasks = []
    ready = asyncio.Event()
    try:
        await service.configure(app_id="123456", client_secret="test-secret", sandbox=True, revision=0)
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        await adapter.set_channel_policy(platform=PLATFORM, chat_type="group", external_chat_id="g",
                                         authorized=True, lanlan_name="Cat")
        await adapter.enqueue_outbound(channel_slug="ext_qq_official_group:g", plugin_id=PLUGIN_ID,
            platform=PLATFORM, external_chat_id="g", text="confirmed reply", semantic_key="close-fence")
        db = await host.ledger.run(lambda c: c.execute("PRAGMA database_list").fetchone()[2])
        lock = sqlite3.connect(db)

        async def release_lock():
            await asyncio.sleep(6.1)  # Longer than both final ACK grace and SQLite's busy timeout.
            lock.rollback()

        async def send(*args, **kwargs):
            await ready.wait()
            lock.execute("BEGIN IMMEDIATE")
            release_tasks.append(asyncio.create_task(release_lock()))
            close_tasks.append(asyncio.create_task(service.close()))
            return "qq-confirmed-id"

        def factory(**kwargs):
            connection = Connection(**kwargs)
            connection.send_group_message_segments.side_effect = send
            return connection
        service.factory = factory
        await service.start()
        await until(lambda: service.state == "connected")
        connection = service.connection
        ready.set()
        await until(lambda: bool(close_tasks))
        await asyncio.wait_for(close_tasks[0], 3)
        assert service.sent == 1
        connection.send_group_message_segments.assert_awaited_once()
        await asyncio.gather(*release_tasks)
        row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_outbox").fetchone()))
        assert row["status"] == "unknown_delivery" and row["last_error"] == "delivery_started"
        assert await adapter.bound_platform_for_plugin(PLUGIN_ID) == PLATFORM
        # Expire the old lease, preserve binding, construct a new connection as on restart.
        await host.ledger.run(lambda c: c.execute("UPDATE channel_outbox SET next_attempt_at = 0"))
        replacement = BuiltinQQ(lambda: tmp_path, adapter, factory=Connection)
        await replacement.start()
        await until(lambda: replacement.state == "connected")
        await asyncio.sleep(.6)
        replacement.connection.send_group_message_segments.assert_not_awaited()
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
    finally:
        if lock is not None:
            lock.rollback()
        await asyncio.gather(*release_tasks, return_exceptions=True)
        await service.close()
        if replacement is not None:
            await replacement.close()
        if lock is not None:
            lock.close()
        await adapter.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def test_delivery_fence_failure_never_calls_qq(tmp_path):
    service = await configured(tmp_path)
    service.bridge.begin_outbound_delivery.return_value = {"ok": False}
    connection = Connection()
    await service.send_item(connection, {"outbox_id": 1, "attempt_token": "stale"})
    connection.send_private_message_segments.assert_not_awaited()
    connection.send_group_message_segments.assert_not_awaited()
    service.bridge.ack_outbound.assert_not_awaited()


@pytest.fixture
def qq_trust_pauses(monkeypatch):
    """Control native trust backoff without replacing asyncio for other modules."""
    from app.agent_server.platforms import builtin_qq
    pauses = asyncio.Queue()

    async def sleep(delay):
        if delay >= 1:
            resume = asyncio.Event()
            await pauses.put((delay, resume))
            await resume.wait()
        else:
            await asyncio.sleep(delay)

    monkeypatch.setattr(builtin_qq, "asyncio", SimpleNamespace(**(vars(asyncio) | {"sleep": sleep})))
    return pauses


async def test_trust_rejection_backoff_caps_and_resets_for_next_payload(tmp_path, qq_trust_pauses):
    service = await configured(tmp_path)
    connection = Connection()
    transient = {"accepted": False, "reason": "trust_store_unavailable"}
    service.bridge.handle_platform_inbound.side_effect = [transient] * 7 + [
        {"accepted": True}, transient, {"accepted": True}]
    for mid in ("first", "next"):
        await connection.messages.put({"message_type": "private", "user_id": "owner",
                                       "message_id": mid, "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        for index, expected in enumerate([1, 2, 4, 8, 16, 30, 30]):
            delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
            await until(lambda: service.received == 2)
            assert delay == expected
            assert service.inbound_pending == 2
            assert service.last_inbound == "trust_store_unavailable"
            calls = service.bridge.handle_platform_inbound.call_args_list
            assert len(calls) == index + 1
            assert all(call.args[1] is calls[0].args[1] for call in calls)
            assert calls[0].args[1]["external_message_id"] == "first"
            resume.set()
        delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
        assert delay == 1 and service.inbound_pending == 1
        resume.set()
        await until(lambda: service.inbound_pending == 0)
        calls = service.bridge.handle_platform_inbound.call_args_list
        assert [c.args[1]["external_message_id"] for c in calls] == ["first"] * 8 + ["next"] * 2
        assert all(c.args[0] is QQ_SOURCE for c in calls)
        assert service.last_inbound == "accepted" and service.received == 2
        assert qq_trust_pauses.empty()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("reason", ["unauthorized_dm", "channel_disabled", "rate_limited"])
async def test_definitive_inbound_rejections_do_not_retry(tmp_path, qq_trust_pauses, reason):
    service = await configured(tmp_path)
    connection = Connection()
    service.bridge.handle_platform_inbound.side_effect = [
        {"accepted": False, "reason": reason}, {"accepted": True}]
    for mid in ("rejected", "next"):
        await connection.messages.put({"message_type": "private", "user_id": "owner",
                                       "message_id": mid, "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(lambda: service.received == 2 and service.inbound_pending == 0)
        assert [c.args[1]["external_message_id"] for c in service.bridge.handle_platform_inbound.call_args_list] == ["rejected", "next"]
        assert qq_trust_pauses.empty()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


async def test_trust_retry_preserves_chat_fifo_capacity_and_other_chats(tmp_path, monkeypatch, qq_trust_pauses):
    from app.agent_server.platforms import builtin_qq
    monkeypatch.setattr(builtin_qq, "INBOUND_CHAT_LIMIT", 2)
    service = await configured(tmp_path)
    connection = Connection()
    recovered = False
    calls = []

    async def ingest(source, payload):
        mid = payload["external_message_id"]
        calls.append(mid)
        if mid == "first" and not recovered:
            return {"accepted": False, "reason": "trust_store_unavailable"}
        return {"accepted": True}

    service.bridge.handle_platform_inbound.side_effect = ingest
    # The group and DM use the same ID but must not share a retry lane.
    for mid, kind in [("first", "private"), ("next", "private"), ("overflow", "private"), ("group", "group")]:
        await connection.messages.put({"message_type": kind, "user_id": "peer", "group_id": "peer",
                                       "message_id": mid, "content": "hello", "is_at_bot": True})
    worker = asyncio.create_task(service._receive(connection))
    try:
        delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
        await until(lambda: "group" in calls and service.inbound_pending == 2)
        assert delay == 1 and calls == ["first", "group"]
        assert service.received == 3 and service.inbound_overloaded == 1
        assert connection.messages.empty()
        recovered = True
        resume.set()
        await until(lambda: service.inbound_pending == 0)
        assert calls == ["first", "group", "first", "next"]
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("stop_mode", ["cancel", "disable", "stop"])
async def test_trust_retry_lifecycle_clears_queue_without_more_dispatch(tmp_path, qq_trust_pauses, stop_mode):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    service.bridge.handle_platform_inbound.return_value = {"accepted": False, "reason": "trust_store_unavailable"}
    try:
        await service.start()
        await until(lambda: service.state == "connected")
        connection = service.connection
        for mid in ("first", "next"):
            await connection.messages.put({"message_type": "private", "user_id": "owner",
                                           "message_id": mid, "content": "hello"})
        await asyncio.wait_for(qq_trust_pauses.get(), 2)
        await until(lambda: service.received == 2)
        assert service.inbound_pending == 2
        if stop_mode == "cancel":
            service.task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(service.task, 2)
        elif stop_mode == "disable":
            enabled = False
            service.wake()
            await asyncio.wait_for(service.task, 2)
        else:
            await asyncio.wait_for(service.stop(), 2)
        service.bridge.handle_platform_inbound.assert_awaited_once()
        assert service.inbound_pending == 0 and connection.disconnected
        assert service.connection is None
    finally:
        await service.close()


@pytest.mark.parametrize("restored_owner", [True, False])
async def test_real_trust_outage_retries_before_storage_and_replies_once(tmp_path, monkeypatch, qq_trust_pauses, restored_owner):
    from nekopower.host.channel import DialogueTurnResult
    from tests.unit.nekopower.test_platform_owner_memory import setup

    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        await adapter.delete_channel_policy(PLATFORM, "owner")
        assert await adapter.get_channel_policy(PLATFORM, "owner") is None
        monkeypatch.setattr(adapter, "_retry_base_delay", 0)
        kick = Mock()
        monkeypatch.setattr(adapter, "_kick_channel", kick)
        profiles = AsyncMock(wraps=memory.get_trust_profile)
        monkeypatch.setattr(memory, "get_trust_profile", profiles)
        memory.loaded = False
        core = AsyncMock(return_value=DialogueTurnResult(
            ok=True, fallback=False, text="recovered reply", tool_used=True, session_id="core:Neko"))
        adapter._owner_core_turn = core
        service = BuiltinQQ(lambda: tmp_path, adapter, factory=Connection)
        connection = Connection()
        incoming = {"message_type": "private", "user_id": "owner", "message_id": "once", "content": "hello"}
        await connection.messages.put(incoming)
        worker = asyncio.create_task(service._receive(connection))
        try:
            delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
            assert delay == 1 and service.last_inbound == "trust_store_unavailable"
            # The initial owner lookup and all three real authorization retries failed.
            assert profiles.await_count == 4
            for table in ("channel_messages", "channel_inbound_rejections", "channel_outbox"):
                assert await host.ledger.run(lambda c, t=table: c.execute("SELECT count(*) FROM " + t).fetchone()[0]) == 0
            assert service.inbound_pending == 1
            core.assert_not_awaited()
            kick.assert_not_called()
            # Keep the outage through another complete admission attempt.
            resume.set()
            delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
            assert delay == 2 and profiles.await_count == 8
            memory.loaded = True
            memory.owner = restored_owner
            resume.set()
            await until(lambda: service.inbound_pending == 0)
            if not restored_owner:
                assert service.last_inbound == "unauthorized_dm"
                assert await host.ledger.run(lambda c: c.execute("SELECT count(*) FROM channel_messages").fetchone()[0]) == 0
                core.assert_not_awaited()
                kick.assert_not_called()
                assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
                return
            assert service.last_inbound == "accepted"
            rows = await host.ledger.run(lambda c: c.execute(
                "SELECT channel_slug, external_message_id FROM channel_messages WHERE direction='in'").fetchall())
            assert len(rows) == 1 and rows[0]["external_message_id"] == "once"
            claim = (await adapter._claim_next_batch(rows[0]["channel_slug"], debounced=True)).claim
            assert claim is not None
            await adapter._process_claim(claim)
            core.assert_awaited_once()
            items = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
            assert len(items) == 1 and items[0]["text"] == "recovered reply"
            await service.send_item(connection, items[0])
            connection.send_private_message_segments.assert_awaited_once()
            assert connection.send_private_message_segments.await_args.args[0] == "owner"
            assert service.sent == 1
            # Even a subsequent transport duplicate must not generate another reply.
            await connection.messages.put(incoming)
            await until(lambda: service.received == 2 and service.inbound_pending == 0)
            assert (await adapter._claim_next_batch(rows[0]["channel_slug"], debounced=True)).claim is None
            core.assert_awaited_once()
            states = await host.ledger.run(lambda c: c.execute("SELECT status FROM channel_outbox").fetchall())
            assert [r[0] for r in states] == ["delivered"]
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            assert service.inbound_pending == 0
            await service.close()


@pytest.mark.parametrize("used_slots", [58, 59])
async def test_real_trust_retry_refunds_only_uncommitted_rate_slots(
    tmp_path, monkeypatch, qq_trust_pauses, used_slots,
):
    from config import nekopower_settings as settings
    from tests.unit.nekopower.test_platform_owner_memory import setup

    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        await adapter.delete_channel_policy(PLATFORM, "owner")
        monkeypatch.setattr(settings, "MESSENGER_RATE_LIMIT_PER_MIN", 60)
        monkeypatch.setattr(adapter, "_retry_base_delay", 0)
        monkeypatch.setattr(adapter, "_clock", lambda: 1000.0)
        kick = Mock()
        monkeypatch.setattr(adapter, "_kick_channel", kick)
        core = AsyncMock()
        adapter._owner_core_turn = core
        window = adapter._rate_windows[f"{PLATFORM}:owner"]
        window.extend([990.0] * used_slots)
        memory.loaded = False
        service = BuiltinQQ(lambda: tmp_path, adapter, factory=Connection)
        connection = Connection()
        incoming = {"message_type": "private", "user_id": "owner", "message_id": "retry", "content": "hello"}
        await connection.messages.put(incoming)
        worker = asyncio.create_task(service._receive(connection))
        try:
            for expected in (1, 2, 4):
                delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
                assert delay == expected
                assert list(window) == [990.0] * used_slots
                assert service.inbound_pending == 1
                assert await host.ledger.run(lambda c: c.execute("SELECT count(*) FROM channel_messages").fetchone()[0]) == 0
                if expected == 4:
                    memory.loaded = True
                resume.set()
            await until(lambda: service.inbound_pending == 0)
            assert service.last_inbound == "accepted"
            assert list(window) == [990.0] * used_slots + [1000.0]
            kick.assert_called_once()
            for index in range(60 - used_slots):
                await connection.messages.put({**incoming, "message_id": f"new-{index}"})
                await until(lambda: service.received == index + 2 and service.inbound_pending == 0)
                assert service.last_inbound == ("rate_limited" if index == 59 - used_slots else "accepted")
            assert len(window) == 60
            rows = await host.ledger.run(lambda c: c.execute(
                "SELECT external_message_id FROM channel_messages WHERE direction='in' ORDER BY id").fetchall())
            assert [r[0] for r in rows] == ["retry"] + (["new-0"] if used_slots == 58 else [])
            assert kick.call_count == 60 - used_slots
            assert adapter._inflight_inbound == 0 and adapter._inbound_idle.is_set()
            core.assert_not_awaited()  # Admission only; no retry may run Core early.
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await service.close()


@pytest.mark.parametrize("restored", [False, True])
async def test_trust_retry_expires_queued_messages_and_releases_global_capacity(
    tmp_path, monkeypatch, qq_trust_pauses, caplog, restored,
):
    from app.agent_server.platforms import builtin_qq
    from tests.unit.nekopower.test_platform_owner_memory import setup

    now = [1000.0]
    monkeypatch.setattr(builtin_qq, "monotonic", lambda: now[0], raising=False)
    monkeypatch.setattr(builtin_qq, "INBOUND_PENDING_LIMIT", 2)
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        await adapter.delete_channel_policy(PLATFORM, "owner")
        monkeypatch.setattr(adapter, "_retry_base_delay", 0)
        kick = Mock()
        monkeypatch.setattr(adapter, "_kick_channel", kick)
        profiles = AsyncMock(wraps=memory.get_trust_profile)
        monkeypatch.setattr(memory, "get_trust_profile", profiles)
        core = AsyncMock()
        adapter._owner_core_turn = core
        memory.loaded = False
        service = BuiltinQQ(lambda: tmp_path, adapter, factory=Connection)
        connection = Connection()
        for mid in ("first-private-id", "queued-private-id"):
            await connection.messages.put({"message_type": "private", "user_id": "owner",
                                           "message_id": mid, "content": "private text"})
        worker = asyncio.create_task(service._receive(connection))
        try:
            _, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
            await until(lambda: service.received == 2)
            assert service.inbound_pending == 2
            now[0] += 180.0
            memory.loaded = restored
            resume.set()
            await until(lambda: service.inbound_pending == 0)
            assert service.last_inbound == "trust_retry_expired"
            # Neither the expired head nor its equally old queued successor is dispatched,
            # even if trust recovered just before the deadline check.
            assert profiles.await_count == 4
            kick.assert_not_called()
            core.assert_not_awaited()
            assert qq_trust_pauses.empty()
            for table in ("channel_messages", "channel_inbound_rejections", "channel_outbox"):
                assert await host.ledger.run(lambda c, t=table: c.execute("SELECT count(*) FROM " + t).fetchone()[0]) == 0
            assert "trust retry expired" in caplog.text
            assert "private text" not in caplog.text and "private-id" not in caplog.text
            # A fresh official group does not need owner trust and can use freed slots.
            await connection.messages.put({"message_type": "group", "group_id": "group", "user_id": "member",
                                           "message_id": "group-after-expiry", "content": "hello", "is_at_bot": True})
            await until(lambda: service.received == 3 and service.inbound_pending == 0)
            assert service.last_inbound == "accepted" and service.inbound_overloaded == 0
            kick.assert_called_once()
            rows = await host.ledger.run(lambda c: c.execute("SELECT external_message_id FROM channel_messages").fetchall())
            assert [r[0] for r in rows] == ["group-after-expiry"]
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            assert service.inbound_pending == 0
            await service.close()


async def test_trust_retry_caps_final_sleep_to_remaining_admission_budget(tmp_path, monkeypatch, qq_trust_pauses):
    from app.agent_server.platforms import builtin_qq

    now = [1000.0]
    monkeypatch.setattr(builtin_qq, "monotonic", lambda: now[0], raising=False)
    service = await configured(tmp_path)
    connection = Connection()
    service.bridge.handle_platform_inbound.return_value = {"accepted": False, "reason": "trust_store_unavailable"}
    await connection.messages.put({"message_type": "private", "user_id": "owner", "message_id": "expire", "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        delays = []
        while now[0] < 1180.0:
            delay, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
            delays.append(delay)
            now[0] += delay
            resume.set()
        await until(lambda: service.inbound_pending == 0)
        assert delays == [1, 2, 4, 8, 16, 30, 30, 30, 30, 29]
        assert service.bridge.handle_platform_inbound.await_count == len(delays)
        assert service.last_inbound == "trust_retry_expired"
        assert qq_trust_pauses.empty()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("recover", [False, True])
async def test_trust_retry_deadline_bounds_ledger_retries(tmp_path, monkeypatch, recover):
    from app.agent_server.platforms import builtin_qq

    now = [1000.0]
    pauses = asyncio.Queue()

    async def sleep(delay):
        if delay > 0:
            resume = asyncio.Event()
            await pauses.put((delay, resume))
            await resume.wait()
        else:
            await asyncio.sleep(0)

    monkeypatch.setattr(builtin_qq, "monotonic", lambda: now[0])
    monkeypatch.setattr(builtin_qq, "INBOUND_PENDING_LIMIT", 2)
    monkeypatch.setattr(builtin_qq, "asyncio", SimpleNamespace(**(vars(asyncio) | {"sleep": sleep})))
    service = await configured(tmp_path)
    connection = Connection()
    calls = []
    healthy = False

    async def inbound(source, payload):
        calls.append((payload["external_message_id"], now[0]))
        if len(calls) == 1:
            return {"accepted": False, "reason": "trust_store_unavailable"}
        if healthy:
            return {"accepted": True}
        raise sqlite3.OperationalError("database is locked")

    service.bridge.handle_platform_inbound.side_effect = inbound
    for mid in ("locked", "queued"):
        await connection.messages.put({"message_type": "private", "user_id": "owner",
                                       "message_id": mid, "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        delay, resume = await asyncio.wait_for(pauses.get(), 2)
        assert delay == 1.0
        await until(lambda: service.received == 2)
        assert service.inbound_pending == 2
        now[0] = 1179.65
        resume.set()
        for expected in (0.1, 0.2):
            delay, resume = await asyncio.wait_for(pauses.get(), 2)
            assert delay == pytest.approx(expected)
            assert service.inbound_pending == 2
            now[0] += delay
            if expected == 0.2:
                healthy = recover
            resume.set()
        if not recover:
            delay, resume = await asyncio.wait_for(pauses.get(), 2)
            assert delay == pytest.approx(0.05)  # Capped to the original deadline.
            now[0] = 1180.0
            resume.set()
        await until(lambda: service.inbound_pending == 0)
        assert service.last_inbound == ("accepted" if recover else "trust_retry_expired")
        assert [mid for mid, _ in calls] == ["locked"] * 4 + (["queued"] if recover else [])
        assert all(stamp < 1180.0 for _, stamp in calls)
        assert pauses.empty()
        healthy = True
        await connection.messages.put({"message_type": "group", "group_id": "group", "user_id": "member",
                                       "message_id": "after-retry", "content": "hello", "is_at_bot": True})
        await until(lambda: service.received == 3 and service.inbound_pending == 0)
        assert service.last_inbound == "accepted" and service.inbound_overloaded == 0
        assert calls[-1][0] == "after-retry"
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        assert service.inbound_pending == 0
        await service.close()


@pytest.mark.parametrize("commits", [False, True])
async def test_inbound_deadline_joins_submitted_ledger_transaction(tmp_path, monkeypatch, commits):
    import threading
    from app.agent_server.platforms import builtin_qq
    from nekopower.host.ledger import Ledger

    now = [1000.0]
    monkeypatch.setattr(builtin_qq, "monotonic", lambda: now[0])
    ledger = Ledger(tmp_path / "deadline.sqlite3")
    await ledger.open()
    entered = threading.Event()
    release = threading.Event()
    service = await configured(tmp_path)
    connection = Connection()

    def transaction(conn):
        conn.execute("CREATE TABLE deadline_probe (value TEXT)")
        conn.execute("INSERT INTO deadline_probe VALUES ('committed')")
        entered.set()
        assert release.wait(5)
        if not commits:
            raise sqlite3.OperationalError("database is locked")
        return {"accepted": True}

    async def inbound(*args):
        return await ledger.run(transaction)

    service.bridge.handle_platform_inbound.side_effect = inbound
    await connection.messages.put({"message_type": "private", "user_id": "owner",
                                   "message_id": "in-flight", "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        await until(entered.is_set)
        now[0] = 1180.0
        await asyncio.sleep(0)
        assert service.inbound_pending == 1  # Still owns the in-flight transaction.
        release.set()
        await until(lambda: service.inbound_pending == 0)
        assert service.last_inbound == ("accepted" if commits else "trust_retry_expired")
        service.bridge.handle_platform_inbound.assert_awaited_once()
        exists = await ledger.run(lambda c: c.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='deadline_probe'").fetchone()[0])
        assert exists == int(commits)
        if commits:
            rows = await ledger.run(lambda c: c.execute("SELECT value FROM deadline_probe").fetchall())
            assert [r[0] for r in rows] == ["committed"]
    finally:
        release.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()
        await ledger.close()


async def test_trust_retry_can_recover_just_before_deadline(tmp_path, monkeypatch, qq_trust_pauses):
    from app.agent_server.platforms import builtin_qq

    now = [1000.0]
    monkeypatch.setattr(builtin_qq, "monotonic", lambda: now[0], raising=False)
    service = await configured(tmp_path)
    connection = Connection()
    service.bridge.handle_platform_inbound.side_effect = [
        {"accepted": False, "reason": "trust_store_unavailable"}, {"accepted": True}]
    await connection.messages.put({"message_type": "private", "user_id": "owner", "message_id": "recover", "content": "hello"})
    worker = asyncio.create_task(service._receive(connection))
    try:
        _, resume = await asyncio.wait_for(qq_trust_pauses.get(), 2)
        now[0] += 179.99
        resume.set()
        await until(lambda: service.inbound_pending == 0)
        assert service.last_inbound == "accepted"
        assert service.bridge.handle_platform_inbound.await_count == 2
        assert qq_trust_pauses.empty()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("qr", [False, True])
async def test_account_save_failure_preserves_real_old_work(tmp_path, monkeypatch, qr):
    from nekopower.host.channel import DialogueTurnResult
    from tests.unit.nekopower.test_platform_owner_memory import setup, send
    async with setup(tmp_path) as (host, memory, source):
        host.channel_adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(
            ok=True, fallback=False, text="old reply", tool_used=True))
        native = BuiltinQQ(lambda: tmp_path / "credentials", host.channel_adapter, factory=Connection)
        await native.configure(app_id="123", client_secret="old", sandbox=False, revision=0)
        await send(host, source, 1)
        from tests.unit.nekopower.messenger_dispatch_helpers import store_message
        for state in ("pending", "running"):
            await store_message(host.ledger, channel_slug="old-inbound-" + state,
                plugin_id=source.binding_id, platform=source.platform, chat_type="dm",
                external_chat_id="owner", sender_id="owner", lanlan_name="Neko",
                text="old input", created_at=1.0, external_message_id="old-" + state, status=state,
                stage="executing" if state == "running" else "",
                lease_host="old-host", lease_token="old-lease-" + state)
        async def rows():
            return await host.ledger.run(lambda conn: [
                [tuple(row) for row in conn.execute("SELECT * FROM " + table)]
                for table in ("channel_messages", "channel_outbox")])
        before = await rows()
        assert before[0] and before[1]
        def disk_full(value):
            raise OSError("disk full")
        monkeypatch.setattr(native.store, "_write", disk_full)
        if qr:
            native.qr_login.poll = AsyncMock(return_value=({"state": "bound"}, {
                "app_id": "456", "client_secret": "new", "sandbox": False, "revision": 1}))
            action = native.qr_poll(session_id="qr")
        else:
            action = native.configure(app_id="456", client_secret="new", sandbox=False, revision=1)
        with pytest.raises(OSError):
            await action
        assert await rows() == before
        assert (await native.store.get())["app_id"] == "123"
        assert native.task is None
        assert (await host.channel_adapter.pull_outbound(source.binding_id, {"limit": 1}))["items"]


@pytest.mark.parametrize("failure", ["retire", "clear_intent"])
async def test_account_switch_recovers_before_connecting_new_bot(tmp_path, monkeypatch, failure):
    service = await configured(tmp_path)
    await service.set_auto_connect(auto_connect=True, revision=1)
    original_write = service.store._write
    def write(value):
        if value["app_id"] == "456" and not value["account_switch_pending"]:
            raise OSError("disk full clearing intent")
        original_write(value)
    if failure == "retire":
        service.bridge.bind_plugin_platform.side_effect = sqlite3.OperationalError("locked")
    else:
        monkeypatch.setattr(service.store, "_write", write)
    with pytest.raises((OSError, sqlite3.OperationalError)):
        await service.configure(app_id="456", client_secret="new", sandbox=False, revision=2)
    saved = await service.store.get()
    assert saved["app_id"] == "456" and saved["account_switch_pending"]
    assert service.task is None
    recovered = BuiltinQQ(lambda: tmp_path, bridge(), factory=Connection)
    order = []
    async def bind(*args, **kwargs):
        order.append("retire" if kwargs.get("retire_inbound") else "enable")
    recovered.bridge.bind_plugin_platform.side_effect = bind
    class CheckedConnection(Connection):
        async def connect(self):
            order.append("connect")
            await super().connect()
    recovered.factory = CheckedConnection
    try:
        await recovered.restore_connection()
        await until(lambda: recovered.state == "connected")
        assert order == ["retire", "enable", "connect"]
        assert not (await recovered.store.get())["account_switch_pending"]
    finally:
        await recovered.close()


@pytest.mark.parametrize("phase", ["worker", "transport"])
@pytest.mark.parametrize("stop", [False, True])
async def test_auto_restore_joins_disconnecting_generation(tmp_path, stop, phase):
    enabled = True
    entered, release = asyncio.Event(), asyncio.Event()
    class SlowDisconnect(Connection):
        async def disconnect(self):
            entered.set()
            await release.wait()
            await super().disconnect()
    service = await configured(tmp_path, enabled=lambda: enabled)
    if phase == "transport":
        service.factory = SlowDisconnect
    else:
        async def receive(connection):
            try:
                await asyncio.Event().wait()
            finally:
                entered.set()
                await release.wait()
        service._receive = receive
    await service.set_auto_connect(auto_connect=True, revision=1)
    restore = stopper = None
    try:
        await service.start()
        await until(lambda: service.state == "connected")
        old = service.task
        enabled = False
        service.wake()
        await asyncio.wait_for(entered.wait(), 2)
        enabled = True
        # Remove unrelated filesystem scheduling: after one loop turn the old
        # implementation has reused the draining task and returned already.
        service.store.get = AsyncMock(return_value=await service.store.get())
        restore = asyncio.create_task(service.restore_connection())
        await asyncio.sleep(0)
        assert not restore.done()
        if stop:
            stopper = asyncio.create_task(service.stop())
            await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(restore, 2)
        if stop:
            await asyncio.wait_for(stopper, 2)
            assert service.task is None and service.state == "stopped"
            service.bridge.kick_recovery.assert_called_once_with()
        else:
            await until(lambda: service.state == "connected")
            assert old.done() and service.task is not old
            current = service.task
            await service.restore_connection()
            assert service.task is current
    finally:
        release.set()
        for task in (restore, stopper):
            if task is not None:
                task.cancel()
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
        await service.close()


async def test_disable_while_binding_never_creates_transport(tmp_path):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    service.factory = Mock(side_effect=AssertionError("transport must not start"))
    async def bind(*args):
        nonlocal enabled
        enabled = False
    service.bridge.bind_plugin_platform.side_effect = bind
    with pytest.raises(ValueError, match="nekopower_disabled"):
        await service.start()
    assert service.task is None and service.state == "stopped"
    await service._run(await service.store.get())
    service.factory.assert_not_called()


@pytest.mark.parametrize("cancel", [False, True])
async def test_fence_exit_releases_unsent_and_publishes_disconnected(tmp_path, cancel):
    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    entered, release = asyncio.Event(), asyncio.Event()
    async def begin(*args):
        entered.set()
        await release.wait()
        return {"ok": True}
    service.bridge.begin_outbound_delivery.side_effect = begin
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "in",
            "text": "hello", "external_chat_id": "peer", "chat_type": "group"}
    service.bridge.pull_outbound.return_value = {"items": [dict(item)]}
    try:
        await service.start()
        await asyncio.wait_for(entered.wait(), 2)
        connection = service.connection
        if cancel:
            service.task.cancel()
        else:
            enabled = False
        release.set()
        result = await asyncio.wait_for(asyncio.gather(service.task, return_exceptions=True), 2)
        assert isinstance(result[0], asyncio.CancelledError) is cancel
        assert (await service.snapshot())["state"] not in {"connected", "connecting", "reconnecting"}
        assert service.connection is None and connection.disconnected
        service.bridge.begin_outbound_delivery.assert_awaited_once_with(PLUGIN_ID, item)
        service.bridge.release_outbound_delivery.assert_awaited_once_with(PLUGIN_ID, item)
        connection.send_group_message_segments.assert_not_awaited()
        service.bridge.ack_outbound.assert_not_awaited()
    finally:
        release.set()
        await service.close()


async def test_qr_start_failure_redacts_binding_conflict_suffix(tmp_path):
    service = await configured(tmp_path)
    service.qr_login.poll = AsyncMock(return_value=({"state": "bound"}, {
        "app_id": "123456", "client_secret": "new", "sandbox": True, "revision": 1}))
    service.bridge.bind_plugin_platform.side_effect = ValueError("platform_already_bound:private-plugin-id")
    result = await service.qr_poll(session_id="qr")
    assert result["status"]["error"] == "platform_already_bound"
    assert "private-plugin-id" not in json.dumps(result)


@pytest.mark.parametrize("failure", ["retire", "clear_intent"])
async def test_recovered_account_never_receives_old_accounts_real_outbox(tmp_path, monkeypatch, failure):
    from nekopower.host.channel import DialogueTurnResult
    from tests.unit.nekopower.test_platform_owner_memory import setup, send
    async with setup(tmp_path) as (host, memory, source):
        adapter = host.channel_adapter
        adapter._owner_core_turn = AsyncMock(return_value=DialogueTurnResult(
            ok=True, fallback=False, text="old reply", tool_used=True))
        native = BuiltinQQ(lambda: tmp_path / "credentials", adapter, factory=Connection)
        await native.configure(app_id="123", client_secret="old", sandbox=False, revision=0)
        await send(host, source, 1)
        item = (await adapter.pull_outbound(source.binding_id, {"limit": 1}))["items"][0]
        row = await host.ledger.run(lambda c: dict(c.execute(
            "SELECT * FROM channel_outbox WHERE id=?", (item["outbox_id"],)).fetchone()))
        assert row["status"] == "pending"
        assert row["lease_token"] == item["attempt_token"] and row["lease_token"]
        bind, write = adapter.bind_plugin_platform, native.store._write
        if failure == "retire":
            monkeypatch.setattr(adapter, "bind_plugin_platform", AsyncMock(side_effect=sqlite3.OperationalError("locked")))
        else:
            def fail_clear(value):
                if not value["account_switch_pending"]:
                    raise OSError("disk full")
                write(value)
            monkeypatch.setattr(native.store, "_write", fail_clear)
        with pytest.raises((OSError, sqlite3.OperationalError)):
            await native.configure(app_id="456", client_secret="new", sandbox=False, revision=1)
        assert (await native.store.get())["account_switch_pending"]
        assert native.task is None
        monkeypatch.setattr(adapter, "bind_plugin_platform", bind)
        recovered = BuiltinQQ(lambda: tmp_path / "credentials", adapter, factory=Connection)
        try:
            await recovered.start()
            await until(lambda: recovered.state == "connected")
            assert not (await recovered.store.get())["account_switch_pending"]
            assert not (await adapter.pull_outbound(source.binding_id, {"limit": 10}))["items"]
            recovered.connection.send_private_message_segments.assert_not_awaited()
            row = await host.ledger.run(lambda c: dict(c.execute(
                "SELECT * FROM channel_outbox WHERE id=?", (item["outbox_id"],)).fetchone()))
            assert row["status"] == "expired" and row["lease_token"] == ""
        finally:
            await recovered.close()


async def test_idle_ingress_waits_once_until_cancelled(tmp_path):
    service = await configured(tmp_path)
    entered = asyncio.Event()
    async def receive(*, timeout):
        assert timeout is None
        entered.set()
        await asyncio.Event().wait()
    connection = Connection()
    connection.receive_message = AsyncMock(side_effect=receive)
    worker = asyncio.create_task(service._receive(connection))
    try:
        await entered.wait()
        await asyncio.sleep(0)
        connection.receive_message.assert_awaited_once_with(timeout=None)
        service.bridge.handle_platform_inbound.assert_not_awaited()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("action", ["master_off", "stop", "close"])
async def test_fully_subscribed_idle_delivery_exits_on_lifecycle_event(tmp_path, monkeypatch, action):
    from app.agent_server import nekopower_mount
    from nekopower.host.platform_adapters import PlatformAdapterRegistry

    enabled = True
    service = await configured(tmp_path, enabled=lambda: enabled)
    parked, receiving = asyncio.Event(), asyncio.Event()
    bridge_listeners, connect_listeners = set(), set()

    def subscribe_bridge(plugin_id, callback):
        assert plugin_id == PLUGIN_ID
        bridge_listeners.add(callback)
        return lambda: bridge_listeners.discard(callback)

    class HookedConnection(Connection):
        def add_connect_listener(self, callback):
            connect_listeners.add(callback)
            return lambda: connect_listeners.discard(callback)

        async def receive_message(self, *, timeout):
            assert timeout is None
            receiving.set()
            return await self.messages.get()

    service.factory = HookedConnection
    service.bridge.subscribe_outbound = subscribe_bridge
    original_park = service._park

    async def park(delay, *, enabled_recheck=None):
        assert enabled_recheck is None, "master switch must also be event-driven"
        assert delay is None, "both subscriptions must select an indefinite, timer-free wait"
        parked.set()
        await original_park(delay, enabled_recheck=enabled_recheck)

    monkeypatch.setattr(service, "_park", park)
    registry = PlatformAdapterRegistry()
    registry.register(QQ_DESCRIPTOR, service)
    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: SimpleNamespace(platform_adapters=registry))
    try:
        await service.start()
        await asyncio.wait_for(parked.wait(), 2)
        await asyncio.wait_for(receiving.wait(), 2)
        connection, task = service.connection, service.task
        assert bridge_listeners and connect_listeners and not task.done()
        assert service.wake in service._listeners
        service.bridge.pull_outbound.assert_awaited_once()
        if action == "master_off":
            enabled = False
            nekopower_mount.notify_platform_enabled_changed()
            await asyncio.wait_for(asyncio.shield(task), 2)
        else:
            await asyncio.wait_for(getattr(service, action)(), 2)
        assert task.done() and connection.disconnected
        assert not bridge_listeners and not connect_listeners
        assert service.wake not in service._listeners
        service.bridge.pull_outbound.assert_awaited_once()
        connection.send_private_message_segments.assert_not_awaited()
        connection.send_group_message_segments.assert_not_awaited()
        assert service.state == ("error" if action == "master_off" else "stopped")
    finally:
        await registry.close()


@pytest.mark.parametrize("auto_connect", [False, True])
async def test_legacy_enable_restores_disconnected_qq_only_when_opted_in(tmp_path, monkeypatch, auto_connect):
    from app.agent_server import api_routes, nekopower_mount
    from app.agent_server.platforms import catalog

    modules = SimpleNamespace(analyzer_enabled=True, analyzer_profile={})
    monkeypatch.setattr(api_routes, "Modules", modules)
    monkeypatch.setattr(api_routes, "forget_turns_for_task_agents", lambda: None)
    command = api_routes.admin_control
    monkeypatch.setattr(api_routes, "admin_control", AsyncMock())
    tasks = []
    def track(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task
    monkeypatch.setattr(api_routes, "_create_tracked_task", track)
    service = await configured(tmp_path, enabled=lambda: modules.analyzer_enabled)
    await service.set_auto_connect(auto_connect=auto_connect, revision=1)
    connected, parked = asyncio.Event(), asyncio.Event()
    class HookedConnection(Connection):
        async def connect(self):
            await super().connect()
            connected.set()
        def add_connect_listener(self, callback):
            return lambda: None
        async def receive_message(self, *, timeout):
            assert timeout is None
            return await self.messages.get()
    service.factory = HookedConnection
    service.bridge.subscribe_outbound = lambda plugin, callback: lambda: None
    original_park = service._park
    async def park(delay, *, enabled_recheck=None):
        assert enabled_recheck is None, "master switch must also be event-driven"
        assert delay is None
        parked.set()
        await original_park(delay, enabled_recheck=enabled_recheck)
    monkeypatch.setattr(service, "_park", park)
    host = qq_host(service)
    monkeypatch.setattr(nekopower_mount, "peek_host", lambda: host)
    monkeypatch.setattr(nekopower_mount, "ready_host", AsyncMock(return_value=host))
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: modules.analyzer_enabled)
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    # Exercise the adapter's policy too, even if catalog selection is overbroad.
    monkeypatch.setattr(catalog, "configured_platform_ids", AsyncMock(return_value=("qq-official",)))
    try:
        await service.start()
        await asyncio.wait_for(connected.wait(), 2)
        await asyncio.wait_for(parked.wait(), 2)
        previous, running = service.connection, service.task
        await command({"action": "disable_analyzer"})
        await asyncio.wait_for(asyncio.shield(running), 2)
        assert previous.disconnected
        connected.clear()
        await command({"action": "enable_analyzer"})
        assert len(tasks) == 1
        await asyncio.wait_for(tasks[0], 2)
        if auto_connect:
            await asyncio.wait_for(connected.wait(), 2)
            assert service.connection is not previous
        else:
            assert not connected.is_set() and service.connection is None
            assert service.task is None or (service.task is running and running.done())
        await command({"action": "enable_analyzer"})
        assert len(tasks) == 1
    finally:
        await host.platform_adapters.close()
        await asyncio.gather(*tasks, return_exceptions=True)

async def test_restore_joins_worker_that_is_releasing_disabled_send_fence(tmp_path):
    enabled = True
    releasing, release, connected, joining = (asyncio.Event() for _ in range(4))
    service = await configured(tmp_path, enabled=lambda: enabled)
    await service.set_auto_connect(auto_connect=True, revision=1)
    class EventConnection(Connection):
        async def connect(self):
            await super().connect()
            connected.set()
        def add_connect_listener(self, callback):
            return lambda: None
        async def receive_message(self, *, timeout):
            return await self.messages.get()
    service.factory = EventConnection
    service.bridge.subscribe_outbound = lambda *args: lambda: None
    item = {'outbox_id': 'reply', 'attempt_token': 'attempt'}
    service.bridge.pull_outbound.side_effect = [{'items': [item]}, {'items': []}]
    async def begin(*args):
        nonlocal enabled
        enabled = False
        return {'ok': True}
    async def release_fence(*args):
        releasing.set()
        await release.wait()
        return {'ok': True}
    service.bridge.begin_outbound_delivery.side_effect = begin
    service.bridge.release_outbound_delivery.side_effect = release_fence
    restore = None
    try:
        await service.start()
        await asyncio.wait_for(releasing.wait(), 2)
        old, connection = service.task, service.connection
        assert service._disconnecting and not old.done()
        enabled = True
        connected.clear()
        original_join = service._join_exiting_connection
        async def join():
            joining.set()
            await original_join()
        service._join_exiting_connection = join
        restore = asyncio.create_task(service.restore_connection())
        await asyncio.wait_for(joining.wait(), 2)
        assert not restore.done()
        release.set()
        await asyncio.wait_for(restore, 2)
        await asyncio.wait_for(connected.wait(), 2)
        assert old.done() and connection.disconnected
        assert service.task is not old and service.connection is not connection
        service.bridge.release_outbound_delivery.assert_awaited_once()
    finally:
        release.set()
        if restore is not None:
            await asyncio.gather(restore, return_exceptions=True)
        await service.close()


@pytest.mark.parametrize("explicit_stop", [False, True])
async def test_ack_reenabled_resets_disabled_grace_backoff(tmp_path, monkeypatch, explicit_stop):
    from app.agent_server.platforms import builtin_qq as module
    enabled = False
    service = await configured(tmp_path, enabled=lambda: enabled)
    clock = [100.0]
    pauses = []
    operation = AsyncMock(side_effect=[sqlite3.OperationalError("busy")] * 4 + [True])
    async def sleep(delay):
        nonlocal enabled
        pauses.append(delay)
        clock[0] += 3.0  # Expire disabled grace before retry observes re-enable.
        enabled = True
    try:
        with monkeypatch.context() as patch:
            patch.setattr(module, "asyncio", SimpleNamespace(
                sleep=sleep, get_running_loop=lambda: SimpleNamespace(time=lambda: clock[0])))
            patch.setattr(module, "monotonic", lambda: clock[0])
            if explicit_stop:
                with pytest.raises(module._InboundRetryExpired):
                    await service._bridge_retry(operation, stop_when_disabled=False, deadline=102.0)
                assert operation.await_count == 1
            else:
                assert await service._bridge_retry(operation, stop_when_disabled=False)
                assert pauses == pytest.approx([.1, .2, .4, .8])
    finally:
        await service.close()
