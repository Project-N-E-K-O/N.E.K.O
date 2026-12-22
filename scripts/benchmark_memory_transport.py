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

"""Measure connector history POST overhead against an ephemeral local ASGI app.

Run with uv run python -m scripts.benchmark_memory_transport. The fixture
never starts the Memory service or touches a character's real conversation.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import tempfile
import time
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI, Request

from utils.merged_runtime import bind_merged_runtime

WARMUP = 20
SAMPLES = 125
app = FastAPI()


@app.post("/cache/{character}")
async def cache(character: str, request: Request) -> dict:
    body = await request.json()
    messages = json.loads(body["input_history"])
    await asyncio.sleep(0)
    return {"status": "cached", "count": len(messages)}


async def benchmark() -> None:
    from main_logic import cross_server
    from utils.http.internal_client import aclose_internal_http_client_current_loop, get_internal_http_client

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=0, access_log=False, lifespan="off", log_level="error", loop="asyncio",
    ))
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if serving.done():
                    serving.result()
                    raise RuntimeError("Local fixture did not start")
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        http_calls = 0

        def pooled():
            nonlocal http_calls
            http_calls += 1
            return get_internal_http_client()

        with (
            bind_merged_runtime([(app, port, "Memory")], {"Memory": server}, stopping=lambda: False) as binding,
            patch.object(cross_server, "MEMORY_SERVER_PORT", port),
            patch.object(cross_server, "get_internal_http_client", pooled),
        ):
            binding.mark_ready({"Memory": serving})
            print("chars  transport    samples   median_ms    p95_ms")
            for size in (40, 512, 4096):
                history = [{"role": "user", "content": "a" * size}, {"role": "assistant", "content": "b" * size}]
                samples: dict[str, list[float]] = {"http": [], "inprocess": []}
                for i in range(WARMUP + SAMPLES):
                    for mode in (reversed(samples) if i % 2 else samples):
                        os.environ["NEKO_MEMORY_TRANSPORT"] = mode
                        calls = http_calls
                        start = time.perf_counter_ns()
                        result = await cross_server._post_memory_server("cache", "fixture", history, timeout_s=3)
                        elapsed_ms = (time.perf_counter_ns() - start) / 1e6
                        if result != (True, "", {"status": "cached", "count": 2}):
                            raise RuntimeError("Unexpected response from local fixture")
                        if http_calls - calls != int(mode == "http"):
                            raise RuntimeError(f"Unexpected transport selection for {mode}")
                        if i >= WARMUP:
                            samples[mode].append(elapsed_ms)
                for mode, elapsed in samples.items():
                    median = statistics.median(elapsed)
                    p95 = statistics.quantiles(elapsed, n=20)[18]
                    print(f"{size:5d}  {mode:11s}  {len(elapsed):7d}  {median:10.3f}  {p95:8.3f}")
    finally:
        server.should_exit = True
        await aclose_internal_http_client_current_loop()
        await serving


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"NEKO_USER_DATA_DIR": root}):
        asyncio.run(benchmark())
