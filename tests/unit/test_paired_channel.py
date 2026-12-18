"""Interoperate with the actual unpacked worker's WebCrypto module, without a browser or network."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_routers import paired_channel
from tests.node_harness import run_node_script

_MODULE = Path(__file__).resolve().parents[2] / "adapters/media/extension/paired-channel.mjs"
_WORKER = """
const { subtle } = require("node:crypto").webcrypto;
const { url, fixtures } = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const bytes = hex => Uint8Array.from(Buffer.from(hex, "hex"));
(async () => {
    const { openPairedChannel } = await import(url);
    const key = await subtle.importKey("raw", new Uint8Array(32).fill(7), "HKDF", false, ["deriveKey"]);
    const results = [];
    for (const { local, packets } of fixtures) {
        Object.defineProperty(globalThis, "crypto", { configurable: true, value: {
            subtle, getRandomValues: b => b.fill(local),
        }});
        const sent = [], received = [];
        let drained;
        const writes = new Promise(resolve => { drained = resolve; });
        const socket = {
            readyState: 1, bufferedAmount: 0, close() {},
            send(data) {
                sent.push(Buffer.from(data).toString("hex"));
                if (sent.length === 4) drained();
            },
        };
        const opening = openPairedChannel(socket, key);
        socket.onopen();
        // The host can send its first message immediately after confirming.
        for (const hex of packets) socket.onmessage({ data: bytes(hex).buffer });
        const channel = await opening;
        const closed = new Promise(resolve => { channel.onclose = resolve; });
        channel.onmessage = ({ data }) => received.push(JSON.parse(data));
        channel.send('{"kind":"resume"}');
        channel.send('{"kind":"frame","cue":"台詞"}');
        await writes;
        socket.onclose();
        await closed;
        results.push({ sent, received });
    }
    console.log(JSON.stringify(results));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_paired_worker_and_host_preserve_order_across_reconnect(monkeypatch):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js required for WebCrypto interop")
    key = bytes([7]) * 32
    messages = [{"kind": "preview", "role": "小雪"}, {"kind": "ready"}]
    fixtures = []
    # Stage the host's half of two synthetic transcripts. Feed the worker's
    # replies to the full handshake below and compare both ends byte for byte.
    for local in (1, 2):
        host = bytes([local + 2]) * 32
        wire = SimpleNamespace(send_bytes=AsyncMock())
        stream = paired_channel.PairedChannel(wire, key, host + bytes([local]) * 32)
        await stream._send(b"")
        for body in messages:
            await stream.send_json(body)
        packets = [host.hex(), *(call.args[0].hex() for call in wire.send_bytes.await_args_list)]
        fixtures.append({"local": local, "packets": packets})

    result = run_node_script(
        node, _WORKER, input=json.dumps({"url": _MODULE.as_uri(), "fixtures": fixtures}),
        capture_output=True, check=True, rerun_safe=True,
    )
    for fixture, answer in zip(fixtures, json.loads(result.stdout), strict=True):
        assert answer["received"] == messages
        packets = [bytes.fromhex(raw) for raw in fixture["packets"]]
        monkeypatch.setattr(paired_channel, "token_bytes", lambda size: packets[0])
        wire = SimpleNamespace(
            send_bytes=AsyncMock(),
            receive_bytes=AsyncMock(side_effect=[bytes.fromhex(raw) for raw in answer["sent"]]),
        )
        channel = await paired_channel.open_paired_channel(wire, key)
        for body in messages:
            await channel.send_json(body)
        assert [call.args[0] for call in wire.send_bytes.await_args_list] == packets
        assert json.loads(await channel.receive_text()) == {"kind": "resume"}
        assert json.loads(await channel.receive_text()) == {"kind": "frame", "cue": "台詞"}
