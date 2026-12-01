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
        def __init__(self, prefix: str, *, always_alive: bool = False) -> None:
            self._prefix = prefix
            self._alive = True
            self._always_alive = always_alive

        def is_alive(self) -> bool:
            return self._alive

        def join(self, timeout: float | None = None) -> None:
            del timeout
            calls.append(f"{self._prefix}.join")
            if not self._always_alive:
                self._alive = False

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
    assert "pub_srv.close" in calls

    calls.clear()
    runner._cleanup_embedded(
        rpc_srv=_NamedStopClose("rpc_srv"),
        ingest_srv=_NamedStopClose("ingest_srv"),
        pub_srv=_NamedStopClose("pub_srv"),
        ingest_thread=None,
        rpc_thread=None,
    )
    assert "rpc_srv.close" in calls
    assert "pub_srv.close" in calls

    calls.clear()
    runner._cleanup_embedded(
        rpc_srv=_NamedStopClose("rpc_srv"),
        ingest_srv=_NamedStopClose("ingest_srv"),
        pub_srv=_NamedStopClose("pub_srv"),
        ingest_thread=_NamedThread("ingest_thread"),  # type: ignore[arg-type]
        rpc_thread=_NamedThread("rpc_thread", always_alive=True),  # type: ignore[arg-type]
    )
    assert "rpc_srv.close" not in calls
    assert "pub_srv.close" not in calls


def test_runner_stop_defers_rpc_and_pub_close_when_rpc_thread_outlives_join(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.message_plane.runner import MessagePlaneEndpoints, PythonMessagePlaneRunner

    endpoints = MessagePlaneEndpoints(
        rpc=f"tcp://127.0.0.1:{_free_tcp_port()}",
        pub=f"tcp://127.0.0.1:{_free_tcp_port()}",
        ingest=f"tcp://127.0.0.1:{_free_tcp_port()}",
    )
    runner = PythonMessagePlaneRunner(
        endpoints=endpoints,
        auth_token="runner-ingest-tok",
        rpc_auth_secret="runner-rpc-secret",
    )
    runner.start()
    rpc_thread = runner._thread
    rpc_srv = runner._rpc
    pub_srv = runner._pub
    stores = runner._stores
    assert rpc_thread is not None and rpc_srv is not None and pub_srv is not None and stores is not None
    events_store = stores.get("events")
    assert events_store is not None

    assert runner.health_check(timeout_s=2.0)

    query_entered = threading.Event()
    release_query = threading.Event()
    real_query = events_store.query

    def _blocked_query(*args, **kwargs):
        if kwargs.get("source") == "slow-stop":
            query_entered.set()
            assert release_query.wait(timeout=4.0)
        return real_query(*args, **kwargs)

    monkeypatch.setattr(events_store, "query", _blocked_query)
    tok = rpc_auth.mint_rpc_token("alpha", secret="runner-rpc-secret")
    cli = MessagePlaneRpcClient(plugin_id="alpha", endpoint=endpoints.rpc, auth_token=tok)
    responses: list[dict | None] = []
    client_thread = threading.Thread(
        target=lambda: responses.append(
            cli.request_sync(
                op="bus.query",
                args={"store": "events", "topic": "all", "source": "slow-stop", "limit": 5},
                timeout=4.0,
            )
        )
    )
    try:
        client_thread.start()
        assert query_entered.wait(timeout=3.0)

        real_join = rpc_thread.join
        monkeypatch.setattr(rpc_thread, "join", lambda timeout=None: real_join(timeout=0.05))
        runner.stop()

        # RPC thread is still running the blocked query; resources must stay open for _run_rpc.
        assert rpc_thread.is_alive()
        assert rpc_srv._closed is False
        assert pub_srv._closed is False
        assert runner.is_alive() is False
        assert runner.is_shutting_down() is True
        # Second stop() must be a no-op and preserve the active draining shutdown state.
        runner.stop()
        assert runner.is_shutting_down() is True
        with pytest.raises(RuntimeError, match="still shutting down"):
            runner.start()

        release_query.set()
        client_thread.join(timeout=3.0)
        real_join(timeout=3.0)

        assert not rpc_thread.is_alive()
        assert len(responses) == 1 and responses[0] is not None and responses[0]["ok"] is True
        assert rpc_srv._closed is True
        assert pub_srv._closed is True
        assert runner.is_shutting_down() is False

        # Once the draining thread finishes, the same runner can bind the original endpoints again.
        runner.start()
        try:
            assert runner.health_check(timeout_s=2.0)
        finally:
            runner.stop()
    finally:
        release_query.set()
        _close_rpc_client(cli)
        client_thread.join(timeout=2.0)
        if rpc_thread.is_alive():
            rpc_srv.stop()
            rpc_thread.join(timeout=2.0)
        rpc_srv.close()
        pub_srv.close()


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
        sys,
        "argv",
        ["plugin_conversation_probe.py", "--rpc", "tcp://127.0.0.1:39999", "--token", "secret-tok-123"],
    )
    assert probe.main() == 2
    explicit_reqs = [req for ep, req in sent_payloads if ep == "tcp://127.0.0.1:39999"]
    scan_reqs = [(ep, req) for ep, req in sent_payloads if ep != "tcp://127.0.0.1:39999"]
    assert any(req.get("op") == "ping" and req.get("_auth") == "secret-tok-123" for req in explicit_reqs)
    assert any(ep.endswith(":38861") for ep, _ in scan_reqs)
    assert all("_auth" not in req for _, req in scan_reqs)
    out = capsys.readouterr().out
    assert "38861" in out

    # Without --rpc or env endpoint, the unconfirmed default fallback must NEVER receive the token.
    sent_payloads.clear()
    monkeypatch.delenv("NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["plugin_conversation_probe.py", "--token", "secret-tok-123"],
    )
    assert probe.main() == 2
    assert any(ep.endswith(":38861") for ep, _ in sent_payloads)
    assert all("_auth" not in req for _, req in sent_payloads)
    out_default = capsys.readouterr().out
    assert "38861" in out_default


def test_conversation_probe_self_test_ignores_host_max_rps_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    from plugin.message_plane import rpc_server as rpc_server_mod

    probe = importlib.import_module("scripts.plugin_conversation_probe")
    monkeypatch.setattr(rpc_server_mod, "MESSAGE_PLANE_RPC_MAX_RPS", 1)
    assert probe._self_test() == 0


def test_pub_server_only_evicts_when_queue_actually_full_and_keeps_sentinel_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from collections import deque
    from plugin.message_plane.pub_server import MessagePlanePubServer

    pub_srv = MessagePlanePubServer.__new__(MessagePlanePubServer)
    pub_srv.endpoint = "tcp://127.0.0.1:0"
    pub_srv.max_queue_size = 2
    pub_srv._max_queue_size = 2
    pub_srv._queue = deque([(b"a", b"{}"), (b"b", b"{}")])
    pub_srv._state_lock = threading.Lock()
    pub_srv._not_empty = threading.Condition(pub_srv._state_lock)
    pub_srv._closed = False
    pub_srv._sock = object()  # type: ignore[assignment]

    # When consumer drains one slot before publish acquires the lock, B is kept intact.
    with pub_srv._not_empty:
        popped = pub_srv._queue.popleft()
    assert popped == (b"a", b"{}")
    with caplog.at_level("WARNING"):
        pub_srv.publish("events.c", {"n": 3})
    assert [t for t, _ in list(pub_srv._queue) if isinstance(t, bytes)] == [b"b", b"events.c"]
    assert not any("dropped oldest" in rec.message for rec in caplog.records)

    # When queue is genuinely still full, oldest (b) is evicted and drop warning is logged.
    caplog.clear()
    with caplog.at_level("WARNING"):
        pub_srv.publish("events.d", {"n": 4})
    assert [t for t, _ in list(pub_srv._queue) if isinstance(t, bytes)] == [b"events.c", b"events.d"]
    assert any("dropped oldest" in rec.message for rec in caplog.records)

    # Sentinel enqueue uses the same shared lock and never drops when space exists.
    with pub_srv._not_empty:
        pub_srv._queue.popleft()
        pub_srv._enqueue_stop_sentinel_locked()
        items_after_nonfull = list(pub_srv._queue)
    assert len(items_after_nonfull) == 2
    assert items_after_nonfull[0][0] == b"events.d"  # type: ignore[index]
    assert items_after_nonfull[1] is None


def test_rpc_server_enforces_auth_and_rate_limit_before_worker_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    events_store = registry.get("events")
    assert events_store is not None

    worker_entered = threading.Event()
    release_worker = threading.Event()
    real_query = events_store.query

    def _blocking_query(*args, **kwargs):
        if kwargs.get("source") == "block-noisy":
            worker_entered.set()
            assert release_worker.wait(timeout=4.0)
        return real_query(*args, **kwargs)

    events_store.query = _blocking_query  # type: ignore[method-assign]
    clock = [1000.0]
    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="pre-admit-secret",
        max_workers=1,
        max_rps=2,
    )
    monkeypatch.setattr(server, "_rate_monotonic", lambda: clock[0])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    noisy_tok = rpc_auth.mint_rpc_token("noisy", secret="pre-admit-secret")
    clean_tok = rpc_auth.mint_rpc_token("clean", secret="pre-admit-secret")
    noisy_cli = MessagePlaneRpcClient(plugin_id="noisy", endpoint=ep, auth_token=noisy_tok)
    noisy_ctrl = MessagePlaneRpcClient(plugin_id="noisy", endpoint=ep, auth_token=noisy_tok)
    clean_cli = MessagePlaneRpcClient(plugin_id="clean", endpoint=ep, auth_token=clean_tok)
    unauth_cli = MessagePlaneRpcClient(plugin_id="anon", endpoint=ep, auth_token="bad-token")

    blocked_resps: list[dict | None] = []
    t_blocked = threading.Thread(
        target=lambda: blocked_resps.append(
            noisy_cli.request_sync(
                op="bus.query",
                args={"store": "events", "topic": "all", "source": "block-noisy", "limit": 5},
                timeout=4.0,
            )
        )
    )
    clean_resps: list[dict | None] = []
    t_clean = threading.Thread(
        target=lambda: clean_resps.append(
            clean_cli.request_sync(
                op="bus.list_topics",
                args={"store": "events"},
                timeout=3.0,
            )
        )
    )
    try:
        t_blocked.start()
        assert worker_entered.wait(timeout=3.0)

        # Bad auth is rejected immediately before entering the executor queue.
        unauth_resp = unauth_cli.request_sync(op="bus.list_topics", args={"store": "events"}, timeout=1.0)
        assert unauth_resp is not None and unauth_resp["ok"] is False
        assert unauth_resp["error"]["code"] == "UNAUTHORIZED"

        # Consume noisy's 2nd RPS token with an async thread so all excess calls exceed max_in_flight=16 if queued.
        second_resps: list[dict | None] = []
        noisy_second = MessagePlaneRpcClient(plugin_id="noisy", endpoint=ep, auth_token=noisy_tok)
        t_second = threading.Thread(
            target=lambda: second_resps.append(
                noisy_second.request_sync(op="bus.list_topics", args={"store": "events"}, timeout=3.0)
            )
        )
        t_second.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with server._rate_lock:
                if len(server._rate_windows.get("noisy", ())) >= 2:
                    break
            time.sleep(0.01)

        excess_resps = [
            noisy_ctrl.request_sync(op="bus.list_topics", args={"store": "events"}, timeout=1.0)
            for _ in range(20)
        ]
        assert all(r is not None and not r["ok"] and r["error"]["code"] == "RATE_LIMITED" for r in excess_resps)

        # Clean caller must be queued and succeed once the single worker unblocks (never BUSY).
        t_clean.start()
        time.sleep(0.05)
        release_worker.set()

        t_blocked.join(timeout=3.0)
        t_second.join(timeout=3.0)
        t_clean.join(timeout=3.0)
        _close_rpc_client(noisy_second)

        assert len(blocked_resps) == 1 and blocked_resps[0] is not None and blocked_resps[0]["ok"] is True
        assert len(second_resps) == 1 and second_resps[0] is not None and second_resps[0]["ok"] is True
        assert len(clean_resps) == 1 and clean_resps[0] is not None and clean_resps[0]["ok"] is True

        # At fixed clock, clean used 1 token on admission, so 1 more succeeds and 3rd hits RATE_LIMITED.
        clean_2 = clean_cli.request_sync(op="bus.list_topics", args={"store": "events"}, timeout=2.0)
        clean_3 = clean_cli.request_sync(op="bus.list_topics", args={"store": "events"}, timeout=2.0)
        assert clean_2 is not None and clean_2["ok"] is True
        assert clean_3 is not None and clean_3["ok"] is False and clean_3["error"]["code"] == "RATE_LIMITED"

        # Advancing the rate-limiter clock beyond 1.0s restores clean's quota cleanly.
        clock[0] += 1.01
        clean_recovered = clean_cli.request_sync(op="bus.list_topics", args={"store": "events"}, timeout=2.0)
        assert clean_recovered is not None and clean_recovered["ok"] is True
    finally:
        release_worker.set()
        _close_rpc_client(noisy_cli)
        _close_rpc_client(noisy_ctrl)
        _close_rpc_client(clean_cli)
        _close_rpc_client(unauth_cli)
        server.stop()
        thread.join(timeout=2.0)
        server.close()


def test_rpc_server_stop_before_serve_forever_prevents_entering_loop() -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    server = MessagePlaneRpcServer(endpoint=ep, auth_secret="prestop-secret")
    server.stop()
    t0 = time.monotonic()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        t.start()
        t.join(timeout=2.0)
        assert not t.is_alive()
        assert time.monotonic() - t0 < 1.0
        assert server._running is False
    finally:
        server.close()


def test_rpc_server_stop_returns_stopping_error_for_cancelled_queued_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    registry = build_default_store_registry(maxlen=32, frames_maxlen=4)
    events_store = registry.get("events")
    assert events_store is not None

    worker_entered = threading.Event()
    release_worker = threading.Event()
    real_query = events_store.query

    def _blocked_query(*args, **kwargs):
        if kwargs.get("source") == "running-a":
            worker_entered.set()
            assert release_worker.wait(timeout=4.0)
        return real_query(*args, **kwargs)

    monkeypatch.setattr(events_store, "query", _blocked_query)
    server = MessagePlaneRpcServer(
        endpoint=ep,
        stores=registry,
        auth_secret="stopping-secret",
        max_workers=1,
        max_rps=20,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    tok_a = rpc_auth.mint_rpc_token("plugin-a", secret="stopping-secret")
    tok_b = rpc_auth.mint_rpc_token("plugin-b", secret="stopping-secret")
    cli_a = MessagePlaneRpcClient(plugin_id="plugin-a", endpoint=ep, auth_token=tok_a)
    cli_b = MessagePlaneRpcClient(plugin_id="plugin-b", endpoint=ep, auth_token=tok_b)
    res_a: list[dict | None] = []
    res_b: list[dict | None] = []
    t_a = threading.Thread(
        target=lambda: res_a.append(
            cli_a.request_sync(
                op="bus.query",
                args={"store": "events", "topic": "all", "source": "running-a", "limit": 5},
                timeout=4.0,
            )
        )
    )
    t_b = threading.Thread(
        target=lambda: res_b.append(
            cli_b.request_sync(
                op="bus.list_topics",
                args={"store": "events"},
                timeout=4.0,
            )
        )
    )
    try:
        t_a.start()
        assert worker_entered.wait(timeout=3.0)

        t_b.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            ex = server._executor
            if ex is not None and ex._work_queue.qsize() >= 1:
                break
            time.sleep(0.01)
        assert server._executor is not None and server._executor._work_queue.qsize() >= 1

        server.stop()
        # Queued B receives STOPPING immediately while worker A is still blocked inside query.
        t_b.join(timeout=3.0)
        assert not t_b.is_alive()
        assert t_a.is_alive()
        assert len(res_b) == 1 and res_b[0] is not None
        assert res_b[0]["ok"] is False
        assert res_b[0]["error"]["code"] == "STOPPING"

        release_worker.set()
        t_a.join(timeout=3.0)
        thread.join(timeout=3.0)

        assert not thread.is_alive()
        assert len(res_a) == 1 and res_a[0] is not None and res_a[0]["ok"] is True
    finally:
        release_worker.set()
        _close_rpc_client(cli_a)
        _close_rpc_client(cli_b)
        server.stop()
        thread.join(timeout=2.0)
        server.close()


def test_rpc_server_stop_after_recv_returns_stopping_before_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ep = f"tcp://127.0.0.1:{_free_tcp_port()}"
    server = MessagePlaneRpcServer(endpoint=ep, auth_secret="recv-stop-secret")
    real_recv = server._recv

    def _recv_then_stop():
        recvd = real_recv()
        if recvd is not None:
            server.stop()
        return recvd

    monkeypatch.setattr(server, "_recv", _recv_then_stop)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    tok = rpc_auth.mint_rpc_token("after-recv", secret="recv-stop-secret")
    cli = MessagePlaneRpcClient(plugin_id="after-recv", endpoint=ep, auth_token=tok)
    try:
        resp = cli.request_sync(op="ping", args={}, timeout=2.0)
        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert resp is not None
        assert resp["ok"] is False
        assert resp["error"]["code"] == "STOPPING"
    finally:
        _close_rpc_client(cli)
        server.stop()
        thread.join(timeout=2.0)
        server.close()


def test_runner_remains_shutting_down_until_pub_socket_closes() -> None:
    from plugin.message_plane.pub_server import MessagePlanePubServer
    from plugin.message_plane.runner import MessagePlaneEndpoints, PythonMessagePlaneRunner, _RpcShutdownState

    pub_srv = MessagePlanePubServer(endpoint=f"tcp://127.0.0.1:{_free_tcp_port()}")
    try:
        assert pub_srv.is_socket_closed() is False
    finally:
        pub_srv.close()
    assert pub_srv.is_socket_closed() is True

    class _PubGate:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            pass

        def is_socket_closed(self) -> bool:
            return self.closed

    class _DummyThread:
        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            del timeout

    endpoints = MessagePlaneEndpoints(
        rpc=f"tcp://127.0.0.1:{_free_tcp_port()}",
        pub=f"tcp://127.0.0.1:{_free_tcp_port()}",
        ingest=f"tcp://127.0.0.1:{_free_tcp_port()}",
    )
    runner = PythonMessagePlaneRunner(
        endpoints=endpoints,
        auth_token="pub-gate-ingest",
        rpc_auth_secret="pub-gate-rpc",
    )
    pub_gate = _PubGate()
    done_ev = threading.Event()
    done_ev.set()
    state = _RpcShutdownState(pub_srv=pub_gate, exited=False, done_event=done_ev)
    runner._cleanup_embedded(
        pub_srv=pub_gate,
        rpc_thread=_DummyThread(),  # type: ignore[arg-type]
        rpc_shutdown_state=state,
    )
    # Even when rpc_thread already set done_event, runner must stay shutting down until PUB socket closes.
    assert runner.is_shutting_down() is True
    with pytest.raises(RuntimeError, match="still shutting down"):
        runner.start()

    pub_gate.closed = True
    assert runner.is_shutting_down() is False

    # Synchronous _cleanup_embedded path also stays shutting down if pub_srv socket close is still pending.
    pub_gate2 = _PubGate()
    runner._cleanup_embedded(pub_srv=pub_gate2)
    assert runner.is_shutting_down() is True
    pub_gate2.closed = True
    assert runner.is_shutting_down() is False

    runner.start()
    try:
        assert runner.health_check(timeout_s=2.0)
    finally:
        runner.stop()
    assert runner.is_shutting_down() is False


@pytest.mark.asyncio
async def test_async_rpc_cancellation_on_lock_and_recv_cleanup_for_core_and_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import ormsgpack
    from plugin.message_plane.protocol import ok_response
    from plugin.sdk.shared.transport.message_plane import MessagePlaneRpcClient as SdkRpcClient

    class _SignalingLock(asyncio.Lock):
        def __init__(self) -> None:
            super().__init__()
            self.waiter_entered = asyncio.Event()

        async def acquire(self) -> bool:
            if self.locked():
                self.waiter_entered.set()
            return await super().acquire()

    class _RecordingSock:
        def __init__(self, *, stall_recv: bool = False) -> None:
            self.sent_frames: list[bytes] = []
            self.replies: asyncio.Queue[bytes] = asyncio.Queue()
            self.stall_recv = stall_recv
            self.cleanup_started = asyncio.Event()
            self.release_cleanup = asyncio.Event()

        async def send(self, data: bytes, **_kwargs: object) -> None:
            self.sent_frames.append(data)
            if not self.stall_recv:
                req = ormsgpack.unpackb(data)
                await self.replies.put(ormsgpack.packb(ok_response(req["req_id"], {"ok": True})))

        async def recv(self, **_kwargs: object) -> bytes:
            if not self.stall_recv:
                return await self.replies.get()
            try:
                return await self.replies.get()
            except asyncio.CancelledError:
                self.cleanup_started.set()
                await self.release_cleanup.wait()
                raise

    loop = asyncio.get_running_loop()
    for cls, single_name, batch_name in (
        (MessagePlaneRpcClient, "request_async", "batch_request_async"),
        (SdkRpcClient, "request", "batch_request"),
    ):
        # 1) External cancel arriving in the same loop turn as send_lock.release() must NOT send.
        cli = cls(plugin_id="cancel-test", endpoint="tcp://127.0.0.1:1")
        sock = _RecordingSock(stall_recv=False)
        monkeypatch.setattr(cli, "_get_async_sock", lambda _s=sock: _async_const(_s))
        state = cli._get_loop_state(loop)
        send_lock = _SignalingLock()
        state.send_lock = send_lock

        for caller in (
            lambda c=cli, m=single_name: getattr(c, m)(op="bus.list_topics", args={"store": "events"}, timeout=2.0),
            lambda c=cli, m=batch_name: getattr(c, m)([{"op": "bus.list_topics", "args": {"store": "events"}}], timeout=2.0),
        ):
            sock.sent_frames.clear()
            send_lock.waiter_entered.clear()
            await send_lock.acquire()
            t = asyncio.create_task(caller())
            await asyncio.wait_for(send_lock.waiter_entered.wait(), timeout=2.0)
            await asyncio.sleep(0)
            send_lock.release()
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
            assert sock.sent_frames == []
            assert not send_lock.locked()

        # Self-timeout returns None / [None] cleanly, then normal requests continue to work.
        await send_lock.acquire()
        try:
            timed_single = await getattr(cli, single_name)(op="bus.list_topics", args={"store": "events"}, timeout=0.03)
            timed_batch = await getattr(cli, batch_name)(
                [{"op": "bus.list_topics", "args": {"store": "events"}}], timeout=0.03
            )
            assert timed_single is None
            assert timed_batch == [None]
        finally:
            send_lock.release()

        ok_single = await getattr(cli, single_name)(op="bus.list_topics", args={"store": "events"}, timeout=1.0)
        ok_batch = await getattr(cli, batch_name)(
            [{"op": "bus.list_topics", "args": {"store": "events"}}], timeout=1.0
        )
        assert ok_single is not None and ok_single["ok"] is True
        assert len(ok_batch) == 1 and ok_batch[0] is not None and ok_batch[0]["ok"] is True

        # 2) External cancel while finally awaits _cancel_async_recv_task_if_idle must propagate CancelledError,
        # even when a batch already obtained an earlier item result before its idle cleanup.
        cli2 = cls(plugin_id="recv-cancel-test", endpoint="tcp://127.0.0.1:1")
        sock2 = _RecordingSock(stall_recv=True)
        monkeypatch.setattr(cli2, "_get_async_sock", lambda _s=sock2: _async_const(_s))

        # Single request: times out while recv_task awaits sock.recv(), then caller cancels during cleanup wait.
        t_single = asyncio.create_task(
            getattr(cli2, single_name)(op="bus.list_topics", args={"store": "events"}, timeout=0.03)
        )
        await asyncio.wait_for(sock2.cleanup_started.wait(), timeout=2.0)
        t_single.cancel()
        sock2.release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await t_single

        # Batch request: first item gets a response, second item times out -> cleanup wait -> caller cancels.
        sock3 = _RecordingSock(stall_recv=True)
        orig_send = sock3.send
        send_count = 0

        async def _first_replies_only(data: bytes, **kwargs: object) -> None:
            nonlocal send_count
            await orig_send(data, **kwargs)
            send_count += 1
            if send_count == 1:
                req = ormsgpack.unpackb(data)
                await sock3.replies.put(ormsgpack.packb(ok_response(req["req_id"], {"first": True})))

        sock3.send = _first_replies_only  # type: ignore[method-assign]
        cli3 = cls(plugin_id="batch-recv-cancel", endpoint="tcp://127.0.0.1:1")
        monkeypatch.setattr(cli3, "_get_async_sock", lambda _s=sock3: _async_const(_s))
        t_batch = asyncio.create_task(
            getattr(cli3, batch_name)(
                [
                    {"op": "bus.list_topics", "args": {"store": "events"}},
                    {"op": "bus.query", "args": {"store": "events", "topic": "all"}},
                ],
                timeout=0.04,
            )
        )
        await asyncio.wait_for(sock3.cleanup_started.wait(), timeout=2.0)
        t_batch.cancel()
        sock3.release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await t_batch


async def _async_const(value: object) -> object:
    return value


@pytest.mark.asyncio
async def test_sdk_batch_request_respects_instance_and_subclass_request_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from plugin.sdk.shared.transport.message_plane import MessagePlaneRpcClient as SdkRpcClient

    cli = SdkRpcClient(plugin_id="override-test", endpoint="tcp://127.0.0.1:1")
    instance_calls: list[tuple[str, dict, float]] = []
    active = 0
    max_active = 0

    async def _instance_request(*, op: str, args: dict, timeout: float):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0)
            instance_calls.append((op, args, timeout))
            if (args or {}).get("fail"):
                raise RuntimeError("boom")
            return {"v": 1, "req_id": "inst", "ok": True, "result": {"op": op}}
        finally:
            active -= 1

    monkeypatch.setattr(cli, "request", _instance_request)
    res_inst = await cli.batch_request(
        [
            {"op": "bus.list_topics", "args": {"store": "events"}},
            {"op": "bus.query", "args": {"store": "events", "topic": "all"}},
        ],
        timeout=1.5,
    )
    assert max_active == 1
    assert [op for op, _, _ in instance_calls] == ["bus.list_topics", "bus.query"]
    assert res_inst[0]["result"]["op"] == "bus.list_topics"  # type: ignore[index]

    instance_calls.clear()
    with pytest.raises(RuntimeError, match="boom"):
        await cli.batch_request(
            [
                {"op": "bus.list_topics", "args": {"store": "events", "fail": True}},
                {"op": "bus.query", "args": {"store": "events", "topic": "all"}},
            ],
            timeout=1.5,
        )
    assert [op for op, _, _ in instance_calls] == ["bus.list_topics"]

    class _SubClient(SdkRpcClient):
        def __init__(self) -> None:
            super().__init__(plugin_id="sub-test", endpoint="tcp://127.0.0.1:1")
            self.sub_calls: list[str] = []
            self.active = 0
            self.max_active = 0

        async def request(self, *, op: str, args: dict, timeout: float):
            del timeout
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                await asyncio.sleep(0)
                self.sub_calls.append(op)
                if (args or {}).get("fail"):
                    raise RuntimeError("sub-boom")
                return {"v": 1, "req_id": "sub", "ok": True, "result": {"sub": op}}
            finally:
                self.active -= 1

    sub_cli = _SubClient()
    res_sub = await sub_cli.batch_request(
        [{"op": "ping", "args": {}}, {"op": "health", "args": {}}],
        timeout=1.0,
    )
    assert sub_cli.max_active == 1
    assert sub_cli.sub_calls == ["ping", "health"]
    assert res_sub[0]["result"]["sub"] == "ping"  # type: ignore[index]

    sub_cli.sub_calls.clear()
    with pytest.raises(RuntimeError, match="sub-boom"):
        await sub_cli.batch_request(
            [{"op": "ping", "args": {"fail": True}}, {"op": "health", "args": {}}],
            timeout=1.0,
        )
    assert sub_cli.sub_calls == ["ping"]
