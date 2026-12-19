"""Offline Main -> Agent -> Main turn workload with real SQLite and ZMQ.

Run from the repository root with a locally cached o200k_base tokenizer:
    uv run python -m scripts.benchmark_agent_event_workload --pairs 2 --samples 30

Exercise a promise to use the native music tool, followed by no tool call.
The deterministic judge replaces model I/O. The session accepts a follow-up
without running the player. Report receipt and delivery separately, including
the actual turn gates, tokenization, decision parser, outbox and Main dispatch.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, OrderedDict
from contextlib import redirect_stdout
import json
import logging
import math
import os
from pathlib import Path
import platform
from statistics import median
import sys
import tempfile
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch


class _Judge:
    def __init__(self):
        self.calls = 0

    async def complete(self, tier, messages):
        self.calls += 1
        await asyncio.sleep(0)
        return '{"verdict":"promised","scope":"builtin","task":"播放音乐"}'


class _Session:
    """One synthetic character. Only one user turn per character is open."""

    def __init__(self, name):
        self.lanlan_name = name
        self._user_turn_serial = 0
        self.notices = Counter()

    def submit_proactive_callback(self, callback, **_):
        serial = callback["metadata"]["user_turn_serial"]
        self.notices[serial] += 1
        if serial == self._user_turn_serial and callback["metadata"]["toolkit_turn_check_reason"] == "not_called":
            self.done.set_result(perf_counter_ns())


def _dialogue(size):
    # A short request or a pasted list. The latest user turn alone has
    # exactly size UTF-8 bytes. No real chat or external plugin data.
    lead = "请帮我播放一首轻音乐，我把之前听过的歌单发给你。"
    row = "\n海边的云、夏夜小调、森林的清晨、下雨天的街道。"
    count, extra = divmod(size - len(lead.encode()), len(row.encode()))
    return [
        {"role": "user", "content": "今天写作时我想听点歌。"},
        {"role": "assistant", "content": "你喜欢什么风格？"},
        {"role": "user", "content": lead + row * count + "." * extra},
        {"role": "assistant", "content": "好，我来放一首轻音乐。"},
    ]


def _wait_for_writers(zmq, main, agent):
    # Both PUSH sends use NOBLOCK. The connection handshake runs on ZMQ's
    # I/O threads. Poll on the socket-owning thread before any business send.
    deadline = asyncio.get_running_loop().time() + 5
    for name, writer in (("request", main.analyze_push), ("reply", agent.push)):
        remaining = math.ceil((deadline - asyncio.get_running_loop().time()) * 1000)
        if remaining <= 0 or not (writer.poll(remaining, zmq.POLLOUT) & zmq.POLLOUT):
            raise TimeoutError(f"ZMQ {name} writer did not become ready")


async def _measure(root, mode, args, sizes):
    from app.agent_server import api_runtime, nekopower_mount
    from app.main_server import character_runtime
    from main_logic import agent_event_bus as bus, cross_server
    from nekopower.host.service import NekoPowerHost
    from utils.merged_runtime import bind_merged_runtime

    samples, concurrency = args.samples, args.concurrency
    judge = _Judge()
    host = NekoPowerHost(
        root=root, plugins_enabled=lambda: False, task_agents_enabled=lambda: False,
        decision_llm=judge, send_report=nekopower_mount.send_report,
    )
    sessions = [_Session(f"synthetic-{i}") for i in range(concurrency)]
    roles = {s.lanlan_name: SimpleNamespace(session_manager=s) for s in sessions}
    received, acks, reports = Counter(), Counter(), Counter()
    first = None
    timeline = {}
    repeated = asyncio.Event()

    async def ready_host():
        return host

    async def receive_agent(event):
        nonlocal first
        received[event["event_id"]] += 1
        if first is None:
            first = event
        event_id = event["event_id"]
        timeline[event_id] = [perf_counter_ns()]
        roles[event["lanlan_name"]].session_manager.event_id = event_id
        return await api_runtime._on_session_event(event)

    async def receive_main(event):
        event_id = event["event_id"]
        if event["event_type"] == "turn_check_ack":
            acks[event_id] += 1
            if acks[event_id] == 2:
                repeated.set()
        elif event["event_type"] == "builtin_turn_check":
            reports[event_id] += 1
            timeline[event_id].append(perf_counter_ns())
        return await character_runtime._handle_agent_event(event)

    async def turn(session, messages):
        session._user_turn_serial += 1
        session.done = asyncio.get_running_loop().create_future()
        start = perf_counter_ns()
        ok = await cross_server._publish_turn_check_with_fallback(
            session.lanlan_name, "turn_end", messages,
            conversation_id=f"chat-{session.lanlan_name}", language="zh-CN",
            user_turn_serial=session._user_turn_serial, settings_write_generation=1,
        )
        ack = perf_counter_ns()
        if not ok:
            raise RuntimeError("Missing turn ACK")
        done = await asyncio.wait_for(session.done, 5)
        arrived, reported, delivered = timeline.pop(session.event_id)
        return {
            "ack": (ack - start) / 1e6, "followup": (done - start) / 1e6,
            "request": (arrived - start) / 1e6, "agent": (reported - arrived) / 1e6,
            "return": (delivered - reported) / 1e6, "main": (done - delivered) / 1e6,
        }

    async def drain():
        # Main can accept a follow-up before Agent has removed its SQLite
        # outbox row. Finish that batch's work outside the next sample.
        async with asyncio.timeout(5):
            while True:
                tasks = [host.outbox._task, *api_runtime.Modules._background_tasks,
                         *character_runtime._self_settings_turn_check_tasks]
                for server in servers.values():
                    tasks.extend(server.server_state.tasks)
                pending = [t for t in tasks if t is not None and not t.done()]
                if not pending:
                    break
                await asyncio.gather(*pending)
            if (api_runtime._turn_checks_active or bus._ack_waiters
                    or await host.ledger.outbox_next_due() is not None):
                raise RuntimeError("Turn, ACK waiter or report still pending")

    async def batch(messages, count):
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(turn(s, messages)) for s in sessions[:count]]
        await drain()
        return [task.result() for task in tasks]

    main = bus.MainServerAgentBridge(receive_main)
    class TimedAgent(bus.AgentServerEventBridge):
        async def emit_to_main(self, event):
            if event.get("event_type") == "builtin_turn_check":
                timeline[event["event_id"]].append(perf_counter_ns())
            return await super().emit_to_main(event)

    agent = TimedAgent(receive_agent)
    apps = [(object(), i, name) for i, name in enumerate(("Main", "Agent", "Memory"), 15000)]
    servers = {name: SimpleNamespace(started=True, server_state=SimpleNamespace(tasks=set()))
               for _, _, name in apps}
    wildcard = "tcp://127.0.0.1:*"
    with (
        patch.dict(os.environ),
        patch.multiple(bus, SESSION_PUB_ADDR=wildcard, ANALYZE_PUSH_ADDR=wildcard,
                       AGENT_PUSH_ADDR=wildcard, _main_bridge_ref=main),
        patch.multiple(api_runtime, ready_host=ready_host, nekopower_on=lambda: True,
                       _turn_checks_seen=OrderedDict(), _turn_checks_active=set()),
        patch.object(api_runtime.Modules, "agent_bridge", agent),
        patch.object(character_runtime, "role_state", roles),
        bind_merged_runtime(apps, servers, stopping=lambda: False) as runtime,
    ):
        if mode == "inprocess" and args.default_direct:
            os.environ.pop("NEKO_AGENT_EVENT_TRANSPORT", None)
        else:
            os.environ["NEKO_AGENT_EVENT_TRANSPORT"] = mode
        runtime.mark_ready({name: asyncio.current_task() for name in servers})
        existing = asyncio.all_tasks()
        try:
            await main.start()
            bus.SESSION_PUB_ADDR = main.pub.getsockopt_string(bus.zmq.LAST_ENDPOINT)
            bus.AGENT_PUSH_ADDR = main.pull.getsockopt_string(bus.zmq.LAST_ENDPOINT)
            if main.analyze_push is not None:
                bus.ANALYZE_PUSH_ADDR = main.analyze_push.getsockopt_string(bus.zmq.LAST_ENDPOINT)
            await agent.start()
            if any((b._direct is not None) != (mode == "inprocess") for b in (main, agent)):
                raise RuntimeError("Unexpected transport")
            if mode == "zmq":
                _wait_for_writers(bus.zmq, main, agent)

            # Verify ACK retry deduplication over the actual transport outside
            # the timed sample. An accepted resend must not run the judge twice.
            await batch(_dialogue(512), 1)
            if not await main.publish_analyze_request(first):
                raise RuntimeError("Could not replay warm-up request")
            await asyncio.wait_for(repeated.wait(), 5)
            await drain()
            if judge.calls != 1 or acks[first["event_id"]] != 2:
                raise RuntimeError("Retry was not deduplicated")

            timings = {}
            for size in sizes:
                messages = _dialogue(size)
                for _ in range(2):
                    await batch(messages, concurrency)
                rows = []
                for i in range(0, samples, concurrency):
                    rows.extend(await batch(messages, min(concurrency, samples - i)))
                timings[size] = rows
            expected = 1 + len(timings) * (samples + 2 * concurrency)
            if (len(received) != expected or received != acks or sum(received.values()) != expected + 1
                    or judge.calls != expected or reports != Counter(received.keys())
                    or any(s.notices != Counter(range(1, s._user_turn_serial + 1)) for s in sessions)):
                raise RuntimeError("Lost, retried or duplicate turn")
        finally:
            readers = (main._recv_thread, agent._recv_thread, agent._analyze_recv_thread)
            try:
                await host.shutdown()
            finally:
                await asyncio.gather(main.stop(), agent.stop())
        if any(t and t.is_alive() for t in readers) or asyncio.all_tasks() - existing:
            raise RuntimeError("A transport arm left a reader thread or asynchronous task running")
        return timings


def _stats(values):
    return {"p50_ms": round(median(values), 4),
            "p95_ms": round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 4)}


def _tail_components(turns):
    # Follow the same slow requests across stages. Summing percentiles of
    # independent stages would mix different turns. ACK waits overlap work.
    tail = sorted(turns, key=lambda row: row["followup"])[-math.ceil(len(turns) * 0.05):]
    return {k: round(sum(t[k] for t in tail) / len(tail), 4) for k in turns[0] if k != "ack"}


async def _run(root, args):
    from utils.tokenize import tokenizer_identity

    tokenizer = tokenizer_identity()
    if not tokenizer.startswith("tiktoken:"):
        raise RuntimeError("Cache o200k_base locally or set TIKTOKEN_CACHE_DIR before running this workload")
    all_rows = {}
    per_run = {}
    modes = ("zmq", "inprocess")
    for pair in range(args.pairs):
        for mode in modes if pair % 2 == 0 else reversed(modes):
            sizes = args.sizes if pair % 2 == 0 else args.sizes[::-1]
            rows = await _measure(root / f"{pair}-{mode}", mode, args, sizes)
            for size, turns in rows.items():
                all_rows.setdefault((mode, size), []).extend(turns)
                per_run.setdefault((mode, size), []).append(_stats([t["followup"] for t in turns])["p95_ms"])
    return {
        "system": platform.system(), "python": platform.python_version(), "tokenizer": tokenizer,
        "pairs": args.pairs, "concurrency": args.concurrency,
        "warmup_batches_per_size": 2,
        "direct_selection": "default" if args.default_direct else "explicit",
        "replay_checks": 2 * args.pairs, "missing_or_duplicate_turns": 0,
        "results": [
            {"mode": mode, "user_text_bytes": size, "samples": len(turns),
             **{key: _stats([t[key] for t in turns]) for key in turns[0]},
             "followup_p95_by_run_ms": per_run[mode, size],
             "slowest_5pct_mean_ms": _tail_components(turns)}
            for (mode, size), turns in all_rows.items()
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--sizes", type=int, nargs="+", default=[512, 8192, 65536])
    parser.add_argument("--default-direct", action="store_true",
                        help="Require automatic in-process delivery in the second arm, without an override")
    args = parser.parse_args()
    if len(set(args.sizes)) != len(args.sizes) or min(args.sizes) < 96:
        parser.error("give unique UTF-8 sizes of at least 96 bytes")
    if min(args.pairs, args.samples, args.concurrency) < 1 or args.concurrency > args.samples:
        parser.error("pairs and samples must be positive and 1 <= concurrency <= samples")

    # Resolve the local tokenizer cache before changing the temp directory.
    cache = os.getenv("TIKTOKEN_CACHE_DIR") or os.getenv("DATA_GYM_CACHE_DIR") or str(
        Path(tempfile.gettempdir()) / "data-gym-cache"
    )
    with tempfile.TemporaryDirectory(prefix="neko-agent-workload-") as directory:
        root = Path(directory).resolve()
        profile, storage, runtime = root / "profile", root / "storage", root / "runtime"
        for folder in (profile, storage, runtime):
            folder.mkdir()
        # Set isolated paths before importing either server. No lifespan startup.
        with patch.object(tempfile, "tempdir", directory), redirect_stdout(sys.stderr), patch.dict(os.environ, {
            "NEKO_DO_NOT_TRACK": "1",
            "USERPROFILE": str(profile), "APPDATA": str(profile), "LOCALAPPDATA": str(profile),
            "HOME": str(profile), "NEKO_USER_DATA_DIR": str(profile), "NEKO_RUNTIME_STATE_DIR": str(runtime),
            "NEKO_STORAGE_SELECTED_ROOT": str(storage), "NEKO_STORAGE_ANCHOR_ROOT": str(storage),
            "NEKO_STORAGE_CLOUDSAVE_ROOT": str(storage / "cloud"), "_NEKO_MAIN_SERVER_INITIALIZED": "1",
            "NEKO_LOG_CONSOLE_LEVEL": "ERROR", "TIKTOKEN_CACHE_DIR": cache,
        }):
            os.environ.pop("NEKO_STORAGE_RUNTIME_LAYOUT", None)
            import tiktoken.load
            from utils import logger_config
            from utils.config_manager import ConfigManager

            with (
                patch.object(ConfigManager, "_get_documents_directory", lambda _: profile),
                patch.object(ConfigManager, "_get_standard_data_directory_candidates", lambda _: [profile]),
                patch.object(logger_config, "_get_development_log_directory", lambda: storage / "logs"),
                patch.object(tiktoken.load, "read_file", side_effect=RuntimeError("offline tokenizer")),
            ):
                logging.disable(logging.INFO)
                try:
                    result = asyncio.run(_run(root, args))
                finally:
                    logging.disable(logging.NOTSET)
                    logging.shutdown()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
