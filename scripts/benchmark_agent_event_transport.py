"""Synthetic turn-check → ACK round-trip benchmark. No user or model traffic.

Run from the repository root with
    uv run python -m scripts.benchmark_agent_event_transport --pairs 3 --samples 300
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
from statistics import median
from types import SimpleNamespace
from time import perf_counter_ns
from unittest.mock import patch

from main_logic import agent_event_bus as bus
from utils.merged_runtime import bind_merged_runtime


async def _measure(mode: str, payloads: list[int], samples: int) -> dict[int, list[float]]:
    async def receive_main(event):
        bus.notify_turn_check_ack(event["event_id"])

    async def receive_agent(event):
        await agent.emit_to_main({"event_type": "turn_check_ack", "event_id": event["event_id"]})

    main = bus.MainServerAgentBridge(receive_main)
    agent = bus.AgentServerEventBridge(receive_agent)
    apps = [(object(), port, name) for port, name in enumerate(("Main", "Agent", "Memory"), 15000)]
    servers = {
        name: SimpleNamespace(started=True, server_state=SimpleNamespace(tasks=set()))
        for _, _, name in apps
    }
    # Bind three ephemeral loopback ports to avoid contacting a running N.E.K.O.
    wildcard = "tcp://127.0.0.1:*"
    with (
        patch.dict(os.environ, NEKO_AGENT_EVENT_TRANSPORT=mode),
        patch.multiple(bus, SESSION_PUB_ADDR=wildcard, ANALYZE_PUSH_ADDR=wildcard,
                       AGENT_PUSH_ADDR=wildcard, _main_bridge_ref=main),
        bind_merged_runtime(apps, servers, stopping=lambda: False) as runtime,
    ):
        runtime.mark_ready({name: asyncio.current_task() for name in servers})
        try:
            await main.start()
            bus.SESSION_PUB_ADDR = main.pub.getsockopt_string(bus.zmq.LAST_ENDPOINT)
            bus.AGENT_PUSH_ADDR = main.pull.getsockopt_string(bus.zmq.LAST_ENDPOINT)
            if main.analyze_push is not None:
                bus.ANALYZE_PUSH_ADDR = main.analyze_push.getsockopt_string(bus.zmq.LAST_ENDPOINT)
            await agent.start()
            if (main._direct is not None) != (mode == "inprocess"):
                raise RuntimeError(f"Requested {mode} but the transport did not match")

            async def round_trip(text):
                return await bus.publish_turn_check_reliably(
                    "benchmark", user_text=text, reply_text="", retries=0, ack_timeout_s=2,
                )

            async with asyncio.timeout(5):
                while not await round_trip("warmup"):
                    await asyncio.sleep(0.01)
            timings = {}
            for size in payloads:
                text = "x" * size
                latencies = []
                for index in range(samples + 20):
                    start = perf_counter_ns()
                    if not await round_trip(text):
                        raise RuntimeError(f"Missed ACK in {mode} at {size} bytes")
                    duration_us = (perf_counter_ns() - start) / 1000
                    if index >= 20:
                        latencies.append(duration_us)
                timings[size] = latencies
            return timings
        finally:
            await asyncio.gather(main.stop(), agent.stop())


async def _run(pairs: int, samples: int) -> None:
    if bus.zmq is None:
        raise RuntimeError("This benchmark requires pyzmq")
    modes = ["zmq", "inprocess"]
    payloads = [512, 8192, 65536]
    results = {(mode, size): [] for mode in modes for size in payloads}
    for index in range(pairs):
        for mode in modes if index % 2 == 0 else reversed(modes):
            measured = await _measure(mode, payloads, samples)
            for size, times in measured.items():
                results[mode, size].extend(times)
    print(json.dumps({
        "system": platform.system(),
        "python": platform.python_version(),
        "pyzmq": bus.zmq.__version__,
        "pairs": pairs,
        "round_trips": [
            {
                "mode": mode,
                "user_text_bytes": size,
                "samples": len(times),
                "p50_us": round(median(times), 2),
                "p95_us": round(sorted(times)[math.ceil(len(times) * 0.95) - 1], 2),
            }
            for (mode, size), times in results.items()
        ],
    }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--samples", type=int, default=300)
    args = parser.parse_args()
    if min(args.pairs, args.samples) < 1:
        parser.error("pairs and samples must be positive")
    asyncio.run(_run(args.pairs, args.samples))
