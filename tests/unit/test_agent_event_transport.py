"""Exercise both event lanes with real loopback sockets and synthetic events."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import contextvars
import threading
from types import SimpleNamespace

import orjson
import pytest

from main_logic import agent_event_bus as bus
from main_logic import agent_event_transport as transport
from utils.merged_runtime import bind_merged_runtime

from tests.support.loop_waits import WaitBudget, wait_until


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@contextmanager
def _merged(*, stopping=lambda: False):
    apps = [(object(), port, name) for port, name in enumerate(("Main", "Agent", "Memory"), 15000)]
    servers = {
        name: SimpleNamespace(started=True, server_state=SimpleNamespace(tasks=set()))
        for _, _, name in apps
    }
    with bind_merged_runtime(apps, servers, stopping=stopping) as runtime:
        runtime.mark_ready({name: asyncio.current_task() for name in servers})
        yield runtime


def _bind_random_ports(monkeypatch):
    for name in ("SESSION_PUB_ADDR", "AGENT_PUSH_ADDR", "ANALYZE_PUSH_ADDR"):
        monkeypatch.setattr(bus, name, "tcp://127.0.0.1:*")


def _connect_bound_ports(monkeypatch, main):
    for name, sock in (
        ("SESSION_PUB_ADDR", main.pub),
        ("AGENT_PUSH_ADDR", main.pull),
        ("ANALYZE_PUSH_ADDR", main.analyze_push),
    ):
        if sock is not None:
            monkeypatch.setattr(bus, name, sock.getsockopt_string(bus.zmq.LAST_ENDPOINT))


async def _until(predicate):
    await wait_until(predicate, 5)


@pytest.mark.parametrize("mode", ["zmq", "inprocess"])
@pytest.mark.skipif(bus.zmq is None, reason="pyzmq unavailable")
async def test_ack_session_broadcast_and_external_plugin_coexist(monkeypatch, mode):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", mode)
    _bind_random_ports(monkeypatch)
    received, broadcasts = [], []

    async def main_event(event):
        received.append(event)
        if event.get("event_type") == "turn_check_ack":
            bus.notify_turn_check_ack(event["event_id"])

    async def agent_event(event):
        if event.get("event_type") == "turn_check_request":
            await agent.emit_to_main({"event_type": "turn_check_ack", "event_id": event["event_id"]})
        else:
            broadcasts.append(event)

    main = bus.MainServerAgentBridge(main_event)
    agent = bus.AgentServerEventBridge(agent_event)
    plugin = bus.zmq.Context()
    push = plugin.socket(bus.zmq.PUSH)
    subscriber = plugin.socket(bus.zmq.SUB)
    subscriber.setsockopt(bus.zmq.SUBSCRIBE, b"")
    with _merged():
        try:
            await main.start()
            _connect_bound_ports(monkeypatch, main)
            monkeypatch.setattr(bus, "_main_bridge_ref", main)
            push.connect(bus.AGENT_PUSH_ADDR)
            subscriber.connect(bus.SESSION_PUB_ADDR)
            assert not await main.publish_analyze_request({"event_type": "before-peer"})
            await agent.start()
            assert (main.analyze_push is None) == (mode == "inprocess")
            assert (agent.sub is None) == (mode == "inprocess")
            assert (agent._recv_thread is None) == (mode == "inprocess")
            assert (agent._analyze_recv_thread is None) == (mode == "inprocess")
            assert (agent.analyze_pull is None) == (mode == "inprocess")
            assert (agent.push is None) == (mode == "inprocess")
            # Wait for subscriptions and the reliable receiver independently.
            budget = WaitBudget(5)
            while not broadcasts or not subscriber.poll(0):
                assert not budget.spent(), "no subscription was made"
                assert await main.publish_session_event({"event_type": "warmup"})
                await asyncio.sleep(0.01)
            while not await main.publish_analyze_request({"event_type": "ready"}):
                assert not budget.spent(), "the reliable receiver never answered"
                await asyncio.sleep(0.01)
            await _until(lambda: {"event_type": "ready"} in broadcasts)
            assert await bus.publish_turn_check_reliably(
                "test", user_text="synthetic", reply_text="synthetic", retries=0, ack_timeout_s=3,
            )

            # The plugin uses the external PULL receiver even in merged mode.
            # Malformed JSON and non-object envelopes must never reach the app.
            push.send(b"{", bus.zmq.NOBLOCK)
            push.send(b"[]", bus.zmq.NOBLOCK)
            push.send(orjson.dumps({"event_type": "plugin-probe"}), bus.zmq.NOBLOCK)
            await _until(lambda: {"event_type": "plugin-probe"} in received)
            assert [event["event_type"] for event in received] == ["turn_check_ack", "plugin-probe"]

            observed = {"event_type": "conversation_turn_observed", "event_id": "exactly-once"}
            assert await main.publish_session_event(observed)
            assert await main.publish_session_event({"event_type": "barrier"})
            await _until(lambda: {"event_type": "barrier"} in broadcasts)
            assert broadcasts.count(observed) == 1
            observed_external = []
            budget = WaitBudget(5)
            while {"event_type": "barrier"} not in observed_external:
                assert not budget.spent(), observed_external
                if subscriber.poll(0):
                    observed_external.append(orjson.loads(subscriber.recv(bus.zmq.NOBLOCK)))
                else:
                    await asyncio.sleep(0.01)
            assert observed_external.count(observed) == 1
        finally:
            push.close(linger=0)
            subscriber.close(linger=0)
            plugin.term()
            await asyncio.gather(main.stop(), agent.stop())
        assert not await main.publish_analyze_request({})
        assert not await agent.emit_to_main({})


@pytest.mark.parametrize(
    ("mode", "local"),
    [(None, True), ("", True), (" auto ", True), ("inprocess", True), ("zmq", False), ("unknown", False)],
)
async def test_local_transport_needs_launcher_and_selects_once_per_run(monkeypatch, mode, local):
    if mode is None:
        monkeypatch.delenv("NEKO_AGENT_EVENT_TRANSPORT", raising=False)
    else:
        monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", mode)
    assert transport.merged_event_bus() is None
    with _merged():
        selected = transport.merged_event_bus()
        assert (selected is not None) is local
        monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "zmq" if local else "inprocess")
        assert transport.merged_event_bus() is selected
    with _merged():
        assert (transport.merged_event_bus() is None) is local


@pytest.mark.parametrize("pub_ok", [True, False])
@pytest.mark.parametrize("local", ["accept", "refuse", "raise"])
async def test_broadcast_attempts_each_lane_once_with_one_wire_snapshot(monkeypatch, pub_ok, local):
    event = {"event_type": "conversation_turn_observed", "metadata": {"keys": (1, 2)}}
    wire = orjson.dumps(event)
    sends, admissions = [], []

    def publish(payload, flags):
        sends.append((payload, flags))
        if not pub_ok:
            raise BlockingIOError

    async def admit(value, *, wire):
        admissions.append((value, wire))
        if local == "raise":
            raise RuntimeError("peer closed")
        return local == "accept"

    monkeypatch.setattr(bus, "zmq", SimpleNamespace(NOBLOCK=1))
    main = bus.MainServerAgentBridge(None)
    main.pub = SimpleNamespace(send=publish)
    main._direct = SimpleNamespace(send=admit)
    assert not await main.publish_session_event(event)
    main.ready = True
    assert not await main.publish_session_event({"invalid": object()})
    assert await main.publish_session_event(event) is (pub_ok or local == "accept")
    assert sends == [(wire, bus.zmq.NOBLOCK)]
    assert admissions == [(event, wire)]
    assert admissions[0][1] is sends[0][0]


async def test_broadcast_stays_on_the_snapshot_sent_to_external_subscribers(monkeypatch):
    monkeypatch.delenv("NEKO_AGENT_EVENT_TRANSPORT", raising=False)
    monkeypatch.setattr(bus, "zmq", SimpleNamespace(NOBLOCK=1))
    event = {"event_type": "voice_transcript_observed", "transcript": "before"}
    external, local = [], []

    def publish(payload, flags):
        external.append(orjson.loads(payload))
        # The socket can release the GIL while a producer updates its own dict.
        event["transcript"] = "after"

    main = bus.MainServerAgentBridge(None)
    with _merged():
        channel = transport.merged_event_bus()
        main._direct = channel.connect("main", main._receive_direct)
        agent = channel.connect("agent", lambda item, submit: local.append(item) is None)
        main.pub = SimpleNamespace(send=publish, close=lambda **kwargs: None)
        main.ready = True
        try:
            assert await main.publish_session_event(event)
            assert local == external == [{"event_type": "voice_transcript_observed", "transcript": "before"}]
        finally:
            agent.close()
            await main.stop()


async def test_merged_session_broadcast_preserves_external_delivery_when_agent_is_unavailable(monkeypatch):
    monkeypatch.delenv("NEKO_AGENT_EVENT_TRANSPORT", raising=False)
    monkeypatch.setattr(bus, "zmq", SimpleNamespace(NOBLOCK=1))
    monkeypatch.setattr(bus, "AGENT_FRAME_HANDOFF_MAX_IN_FLIGHT", 1)
    monkeypatch.setattr(transport, "_MAX_PENDING", 2)
    external, received = [], []
    release = asyncio.Event()
    stopping = False

    async def consume(event):
        received.append(event)
        await release.wait()

    def publish(payload, flags):
        external.append(orjson.loads(payload)["id"])

    main = bus.MainServerAgentBridge(None)
    agent = bus.AgentServerEventBridge(consume)
    with _merged(stopping=lambda: stopping) as runtime:
        channel = transport.merged_event_bus()
        main._direct = channel.connect("main", main._receive_direct)
        main.pub = SimpleNamespace(send=publish, close=lambda **kwargs: None)
        main.ready = True
        draining = runtime.services["agent"][2].server_state.tasks
        try:
            # Before the peer joins, the external PUB is already usable. No replay on connect.
            assert await main.publish_session_event({"id": 0})
            await agent.start()
            frame = {"event_type": bus.PROVIDER_FRAME_OBSERVED_EVENT, "image_base64": "x" * 65536}
            assert await main.publish_session_event({**frame, "id": 1})
            assert await main.publish_session_event({**frame, "id": 2})
            assert agent.frame_handoff_drops == 1
            event = {"event_type": "conversation_turn_observed", "id": 3, "metadata": {"keys": (1, 2)}}
            assert await main.publish_session_event(event)
            event["metadata"].clear()
            assert await main.publish_session_event({"id": 4})  # Local admission is full.
            await asyncio.sleep(0)
            assert [message["id"] for message in received] == [1, 3]
            assert received[1]["metadata"] == {"keys": [1, 2]}
            release.set()
            await asyncio.gather(*draining)

            # After the backlog clears, a new frame joins the service drain.
            # Closing the bridge refuses new work but must not cancel that frame.
            release.clear()
            assert await main.publish_session_event({**frame, "id": 5})
            await asyncio.sleep(0)
            stopping = True
            assert await main.publish_session_event({"id": 6})
            await agent.stop()
            assert await main.publish_session_event({"id": 7})
            assert len(draining) == 1
            release.set()
            await asyncio.gather(*draining)
            assert external == list(range(8))
            assert [message["id"] for message in received] == [1, 3, 5]
        finally:
            release.set()
            await asyncio.gather(*draining)
            await asyncio.gather(main.stop(), agent.stop())
        assert not await main.publish_session_event({"id": 8})


def _receiver(callback):
    def receive(event, submit):
        submit(callback(event))
        return True
    return receive


async def test_broadcast_and_analysis_bursts_have_independent_capacity_and_recover(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(transport, "_MAX_PENDING", 1)
    received = []

    async def consume(event):
        received.append(event["id"])

    with _merged() as runtime:
        channel = transport.merged_event_bus()
        main = bus.MainServerAgentBridge(consume)
        main._direct = channel.connect("main", main._receive_direct)
        main.ready = True
        agent = channel.connect("agent", _receiver(consume))
        # No external PUB in this test, so the result reports local admission alone.
        broadcast = main.publish_session_event
        analyze = main.publish_analyze_request
        draining = runtime.services["agent"][2].server_state.tasks
        try:
            for first, second in ((broadcast, analyze), (analyze, broadcast)):
                assert await first({"id": 1})
                assert not await first({"id": 2})
                assert await second({"id": 3})
                assert not await second({"id": 4})
                assert not received
                await asyncio.gather(*draining)
                assert received == [1, 3]
                received.clear()
        finally:
            await asyncio.gather(*draining)
            agent.close()
            await main.stop()


async def test_direct_snapshot_context_order_pressure_and_worker_handoff(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(transport, "_MAX_PENDING", 2)
    marker = contextvars.ContextVar("speaker", default=None)
    marker.set("publisher")
    owner = asyncio.get_running_loop()
    deliveries = []
    gate = asyncio.Event()

    async def consume(event):
        deliveries.append((event, marker.get(), asyncio.get_running_loop()))
        await gate.wait()

    with _merged():
        channel = transport.merged_event_bus()
        agent = channel.connect("agent", _receiver(consume))
        assert not await agent.send({})
        main = channel.connect("main", _receiver(consume))
        try:
            assert not await main.send({"unsupported": object()})
            assert not await main.send([])
            first = {"nested": [{"items": (1, 2)}]}
            assert await main.send(first)
            first["nested"].clear()
            assert await main.send({"id": 2})
            assert not await main.send({"id": 3})
            assert not deliveries
            await asyncio.sleep(0)
            assert deliveries == [
                ({"nested": [{"items": [1, 2]}]}, None, owner),
                ({"id": 2}, None, owner),
            ]
            gate.set()
            await _until(lambda: not agent._pending)
            assert await asyncio.to_thread(lambda: asyncio.run(agent.send({"id": 4})))
            await _until(lambda: len(deliveries) == 3)
            assert deliveries[-1] == ({"id": 4}, None, owner)
        finally:
            main.close()
            agent.close()


async def test_direct_frame_cap_and_stop_do_not_leak_to_next_owner(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(bus, "AGENT_FRAME_HANDOFF_MAX_IN_FLIGHT", 2)
    waiting = asyncio.Event()
    received = []
    cancelled = []
    stopping = False

    async def consume(event):
        received.append(event["id"])
        try:
            await waiting.wait()
        finally:
            cancelled.append(event["id"])

    with _merged(stopping=lambda: stopping) as runtime:
        channel = transport.merged_event_bus()
        receiver = bus.AgentServerEventBridge(consume)
        receiver._owner_loop = asyncio.get_running_loop()
        main = channel.connect("main", _receiver(consume))
        agent = channel.connect("agent", receiver._submit_to_loop)
        try:
            for index in range(3):
                accepted = await main.send({"event_type": bus.PROVIDER_FRAME_OBSERVED_EVENT, "id": index})
                assert accepted == (index < 2)
            assert receiver.frame_handoff_drops == 1
            assert await main.send({"event_type": "turn_check_request", "id": 3})
            await asyncio.sleep(0)
            assert received == [0, 1, 3]
            stopping = True
            assert not await main.send({"id": 4})
            agent.close()
            # Uvicorn owns cancellation of requests that exceed its grace period.
            draining = runtime.services["agent"][2].server_state.tasks
            assert len(draining) == 3
            for task in draining:
                task.cancel()
            await asyncio.gather(*draining, return_exceptions=True)
            assert sorted(cancelled) == [0, 1, 3]
            assert not receiver._inflight_frames
            assert not agent._pending
        finally:
            main.close()
            agent.close()
    with _merged():
        assert transport.merged_event_bus() is not channel
        assert not await main.send({"id": 5})

async def test_worker_timeout_cannot_report_failure_after_admission_started(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(transport, "_WORKER_TIMEOUT_S", 0.03)
    started = threading.Event()
    release = threading.Event()
    received = []

    def delayed_receive(event, _submit):
        started.set()
        if not release.wait(30):
            raise AssertionError("worker never released the admission barrier")
        received.append(event)
        return True

    with _merged():
        channel = transport.merged_event_bus()
        main = channel.connect("main", delayed_receive)
        agent = channel.connect("agent", delayed_receive)

        async def worker():
            sending = asyncio.create_task(agent.send({"id": 1}))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                await asyncio.sleep(0.08)
                assert not sending.done(), "the owner already started delivery"
            finally:
                release.set()
            return await sending

        try:
            assert await asyncio.to_thread(lambda: asyncio.run(worker()))
            assert received == [{"id": 1}]
        finally:
            main.close()
            agent.close()


@pytest.mark.parametrize("error", [asyncio.CancelledError, BaseException])
async def test_worker_receipt_settles_if_owner_admission_raises(monkeypatch, error):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(transport, "_WORKER_TIMEOUT_S", 0.02)
    monkeypatch.setattr(transport, "_MAX_PENDING", 1)
    entered = threading.Event()
    release = threading.Event()
    received = []

    def receive(event, _submit):
        if event["id"] == 1:
            entered.set()
            if not release.wait(30):
                raise AssertionError("admission barrier was never released")
            raise error("private failure")
        received.append(event["id"])
        return True

    with _merged():
        channel = transport.merged_event_bus()
        main = channel.connect("main", receive)
        agent = channel.connect("agent", receive)

        async def worker():
            sending = asyncio.create_task(agent.send({"id": 1}))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                await asyncio.sleep(0.08)
                assert not sending.done()
            finally:
                release.set()
            assert not await asyncio.wait_for(sending, 1)
            assert await agent.send({"id": 2})

        try:
            await asyncio.to_thread(lambda: asyncio.run(worker()))
            assert received == [2]
        finally:
            release.set()
            main.close()
            agent.close()


async def test_worker_timeout_withdraws_unstarted_delivery_and_bounds_backlog(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(transport, "_WORKER_TIMEOUT_S", 0.03)
    monkeypatch.setattr(transport, "_MAX_PENDING", 1)
    received = []
    results = []

    def receive(event, _submit):
        received.append(event)
        return True

    with _merged():
        channel = transport.merged_event_bus()
        main = channel.connect("main", receive)
        agent = channel.connect("agent", receive)

        async def worker():
            results.append(await agent.send({"id": 1}))
            # The loop still holds the cancelled callback. It must not
            # accumulate another callback for each stalled worker.
            assert not agent._worker_slots.acquire(blocking=False)
            results.append(await agent.send({"id": 2}))

        def stall_owner_until_timeout():
            thread = threading.Thread(target=lambda: asyncio.run(worker()), daemon=True)
            thread.start()
            thread.join(3)
            assert not thread.is_alive()

        try:
            stall_owner_until_timeout()
            assert results == [False, False]
            await asyncio.sleep(0)
            assert received == []
            assert await asyncio.to_thread(lambda: asyncio.run(agent.send({"id": 3})))
            assert received == [{"id": 3}]
        finally:
            main.close()
            agent.close()


@pytest.mark.parametrize("all_lost", [False, True])
async def test_direct_lost_ack_retries_once_without_replaying_work(monkeypatch, all_lost):
    from collections import OrderedDict

    from app.agent_server import api_runtime

    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    attempts, checks = [], []

    class Host:
        async def check_turn(self, **kwargs):
            checks.append(kwargs["event_id"])
            return SimpleNamespace(verdict="none", skipped="", action="", model_calls=0)

    async def ready_host():
        return Host()

    async def emit_ack(kind, character, **payload):
        attempts.append(payload["event_id"])
        if not all_lost and len(attempts) == 2:
            await agent.emit_to_main({"event_type": kind, **payload})

    async def consume_ack(event):
        bus.notify_turn_check_ack(event["event_id"])

    main = bus.MainServerAgentBridge(consume_ack)
    agent = bus.AgentServerEventBridge(api_runtime._on_session_event)
    monkeypatch.setattr(bus, "_main_bridge_ref", main)
    monkeypatch.setattr(api_runtime, "_turn_checks_seen", OrderedDict())
    monkeypatch.setattr(api_runtime, "_emit_main_event", emit_ack)
    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(api_runtime, "ready_host", ready_host)
    with _merged():
        channel = transport.merged_event_bus()
        main._direct = channel.connect("main", main._receive_direct)
        agent._direct = channel.connect("agent", agent._submit_to_loop)
        main.ready = agent.ready = True
        main.owner_loop = agent._owner_loop = asyncio.get_running_loop()
        main.owner_thread_id = threading.get_ident()
        try:
            success = await bus.publish_turn_check_reliably(
                "test", user_text="synthetic", reply_text="synthetic", ack_timeout_s=0.1, retries=1,
            )
            assert success is not all_lost
            assert len(attempts) == 2 and attempts[0] == attempts[1]
            assert checks == attempts[:1]
            assert attempts[0] not in bus._ack_waiters
        finally:
            await asyncio.gather(main.stop(), agent.stop())

async def test_accepted_report_outlives_bridge_and_is_tracked_by_the_destination(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    reports = []

    async def receive(event):
        await asyncio.sleep(0.3)
        reports.append(event)

    with _merged() as runtime:
        channel = transport.merged_event_bus()
        main = channel.connect("main", _receiver(receive))
        agent = channel.connect("agent", _receiver(receive))
        report = {"event_type": "task_result", "event_id": "committed"}
        assert await agent.send(report)
        main.close()
        assert not await agent.send({"event_type": "another"})
        agent.close()
        draining = runtime.services["main"][2].server_state.tasks
        assert len(draining) == 1
        await asyncio.gather(*draining)
        assert reports == [report]
        assert not draining


async def test_direct_admission_requires_signed_startup_and_live_drain(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    apps = [(object(), 12345, "Main"), (object(), 12346, "Agent")]
    servers = {name: SimpleNamespace(started=True) for _, _, name in apps}
    received = []

    async def receive(event):
        received.append(event)

    with bind_merged_runtime(apps, servers, stopping=lambda: False) as runtime:
        channel = transport.merged_event_bus()
        main = channel.connect("main", _receiver(receive))
        agent = channel.connect("agent", _receiver(receive))
        try:
            assert not await agent.send({"id": "startup"})
            runtime.mark_ready({name: asyncio.current_task() for name in servers})
            assert not await agent.send({"id": "no-drain"})
            await asyncio.sleep(0)
            assert received == []
        finally:
            main.close()
            agent.close()


def _turn_lane(monkeypatch, kind, ready):
    from collections import OrderedDict

    from app.agent_server import api_runtime

    acks = []

    async def acknowledge(_kind, _character, *, event_id):
        acks.append(event_id)

    name = "_turn_checks" if kind == "request" else "_turn_check_fallbacks"
    seen = OrderedDict()
    active = set()
    monkeypatch.setattr(api_runtime, name + "_seen", seen)
    monkeypatch.setattr(api_runtime, name + "_active", active, raising=False)
    monkeypatch.setattr(api_runtime, "ready_host", ready)
    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(api_runtime, "_resolve_session_language", lambda _: "en")
    monkeypatch.setattr(api_runtime, "_emit_main_event", acknowledge)
    handler = getattr(api_runtime, "_handle_turn_check_" + kind)

    async def send(event_id):
        await handler({
            "event_id": event_id, "lanlan_name": "test", "verdict": "unable",
            "user_text": "fixture", "reply_text": "fixture",
        })

    return send, acks, seen, active


@pytest.mark.parametrize("kind", ["request", "external_fallback"])
async def test_turn_check_inflight_outlives_recent_ids_without_rejecting_new_work(monkeypatch, kind):
    calls = 0
    release = asyncio.Event()

    async def check(**kwargs):
        nonlocal calls
        calls += 1
        await release.wait()
        return SimpleNamespace(verdict="none", skipped="", action="", model_calls=0)

    async def ready():
        return SimpleNamespace(check_turn=check, complete_external_turn_check=check)

    send, acks, seen, active = _turn_lane(monkeypatch, kind, ready)
    tasks = [asyncio.create_task(send(str(i))) for i in range(257)]
    try:
        await _until(lambda: calls == 257)
        assert calls == 257 and len(seen) == 256 and "0" not in seen
        # Resend the oldest item as if its ACK had been lost.
        tasks.append(asyncio.create_task(send("0")))
        await _until(lambda: acks.count("0") == 2)
        assert calls == 257 and acks.count("0") == 2
        assert len(active) == 257
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert not active and len(seen) == 256


@pytest.mark.parametrize("kind", ["request", "external_fallback"])
@pytest.mark.parametrize("cancel_before_dispatch", [False, True])
async def test_slow_turn_check_settles_after_recent_ids_roll_over(monkeypatch, kind, cancel_before_dispatch):
    from app.agent_server import api_runtime

    monkeypatch.setattr(api_runtime, "_TURN_CHECKS_REMEMBERED", 2)
    blocked = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def check(**kwargs):
        nonlocal calls
        calls += 1
        return SimpleNamespace(verdict="none", skipped="", action="", model_calls=0)

    async def ready():
        if not blocked.is_set():
            blocked.set()
            await release.wait()
        return SimpleNamespace(check_turn=check, complete_external_turn_check=check)

    send, acks, seen, active = _turn_lane(monkeypatch, kind, ready)
    slow = asyncio.create_task(send("slow"))
    try:
        await _until(blocked.is_set)
        await send("next")
        await send("last")
        assert "slow" not in seen and active == {"slow"}
        if cancel_before_dispatch:
            slow.cancel()
    finally:
        release.set()
        await asyncio.gather(slow, return_exceptions=True)

    assert not active and len(seen) == 2
    assert ("slow" in seen) is not cancel_before_dispatch
    assert calls == (2 if cancel_before_dispatch else 3)
    await send("slow")
    await _until(lambda: acks.count("slow") == 2)
    assert calls == 3 and len(seen) == 2 and not active


@pytest.mark.parametrize("kind", ["request", "external_fallback"])
@pytest.mark.parametrize("before_dispatch", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_turn_check_inflight_cleanup_preserves_retry_boundary(monkeypatch, kind, before_dispatch, cancel):
    calls = 0
    fail = True
    entered = asyncio.Event()

    async def interrupt():
        entered.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("fixture failure")

    async def check(**kwargs):
        nonlocal calls
        calls += 1
        if fail:
            await interrupt()
        return SimpleNamespace(verdict="none", skipped="", action="", model_calls=0)

    async def ready():
        if fail and before_dispatch:
            await interrupt()
        return SimpleNamespace(check_turn=check, complete_external_turn_check=check)

    send, acks, seen, active = _turn_lane(monkeypatch, kind, ready)
    task = asyncio.create_task(send("same"))
    await _until(entered.is_set)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    assert not active
    assert ("same" in seen) is not before_dispatch

    fail = False
    await send("same")
    await _until(lambda: len(acks) == 2)
    assert acks == ["same", "same"]
    assert calls == 1 and not active


@pytest.mark.parametrize("event_type", [
    "turn_check_request", "turn_check_external_fallback", "self_settings_turn_check", "builtin_turn_check",
])
@pytest.mark.parametrize("mode", ["background", "graceful", "forced"])
async def test_real_turn_dispatch_keeps_only_direct_admission_until_work_finishes(monkeypatch, event_type, mode):
    from app.agent_server import api_runtime
    from app.main_server import character_runtime

    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    monkeypatch.setattr(transport, "_MAX_PENDING", 1)
    entered = asyncio.Event()
    release = asyncio.Event()
    completions = []

    async def check(*args, **kwargs):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            completions.append("cancelled")
            raise
        completions.append("finished")
        return SimpleNamespace(verdict="none", skipped="", action="", model_calls=0)

    async def ready():
        return SimpleNamespace(check_turn=check, complete_external_turn_check=check)

    event = {
        "event_type": event_type, "event_id": "first", "lanlan_name": "test",
        "user_text": "fixture", "reply_text": "fixture", "verdict": "unable",
    }
    main = bus.MainServerAgentBridge(character_runtime._handle_agent_event)
    agent = bus.AgentServerEventBridge(api_runtime._on_session_event)
    if event_type.startswith("turn_check_"):
        kind = event_type.removeprefix("turn_check_")
        _, acks, _, _ = _turn_lane(monkeypatch, kind, ready)
        destination, publish = "agent", main.publish_analyze_request
    else:
        from main_logic.self_settings import turn_check as settings
        from main_logic.toolkit import turn_check as toolkit
        monkeypatch.setattr(settings, "handle_self_settings_turn_check_event", check)
        monkeypatch.setattr(toolkit, "handle_builtin_turn_check_event", check)
        destination, publish = "main", agent.emit_to_main

    if mode == "background":
        # ZMQ invokes these same callbacks and ignores the returned task.
        # Independent callers must also be able to dispatch without waiting.
        callback = agent.on_session_event if destination == "agent" else main.on_agent_event
        try:
            work = await asyncio.wait_for(callback(event), timeout=2)
            await _until(entered.is_set)
            assert not work.done()
        finally:
            release.set()
        await work
        assert completions == ["finished"]
        return

    with _merged() as runtime:
        channel = transport.merged_event_bus()
        main._direct = channel.connect("main", main._receive_direct)
        agent._direct = channel.connect("agent", agent._submit_to_loop)
        main.ready = agent.ready = True
        agent._owner_loop = asyncio.get_running_loop()
        draining = runtime.services[destination][2].server_state.tasks
        try:
            assert await publish(event)
            await _until(entered.is_set)
            if destination == "agent":
                await _until(lambda: bool(acks))
                assert acks == ["first"]
            assert len(draining) == 1
            assert not await publish({**event, "event_id": "second"})

            await asyncio.gather(main.stop(), agent.stop())
            assert len(draining) == 1 and not completions
            if mode == "forced":
                for task in draining:
                    task.cancel()
            else:
                release.set()
            await asyncio.gather(*draining, return_exceptions=True)
            assert completions == ["cancelled" if mode == "forced" else "finished"]
            assert not draining
        finally:
            release.set()
            await asyncio.gather(main.stop(), agent.stop())
            await asyncio.gather(*draining, return_exceptions=True)
