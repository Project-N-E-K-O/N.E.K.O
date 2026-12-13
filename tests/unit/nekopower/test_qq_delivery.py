"""QQ send-path tests independent of login, platform registry and ingress."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from nekopower.host.qq_delivery import QQTextDelivery, PLUGIN_ID

pytestmark = pytest.mark.unit


def bridge():
    return SimpleNamespace(
        pull_outbound=AsyncMock(return_value={"items": []}),
        begin_outbound_delivery=AsyncMock(return_value={"ok": True}),
        release_outbound_delivery=AsyncMock(return_value={"ok": True}),
        ack_outbound=AsyncMock(return_value={"ok": True}),
    )


async def configured(tmp_path):
    return QQTextDelivery(bridge())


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


@pytest.mark.parametrize("chat_type,method", [("group", "send_group_message_segments"), ("dm", "send_private_message_segments")])
async def test_delivery_anchor_and_ack(tmp_path, chat_type, method):
    service = await configured(tmp_path)
    connection = Connection()
    item = {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "incoming-1",
            "text": "喵", "external_chat_id": "peer", "chat_type": chat_type}
    await service._send_item(connection, item)
    getattr(connection, method).assert_awaited_once_with("peer", [
        {"type": "reply", "data": {"id": "incoming-1"}}, {"type": "text", "data": {"text": "喵"}},
    ], raise_errors=True, expand_cq=False, **({"markdown": False} if chat_type == "group" else {}))
    ack = service.bridge.ack_outbound.call_args.args[1]
    assert ack["status"] == "delivered" and ack["attempt_token"] == "lease"
    getattr(connection, method).return_value = None
    await service._send_item(connection, item)
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == "unknown_delivery"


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
    assert ({"last_delivery": service.last_delivery})["last_delivery"] == "RuntimeError:40054002"
    assert "secret-and-message-body" not in json.dumps({"last_delivery": service.last_delivery})
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == "unknown_delivery"
    connection.send_group_message_segments.side_effect = None
    await service._send_item(connection, {
        "outbox_id": 2, "attempt_token": "lease2", "reply_to_message_id": "in2",
        "chat_type": "group", "external_chat_id": "g", "text": "reply2",
    })
    assert ({"last_delivery": service.last_delivery})["last_delivery"] == "delivered"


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
        assert "private-body-never-show" not in json.dumps({"last_delivery": service.last_delivery})
        assert service.bridge.ack_outbound.call_args.args[1]["status"] == "failed"
        assert conn._api.await_count == (0 if failure == "token" else 1)
        # Preserve the old contract for adapters that do not opt in.
        send = conn.send_group_message_segments if chat_type == "group" else conn.send_private_message_segments
        assert await send("test-target", [{"type": "text", "data": {"text": "test"}}]) is None


@pytest.mark.parametrize("status,expected", [
    (0, "unknown_delivery"), (200, "unknown_delivery"), (202, "unknown_delivery"),
    (302, "unknown_delivery"), (400, "failed"), (429, "failed"), (500, "unknown_delivery"),
])
async def test_only_definitive_rejections_are_retried(tmp_path, status, expected):
    from utils.connection.qq.open_platform import QQOpenPlatformAPIError
    service = await configured(tmp_path)
    connection = Connection()
    connection.send_private_message_segments.side_effect = QQOpenPlatformAPIError(
        method="POST", path="/redacted", http_status=status, err_code=1, message="private")
    await service._send_item(connection, {"outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "m",
        "external_chat_id": "owner", "chat_type": "dm", "text": "reply"})
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == expected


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


async def test_delivery_fence_failure_never_calls_qq(tmp_path):
    service = await configured(tmp_path)
    service.bridge.begin_outbound_delivery.return_value = {"ok": False}
    connection = Connection()
    await service._send_item(connection, {"outbox_id": 1, "attempt_token": "stale"})
    connection.send_private_message_segments.assert_not_awaited()
    connection.send_group_message_segments.assert_not_awaited()
    service.bridge.ack_outbound.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["release", "failed", "unknown", "revoke", "unbind"])
async def test_real_outbox_fence_never_replays_uncertain_or_retired_delivery(tmp_path, operation):
    from tests.unit.nekopower.host_fakes import make_host

    host = make_host(tmp_path)
    adapter = host.channel_adapter
    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, "qq_official")
        await adapter.set_channel_policy(platform="qq_official", external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=True)
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=PLUGIN_ID, platform="qq_official",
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
                await adapter.set_channel_policy(platform="qq_official", external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=False)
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
    policy = dict(platform="qq_official", external_chat_id="g", chat_type="group", lanlan_name="cat", authorized=True)
    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, "qq_official")
        await adapter.set_channel_policy(**policy)
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=PLUGIN_ID, platform="qq_official",
            external_chat_id="g", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type="group",
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
        if started:
            assert (await adapter.begin_outbound_delivery(PLUGIN_ID, item))["ok"] is True
        if operation == "disable":
            await adapter.bind_plugin_platform(PLUGIN_ID, "qq_official", enabled=False)
        elif operation == "rebind":
            await adapter.bind_plugin_platform(PLUGIN_ID, "other_platform")
        elif operation == "delete":
            assert await adapter.delete_channel_policy("qq_official", "g")
        else:
            await adapter.set_channel_policy(**dict(policy, chat_type="dm"))
        row = await adapter._ledger.run(lambda conn: dict(conn.execute(
            "SELECT status, last_error, lease_token FROM channel_outbox WHERE id = ?", (item["outbox_id"],),
        ).fetchone()))
        expected = "unknown_delivery" if started else "expired"
        assert row == dict(status=expected, last_error=reason, lease_token="")
        # Restore the original policy before a late ACK and let all backoff expire.
        await adapter.bind_plugin_platform(PLUGIN_ID, "qq_official")
        await adapter.set_channel_policy(**policy)
        result = await adapter.ack_outbound(PLUGIN_ID, dict(item, status="failed"))
        assert result["status"] == expected and result["changed"] is False
        assert (await adapter.release_outbound_delivery(PLUGIN_ID, item))["changed"] is False
        now[0] += 600
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
    finally:
        await host.shutdown()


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
])
async def test_real_token_refresh_preserves_definitive_rejection(
    tmp_path, chat_type, rejection_status, failure, expected,
):
    import httpx
    from tests.unit.test_qq_open_platform_api_v2 import _conn, _Response
    from utils.connection.qq.open_platform import ERR_TOKEN_INVALID, QQOpenPlatformAPIError

    rejected = _Response({"err_code": ERR_TOKEN_INVALID}, status_code=rejection_status)
    timeout = httpx.ReadTimeout("private transport details")
    server_error = _Response({"err_code": 1}, status_code=503)
    if failure in ("transport", "5xx", "5xx_token_code"):
        response = {"transport": timeout, "5xx": server_error,
                    "5xx_token_code": _Response({"err_code": ERR_TOKEN_INVALID}, status_code=503)}[failure]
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
    service = await configured(tmp_path)
    await service._send_item(conn, {
        "outbox_id": 1, "attempt_token": "lease", "reply_to_message_id": "anchor",
        "external_chat_id": "target", "chat_type": chat_type, "text": "hello",
    })
    assert service.bridge.ack_outbound.call_args.args[1]["status"] == expected
    retried = failure == "refresh_success" or (failure.startswith("retry_") and failure != "retry_token")
    assert len(conn._http.calls) == (2 if retried else 1)
    assert conn._refresh_token.await_count == (0 if failure in ("transport", "5xx", "5xx_token_code") else 1)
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
    service = QQTextDelivery(adapter)
    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, "qq_official")
        await adapter.set_channel_policy(
            platform="qq_official", external_chat_id="g", chat_type="group",
            lanlan_name="cat", authorized=True,
        )
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=PLUGIN_ID, platform="qq_official",
            external_chat_id="g", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type="group",
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
        await service._send_item(conn, item)
        row = await adapter._ledger.run(lambda db: dict(db.execute(
            "SELECT status, lease_token, attempts FROM channel_outbox WHERE id = ?",
            (item["outbox_id"],),
        ).fetchone()))
        assert row == dict(status="unknown_delivery", lease_token="", attempts=0)
        assert len(conn._http.calls) == 1
        assert service.sent == 0
        # Neither a late failed ACK nor expiration of retry/lease delays may replay it.
        late_ack = await adapter.ack_outbound(PLUGIN_ID, dict(item, status="failed"))
        assert late_ack["changed"] is False
        assert late_ack["status"] == "unknown_delivery"
        now[0] += 600
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []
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
    service = QQTextDelivery(adapter)
    try:
        await adapter.bind_plugin_platform(PLUGIN_ID, "qq_official")
        await adapter.set_channel_policy(
            platform="qq_official", external_chat_id="target", chat_type=chat_type,
            lanlan_name="cat", authorized=True,
        )
        queued = await adapter.enqueue_outbound(
            channel_slug="send-test", plugin_id=PLUGIN_ID, platform="qq_official",
            external_chat_id="target", text="reply", reply_to_message_id="anchor",
            semantic_key="send-test", chat_type=chat_type,
        )
        assert queued["queued"] is True
        item, = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
        await service._send_item(conn, item)
        row = await adapter._ledger.run(lambda db: dict(db.execute(
            "SELECT status, lease_token, attempts FROM channel_outbox WHERE id = ?",
            (item["outbox_id"],),
        ).fetchone()))
        assert row == dict(status="pending", lease_token="", attempts=1)
        assert len(conn._http.calls) == 2
        conn._refresh_token.assert_awaited_once()
        assert service.sent == 0
        assert (await adapter.pull_outbound(PLUGIN_ID, {}))["items"] == []

        # Once backoff elapses and the token recovers, the same row can be delivered.
        now[0] += 60
        retry, = (await adapter.pull_outbound(PLUGIN_ID, {}))["items"]
        assert retry["outbox_id"] == item["outbox_id"]
        assert retry["attempt_token"] != item["attempt_token"]
        await service._send_item(conn, retry)
        status = await adapter._ledger.run(lambda db: db.execute(
            "SELECT status FROM channel_outbox WHERE id = ?", (item["outbox_id"],),
        ).fetchone()[0])
        assert status == "delivered"
        assert len(conn._http.calls) == 3
        assert service.sent == 1
    finally:
        await host.shutdown()
