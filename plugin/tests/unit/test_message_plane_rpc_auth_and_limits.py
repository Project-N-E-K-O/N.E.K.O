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


def _close_rpc_client(client: MessagePlaneRpcClient) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass
    for attr, closer in (("sock", "close"), ("ctx", "term")):
        target = getattr(getattr(client, "_tls", None), attr, None)
        if target is not None:
            try:
                getattr(target, closer)()
            except Exception:
                pass
    for attr, closer in (("_async_sock_cache", "close"), ("_async_ctx_cache", "term")):
        target = getattr(client, attr, None)
        if target is not None:
            try:
                getattr(target, closer)()
            except Exception:
                pass


def test_rpc_server_thread_pool_serves_concurrent_requests_and_stops_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    msg_store = registry.get("messages")
    assert msg_store is not None
    msg_store.publish("all", {"message_id": "m1", "plugin_id": "pool-client", "content": "ok"})

    both_entered = threading.Barrier(2, timeout=3.0)
    real_query = msg_store.query

    def _concurrent_query(*args, **kwargs):
        both_entered.wait()
        return real_query(*args, **kwargs)

    monkeypatch.setattr(msg_store, "query", _concurrent_query)

    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="pool-secret",
        max_workers=2,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tok = rpc_auth.mint_rpc_token("pool-client", secret="pool-secret")
    c1 = MessagePlaneRpcClient(plugin_id="pool-client", endpoint=ep, auth_token=tok)
    c2 = MessagePlaneRpcClient(plugin_id="pool-client", endpoint=ep, auth_token=tok)
    results: list[dict | None] = []
    errors: list[BaseException] = []

    def _run_query(cli: MessagePlaneRpcClient) -> None:
        try:
            results.append(
                cli.request_sync(op="bus.query", args={"store": "messages", "topic": "all", "limit": 5}, timeout=3.0)
            )
        except BaseException as exc:
            errors.append(exc)

    try:
        t1 = threading.Thread(target=_run_query, args=(c1,))
        t2 = threading.Thread(target=_run_query, args=(c2,))
        t1.start()
        t2.start()
        t1.join(timeout=4.0)
        t2.join(timeout=4.0)
        assert errors == []
        assert len(results) == 2
        assert all(r is not None and r["ok"] is True for r in results)
    finally:
        _close_rpc_client(c1)
        _close_rpc_client(c2)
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


@pytest.mark.asyncio
async def test_shared_async_rpc_client_demuxes_out_of_order_and_batch_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from plugin.sdk.shared.transport.message_plane import MessagePlaneRpcClient as SdkRpcClient

    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    msg_store = registry.get("messages")
    assert msg_store is not None
    msg_store.publish("all", {"message_id": "m1", "plugin_id": "alpha", "content": "hello"})

    slow_entered = threading.Event()
    release_slow = threading.Event()
    real_query = msg_store.query

    def _query_with_slow_first(*args, **kwargs):
        if kwargs.get("source") == "slow":
            slow_entered.set()
            assert release_slow.wait(timeout=4.0)
        return real_query(*args, **kwargs)

    monkeypatch.setattr(msg_store, "query", _query_with_slow_first)

    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="demux-secret",
        max_workers=4,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tok = rpc_auth.mint_rpc_token("alpha", secret="demux-secret")
    client = MessagePlaneRpcClient(plugin_id="alpha", endpoint=ep, auth_token=tok)
    sdk_client = SdkRpcClient(plugin_id="alpha", endpoint=ep, auth_token=tok)
    try:
        slow_task = asyncio.create_task(
            client.request_async(
                op="bus.query",
                args={"store": "messages", "topic": "all", "source": "slow", "limit": 5},
                timeout=4.0,
            )
        )
        wait_deadline = asyncio.get_running_loop().time() + 3.0
        while not slow_entered.is_set():
            if slow_task.done():
                raise AssertionError(f"slow_task exited early: {slow_task.result()!r}")
            if asyncio.get_running_loop().time() >= wait_deadline:
                raise AssertionError("timed out waiting for slow bus.query to enter store.query")
            await asyncio.sleep(0.01)

        fast_resp = await client.request_async(
            op="bus.query",
            args={"store": "messages", "topic": "all", "source": "fast", "limit": 5},
            timeout=2.0,
        )
        assert fast_resp is not None and fast_resp["ok"] is True

        release_slow.set()
        slow_resp = await slow_task
        assert slow_resp is not None and slow_resp["ok"] is True
        assert slow_resp["req_id"] != fast_resp["req_id"]

        batch_resps = await client.batch_request_async(
            [
                {"op": "bus.query", "args": {"store": "messages", "topic": "all", "limit": 5}},
                {"op": "bus.list_topics", "args": {"store": "messages"}},
            ],
            timeout=2.0,
        )
        assert len(batch_resps) == 2
        assert all(r is not None and r["ok"] is True for r in batch_resps)
        assert isinstance(batch_resps[0]["result"].get("items"), list)
        assert "topics" not in batch_resps[0]["result"]
        assert isinstance(batch_resps[1]["result"].get("topics"), list)
        assert "items" not in batch_resps[1]["result"]

        sdk_resps = await asyncio.gather(
            sdk_client.request(op="bus.list_topics", args={"store": "messages"}, timeout=2.0),
            sdk_client.request(op="bus.query", args={"store": "messages", "topic": "all", "limit": 5}, timeout=2.0),
        )
        assert all(r is not None and r["ok"] is True for r in sdk_resps)
        assert isinstance(sdk_resps[0]["result"].get("topics"), list)
        assert "items" not in sdk_resps[0]["result"]
        assert isinstance(sdk_resps[1]["result"].get("items"), list)
        assert "topics" not in sdk_resps[1]["result"]

        sdk_batch = await sdk_client.batch_request(
            [
                {"op": "bus.query", "args": {"store": "messages", "topic": "all", "limit": 5}},
                {"op": "bus.list_topics", "args": {"store": "messages"}},
            ],
            timeout=2.0,
        )
        assert len(sdk_batch) == 2
        assert all(r is not None and r["ok"] is True for r in sdk_batch)
        assert isinstance(sdk_batch[0]["result"].get("items"), list)
        assert isinstance(sdk_batch[1]["result"].get("topics"), list)
    finally:
        release_slow.set()
        _close_rpc_client(client)
        _close_rpc_client(sdk_client)  # type: ignore[arg-type]
        server.stop()
        thread.join(timeout=2.0)
        server.close()


def test_rpc_server_concurrent_pub_and_atomic_topic_cap_and_drain_on_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import zmq
    from plugin.message_plane import rpc_server as rpc_server_mod
    from plugin.message_plane.pub_server import MessagePlanePubServer

    rpc_ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    pub_ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    monkeypatch.setattr(rpc_server_mod, "MESSAGE_PLANE_TOPIC_MAX", 3)

    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    pub_srv = MessagePlanePubServer(endpoint=pub_ep)
    server = MessagePlaneRpcServer(
        endpoint=rpc_ep,
        pub_server=pub_srv,
        stores=registry,
        auth_secret="pub-cap-secret",
        max_workers=4,
    )
    sub_ctx = zmq.Context()
    sub_sock = sub_ctx.socket(zmq.SUB)
    sub_sock.setsockopt(zmq.LINGER, 0)
    sub_sock.setsockopt_string(zmq.SUBSCRIBE, "")
    sub_sock.connect(pub_ep)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    tok = rpc_auth.mint_rpc_token("pub-plugin", secret="pub-cap-secret")
    clients = [
        MessagePlaneRpcClient(plugin_id="pub-plugin", endpoint=rpc_ep, auth_token=tok)
        for _ in range(6)
    ]
    barrier = threading.Barrier(6, timeout=3.0)
    pub_results: list[dict | None] = []
    drain_entered = threading.Event()
    release_drain = threading.Event()

    def _publish_worker(idx: int) -> None:
        barrier.wait()
        pub_results.append(
            clients[idx].request_sync(
                op="bus.publish",
                args={"store": "events", "topic": f"t-{idx}", "payload": {"n": idx}},
                timeout=3.0,
            )
        )

    try:
        time.sleep(0.1)  # allow SUB handshake before concurrent publishes
        workers = [threading.Thread(target=_publish_worker, args=(i,)) for i in range(6)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=5.0)

        assert len(pub_results) == 6
        accepted = [r for r in pub_results if r and r.get("ok")]
        rejected = [r for r in pub_results if r and not r.get("ok")]
        assert len(accepted) == 3
        assert len(rejected) == 3
        assert all("too many topics" in str(r["error"]["message"]) for r in rejected)
        events_store = registry.get("events")
        assert events_store is not None and len(events_store.meta) == 3

        # Concurrent ingest-style direct publish on the same pub_srv must not race with RPC publishes.
        pub_srv.publish("events.ingest", {"seq": 99, "payload": {"ok": True}})
        received_topics = []
        deadline = time.monotonic() + 2.0
        while len(received_topics) < 4 and time.monotonic() < deadline:
            if sub_sock.poll(100):
                t_bytes, body_bytes = sub_sock.recv_multipart()
                received_topics.append((t_bytes.decode("utf-8"), json.loads(body_bytes.decode("utf-8"))))
        assert any(t == "events.ingest" for t, _ in received_topics)

        # In-flight worker response completed during stop() must be drained and delivered before exit.
        real_query = events_store.query

        def _blocked_query(*args, **kwargs):
            drain_entered.set()
            assert release_drain.wait(timeout=3.0)
            return real_query(*args, **kwargs)

        monkeypatch.setattr(events_store, "query", _blocked_query)
        stop_client = MessagePlaneRpcClient(plugin_id="pub-plugin", endpoint=rpc_ep, auth_token=tok)
        inflight_resp: list[dict | None] = []
        t_inflight = threading.Thread(
            target=lambda: inflight_resp.append(
                stop_client.request_sync(op="bus.query", args={"store": "events", "topic": "all", "limit": 5}, timeout=3.0)
            )
        )
        t_inflight.start()
        assert drain_entered.wait(timeout=2.0)
        server.stop()
        release_drain.set()
        thread.join(timeout=3.0)
        t_inflight.join(timeout=3.0)
        _close_rpc_client(stop_client)
        assert not thread.is_alive()
        assert len(inflight_resp) == 1 and inflight_resp[0] is not None and inflight_resp[0]["ok"] is True
    finally:
        release_drain.set()
        for cli in clients:
            _close_rpc_client(cli)
        sub_sock.close(linger=0)
        sub_ctx.term()
        server.stop()
        thread.join(timeout=2.0)
        server.close()
        pub_srv.close()


def test_topic_store_zero_maxlen_does_not_retain_conversation_index() -> None:
    store = TopicStore(name=CONVERSATIONS_STORE_NAME, maxlen=0)
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m-zero-1", "discarded"))
    store.publish(CONVERSATIONS_TOPIC, _make_conv_payload("m-zero-2", "discarded-2"))
    assert store.conversation_message("m-zero-1") is None
    assert store.conversation_message("m-zero-2") is None
    assert store._conversation_by_id == {}
    assert store._conversation_revisions == {}


def test_verify_rpc_token_rejects_non_ascii_middle_without_raising() -> None:
    assert rpc_auth.verify_rpc_token("mp1.中文.abc", secret="any-secret") is None

    registry = build_default_store_registry(maxlen=8, frames_maxlen=4)
    server = MessagePlaneRpcServer.__new__(MessagePlaneRpcServer)
    server._stores = registry
    server._pub = None
    server._auth_secret = "any-secret"
    resp = server._handle({
        "v": PROTOCOL_VERSION,
        "req_id": "non-ascii-1",
        "op": "ping",
        "_auth": "mp1.中文.abc",
        "args": {},
    })
    assert resp["ok"] is False
    assert resp["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.asyncio
async def test_shared_async_rpc_client_isolates_multiple_event_loops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from plugin.sdk.shared.transport.message_plane import MessagePlaneRpcClient as SdkRpcClient

    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    msg_store = registry.get("messages")
    assert msg_store is not None
    msg_store.publish("all", {"message_id": "m1", "plugin_id": "alpha", "content": "hello"})

    slow_entered = threading.Event()
    release_slow = threading.Event()
    real_query = msg_store.query

    def _query_blocking(*args, **kwargs):
        if kwargs.get("source") == "loop1-slow":
            slow_entered.set()
            assert release_slow.wait(timeout=4.0)
        return real_query(*args, **kwargs)

    monkeypatch.setattr(msg_store, "query", _query_blocking)
    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="multi-loop-secret",
        max_workers=4,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tok = rpc_auth.mint_rpc_token("alpha", secret="multi-loop-secret")
    core_client = MessagePlaneRpcClient(plugin_id="alpha", endpoint=ep, auth_token=tok)
    sdk_client = SdkRpcClient(plugin_id="alpha", endpoint=ep, auth_token=tok)
    try:
        for label, cli, call_fn in (
            ("core", core_client, core_client.request_async),
            ("sdk", sdk_client, sdk_client.request),
        ):
            slow_entered.clear()
            release_slow.clear()
            slow_task = asyncio.create_task(
                call_fn(
                    op="bus.query",
                    args={"store": "messages", "topic": "all", "source": "loop1-slow", "limit": 5},
                    timeout=4.0,
                )
            )
            deadline = asyncio.get_running_loop().time() + 3.0
            while not slow_entered.is_set():
                if slow_task.done():
                    raise AssertionError(f"{label} slow_task exited early: {slow_task.result()!r}")
                if asyncio.get_running_loop().time() >= deadline:
                    raise AssertionError(f"{label} timed out waiting for slow query")
                await asyncio.sleep(0.01)

            other_results: list[dict | None] = []
            other_errors: list[BaseException] = []

            def _run_on_second_loop() -> None:
                try:
                    other_results.append(
                        asyncio.run(
                            call_fn(op="bus.list_topics", args={"store": "messages"}, timeout=2.0)
                        )
                    )
                except BaseException as exc:
                    other_errors.append(exc)

            t2 = threading.Thread(target=_run_on_second_loop)
            t2.start()
            t2.join(timeout=4.0)
            assert other_errors == []
            assert len(other_results) == 1 and other_results[0] is not None and other_results[0]["ok"] is True
            assert not slow_task.done()

            release_slow.set()
            slow_resp = await slow_task
            assert slow_resp is not None and slow_resp["ok"] is True
            assert isinstance(slow_resp["result"].get("items"), list)
    finally:
        release_slow.set()
        _close_rpc_client(core_client)
        _close_rpc_client(sdk_client)  # type: ignore[arg-type]
        server.stop()
        thread.join(timeout=2.0)
        server.close()


@pytest.mark.asyncio
async def test_async_rpc_client_and_sdk_bound_send_lock_and_send_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import ormsgpack
    from plugin.message_plane.protocol import ok_response
    from plugin.sdk.shared.transport.message_plane import MessagePlaneRpcClient as SdkRpcClient

    class _BackpressuredSock:
        def __init__(self) -> None:
            self.replies: asyncio.Queue[bytes] = asyncio.Queue()

        async def send(self, data: bytes, **_kwargs: object) -> None:
            req = ormsgpack.unpackb(data)
            if (req.get("args") or {}).get("stall"):
                await asyncio.sleep(0.35)
                return
            await self.replies.put(ormsgpack.packb(ok_response(req["req_id"], {"items": []})))

        async def recv(self, **_kwargs: object) -> bytes:
            return await self.replies.get()

    for cls, method_name, batch_name in (
        (MessagePlaneRpcClient, "request_async", "batch_request_async"),
        (SdkRpcClient, "request", "batch_request"),
    ):
        cli = cls(plugin_id="bp", endpoint="tcp://127.0.0.1:1")
        sock = _BackpressuredSock()

        async def _fake_get_sock(_sock=sock):
            return _sock

        monkeypatch.setattr(cli, "_get_async_sock", _fake_get_sock)
        t0 = time.monotonic()
        stalled = await getattr(cli, method_name)(op="bus.query", args={"stall": True}, timeout=0.05)
        elapsed = time.monotonic() - t0
        assert stalled is None
        assert elapsed < 0.2

        t1 = time.monotonic()
        batch_res = await getattr(cli, batch_name)(
            [
                {"op": "bus.query", "args": {"stall": False}},
                {"op": "bus.query", "args": {"stall": True}},
            ],
            timeout=0.06,
        )
        batch_elapsed = time.monotonic() - t1
        assert batch_elapsed < 0.25
        assert batch_res[0] is not None and batch_res[0]["ok"] is True
        assert batch_res[1] is None


def test_pub_server_bounded_queue_never_blocks_publish_or_close() -> None:
    from plugin.message_plane.pub_server import MessagePlanePubServer

    pub_ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    pub_srv = MessagePlanePubServer(endpoint=pub_ep, max_queue_size=2)
    t0 = time.monotonic()
    try:
        for idx in range(64):
            pub_srv.publish("events.burst", {"seq": idx, "payload": {"n": idx}})
    finally:
        pub_srv.close()
    assert time.monotonic() - t0 < 2.0


def test_runner_cleanup_embedded_joins_rpc_thread_before_closing_rpc_server() -> None:
    from plugin.message_plane.runner import PythonMessagePlaneRunner

    calls: list[str] = []

    class _NamedStopClose:
        def __init__(self, prefix: str) -> None:
            self._prefix = prefix

        def stop(self) -> None:
            calls.append(f"{self._prefix}.stop")

        def close(self) -> None:
            calls.append(f"{self._prefix}.close")

    class _NamedThread:
        def __init__(self, prefix: str) -> None:
            self._prefix = prefix

        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            del timeout
            calls.append(f"{self._prefix}.join")

    runner = PythonMessagePlaneRunner.__new__(PythonMessagePlaneRunner)
    runner._cleanup_embedded(
        rpc_srv=_NamedStopClose("rpc_srv"),
        ingest_srv=_NamedStopClose("ingest_srv"),
        pub_srv=_NamedStopClose("pub_srv"),
        ingest_thread=_NamedThread("ingest_thread"),  # type: ignore[arg-type]
        rpc_thread=_NamedThread("rpc_thread"),  # type: ignore[arg-type]
    )
    assert calls.index("rpc_srv.stop") < calls.index("rpc_thread.join")
    assert calls.index("rpc_thread.join") < calls.index("rpc_srv.close")


def test_conversation_probe_scan_never_transmits_auth_token(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib
    import sys

    probe = importlib.import_module("scripts.plugin_conversation_probe")
    sent_payloads: list[tuple[str, dict[str, object]]] = []

    class _FakeSock:
        def __init__(self) -> None:
            self.endpoint = ""
            self.linger = 0

        def connect(self, endpoint: str) -> None:
            self.endpoint = endpoint

        def send_json(self, req: dict[str, object]) -> None:
            sent_payloads.append((self.endpoint, dict(req)))

        def poll(self, _timeout_ms: int, _flags: int = 0) -> int:
            return 1 if self.endpoint.endswith(":38861") else 0

        def recv(self) -> bytes:
            return json.dumps({"v": 1, "req_id": "scan", "ok": False, "error": {"code": "UNAUTHORIZED"}}).encode()

        def close(self, linger: int = 0) -> None:
            del linger

    class _FakeCtx:
        def socket(self, _sock_type: int) -> _FakeSock:
            return _FakeSock()

    fake_ctx = _FakeCtx()
    assert probe._scan_endpoints(fake_ctx) == "tcp://127.0.0.1:38861"
    assert sent_payloads
    assert all("_auth" not in req for _, req in sent_payloads)

    sent_payloads.clear()
    monkeypatch.setattr(probe.zmq.Context, "instance", staticmethod(lambda: fake_ctx))
    monkeypatch.setattr(
        probe,
        "_query",
        lambda *_a, **_kw: (_ for _ in ()).throw(TimeoutError("explicit rpc unreachable")),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["plugin_conversation_probe.py", "--rpc", "tcp://127.0.0.1:39999", "--token", "secret-tok-123"],
    )
    assert probe.main() == 2
    assert all(req.get("_auth") != "secret-tok-123" for _, req in sent_payloads)
    out = capsys.readouterr().out
    assert "38861" in out
