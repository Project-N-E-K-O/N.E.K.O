import asyncio
from types import SimpleNamespace

import pytest

from plugin.core import media_limits
from plugin.core.media_limits import UploadGate


@pytest.mark.asyncio
async def test_separate_queues_and_cancellation():
    videos = UploadGate(1, 2, 10, 20, 1)
    images = UploadGate(1, 1, 10, 20, 1)
    await videos.acquire("a")
    await images.acquire("a")
    second = asyncio.create_task(videos.acquire("b"))
    third = asyncio.create_task(videos.acquire("c"))
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="full"):
        await videos.acquire("d")
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    videos.release("a")
    await third
    assert videos._owners == {"c"}


@pytest.mark.asyncio
async def test_queue_timeout_releases_waiter():
    gate = UploadGate(1, 1, 10, 20, 0.01)
    await gate.acquire("a")
    with pytest.raises(TimeoutError):
        await gate.acquire("b")
    gate.release("a")
    await gate.acquire("b")


@pytest.mark.asyncio
async def test_rolling_limits(monkeypatch):
    now = 0
    monkeypatch.setattr(media_limits, "time", SimpleNamespace(monotonic=lambda: now))
    gate = UploadGate(4, 2, 1, 2, 1)
    await gate.acquire("a")
    gate.release("a")
    now = 59
    with pytest.raises(RuntimeError, match="rate"):
        await gate.acquire("a")
    await gate.acquire("b")
    with pytest.raises(RuntimeError, match="rate"):
        await gate.acquire("c")
    now = 60
    await gate.acquire("a")
