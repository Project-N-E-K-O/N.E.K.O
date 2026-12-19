"""Local envelopes must preserve the JSON wire contract without recoding text."""

import asyncio
from contextlib import contextmanager
from functools import partial
from unittest.mock import Mock

import orjson
import pytest

from main_logic import agent_event_transport as transport
from utils.merged_runtime import bind_merged_runtime


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@contextmanager
def _endpoints():
    # Inspect admission itself. The existing transport tests cover task draining.
    deliveries = []

    def receive(role, event, _submit):
        deliveries.append((role, asyncio.get_running_loop(), event))
        return True

    apps = [(object(), 15000, "Main"), (object(), 15001, "Agent")]
    servers = {"Main": object(), "Agent": object()}
    with bind_merged_runtime(apps, servers, stopping=lambda: False) as runtime:
        runtime.mark_ready({name: asyncio.current_task() for name in servers})
        bus = transport.InProcessEventBus(runtime)
        main = bus.connect("main", partial(receive, "main"))
        agent = bus.connect("agent", partial(receive, "agent"))
        try:
            yield main, agent, deliveries
        finally:
            agent.close()
            main.close()


@pytest.mark.parametrize("unit", ["x", "测试🐾"], ids=["ascii", "unicode"])
async def test_large_scalar_request_and_reply_avoid_json_across_loops(monkeypatch, unit):
    owner = asyncio.get_running_loop()
    codec = Mock(wraps=orjson)
    monkeypatch.setattr(transport, "orjson", codec)
    text = unit * 65536
    request = {
        "event_type": "turn_check_request", "event_id": "example",
        "user_text": text, "reply_text": "收到",
        "user_turn_serial": (1 << 64) - 1, "settings_write_generation": -(1 << 63),
        "external_intent": 0.75, "builtin_toolkit": False, "language": None,
    }
    reply = {"event_type": "turn_check_ack", "event_id": "example"}
    with _endpoints() as (main, agent, deliveries):
        outgoing = request.copy()
        assert await asyncio.to_thread(lambda: asyncio.run(main.send(outgoing)))
        outgoing.clear()
        response = reply.copy()
        assert await agent.send(response)
        response.clear()
        assert deliveries == [("agent", owner, request), ("main", owner, reply)]
        codec.dumps.assert_not_called()
        codec.loads.assert_not_called()


@pytest.mark.parametrize("event", [
    {"text": "\ud800"}, {"\udfff": "key"}, {1: "not a string key"},
    {"id": 1 << 64}, {"id": -(1 << 63) - 1},
], ids=["bad-value", "bad-key", "numeric-key", "overflow", "underflow"])
async def test_invalid_envelopes_are_rejected_before_admission(event):
    with _endpoints() as (main, _, deliveries):
        assert not await main.send(event)
        assert not deliveries


@pytest.mark.parametrize("preencoded", [False, True])
@pytest.mark.parametrize("event", [
    {"value": float("nan"), "low": -float("inf"), "high": float("inf")},
    {"event_type": "conversation_turn_observed", "metadata": {"scores": [0.1, float("nan")]}},
    {"event_type": "turn_check_ack", "event_id": "example"},
], ids=["nonfinite", "nested", "flat"])
async def test_delivery_matches_wire_and_never_reencodes_a_broadcast(monkeypatch, preencoded, event):
    wire = orjson.dumps(event)
    codec = Mock(wraps=orjson)
    monkeypatch.setattr(transport, "orjson", codec)
    with _endpoints() as (main, _, deliveries):
        assert await main.send(event, wire=wire if preencoded else None)
        assert deliveries == [("agent", asyncio.get_running_loop(), orjson.loads(wire))]
        if preencoded:
            codec.dumps.assert_not_called()
