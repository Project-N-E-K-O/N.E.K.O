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
from nekopower.host.builtin_qq import BuiltinQQ, PLATFORM, PLUGIN_ID, QQ_SOURCE, QQ_DESCRIPTOR, normalize_message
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
        bound_platform_for_plugin=AsyncMock(return_value=PLATFORM),
        handle_inbound=AsyncMock(return_value={"accepted": True}),
        handle_platform_inbound=AsyncMock(return_value={"accepted": True}),
        pull_outbound=AsyncMock(return_value={"items": []}),
        ack_outbound=AsyncMock(return_value={"ok": True}),
        kick_recovery=Mock(),
    )


class Connection:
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
        await until(lambda: service.received == 1)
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
    await service._send_item(connection, item)
    getattr(connection, method).assert_awaited_once_with("peer", [
        {"type": "reply", "data": {"id": "incoming-1"}}, {"type": "text", "data": {"text": "喵"}},
    ], raise_errors=True, expand_cq=False)
    ack = service.bridge.ack_outbound.call_args.args[1]
    assert ack["status"] == "delivered" and ack["attempt_token"] == "lease"
    getattr(connection, method).return_value = None
    await service._send_item(connection, item)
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
        await service._deliver(connection)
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
    task = asyncio.create_task(service._send_item(Connection(), {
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
    await service._send_item(connection, {
        "outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "in",
        "chat_type": "group", "external_chat_id": "g", "text": "reply",
    })
    assert (await service.snapshot())["last_delivery"] == "RuntimeError:40054002"
    assert "secret-and-message-body" not in json.dumps(await service.snapshot())
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == "unknown_delivery"
    connection.send_group_message_segments.side_effect = None
    await service._send_item(connection, {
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
        service.bridge.bind_plugin_platform.side_effect = ValueError("platform_already_bound")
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
    ready = AsyncMock(return_value=SimpleNamespace(platform_adapters=SimpleNamespace(restore_connections=AsyncMock())))
    monkeypatch.setattr(paths, "data_root", lambda: tmp_path)
    monkeypatch.setattr(nekopower_mount, "nekopower_on", lambda: on)
    monkeypatch.setattr(nekopower_mount, "ready_host", ready)
    monkeypatch.setattr(nekopower_mount, "_platform_restore_stopping", False)
    await nekopower_mount.restore_platform_connections()
    if on and configured_auto:
        ready.assert_awaited_once()
        ready.return_value.platform_adapters.restore_connections.assert_awaited_once_with(("qq-official",))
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
    from nekopower.host.builtin_qq import builtin_qq_settings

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
    monkeypatch.setattr("nekopower.host.builtin_qq.builtin_qq_settings", lambda root: store)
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
    await service._send_item(conn, {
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
    await service._send_item(connection, {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "m",
        "external_chat_id": "owner", "chat_type": "dm", "text": "reply"})
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == expected


async def test_pending_master_restore_cannot_override_explicit_stop(tmp_path, monkeypatch):
    from app.agent_server import nekopower_mount
    from nekopower.host import platform_adapters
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
async def test_qr_switch_retires_old_bot_before_persisting_credentials(tmp_path):
    service = await configured(tmp_path)
    seen = []
    async def retire(*args, **kwargs):
        seen.append((kwargs, (await service.store.get())["app_id"]))
    service.bridge.bind_plugin_platform.side_effect = retire
    service.qr_login.poll = AsyncMock(return_value=({}, {"revision": 1, "app_id": "999999",
        "client_secret": "new-secret", "sandbox": False, "user_openid": "owner"}))
    service._start_locked = AsyncMock(return_value={})
    await service.qr_poll(session_id="qr")
    assert seen == [({"enabled": False, "retire_inbound": True}, "123456")]
    assert (await service.store.get())["app_id"] == "999999"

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
    worker = asyncio.create_task(service._deliver(connection))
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
    worker = asyncio.create_task(service._deliver(connection))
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


async def test_inbound_retries_same_payload_before_receiving_next_event(tmp_path):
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
async def test_inbound_retry_stops_without_consuming_next_event(tmp_path, stop_mode):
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
        if stop_mode == "cancel":
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(worker, 1)
        else:
            enabled = False
            with pytest.raises(RuntimeError, match="nekopower_disabled"):
                await asyncio.wait_for(worker, 1)
        assert service.received == 1
        service.bridge.handle_platform_inbound.assert_awaited_once()
        assert connection.messages.qsize() == 1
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
