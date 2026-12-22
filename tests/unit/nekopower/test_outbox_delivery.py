"""Platform-neutral outbox delivery tests, plus the concrete transports it is driven with.

The generic half uses a fake transport and a made-up platform; the QQ and OneBot
halves prove that each real transport honours the same ``send_text_delivery``
contract. A last guard keeps ``nekopower/`` free of platform-specific modules.
"""
import ast
import asyncio
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from nekopower.host.outbox_delivery import OutboxTextDelivery
from utils.connection.base import OutboundNotSentError, TextDeliveryTransport

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]

# A made-up platform for everything that does not depend on a real transport.
PLUGIN_ID = "@host:mock_sms"
PLATFORM = "mock_sms"
# The real QQ transport is exercised under its own binding id.
QQ_PLUGIN_ID = "@host:qq_official"
QQ_PLATFORM = "qq_official"


def bridge():
    return SimpleNamespace(
        pull_outbound=AsyncMock(return_value={"items": []}),
        begin_outbound_delivery=AsyncMock(return_value={"ok": True}),
        release_outbound_delivery=AsyncMock(return_value={"ok": True}),
        ack_outbound=AsyncMock(return_value={"ok": True}),
    )


def make_service(plugin_id=PLUGIN_ID, **kwargs):
    return OutboxTextDelivery(bridge(), plugin_id=plugin_id, **kwargs)


class Transport:
    """A transport that satisfies ``TextDeliveryTransport`` and nothing platform-specific."""

    def __init__(self):
        self.connected = False
        self.send_text_delivery = AsyncMock(return_value="out-id")

    def is_connected(self):
        return self.connected


def item_of(chat_type="group", **overrides):
    base = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming-1",
            "text": "喵", "external_chat_id": "peer", "chat_type": chat_type}
    base.update(overrides)
    return base


async def until(predicate):
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(.01)
    assert predicate()


def acked_status(service):
    return service.bridge.ack_outbound.call_args.args[1]["status"]


async def stop_worker(worker):
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


# ── generic delivery behaviour ──────────────────────────────────────────────

def test_fake_transport_satisfies_the_protocol():
    assert isinstance(Transport(), TextDeliveryTransport)


@pytest.mark.parametrize("plugin_id", ["", "   ", None])
def test_blank_plugin_id_is_rejected(plugin_id):
    with pytest.raises(ValueError):
        OutboxTextDelivery(bridge(), plugin_id=plugin_id)


@pytest.mark.parametrize("chat_type", ["group", "dm"])
async def test_delivery_passes_the_reply_anchor_and_acks(chat_type):
    service = make_service()
    transport = Transport()
    await service.send_item(transport, item_of(chat_type))
    transport.send_text_delivery.assert_awaited_once_with(
        chat_type=chat_type, chat_id="peer", text="喵", reply_to_message_id="incoming-1",
    )
    service.bridge.begin_outbound_delivery.assert_awaited_once()
    assert service.bridge.begin_outbound_delivery.call_args.args[0] == PLUGIN_ID
    ack = service.bridge.ack_outbound.call_args.args[1]
    assert service.bridge.ack_outbound.call_args.args[0] == PLUGIN_ID
    assert ack["status"] == "delivered" and ack["attempt_token"] == "lease"
    assert ack["external_msg_id"] == "out-id"
    assert service.sent == 1 and service.last_delivery == "delivered"


async def test_missing_message_id_stays_uncertain():
    service = make_service()
    transport = Transport()
    transport.send_text_delivery.return_value = None
    await service.send_item(transport, item_of())
    assert acked_status(service) == "unknown_delivery"
    assert service.sent == 0 and service.last_delivery == "missing_message_id"


async def test_unexpected_errors_are_redacted_and_uncertain():
    service = make_service()
    transport = Transport()
    error = RuntimeError("secret-and-message-body")
    error.err_code = 40054002
    transport.send_text_delivery.side_effect = error
    await service.send_item(transport, item_of())
    assert service.last_delivery == "RuntimeError:40054002"
    assert "secret-and-message-body" not in json.dumps({"last_delivery": service.last_delivery})
    assert acked_status(service) == "unknown_delivery"
    transport.send_text_delivery.side_effect = None
    await service.send_item(transport, item_of(outbox_id=2, attempt_token="lease2"))
    assert service.last_delivery == "delivered"


async def test_a_definite_rejection_is_failed_and_retryable():
    service = make_service()
    transport = Transport()
    transport.send_text_delivery.side_effect = OutboundNotSentError(
        "body-never-shown", diagnostic="SomeRejection", err_code=7)
    await service.send_item(transport, item_of())
    assert acked_status(service) == "failed"
    assert service.last_delivery == "SomeRejection:7"
    assert "body-never-shown" not in service.last_delivery


@pytest.mark.parametrize("diagnostic", ["has spaces and a secret", "x" * 80, "", "9starts-with-digit"])
async def test_unsafe_diagnostic_labels_fall_back_to_the_class_name(diagnostic):
    service = make_service()
    transport = Transport()
    transport.send_text_delivery.side_effect = OutboundNotSentError("r", diagnostic=diagnostic)
    await service.send_item(transport, item_of())
    assert service.last_delivery == "OutboundNotSentError"
    assert acked_status(service) == "failed"


async def test_non_integer_error_codes_are_not_reported():
    service = make_service()
    transport = Transport()
    transport.send_text_delivery.side_effect = OutboundNotSentError("r", diagnostic="Safe", err_code="secret")
    await service.send_item(transport, item_of())
    assert service.last_delivery == "Safe"


async def test_bridge_backoff_is_cancellable():
    import sqlite3
    service = make_service()
    service.bridge.pull_outbound.side_effect = sqlite3.OperationalError("busy")
    transport = Transport()
    transport.connected = True
    worker = asyncio.create_task(service.deliver(transport))
    await asyncio.wait_for(until(lambda: service.bridge.pull_outbound.await_count > 0), 1)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker, 1)


async def test_deliver_waits_for_connect_and_wakes_without_polling():
    service = make_service()
    transport = Transport()
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.sleep(0.15)
        service.bridge.pull_outbound.assert_not_awaited()
        transport.connected = True
        service.wake()
        await asyncio.wait_for(until(lambda: service.bridge.pull_outbound.await_count > 0), 1)
        assert service.bridge.pull_outbound.call_args.args == (PLUGIN_ID, {"limit": 1})
        # Nothing is due and nothing changed: the loop must stay parked, not poll.
        await asyncio.sleep(0.15)
        assert service.bridge.pull_outbound.await_count == 1
    finally:
        await stop_worker(worker)


async def test_delivery_fence_failure_never_calls_the_transport():
    service = make_service()
    service.bridge.begin_outbound_delivery.return_value = {"ok": False}
    transport = Transport()
    await service.send_item(transport, {"outbox_id": 1, "attempt_token": "stale"})
    transport.send_text_delivery.assert_not_awaited()
    service.bridge.ack_outbound.assert_not_awaited()


async def test_cancel_before_the_sender_is_entered_releases_the_fence():
    service = make_service()

    async def slow_fence(*_args):
        await asyncio.sleep(10)

    service.bridge.begin_outbound_delivery.side_effect = slow_fence
    transport = Transport()
    task = asyncio.create_task(service.send_item(transport, item_of()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)
    transport.send_text_delivery.assert_not_awaited()
    service.bridge.release_outbound_delivery.assert_awaited_once()
    assert service.bridge.release_outbound_delivery.call_args.args[0] == PLUGIN_ID


async def test_disabled_after_the_fence_releases_without_sending():
    service = make_service()
    state = {"on": True}
    service.enabled = lambda: state["on"]

    async def fence(*_args):
        state["on"] = False
        return {"ok": True}

    service.bridge.begin_outbound_delivery.side_effect = fence
    transport = Transport()
    with pytest.raises(RuntimeError, match="nekopower_disabled"):
        await service.send_item(transport, item_of())
    transport.send_text_delivery.assert_not_awaited()
    service.bridge.release_outbound_delivery.assert_awaited_once()


async def test_cancel_during_the_send_marks_the_delivery_uncertain():
    service = make_service()
    transport = Transport()
    entered = asyncio.Event()

    async def hang(**_kwargs):
        entered.set()
        await asyncio.sleep(10)

    transport.send_text_delivery.side_effect = hang
    task = asyncio.create_task(service.send_item(transport, item_of()))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)
    assert acked_status(service) == "unknown_delivery"
    service.bridge.release_outbound_delivery.assert_not_awaited()


async def test_send_timeout_is_uncertain_and_does_not_leak():
    service = make_service(send_timeout=0.1)
    transport = Transport()

    async def hang(**_kwargs):
        await asyncio.sleep(10)

    transport.send_text_delivery.side_effect = hang
    await service.send_item(transport, item_of())
    assert acked_status(service) == "unknown_delivery"
    assert service.last_delivery == "TimeoutError"


# ── the real outbox ledger, driven by the generic sender ────────────────────

@pytest.mark.parametrize("operation", ["release", "failed", "unknown", "revoke", "unbind"])
async def test_real_outbox_fence_never_replays_uncertain_or_retired_delivery(tmp_path, operation):
    from tests.unit.nekopower.host_fakes import make_host

    host = make_host(tmp_path)
    adapter = host.channel_adapter
    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        await adapter.set_channel_policy(platform=PLATFORM, external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=True)
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=PLUGIN_ID, platform=PLATFORM,
            external_chat_id="g", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type="group",
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(PLUGIN_ID, {"limit": 1}))["items"]
        assert item["chat_type"] == "group"
        assert (await adapter.begin_outbound_delivery(PLUGIN_ID, dict(item, attempt_token="stale")))["ok"] is False
        assert (await adapter.begin_outbound_delivery(PLUGIN_ID, item))["ok"] is True
        assert (await adapter.begin_outbound_delivery(PLUGIN_ID, item))["ok"] is False
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
        if operation == "release":
            stale = await adapter.release_outbound_delivery(PLUGIN_ID, dict(item, attempt_token="stale"))
            assert stale["changed"] is False
            assert (await adapter.release_outbound_delivery(PLUGIN_ID, item))["changed"] is True
            replacement, = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
            assert replacement["attempt_token"] != item["attempt_token"]
        elif operation == "failed":
            result = await adapter.ack_outbound(PLUGIN_ID, dict(item, status="failed"))
            assert result["status"] == "pending"
            assert result["attempts"] == 1
            duplicate = await adapter.ack_outbound(PLUGIN_ID, dict(item, status="failed"))
            assert duplicate["changed"] is False
        else:
            if operation == "revoke":
                await adapter.set_channel_policy(platform=PLATFORM, external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=False)
            elif operation == "unbind":
                await adapter.unbind_plugin_platform(PLUGIN_ID)
            else:
                assert (await adapter.ack_outbound(PLUGIN_ID, dict(item, status="unknown_delivery")))["status"] == "unknown_delivery"
            assert (await adapter.release_outbound_delivery(PLUGIN_ID, item))["changed"] is False
            assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
    finally:
        await host.shutdown()


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("operation,reason", [
    ("disable", "plugin_disabled"), ("rebind", "plugin_rebound"),
    ("delete", "channel_deleted"), ("chat_type", "channel_type_changed"),
])
async def test_retired_outbox_cannot_be_revived_by_failed_ack(tmp_path, started, operation, reason):
    from tests.unit.nekopower.host_fakes import make_host

    host = make_host(tmp_path)
    adapter = host.channel_adapter
    now = [1000.0]
    adapter._clock = lambda: now[0]
    policy = dict(platform=PLATFORM, external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=True)
    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        await adapter.set_channel_policy(**policy)
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=PLUGIN_ID, platform=PLATFORM,
            external_chat_id="g", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type="group",
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
        if started:
            assert (await adapter.begin_outbound_delivery(PLUGIN_ID, item))["ok"] is True
        if operation == "disable":
            await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM, enabled=False)
        elif operation == "rebind":
            await adapter.bind_plugin_platform(PLUGIN_ID, "other_platform")
        elif operation == "delete":
            assert await adapter.delete_channel_policy(PLATFORM, "g")
        else:
            await adapter.set_channel_policy(**dict(policy, chat_type="dm"))
        row = await adapter._ledger.run(lambda conn: dict(conn.execute(
            "SELECT status, last_error, lease_token FROM channel_outbox WHERE id = ?", (item["outbox_id"],),
        ).fetchone()))
        expected = "unknown_delivery" if started else "expired"
        assert row == dict(status=expected, last_error=reason, lease_token="")
        # Restore the original policy before a late ACK and let all backoff expire.
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        await adapter.set_channel_policy(**policy)
        result = await adapter.ack_outbound(PLUGIN_ID, dict(item, status="failed"))
        assert result["status"] == expected and result["changed"] is False
        assert (await adapter.release_outbound_delivery(PLUGIN_ID, item))["changed"] is False
        now[0] += 600
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
    finally:
        await host.shutdown()


# ── OneBot honours the same contract ────────────────────────────────────────

def make_onebot(connected):
    from utils.connection.onebot import OneBotClient

    client = OneBotClient(onebot_url="ws://127.0.0.1:1")
    if connected:
        client._main_client = object()
    return client


async def test_disconnected_onebot_reports_a_definite_failure():
    client = make_onebot(connected=False)
    service = make_service()
    await service.send_item(client, item_of("group"))
    assert acked_status(service) == "failed"
    assert service.last_delivery == "ConnectionError"


class FakeSocket:
    def __init__(self, close_code):
        self.close_code = close_code


async def test_closed_forward_socket_is_a_definite_failure():
    client = make_onebot(connected=False)
    client._main_client = FakeSocket(1006)
    service = make_service()
    await service.send_item(client, item_of("group"))
    assert acked_status(service) == "failed"
    assert service.last_delivery == "ConnectionError"
    assert client._main_client is None


async def test_closed_main_socket_switches_to_a_live_connection():
    client = make_onebot(connected=False)
    dead, live = FakeSocket(1006), FakeSocket(None)
    client._main_client = dead
    client._connected_clients = {dead, live}
    client.send_group_message_segments = AsyncMock(return_value="ob-3")
    service = make_service()
    await service.send_item(client, item_of("group"))
    assert client._main_client is live and client._connected_clients == {live}
    assert acked_status(service) == "delivered"


async def test_onebot_rejects_an_unknown_chat_type_before_sending():
    client = make_onebot(connected=True)
    with pytest.raises(OutboundNotSentError):
        await client.send_text_delivery(chat_type="channel", chat_id="1", text="x")


@pytest.mark.parametrize("chat_type,method", [
    ("group", "send_group_message_segments"), ("dm", "send_private_message_segments"),
])
async def test_onebot_text_delivery_sends_one_reply_and_one_text_segment(chat_type, method):
    client = make_onebot(connected=True)
    setattr(client, method, AsyncMock(return_value="ob-1"))
    service = make_service()
    await service.send_item(client, item_of(chat_type))
    getattr(client, method).assert_awaited_once_with("peer", [
        {"type": "reply", "data": {"id": "incoming-1"}}, {"type": "text", "data": {"text": "喵"}},
    ])
    assert acked_status(service) == "delivered"
    getattr(client, method).return_value = None
    await service.send_item(client, item_of(chat_type))
    assert acked_status(service) == "unknown_delivery"


async def test_onebot_without_a_reply_anchor_sends_text_only():
    client = make_onebot(connected=True)
    client.send_group_message_segments = AsyncMock(return_value="ob-2")
    assert await client.send_text_delivery(chat_type="group", chat_id="9", text="hi") == "ob-2"
    client.send_group_message_segments.assert_awaited_once_with(
        "9", [{"type": "text", "data": {"text": "hi"}}])


# ── the QQ Open Platform honours the same contract ──────────────────────────

def qq_connection():
    from utils.connection.qq.open_platform import QQOpenPlatformConnection

    return QQOpenPlatformConnection(app_id="123", client_secret="test-only")


def test_qq_connection_satisfies_the_transport_protocol():
    assert isinstance(qq_connection(), TextDeliveryTransport)


@pytest.mark.parametrize("chat_type", ["group", "dm"])
@pytest.mark.parametrize("failure", ["", "token", "api"])
async def test_real_transport_reply_anchor_and_error_reporting(chat_type, failure):
    from utils.connection.qq.open_platform import QQOpenPlatformAPIError

    service = make_service(QQ_PLUGIN_ID)
    conn = qq_connection()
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
    await service.send_item(conn, item_of(chat_type, reply_to_message_id=anchor,
                                           external_chat_id="test-target", text="test reply"))
    if not failure:
        body = conn._api.call_args.kwargs["payload"]
        assert body["msg_id"] == anchor
        assert body["msg_seq"] == 1
        assert body["content"] == "test reply" and "markdown" not in body
        if chat_type == "group":
            assert body["msg_type"] == 0
        assert service.sent == 1
        assert service.last_delivery == "delivered"
        assert acked_status(service) == "delivered"
    else:
        assert service.sent == 0
        assert service.last_delivery == ("QQMessageNotSent" if failure == "token" else "QQOpenPlatformAPIError:40054002")
        assert "private-body-never-show" not in json.dumps({"last_delivery": service.last_delivery})
        assert acked_status(service) == "failed"
        assert conn._api.await_count == (0 if failure == "token" else 1)
        # The legacy contract for callers that do not opt in is unchanged.
        send = conn.send_group_message_segments if chat_type == "group" else conn.send_private_message_segments
        assert await send("test-target", [{"type": "text", "data": {"text": "test"}}]) is None


@pytest.mark.parametrize("status,expected", [
    (0, "unknown_delivery"), (200, "unknown_delivery"), (202, "unknown_delivery"),
    (302, "unknown_delivery"), (400, "failed"), (429, "failed"), (500, "unknown_delivery"),
])
async def test_only_definitive_rejections_are_retried(status, expected):
    from utils.connection.qq.open_platform import QQOpenPlatformAPIError

    service = make_service(QQ_PLUGIN_ID)
    conn = qq_connection()
    conn.send_private_message_segments = AsyncMock(side_effect=QQOpenPlatformAPIError(
        method="POST", path="/redacted", http_status=status, err_code=1, message="private"))
    await service.send_item(conn, item_of("dm", external_chat_id="owner"))
    assert acked_status(service) == expected
    assert "private" not in service.last_delivery


def test_qq_not_sent_error_is_the_neutral_contract_type():
    from utils.connection.qq.open_platform import QQMessageNotSent

    error = QQMessageNotSent("TimeoutError")
    assert isinstance(error, OutboundNotSentError) and isinstance(error, RuntimeError)
    assert error.diagnostic == "QQMessageNotSent" and error.err_code is None


@pytest.mark.parametrize("chat_type", ["group", "dm"])
@pytest.mark.parametrize("rejection_status", [200, 401])
@pytest.mark.parametrize("failure,expected", [
    ("refresh_success", "delivered"),
    ("refresh_transport", "failed"), ("refresh_api", "failed"),
    ("retry_token", "failed"), ("retry_token_rejected", "failed"),
    ("retry_5xx_token_code", "unknown_delivery"),
    ("retry_304023", "unknown_delivery"), ("retry_304024", "unknown_delivery"),
    ("retry_transport", "unknown_delivery"),
    ("retry_5xx", "unknown_delivery"), ("transport", "unknown_delivery"),
    ("5xx", "unknown_delivery"), ("5xx_token_code", "unknown_delivery"),
    ("3xx_token_code", "unknown_delivery"),
])
async def test_real_token_refresh_preserves_definitive_rejection(chat_type, rejection_status, failure, expected):
    import httpx2 as httpx
    from tests.unit.test_qq_open_platform_api_v2 import _conn, _Response
    from utils.connection.qq.open_platform import ERR_TOKEN_INVALID, QQOpenPlatformAPIError

    rejected = _Response({"err_code": ERR_TOKEN_INVALID}, status_code=rejection_status)
    timeout = httpx.ReadTimeout("private transport details")
    server_error = _Response({"err_code": 1}, status_code=503)
    if failure in ("transport", "5xx", "5xx_token_code", "3xx_token_code"):
        response = {"transport": timeout, "5xx": server_error,
                    "5xx_token_code": _Response({"err_code": ERR_TOKEN_INVALID}, status_code=503),
                    "3xx_token_code": _Response({"err_code": ERR_TOKEN_INVALID}, status_code=302)}[failure]
        script = [response]
    else:
        script = [rejected]
        if failure == "retry_transport":
            script.append(timeout)
        elif failure == "retry_5xx":
            script.append(server_error)
        elif failure == "retry_token_rejected":
            script.append(rejected)
        elif failure == "retry_5xx_token_code":
            script.append(_Response({"err_code": ERR_TOKEN_INVALID}, status_code=503))
        elif failure in ("retry_304023", "retry_304024"):
            script.append(_Response({"err_code": int(failure.removeprefix("retry_"))}))
    conn = _conn(script)
    conn._ensure_token = AsyncMock()
    conn._refresh_token = AsyncMock()
    if failure == "refresh_transport":
        conn._refresh_token.side_effect = timeout
    elif failure == "refresh_api":
        conn._refresh_token.side_effect = QQOpenPlatformAPIError(method="POST", path="/token", http_status=503)
    elif failure == "retry_token":
        conn._ensure_token.side_effect = [None, None, timeout]
    service = make_service(QQ_PLUGIN_ID)
    await service.send_item(conn, item_of(chat_type, reply_to_message_id="anchor",
                                           external_chat_id="target", text="hello"))
    assert acked_status(service) == expected
    retried = failure == "refresh_success" or (failure.startswith("retry_") and failure != "retry_token")
    assert len(conn._http.calls) == (2 if retried else 1)
    assert conn._refresh_token.await_count == (
        0 if failure in ("transport", "5xx", "5xx_token_code", "3xx_token_code") else 1)
    assert "private" not in service.last_delivery


@pytest.mark.parametrize("status", [200, 202])
@pytest.mark.parametrize("code_key", ["code", "err_code"])
@pytest.mark.parametrize("code", [304023, 304024])
async def test_2xx_business_code_keeps_real_outbox_fenced(tmp_path, status, code_key, code):
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.test_qq_open_platform_api_v2 import _conn, _Response

    host = make_host(tmp_path)
    adapter = host.channel_adapter
    now = [1000.0]
    adapter._clock = lambda: now[0]
    conn = _conn([_Response({code_key: code}, status_code=status)])
    service = OutboxTextDelivery(adapter, plugin_id=QQ_PLUGIN_ID)
    try:
        await adapter.bind_plugin_platform(QQ_PLUGIN_ID, QQ_PLATFORM)
        await adapter.set_channel_policy(
            platform=QQ_PLATFORM, external_chat_id="g", chat_type="group",
            lanlan_name="cat", authorized=True,
        )
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=QQ_PLUGIN_ID, platform=QQ_PLATFORM,
            external_chat_id="g", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type="group",
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(QQ_PLUGIN_ID, {}))["items"]
        await service.send_item(conn, item)
        row = await adapter._ledger.run(lambda db: dict(db.execute(
            "SELECT status, lease_token, attempts FROM channel_outbox WHERE id = ?",
            (item["outbox_id"],),
        ).fetchone()))
        assert row == dict(status="unknown_delivery", lease_token="", attempts=0)
        assert len(conn._http.calls) == 1
        assert service.sent == 0
        # Neither a late failed ACK nor expiration of retry/lease delays may replay it.
        late_ack = await adapter.ack_outbound(QQ_PLUGIN_ID, dict(item, status="failed"))
        assert late_ack["changed"] is False
        assert late_ack["status"] == "unknown_delivery"
        now[0] += 600
        assert (await adapter.pull_outbound(QQ_PLUGIN_ID, {}))["items"] == []
    finally:
        await host.shutdown()


@pytest.mark.parametrize("chat_type", ["group", "dm"])
@pytest.mark.parametrize("code_key", ["code", "err_code"])
async def test_repeated_token_rejection_retries_real_outbox(tmp_path, chat_type, code_key):
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.test_qq_open_platform_api_v2 import _conn, _Response
    from utils.connection.qq.open_platform import ERR_TOKEN_INVALID

    host = make_host(tmp_path)
    adapter = host.channel_adapter
    now = [1000.0]
    adapter._clock = lambda: now[0]
    conn = _conn([_Response({code_key: ERR_TOKEN_INVALID}) for _ in range(2)])
    conn._ensure_token = AsyncMock()
    conn._refresh_token = AsyncMock()
    service = OutboxTextDelivery(adapter, plugin_id=QQ_PLUGIN_ID)
    try:
        await adapter.bind_plugin_platform(QQ_PLUGIN_ID, QQ_PLATFORM)
        await adapter.set_channel_policy(
            platform=QQ_PLATFORM, external_chat_id="target", chat_type=chat_type,
            lanlan_name="cat", authorized=True,
        )
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=QQ_PLUGIN_ID, platform=QQ_PLATFORM,
            external_chat_id="target", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type=chat_type,
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(QQ_PLUGIN_ID, {}))["items"]
        await service.send_item(conn, item)
        row = await adapter._ledger.run(lambda db: dict(db.execute(
            "SELECT status, lease_token, attempts FROM channel_outbox WHERE id = ?",
            (item["outbox_id"],),
        ).fetchone()))
        assert row == dict(status="pending", lease_token="", attempts=1)
        assert len(conn._http.calls) == 2
        conn._refresh_token.assert_awaited_once()
        assert service.sent == 0
        assert (await adapter.pull_outbound(QQ_PLUGIN_ID, {}))["items"] == []

        # Once backoff elapses and the token recovers, the same row can be delivered.
        now[0] += 60
        retry, = (await adapter.pull_outbound(QQ_PLUGIN_ID, {}))["items"]
        assert retry["outbox_id"] == item["outbox_id"]
        assert retry["attempt_token"] != item["attempt_token"]
        await service.send_item(conn, retry)
        status = await adapter._ledger.run(lambda db: db.execute(
            "SELECT status FROM channel_outbox WHERE id = ?", (item["outbox_id"],),
        ).fetchone()[0])
        assert status == "delivered"
        assert len(conn._http.calls) == 3
        assert service.sent == 1
    finally:
        await host.shutdown()


# ── event-driven delivery: no polling anywhere ────────────────────────────────────

async def bound_host(tmp_path, plugin_id=PLUGIN_ID, platform=PLATFORM):
    from tests.unit.nekopower.host_fakes import make_host

    host = make_host(tmp_path)
    adapter = host.channel_adapter
    await adapter.bind_plugin_platform(plugin_id, platform)
    await adapter.set_channel_policy(
        platform=platform, external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=True,
    )
    return host, adapter


async def enqueue(adapter, key, plugin_id=PLUGIN_ID, platform=PLATFORM):
    queued = await adapter.enqueue_outbound(
        channel_slug="send-test", plugin_id=plugin_id, platform=platform,
        external_chat_id="g", text=f"reply {key}", reply_to_message_id="anchor",
        semantic_key=key, chat_type="group",
    )
    assert queued["queued"] is True
    return queued


def count_pulls(adapter):
    pulls = []
    real_pull = adapter.pull_outbound

    async def counting(*args, **kwargs):
        pulls.append(1)
        return await real_pull(*args, **kwargs)

    adapter.pull_outbound = counting
    return pulls


async def test_real_outbox_delivers_on_enqueue_and_never_polls(tmp_path):
    host, adapter = await bound_host(tmp_path)
    pulls = count_pulls(adapter)
    transport = Transport()
    transport.connected = True
    service = OutboxTextDelivery(adapter, plugin_id=PLUGIN_ID)
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await until(lambda: len(pulls) >= 1)
        await asyncio.sleep(0.15)
        assert len(pulls) == 1
        for index in range(3):
            await enqueue(adapter, f"key-{index}")
        await until(lambda: service.sent == 3)
        assert transport.send_text_delivery.await_count == 3
        # One closing pull confirms the queue is empty; after that the loop is parked.
        await asyncio.sleep(0.1)
        settled = len(pulls)
        await asyncio.sleep(0.15)
        assert len(pulls) == settled
    finally:
        await stop_worker(worker)
        await host.shutdown()
    assert PLUGIN_ID not in adapter._outbound_listeners


async def test_a_backed_off_row_does_not_block_new_rows_and_never_triggers_a_poll(tmp_path):
    host, adapter = await bound_host(tmp_path)
    pulls = count_pulls(adapter)
    transport = Transport()
    transport.connected = True
    attempts = []

    async def send(**kwargs):
        attempts.append(kwargs["text"])
        if kwargs["text"] == "reply rejected":
            raise OutboundNotSentError("no", diagnostic="Rejected")
        return "id-" + kwargs["text"]

    transport.send_text_delivery.side_effect = send
    service = OutboxTextDelivery(adapter, plugin_id=PLUGIN_ID)
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await enqueue(adapter, "rejected")
        await until(lambda: service.last_delivery == "Rejected")
        await enqueue(adapter, "fresh")
        await until(lambda: service.sent == 1)
        # The rejected row waits out its backoff: no retry, and no polling while it waits.
        assert attempts == ["reply rejected", "reply fresh"]
        await asyncio.sleep(0.1)
        settled = len(pulls)
        await asyncio.sleep(0.15)
        assert len(pulls) == settled
    finally:
        await stop_worker(worker)
        await host.shutdown()


async def test_the_next_due_timer_wakes_the_loop_without_any_event():
    service = make_service()
    transport = Transport()
    transport.connected = True
    service.bridge.pull_outbound.side_effect = [
        {"items": [], "next_due_in": 0.1},
        {"items": [item_of()], "next_due_in": None},
        {"items": [], "next_due_in": None},
    ]
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await until(lambda: service.sent == 1)
        await until(lambda: service.bridge.pull_outbound.await_count == 3)
        await asyncio.sleep(0.15)
        assert service.bridge.pull_outbound.await_count == 3
    finally:
        await stop_worker(worker)


async def test_a_bridge_that_always_says_due_now_cannot_spin_the_loop():
    service = make_service()
    transport = Transport()
    transport.connected = True
    service.bridge.pull_outbound.return_value = {"items": [], "next_due_in": 0.0}
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.sleep(0.3)
        assert service.bridge.pull_outbound.await_count < 20
    finally:
        await stop_worker(worker)


async def test_releasing_a_fence_wakes_a_parked_loop(tmp_path):
    host, adapter = await bound_host(tmp_path)
    transport = Transport()
    transport.connected = True
    service = OutboxTextDelivery(adapter, plugin_id=PLUGIN_ID)
    try:
        await enqueue(adapter, "fenced")
        item, = (await adapter.pull_outbound(PLUGIN_ID, {"limit": 1}))["items"]
        assert (await adapter.begin_outbound_delivery(PLUGIN_ID, item))["ok"] is True
        pulls = count_pulls(adapter)
        worker = asyncio.create_task(service.deliver(transport))
        await until(lambda: len(pulls) == 1)
        await asyncio.sleep(0.1)
        assert len(pulls) == 1 and service.sent == 0
        assert (await adapter.release_outbound_delivery(PLUGIN_ID, item))["changed"] is True
        await until(lambda: service.sent == 1)
    finally:
        await stop_worker(worker)
        await host.shutdown()


async def test_disabling_the_binding_wakes_a_parked_loop(tmp_path):
    host, adapter = await bound_host(tmp_path)
    pulls = count_pulls(adapter)
    transport = Transport()
    transport.connected = True
    state = {"on": True}
    service = OutboxTextDelivery(adapter, plugin_id=PLUGIN_ID, enabled=lambda: state["on"])
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await until(lambda: len(pulls) == 1)
        state["on"] = False
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM, enabled=False)
        with pytest.raises(RuntimeError, match="nekopower_disabled"):
            await asyncio.wait_for(worker, 1)
    finally:
        await stop_worker(worker)
        await host.shutdown()


async def test_outbox_listener_lifecycle_and_isolation(tmp_path):
    host, adapter = await bound_host(tmp_path)
    try:
        with pytest.raises(ValueError):
            adapter.subscribe_outbound("  ", lambda: None)
        woken = asyncio.Event()
        other = Mock()
        unsubscribe = adapter.subscribe_outbound(PLUGIN_ID, woken.set)
        adapter.subscribe_outbound("@host:other", other)
        adapter.subscribe_outbound(PLUGIN_ID, Mock(side_effect=RuntimeError("listener bug")))
        await enqueue(adapter, "wake")
        assert woken.is_set()
        other.assert_not_called()
        woken.clear()
        await adapter.bind_plugin_platform(PLUGIN_ID, PLATFORM, enabled=True)
        assert woken.is_set()
        unsubscribe()
        unsubscribe()
        woken.clear()
        await enqueue(adapter, "after-unsubscribe")
        assert not woken.is_set()
    finally:
        await host.shutdown()


async def test_a_deduplicated_enqueue_still_wakes_the_sender(tmp_path):
    host, adapter = await bound_host(tmp_path)
    try:
        woken = asyncio.Event()
        adapter.subscribe_outbound(PLUGIN_ID, woken.set)
        await enqueue(adapter, "same-key")
        woken.clear()
        again = await enqueue(adapter, "same-key")
        assert again["deduped"] is True and woken.is_set()
    finally:
        await host.shutdown()


async def test_a_cancelled_enqueue_still_wakes_the_sender(tmp_path):
    host, adapter = await bound_host(tmp_path)
    pulls = count_pulls(adapter)
    transport = Transport()
    transport.connected = True
    service = OutboxTextDelivery(adapter, plugin_id=PLUGIN_ID)
    worker = asyncio.create_task(service.deliver(transport))
    real_run = adapter._ledger.run
    try:
        await until(lambda: len(pulls) == 1)
        gate = asyncio.Event()

        async def gated_run(*args, **kwargs):
            await gate.wait()
            return await real_run(*args, **kwargs)

        adapter._ledger.run = gated_run
        caller = asyncio.create_task(enqueue(adapter, "cancelled"))
        await asyncio.sleep(0.05)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        adapter._ledger.run = real_run
        gate.set()
        # The row commits after its caller is gone; the parked sender must still hear about it.
        await until(lambda: service.sent == 1)
    finally:
        adapter._ledger.run = real_run
        await stop_worker(worker)
        await host.shutdown()


async def test_a_transport_and_bridge_without_hooks_are_rechecked(monkeypatch):
    from nekopower.host import outbox_delivery

    monkeypatch.setattr(outbox_delivery, "_UNHOOKED_RECHECK_SECONDS", 0.05)
    service = make_service()
    transport = Transport()
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.sleep(0.15)
        service.bridge.pull_outbound.assert_not_awaited()
        transport.connected = True  # nothing calls wake(): only the recheck can notice
        await until(lambda: service.bridge.pull_outbound.await_count >= 3)
    finally:
        await stop_worker(worker)


async def test_failed_downlink_push_lease_release_wakes_sender_immediately(tmp_path):
    host, adapter = await bound_host(tmp_path)
    completed = []
    saw_leased = asyncio.Event()
    real_pull = adapter.pull_outbound

    async def tracking_pull(*args, **kwargs):
        result = await real_pull(*args, **kwargs)
        completed.append(result)
        if result["items"] == [] and (result["next_due_in"] or 0) > 30:
            saw_leased.set()
        return result

    adapter.pull_outbound = tracking_pull

    async def pusher(_plugin_id, _wire_item):
        # Hold the push until a pull has finished and reported the leased row as not due yet:
        # from then on only the lease release can make the sender look again.
        await asyncio.wait_for(saw_leased.wait(), 2.0)
        await asyncio.sleep(0)
        return False

    # As in the running host: a downlink pusher exists, so a new row is first leased for the push.
    adapter._downlink_pusher = pusher
    transport = Transport()
    transport.connected = True
    service = OutboxTextDelivery(adapter, plugin_id=PLUGIN_ID)
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await until(lambda: len(completed) == 1)
        await enqueue(adapter, "pushed-then-released")
        # Releasing that lease must wake the sender instead of leaving it asleep until it expires.
        await asyncio.wait_for(until(lambda: service.sent == 1), 2.0)
    finally:
        await stop_worker(worker)
        await host.shutdown()


async def test_an_unhooked_bridge_caps_a_long_next_due_wait(monkeypatch):
    from nekopower.host import outbox_delivery

    monkeypatch.setattr(outbox_delivery, "_UNHOOKED_RECHECK_SECONDS", 0.05)
    service = make_service()
    transport = Transport()
    transport.connected = True
    service.bridge.pull_outbound.side_effect = [
        {"items": [], "next_due_in": 3600.0},
        {"items": [item_of()], "next_due_in": None},
        {"items": [], "next_due_in": 3600.0},
    ]
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.wait_for(until(lambda: service.sent == 1), 1.0)
    finally:
        await stop_worker(worker)


async def test_a_failing_subscription_still_removes_the_earlier_one():
    service = make_service()
    transport = Transport()
    transport.add_connect_listener = Mock(side_effect=RuntimeError("boom"))
    unsubscribe = Mock()
    service.bridge.subscribe_outbound = Mock(return_value=unsubscribe)
    with pytest.raises(RuntimeError, match="boom"):
        await service.deliver(transport)
    unsubscribe.assert_called_once()


def _hooked_bridge_and_transport(*, connected: bool = True):
    br = bridge()
    bridge_unsub = Mock()
    br.subscribe_outbound = Mock(return_value=bridge_unsub)
    transport = Transport()
    transport.connected = connected
    transport_unsub = Mock()
    transport.add_connect_listener = Mock(return_value=transport_unsub)
    return br, bridge_unsub, transport, transport_unsub


@pytest.mark.parametrize("state_case", ["disconnected", "idle", "long_backoff"])
async def test_custom_enabled_without_subscribe_enabled_exits_via_recheck_fallback(monkeypatch, state_case):
    from nekopower.host import outbox_delivery

    monkeypatch.setattr(outbox_delivery, "_UNHOOKED_RECHECK_SECONDS", 0.05)
    br, bridge_unsub, transport, transport_unsub = _hooked_bridge_and_transport(
        connected=(state_case != "disconnected"),
    )
    if state_case == "long_backoff":
        br.pull_outbound.return_value = {"items": [], "next_due_in": 3600.0}
    else:
        br.pull_outbound.return_value = {"items": [], "next_due_in": None}
    state = {"on": True}
    service = OutboxTextDelivery(br, plugin_id=PLUGIN_ID, enabled=lambda: state["on"])
    parked = asyncio.Event()
    real_park = service._park

    async def tracked_park(*args, **kwargs):
        parked.set()
        return await real_park(*args, **kwargs)

    service._park = tracked_park
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.wait_for(parked.wait(), 1.0)
        if state_case == "idle":
            # Staying enabled across recheck slices must not trigger unnecessary bridge pulls.
            await asyncio.sleep(0.12)
            assert br.pull_outbound.await_count == 1
        state["on"] = False
        with pytest.raises(RuntimeError, match="nekopower_disabled"):
            await asyncio.wait_for(worker, 1.0)
    finally:
        await stop_worker(worker)
    bridge_unsub.assert_called_once()
    transport_unsub.assert_called_once()
    assert service._loop is None


async def test_custom_enabled_with_subscribe_enabled_wakes_immediately_with_zero_polling(monkeypatch):
    from nekopower.host import outbox_delivery

    monkeypatch.setattr(outbox_delivery, "_UNHOOKED_RECHECK_SECONDS", 0.02)
    br, bridge_unsub, transport, transport_unsub = _hooked_bridge_and_transport(connected=True)
    br.pull_outbound.return_value = {"items": [], "next_due_in": None}
    state = {"on": True, "checks": 0}
    enabled_callbacks = []
    enabled_unsub = Mock()

    def is_enabled():
        state["checks"] += 1
        return state["on"]

    def subscribe_enabled(callback):
        enabled_callbacks.append(callback)
        return enabled_unsub

    service = OutboxTextDelivery(
        br, plugin_id=PLUGIN_ID, enabled=is_enabled, subscribe_enabled=subscribe_enabled,
    )
    park_calls = []
    parked = asyncio.Event()
    real_park = service._park

    async def tracked_park(timeout, *, enabled_recheck=None):
        park_calls.append((timeout, enabled_recheck))
        parked.set()
        return await real_park(timeout, enabled_recheck=enabled_recheck)

    service._park = tracked_park
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.wait_for(parked.wait(), 1.0)
        assert park_calls == [(None, None)]
        assert len(enabled_callbacks) == 1
        checks_before = state["checks"]
        await asyncio.sleep(0.12)
        assert br.pull_outbound.await_count == 1
        assert state["checks"] == checks_before
        state["on"] = False
        enabled_callbacks[0]()
        with pytest.raises(RuntimeError, match="nekopower_disabled"):
            await asyncio.wait_for(worker, 1.0)
    finally:
        await stop_worker(worker)
    enabled_unsub.assert_called_once()
    bridge_unsub.assert_called_once()
    transport_unsub.assert_called_once()
    assert service._loop is None


async def test_default_enabled_with_hooked_bridge_and_transport_uses_zero_polling(monkeypatch):
    from nekopower.host import outbox_delivery

    monkeypatch.setattr(outbox_delivery, "_UNHOOKED_RECHECK_SECONDS", 0.02)
    br, bridge_unsub, transport, transport_unsub = _hooked_bridge_and_transport(connected=True)
    br.pull_outbound.return_value = {"items": [], "next_due_in": None}
    service = OutboxTextDelivery(br, plugin_id=PLUGIN_ID)
    park_calls = []
    parked = asyncio.Event()
    real_park = service._park

    async def tracked_park(timeout, *, enabled_recheck=None):
        park_calls.append((timeout, enabled_recheck))
        parked.set()
        return await real_park(timeout, enabled_recheck=enabled_recheck)

    service._park = tracked_park
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.wait_for(parked.wait(), 1.0)
        assert park_calls == [(None, None)]
        await asyncio.sleep(0.12)
        assert br.pull_outbound.await_count == 1
    finally:
        await stop_worker(worker)
    bridge_unsub.assert_called_once()
    transport_unsub.assert_called_once()
    assert service._loop is None


async def test_failing_subscribe_enabled_unsubscribes_earlier_listeners_and_clears_loop():
    br, bridge_unsub, transport, transport_unsub = _hooked_bridge_and_transport(connected=True)
    service = OutboxTextDelivery(
        br,
        plugin_id=PLUGIN_ID,
        enabled=lambda: True,
        subscribe_enabled=Mock(side_effect=RuntimeError("boom")),
    )
    with pytest.raises(RuntimeError, match="boom"):
        await service.deliver(transport)
    bridge_unsub.assert_called_once()
    transport_unsub.assert_called_once()
    assert service._loop is None


async def test_cross_thread_wake_wakes_deliver_promptly():
    br, _bridge_unsub, transport, _transport_unsub = _hooked_bridge_and_transport(connected=True)
    br.pull_outbound.return_value = {"items": [], "next_due_in": None}
    state = {"on": True}
    service = OutboxTextDelivery(
        br,
        plugin_id=PLUGIN_ID,
        enabled=lambda: state["on"],
        subscribe_enabled=lambda _cb: (lambda: None),
    )
    parked = asyncio.Event()
    real_park = service._park

    async def tracked_park(timeout, *, enabled_recheck=None):
        parked.set()
        return await real_park(timeout, enabled_recheck=enabled_recheck)

    service._park = tracked_park
    worker = asyncio.create_task(service.deliver(transport))
    gate = threading.Event()
    thread_errors: list[Exception] = []

    def wake_from_other_thread():
        try:
            # Delay briefly so the event loop is blocked inside selector wait before wake() fires.
            gate.wait(0.05)
            state["on"] = False
            service.wake()
        except Exception as exc:  # noqa: BLE001 - capture worker thread errors for assertion
            thread_errors.append(exc)

    thread = threading.Thread(target=wake_from_other_thread, daemon=True)
    try:
        await asyncio.wait_for(parked.wait(), 1.0)
        await asyncio.sleep(0)
        started = time.monotonic()
        thread.start()
        with pytest.raises(RuntimeError, match="nekopower_disabled"):
            await asyncio.wait_for(worker, 2.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
    finally:
        gate.set()
        if thread.is_alive():
            await asyncio.to_thread(thread.join, 2.0)
        await stop_worker(worker)
    assert thread_errors == []
    assert service._loop is None


def test_cross_thread_wake_ignores_closed_event_loop_and_works_before_deliver():
    service = make_service()
    service.wake()
    assert service._wake.is_set()
    service._wake.clear()

    closed_loop = asyncio.new_event_loop()
    closed_loop.close()
    service._loop = closed_loop
    errors: list[Exception] = []

    def call_wake():
        try:
            service.wake()
        except Exception as exc:  # noqa: BLE001 - capture worker thread errors for assertion
            errors.append(exc)

    thread = threading.Thread(target=call_wake, daemon=True)
    thread.start()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert errors == []


@pytest.mark.parametrize("mode", ["unhooked_enabled", "unhooked_bridge"])
@pytest.mark.parametrize("cancel_timing", ["same_tick", "after_wake_step"])
async def test_simultaneous_wake_and_cancel_still_cancels_deliver(mode, cancel_timing):
    br, bridge_unsub, transport, transport_unsub = _hooked_bridge_and_transport(connected=True)
    br.pull_outbound.return_value = {"items": [], "next_due_in": None}
    if mode == "unhooked_bridge":
        del br.subscribe_outbound
        service = OutboxTextDelivery(br, plugin_id=PLUGIN_ID)
    else:
        service = OutboxTextDelivery(br, plugin_id=PLUGIN_ID, enabled=lambda: True)
    parked = asyncio.Event()
    real_park = service._park

    async def tracked_park(timeout, *, enabled_recheck=None):
        parked.set()
        return await real_park(timeout, enabled_recheck=enabled_recheck)

    service._park = tracked_park
    worker = asyncio.create_task(service.deliver(transport))
    try:
        await asyncio.wait_for(parked.wait(), 1.0)
        # Let _park enter its inner timed wait before racing wake() against cancel().
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        service.wake()
        if cancel_timing == "same_tick":
            worker.cancel()
        else:
            loop.call_soon(worker.cancel)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(worker, 1.0)
    finally:
        await stop_worker(worker)
    if mode == "unhooked_enabled":
        bridge_unsub.assert_called_once()
    transport_unsub.assert_called_once()
    assert service._loop is None


async def test_pull_reports_when_the_next_row_is_due(tmp_path):
    import time

    host, adapter = await bound_host(tmp_path)
    try:
        assert (await adapter.pull_outbound("@host:nobody", {}))["next_due_in"] is None
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["next_due_in"] is None
        await enqueue(adapter, "backoff")
        item, = (await adapter.pull_outbound(PLUGIN_ID, {"limit": 1}))["items"]
        assert (await adapter.ack_outbound(PLUGIN_ID, dict(item, status="failed")))["status"] == "pending"
        idle = await adapter.pull_outbound(PLUGIN_ID, {"limit": 1})
        assert idle["items"] == [] and 0 < idle["next_due_in"] <= 15.0
        now = time.time() + 1

        def next_due(after_id, had_deferred, at=now):
            return adapter._ledger.run(lambda conn: adapter._next_due_in_conn(
                conn, plugin_id=PLUGIN_ID, platform=PLATFORM, now=at,
                after_id=after_id, had_deferred=had_deferred))

        assert await next_due(0, False, at=now + 3600) == 0.0
        # After a trust-store outage the skipped rows stay due: look again soon, never park forever.
        assert await next_due(item["outbox_id"], True) == pytest.approx(14.0, abs=0.5)
        assert await next_due(0, True, at=now + 3600) == 0.0
        assert (await adapter._ledger.run(lambda conn: adapter._next_due_in_conn(
            conn, plugin_id="@host:nobody", platform=PLATFORM, now=now))) is None
    finally:
        await host.shutdown()


@pytest.mark.parametrize("kind", ["qq", "onebot"])
async def test_a_connect_event_wakes_a_parked_loop_and_cleans_up(kind):
    conn = qq_connection() if kind == "qq" else make_onebot(connected=False)
    service = make_service()
    worker = asyncio.create_task(service.deliver(conn))
    try:
        await asyncio.sleep(0.1)
        service.bridge.pull_outbound.assert_not_awaited()
        assert len(conn._connect_listeners) == 1
        if kind == "qq":
            conn._ws = FakeSocket(None)
        else:
            live = FakeSocket(None)
            conn._main_client = live
            conn._connected_clients = {live}
        conn._notify_connected()
        await until(lambda: service.bridge.pull_outbound.await_count == 1)
        await asyncio.sleep(0.1)
        assert service.bridge.pull_outbound.await_count == 1
    finally:
        await stop_worker(worker)
    assert not conn._connect_listeners


async def test_connect_listeners_are_best_effort_and_removable():
    conn = make_onebot(connected=False)
    seen = []
    conn.add_connect_listener(Mock(side_effect=RuntimeError("listener bug")))
    unsubscribe = conn.add_connect_listener(lambda: seen.append(1))
    conn._notify_connected()
    assert seen == [1]
    unsubscribe()
    unsubscribe()
    conn._notify_connected()
    assert seen == [1]


async def test_onebot_reverse_connection_notifies_listeners():
    conn = make_onebot(connected=False)
    conn.token = "secret"
    conn._self_id = "1"
    seen = []
    conn.add_connect_listener(lambda: seen.append(conn.is_connected()))

    class ClientSocket:
        close_code = None
        remote_address = ("127.0.0.1", 1)
        request = SimpleNamespace(path="/?access_token=secret", headers={})

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    await conn._handle_client(ClientSocket())
    assert seen == [True]


async def test_qq_reconnect_notifies_listeners(monkeypatch):
    from utils.connection.qq import open_platform

    conn = qq_connection()
    conn._refresh_token = AsyncMock()
    conn._get_gateway_url = AsyncMock(return_value="ws://gateway.invalid")
    conn._handshake = AsyncMock()
    monkeypatch.setattr(open_platform.websockets, "connect", AsyncMock(return_value=FakeSocket(None)))
    real_sleep = asyncio.sleep

    async def fast_sleep(delay, *args, **kwargs):
        return await real_sleep(0 if delay == 1.0 else delay, *args, **kwargs)

    monkeypatch.setattr(open_platform.asyncio, "sleep", fast_sleep)
    seen = []
    conn.add_connect_listener(lambda: seen.append(conn.is_connected()))
    await conn._try_reconnect()
    assert seen == [True]


# ── nekopower stays platform-neutral ────────────────────────────────────────

_PLATFORM_NAMED = re.compile(r"(?:^|.*_)qq(?:_.*|$)", re.IGNORECASE)


def _imported_modules(node):
    """Yield the dotted module names a node imports, including dynamic imports by literal name."""
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        yield node.module
        if node.module == "utils.connection":
            yield from (f"utils.connection.{alias.name}" for alias in node.names)
    elif isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in ("import_module", "__import__") and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                yield first.value


def _find_nekopower_platform_violations(root: Path) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        # Check every package directory on the way as well as the module name.
        segments = [*path.relative_to(root).parts[:-1], path.stem]
        if any(_PLATFORM_NAMED.fullmatch(segment) for segment in segments):
            found.append(f"{rel}: platform-named module or package")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            for module in _imported_modules(node):
                parts = module.split(".")
                if parts[:2] == ["utils", "connection"] and len(parts) > 2 and parts[2] != "base":
                    found.append(f"{rel}:{getattr(node, 'lineno', 0)}: imports {module}")
    return found


def test_nekopower_has_no_platform_specific_modules_or_connection_imports():
    assert _find_nekopower_platform_violations(REPO_ROOT / "nekopower") == []


def test_the_platform_guard_catches_violations_and_allows_the_neutral_base(tmp_path):
    root = tmp_path / "nekopower"
    root.mkdir()
    (root / "qq_delivery.py").write_text("x = 1\n", encoding="utf-8")
    (root / "telegram_qq.py").write_text("x = 1\n", encoding="utf-8")
    (root / "static_import.py").write_text(
        "from utils.connection.qq.open_platform import QQMessageNotSent\n", encoding="utf-8")
    (root / "dynamic_import.py").write_text(
        "import importlib\nimportlib.import_module('utils.connection.onebot')\n", encoding="utf-8")
    (root / "package_import.py").write_text("from utils.connection import qq\n", encoding="utf-8")
    (root / "host" / "qq").mkdir(parents=True)
    (root / "host" / "qq" / "__init__.py").write_text("", encoding="utf-8")
    (root / "neutral.py").write_text(
        "from utils.connection.base import OutboundNotSentError\n"
        "from utils.connection import base\n", encoding="utf-8")
    found = _find_nekopower_platform_violations(root)
    flagged = {entry.split(":")[0] for entry in found}
    assert flagged == {"qq_delivery.py", "telegram_qq.py", "static_import.py",
                       "dynamic_import.py", "package_import.py", "host/qq/__init__.py"}
    assert "neutral.py" not in flagged
