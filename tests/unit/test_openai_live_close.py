import asyncio

import pytest

from tests.unit.test_voice_live_sessions import open_client


@pytest.mark.asyncio
async def test_close_reclaims_reader_without_waiting_for_host_task(monkeypatch):
    client, sock = await open_client(monkeypatch)
    live = client.ws
    released = asyncio.Event()
    callback = asyncio.Event()

    async def host_loop():
        await client.handle_messages()
        # Host work may itself wait for the transport to finish closing.
        callback.set()
        await released.wait()

    recv = sock.recv
    closing = asyncio.Event()
    send = sock.send

    async def hold_recv():
        await closing.wait()
        return await recv()

    async def signal_close(raw):
        await send(raw)
        closing.set()

    monkeypatch.setattr(sock, "recv", hold_recv)
    monkeypatch.setattr(sock, "send", signal_close)
    owner = asyncio.create_task(host_loop())
    try:
        await asyncio.sleep(0)
        assert live.receiver is owner
        sock.incoming.put_nowait({"type": "session.output_audio.delta", "delta": "AAE="})
        # Detach immediately, before the reader can consume the tail frame.
        await asyncio.wait_for(client.close(), 1)
        assert callback.is_set()
        assert client.live_usage_final
        assert live.closed.is_set() and sock.closed
        assert not owner.done()
    finally:
        closing.set()
        released.set()
        await owner
        await client.close()
