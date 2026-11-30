from __future__ import annotations

import ast
import json
import os
import socket
import threading
import time
import uuid
from pathlib import Path

import pytest

from plugin.core.message_plane_transport import MessagePlaneRpcClient
from plugin.message_plane import rpc_auth
from plugin.message_plane.protocol import PROTOCOL_VERSION
from plugin.message_plane.rpc_server import MessagePlaneRpcServer
from plugin.message_plane.stores import (
    CONVERSATIONS_STORE_NAME,
    CONVERSATIONS_TOPIC,
    TopicStore,
    build_default_store_registry,
)
from plugin.server.messaging import plane_bridge

pytestmark = pytest.mark.plugin_unit

_HAS_FORK = hasattr(os, "fork") and hasattr(os, "register_at_fork")


def _free_tcp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


def _make_conv_payload(msg_id: str, text: str) -> dict[str, object]:
    return {
        "id": msg_id,
        "timestamp": 1.0,
        "content": text,
        "metadata": {"lanlan_name": "YUI", "turn_type": "user_message", "is_voice": False},
    }


def test_rpc_secret_is_distinct_from_ingest_secret_and_rejects_unauthenticated_reads() -> None:
    assert rpc_auth.rpc_auth_secret() != plane_bridge.ingest_auth_token()

    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    registry.get(CONVERSATIONS_STORE_NAME).publish(
        CONVERSATIONS_TOPIC, _make_conv_payload("m1", "secret-text")
    )
    server = MessagePlaneRpcServer.__new__(MessagePlaneRpcServer)
    server._stores = registry
    server._pub = None
    server._auth_secret = "rpc-secret-1"

    for op, args in (
        ("bus.conversations.get", {}),
        ("bus.conversations.get_message", {"message_id": "m1"}),
        ("bus.get_recent", {"store": "conversations", "topic": "all", "limit": 10}),
        ("bus.query", {"store": "conversations", "topic": "all", "limit": 10}),
    ):
        resp = server._handle({"v": PROTOCOL_VERSION, "req_id": "r1", "op": op, "args": args})
        assert resp["ok"] is False
        assert resp["error"]["code"] == "UNAUTHORIZED"

    # Forged from_plugin mismatch (token belongs to alpha, envelope claims beta).
    alpha_tok = rpc_auth.mint_rpc_token("alpha", secret="rpc-secret-1")
    forged = server._handle({
        "v": PROTOCOL_VERSION,
        "req_id": "r2",
        "op": "bus.get_recent",
        "from_plugin": "beta",
        "_auth": alpha_tok,
        "args": {"store": "conversations", "topic": "all", "limit": 10},
    })
    assert forged["ok"] is False
    assert forged["error"]["code"] == "UNAUTHORIZED"

    # Ingest token must never pass RPC verification.
    ingest_tok = plane_bridge.ingest_auth_token()
    ingest_attempt = server._handle({
        "v": PROTOCOL_VERSION,
        "req_id": "r3",
        "op": "bus.get_recent",
        "from_plugin": "alpha",
        "_auth": ingest_tok,
        "args": {"store": "conversations", "topic": "all", "limit": 10},
    })
    assert ingest_attempt["ok"] is False
    assert ingest_attempt["error"]["code"] == "UNAUTHORIZED"

    # Valid matching token succeeds.
    ok = server._handle({
        "v": PROTOCOL_VERSION,
        "req_id": "r4",
        "op": "bus.conversations.get_message",
        "from_plugin": "alpha",
        "_auth": alpha_tok,
        "args": {"message_id": "m1"},
    })
    assert ok["ok"] is True
    assert ok["result"]["text"] == "secret-text"


def test_rpc_server_per_plugin_rate_limit_isolates_callers() -> None:
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    server = MessagePlaneRpcServer(
        endpoint="inproc://mp-rate-test-" + uuid.uuid4().hex,
        stores=registry,
        auth_secret="rate-secret",
        max_rps=3,
    )
    try:
        tok_a = rpc_auth.mint_rpc_token("noisy", secret="rate-secret")
        tok_b = rpc_auth.mint_rpc_token("quiet", secret="rate-secret")

        for i in range(3):
            resp = server._handle({
                "v": PROTOCOL_VERSION,
                "req_id": f"a-{i}",
                "op": "ping",
                "from_plugin": "noisy",
                "_auth": tok_a,
                "args": {},
            })
            assert resp["ok"] is True

        blocked = server._handle({
            "v": PROTOCOL_VERSION,
            "req_id": "a-over",
            "op": "ping",
            "from_plugin": "noisy",
            "_auth": tok_a,
            "args": {},
        })
        assert blocked["ok"] is False
        assert blocked["error"]["code"] == "RATE_LIMITED"

        # Another plugin is unaffected.
        other = server._handle({
            "v": PROTOCOL_VERSION,
            "req_id": "b-0",
            "op": "ping",
            "from_plugin": "quiet",
            "_auth": tok_b,
            "args": {},
        })
        assert other["ok"] is True
    finally:
        server.close()


def test_rpc_server_thread_pool_serves_concurrent_requests_and_stops_cleanly() -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="pool-secret",
        max_workers=2,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = MessagePlaneRpcClient(
        plugin_id="pool-client",
        endpoint=ep,
        auth_token=rpc_auth.mint_rpc_token("pool-client", secret="pool-secret"),
    )
    try:
        resp = client.request_sync(op="health", args={}, timeout=2.0)
        assert resp is not None and resp["ok"] is True
    finally:
        for attr, closer in (("sock", "close"), ("ctx", "term")):
            target = getattr(getattr(client, "_tls", None), attr, None)
            if target is not None:
                try:
                    getattr(target, closer)()
                except Exception:
                    pass
        t0 = time.monotonic()
        server.stop()
        thread.join(timeout=2.0)
        server.close()
        assert not thread.is_alive()
        assert time.monotonic() - t0 < 1.5


def test_topic_store_conversation_by_id_tracks_eviction_and_replace_topic() -> None:
    store = TopicStore(name=CONVERSATIONS_STORE_NAME, maxlen=2)
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m1", "one"))
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m2", "two"))
    assert store.conversation_message("m1")["text"] == "one"
    assert store.conversation_message("m2")["text"] == "two"

    # m1 is evicted when m3 arrives.
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m3", "three"))
    assert store.conversation_message("m1") is None
    assert store.conversation_message("m2")["text"] == "two"
    assert store.conversation_message("m3")["text"] == "three"

    # patch_conversation updates index entry in place.
    store.patch_conversation("m2", {"text": "two-edited"})
    assert store.conversation_message("m2")["text"] == "two-edited"

    # replace_topic clears evicted ids and indexes new ones.
    store.replace_topic(CONVERSATIONS_TOPIC, [_make_conv_payload("m4", "four")])
    assert store.conversation_message("m2") is None
    assert store.conversation_message("m3") is None
    assert store.conversation_message("m4")["text"] == "four"

    items, _ = store.conversation_messages(filters={}, limit=10, order="asc")
    assert [item["id"] for item in items] == ["m4"]


def test_rpc_auth_registers_fork_hook() -> None:
    tree = ast.parse(Path(rpc_auth.__file__).read_text(encoding="utf-8"))
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "register_at_fork"
        for node in ast.walk(tree)
    )
    if hasattr(os, "register_at_fork"):
        assert rpc_auth._FORK_HOOK_REGISTERED is True


@pytest.mark.skipif(not _HAS_FORK, reason="POSIX fork required")
def test_forked_child_cannot_mint_parent_rpc_token() -> None:
    parent_secret = rpc_auth.rpc_auth_secret()
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        try:
            child_secret = rpc_auth.rpc_auth_secret()
            child_tok = rpc_auth.mint_rpc_token("evil")
            os.write(
                w_fd,
                json.dumps({
                    "same_secret": child_secret == parent_secret,
                    "child_tok": child_tok,
                }).encode("utf-8"),
            )
        finally:
            os.close(w_fd)
            os._exit(0)
    os.close(w_fd)
    data = json.loads(os.read(r_fd, 4096).decode("utf-8"))
    os.close(r_fd)
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    assert data["same_secret"] is False
    assert rpc_auth.verify_rpc_token(data["child_tok"]) is None


def test_scrub_inherited_rpc_credentials_clears_lifecycle_service_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    import plugin.server.lifecycle as lifecycle_mod

    assert hasattr(lifecycle_mod, "_service")
    runner = SimpleNamespace(
        _rpc_auth_secret="HOST_SECRET",
        _rpc=SimpleNamespace(_auth_secret="HOST_SECRET"),
    )
    monkeypatch.setattr(lifecycle_mod._service, "_message_plane_runner", runner, raising=False)

    rpc_auth._scrub_inherited_rpc_credentials()

    assert runner._rpc_auth_secret == ""
    assert runner._rpc._auth_secret == ""


def test_rpc_server_health_and_ping_respond_when_workers_are_saturated() -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    events_store = registry.get("events")
    assert events_store is not None

    worker_entered = threading.Event()
    worker_release = threading.Event()
    orig_query = events_store.query

    def _blocking_query(**kwargs):
        worker_entered.set()
        worker_release.wait(timeout=5.0)
        return orig_query(**kwargs)

    events_store.query = _blocking_query  # type: ignore[method-assign]

    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="sat-secret",
        max_workers=1,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tok = rpc_auth.mint_rpc_token("sat-client", secret="sat-secret")
    blocking_client = MessagePlaneRpcClient(
        plugin_id="sat-client",
        endpoint=ep,
        auth_token=tok,
    )
    health_client = MessagePlaneRpcClient(
        plugin_id="sat-client",
        endpoint=ep,
        auth_token=tok,
    )
    unauth_client = MessagePlaneRpcClient(
        plugin_id="sat-client",
        endpoint=ep,
        auth_token="bad-token",
    )

    def _run_blocking_query() -> None:
        blocking_client.request_sync(
            op="bus.query",
            args={"store": "events", "topic": "all", "limit": 1},
            timeout=5.0,
        )

    blocker_thread = threading.Thread(target=_run_blocking_query, daemon=True)
    try:
        blocker_thread.start()
        assert worker_entered.wait(timeout=2.0)

        health_resp = health_client.request_sync(op="health", args={}, timeout=0.5)
        ping_resp = health_client.request_sync(op="ping", args={}, timeout=0.5)
        unauth_resp = unauth_client.request_sync(op="health", args={}, timeout=0.5)

        assert health_resp is not None and health_resp["ok"] is True
        assert ping_resp is not None and ping_resp["ok"] is True
        assert unauth_resp is not None and unauth_resp["ok"] is False
        assert unauth_resp["error"]["code"] == "UNAUTHORIZED"
        assert not worker_release.is_set()
    finally:
        worker_release.set()
        blocker_thread.join(timeout=2.0)
        for cli in (blocking_client, health_client, unauth_client):
            for attr, closer in (("sock", "close"), ("ctx", "term")):
                target = getattr(getattr(cli, "_tls", None), attr, None)
                if target is not None:
                    try:
                        getattr(target, closer)()
                    except Exception:
                        pass
        server.stop()
        thread.join(timeout=2.0)
        server.close()


def test_topic_store_delete_records_prunes_conversation_index() -> None:
    store = TopicStore(name=CONVERSATIONS_STORE_NAME, maxlen=4)
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m1", "one"))
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m2", "two"))

    removed = store.delete_records(
        CONVERSATIONS_TOPIC,
        ids={"m1"},
        id_fields=("message_id", "id"),
    )

    assert removed == 1
    assert store.conversation_message("m1") is None
    assert store.conversation_message("m2")["text"] == "two"


@pytest.mark.asyncio
async def test_global_state_snapshot_messages_authenticates_against_live_rpc_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.core.state import GlobalState
    from plugin.server.application.messages import query_service as query_service_module

    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    monkeypatch.setenv("NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT", ep)
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    msg_store = registry.get("messages")
    assert msg_store is not None
    msg_store.publish("all", {"message_id": "m1", "plugin_id": "demo", "content": "one"})
    msg_store.publish("all", {"message_id": "m2", "plugin_id": "demo", "content": "two"})

    server = MessagePlaneRpcServer(endpoint=ep, stores=registry, max_workers=2)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        gs = GlobalState()
        gs._message_store.clear()
        gs.delete_message("m1")

        snap = gs.snapshot_messages_from_message_plane(
            limit=10, timeout=2.0, ttl_seconds=0.0, force=True
        )
        assert len(snap) == 1
        assert gs._extract_message_id(snap[0]) == "m2"
        assert gs.sync_message_plane_messages() == 1

        gs._message_store.clear()
        gs._messages_cache_last_sync_ts = 0.0
        monkeypatch.setattr(query_service_module, "state", gs)
        payload = await query_service_module.MessageQueryService().get_plugin_messages(
            plugin_id=None, max_count=10, priority_min=None
        )
        assert payload["count"] == 1
        assert len(payload["messages"]) == 1
    finally:
        server.stop()
        thread.join(timeout=2.0)
        server.close()


def test_global_state_snapshot_uses_lifecycle_runner_secret_and_fails_closed_when_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    import plugin.server.lifecycle as lifecycle_mod
    from plugin.core.state import GlobalState

    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    monkeypatch.setenv("NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT", ep)
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    msg_store = registry.get("messages")
    assert msg_store is not None
    msg_store.publish("all", {"message_id": "m-live", "plugin_id": "demo", "content": "live"})

    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="runner-custom-secret",
        max_workers=2,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(lifecycle_mod._service, "_message_plane_runner", None, raising=False)
        with pytest.raises(RuntimeError, match="UNAUTHORIZED"):
            GlobalState().snapshot_messages_from_message_plane(
                limit=10, timeout=1.0, ttl_seconds=0.0, force=True
            )

        runner = SimpleNamespace(
            _rpc_auth_secret="runner-custom-secret",
            _rpc=SimpleNamespace(_auth_secret="runner-custom-secret"),
        )
        monkeypatch.setattr(lifecycle_mod._service, "_message_plane_runner", runner, raising=False)

        snap = GlobalState().snapshot_messages_from_message_plane(
            limit=10, timeout=2.0, ttl_seconds=0.0, force=True
        )
        assert len(snap) == 1
        assert GlobalState._extract_message_id(snap[0]) == "m-live"

        rpc_auth._scrub_inherited_rpc_credentials()
        assert runner._rpc_auth_secret == ""
        with pytest.raises(RuntimeError, match="UNAUTHORIZED"):
            GlobalState().snapshot_messages_from_message_plane(
                limit=10, timeout=1.0, ttl_seconds=0.0, force=True
            )
    finally:
        server.stop()
        thread.join(timeout=2.0)
        server.close()
