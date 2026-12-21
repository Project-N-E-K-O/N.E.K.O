# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Benchmark real, local Memory history writes for matched synthetic conversations.

uv run python -m scripts.benchmark_memory_history_workload --pairs 2 --samples 20

Each sample sends a turn and then renews with a final unsynced user message.
Time from connector enqueue to the production memory-flush barrier. Start each
sample with the same empty recent history. Verify both files outside the timer.
Add --reopen to write a fourth message beyond the settlement boundary, then
measure ordinary and boundary-limited /new_dialog GETs with fresh readers.
Excluded: startup, Agent turn checks, post-turn signals, and model work.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import closing, redirect_stderr, redirect_stdout
import json
import logging
import math
import os
from pathlib import Path
import platform
import sqlite3
from statistics import median
import tempfile
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

NAME = "HistoryBenchmark"
MODES = ("http", "inprocess")


async def _noop(*args, **kwargs):
    return True


def _user(text):
    return {"type": "user", "data": {"data": text, "input_type": "transcript"}}


async def _flush(queue, *events):
    flushed = asyncio.get_running_loop().create_future()
    start = perf_counter_ns()
    for event in events:
        queue.put_nowait(event)
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": flushed})
    if not await asyncio.wait_for(flushed, timeout=20):
        raise RuntimeError("Memory flush refused a write")
    return (perf_counter_ns() - start) / 1e6


def _check_saved(recent, db_path, expected, last_id):
    from config import TIME_ORIGINAL_TABLE_NAME
    from utils.llm_client import messages_from_dict

    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        indexed = db.execute(
            f"SELECT id, message FROM {TIME_ORIGINAL_TABLE_NAME} WHERE id > ? ORDER BY id", (last_id,),
        ).fetchall()
    rows = messages_from_dict([json.loads(message) for _, message in indexed])
    roles = ["human", "ai", "human"] + (["human"] if len(expected) == 4 else [])
    for store, messages in (("recent", saved), ("time_index", rows)):
        # The connector prefixes the assistant message with a localized timestamp.
        if [m.type for m in messages] != roles or any(
            not msg.content[0]["text"].endswith(text) for text, msg in zip(expected, messages, strict=True)
        ):
            raise RuntimeError(f"{store}: missing, repeated, reordered or truncated turn")
    return indexed[-1][0]


async def _sample(mode, size, sample_id, received):
    from main_logic import cross_server

    def payload(tag):
        prefix = f"{tag}-{sample_id:06d}-"
        return prefix + "x" * (size - len(prefix))

    first, reply, tail = payload("user"), f"reply-{sample_id:06d}", payload("tail")
    queue = asyncio.Queue()
    received.clear()
    connector = asyncio.create_task(cross_server.run_sync_connector(queue, NAME, config={"bullet": False}))
    try:
        cache = await _flush(
            queue, _user(first),
            {"type": "json", "data": {"type": "assistant_response", "text": reply, "isNewMessage": True}},
            {"type": "system", "data": "turn end"},
        )
        settle = await _flush(
            queue, _user(tail),
            {"type": "system", "data": "renew session", "boundary_id": f"renew-{sample_id}"},
        )
        if received != [(mode, f"/cache/{NAME}", "cached"), (mode, f"/settle/{NAME}", "settled")]:
            raise RuntimeError(f"Unexpected transport or Memory result: {received}")
        return (first, reply, tail), {"cache": cache, "settle": settle}
    finally:
        connector.cancel()
        await asyncio.gather(connector, return_exceptions=True)


async def _reopen(mode, port, sample_id, expected, received):
    from app.memory_server import long_term_sync, routes, runtime
    from main_logic import cross_server
    from main_logic.core.session_renewal import SessionRenewalCoordinator
    from memory import introspection
    from memory.recent import CompressedRecentHistoryManager
    from utils.internal_http_client import get_internal_http_client

    # Only the normal opening should see this post-renewal message.
    after = f"after-{sample_id:06d}"
    received.clear()
    ok, _, _ = await cross_server._post_memory_server(
        "cache", NAME, [{"role": "user", "content": [{"type": "text", "text": after}]}], timeout_s=10,
    )
    if not ok or received != [(mode, f"/cache/{NAME}", "cached")]:
        raise RuntimeError("Unexpected post-renewal cache delivery")
    expected = (*expected, after)
    lines = [f"{author} | {text}" for author, text in zip(("User", NAME, "User", "User"), expected, strict=True)]
    renewal = SessionRenewalCoordinator(SimpleNamespace(
        is_user_language_explicit=lambda: False,
        get_conversation_render_language=lambda: "en",
        get_sync_message_queue=lambda: None,  # _sample has already drained and closed the connector.
        get_memory_summary_boundary_id=lambda: f"renew-{sample_id}",
        get_hot_swap_new_dialog_timeout_s=lambda: 10.0,
    ))

    async def roster(**kwargs):
        return {"猫娘": {NAME: {}}}

    async def persona(*args, **kwargs):
        return SimpleNamespace(pinned_prefix="", persona="Offline fixture.\n")

    async def notes(*args):
        return ""

    elapsed = {}
    path = f"/new_dialog/{NAME}"
    with (
        patch.object(runtime._config_manager, "aload_characters", roster),
        patch.object(long_term_sync, "consume_for_name", _noop),
        patch.object(routes, "_arender_behavior_notes", notes),
        patch.object(introspection, "arender_injected_memory", persona),
        patch("utils.holiday_cache.get_holiday_context_line", return_value=""),
    ):
        for kind in (("foreground", "hot") if sample_id % 2 else ("hot", "foreground")):
            # Recreate the reader to avoid serving a cached view when persistence failed.
            with patch.object(runtime, "recent_history_manager", CompressedRecentHistoryManager()):
                received.clear()
                start = perf_counter_ns()
                if kind == "foreground":
                    text = await renewal.fetch_new_dialog(NAME, port)
                else:
                    response = await get_internal_http_client().get(
                        f"http://127.0.0.1:{port}{path}", **renewal.new_dialog_request_kwargs(foreground=False),
                    )
                    response.raise_for_status()
                    text = response.text
                elapsed[kind] = (perf_counter_ns() - start) / 1e6
            if received != [(mode, path, 200)]:
                raise RuntimeError("Unexpected new_dialog transport or status")
            actual = [line for line in text.splitlines() if line.startswith(("User | ", f"{NAME} | "))]
            required = lines if kind == "foreground" else lines[:3]
            if actual != required or (kind == "hot" and after in text):
                raise RuntimeError(f"{kind}: dialogue order or boundary mismatch")
    return expected, elapsed


def _schedule(args):
    # One warmup per mode per pair. Reverse the order to spread disk and CPU jitter.
    for size in args.sizes:
        for pair in range(args.pairs):
            for i in range(-1, args.samples):
                for mode in (MODES if (i + pair) % 2 == 0 else reversed(MODES)):
                    yield size, mode, i < 0


async def _measure(root: Path, args, records):
    import uvicorn

    from app.memory_server import gates, post_turn, review, runtime
    from main_logic import cross_server
    from memory.recent import CompressedRecentHistoryManager
    from memory.timeindex import TimeIndexedMemory
    from utils.http.internal_client import aclose_internal_http_client_current_loop
    from utils.merged_runtime import bind_merged_runtime

    config = runtime._config_manager
    directory = (Path(config.memory_dir) / NAME).resolve()
    if not directory.is_relative_to(root):
        raise RuntimeError("Memory storage is not isolated")
    directory.mkdir(parents=True)
    db_path = directory / "time_indexed.db"
    recent = directory / "recent.json"
    mapping = {"human": "User", "ai": NAME, "system": "SYSTEM_MESSAGE"}
    character = ("User", NAME, {}, {}, mapping, {}, {NAME: str(db_path)}, {}, {NAME: str(recent)})
    received = []

    # The two adapters call the same real application. A silent fallback or a
    # duplicate dispatch fails the sample even if the HTTP response was 200.
    def observe(mode):
        async def app(scope, receive, send):
            body = bytearray()

            async def forward(message):
                if scope["method"] == "GET":
                    if message["type"] == "http.response.start":
                        received.append((mode, scope["path"], message["status"]))
                elif message["type"] == "http.response.body":
                    body.extend(message["body"])
                    if not message.get("more_body", False):
                        received.append((mode, scope["path"], json.loads(body).get("status")))
                await send(message)

            await runtime.app(scope, receive, forward)

        return app

    server = uvicorn.Server(uvicorn.Config(
        observe("http"), host="127.0.0.1", port=0, access_log=False, lifespan="off", log_level="error", log_config=None,
    ))
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if serving.done():
                    serving.result()
                    raise RuntimeError("Memory benchmark server failed to start")
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        with (
            patch.object(config, "get_character_data", lambda **kwargs: character),
            patch.object(runtime, "_memory_runtime_init_completed", True),
            patch.object(runtime, "_memory_storage_blocked_after_init", False),
            patch.object(runtime, "recent_history_manager", CompressedRecentHistoryManager()) as history,
            patch.object(runtime, "time_manager", TimeIndexedMemory(history)) as index,
            patch.object(post_turn, "_spawn_outbox_post_turn_signals", _noop),
            patch.object(gates, "_aclear_review_clean", _noop),
            patch.object(review, "maybe_spawn_review", _noop),
            patch.object(review, "_on_compress_done", _noop),
            patch.object(cross_server, "_publish_turn_check_with_fallback", _noop),
            patch.object(cross_server, "MEMORY_SERVER_PORT", port),
            bind_merged_runtime(
                [(observe("inprocess"), port, "Memory")], {"Memory": server}, stopping=lambda: False,
            ) as binding,
        ):
            binding.mark_ready({"Memory": serving})
            last_id = 0
            try:
                for sample_id, (size, mode, warmup) in enumerate(_schedule(args), 1):
                    if args.default_direct and mode == "inprocess":
                        os.environ.pop("NEKO_MEMORY_TRANSPORT", None)
                    else:
                        os.environ["NEKO_MEMORY_TRANSPORT"] = mode
                    await asyncio.to_thread(recent.write_text, "[]", encoding="utf-8")
                    expected, elapsed = await _sample(mode, size, sample_id, received)
                    if args.reopen:
                        expected, reads = await _reopen(mode, port, sample_id, expected, received)
                        elapsed.update(reads)
                    last_id = await asyncio.to_thread(_check_saved, recent, db_path, expected, last_id)
                    if not warmup:
                        for endpoint, ms in elapsed.items():
                            records[size, endpoint, mode].append(ms)
            finally:
                await asyncio.to_thread(index.dispose_engine, NAME)
    finally:
        server.should_exit = True
        await aclose_internal_http_client_current_loop()
        await serving


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--sizes", type=int, nargs="+", default=[512, 65536])
    parser.add_argument(
        "--default-direct", action="store_true",
        help="Require direct delivery with NEKO_MEMORY_TRANSPORT unset instead of opting in.",
    )
    parser.add_argument("--reopen", action="store_true", help="Verify foreground and hot-swap context after writes.")
    args = parser.parse_args()
    if min(args.pairs, args.samples) < 1 or min(args.sizes) < 32:
        parser.error("positive pairs and samples and at least 32 bytes are required")
    records = defaultdict(list)
    # Set the storage roots before importing any app module, including the logger.
    with tempfile.TemporaryDirectory(prefix="neko-memory-workload-") as tmp:
        root = Path(tmp).resolve()
        profile, storage, state = root / "profile", root / "storage", root / "runtime"
        for folder in (profile, storage, state):
            folder.mkdir()
        with patch.object(tempfile, "tempdir", str(root)), patch.dict(os.environ, {
            "NEKO_DO_NOT_TRACK": "1",
            "USERPROFILE": str(profile), "APPDATA": str(profile), "LOCALAPPDATA": str(profile),
            "HOME": str(profile), "NEKO_USER_DATA_DIR": str(profile), "NEKO_RUNTIME_STATE_DIR": str(state),
            "NEKO_STORAGE_SELECTED_ROOT": str(storage), "NEKO_STORAGE_ANCHOR_ROOT": str(storage),
            "NEKO_LOG_CONSOLE_LEVEL": "ERROR", "NEKO_INTERNAL_HTTP_TRANSPORT": "auto",
        }):
            # Suppress startup diagnostics. The report contains only aggregate metrics.
            failures = 0
            try:
                with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
                    asyncio.run(_measure(root, args, records))
            except Exception:
                failures += 1
                raise
            finally:
                logging.shutdown()
                _report(args, records, failures)


def _report(args, records, failures):
    def timings(endpoints):
        return [
            {
                "user_bytes": size, "endpoint": endpoint, "mode": mode, "samples": len(times),
                "p50_ms": round(median(times), 3),
                "p95_ms": round(sorted(times)[math.ceil(0.95 * len(times)) - 1], 3),
            }
            for (size, endpoint, mode), times in sorted(records.items())
            if endpoint in endpoints
        ]

    report = {
        "system": platform.system(), "python": platform.python_version(), "pairs": args.pairs,
        "default_direct": args.default_direct, "failures": failures,
        "verified_conversations": sum(len(v) for (_, endpoint, _), v in records.items() if endpoint == "settle"),
        "queue_to_flush": timings({"cache", "settle"}),
    }
    if args.reopen:
        report["read_context"] = timings({"foreground", "hot"})
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
