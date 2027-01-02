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
    assert [name for _, name in videos._recent] == ["a", "c"]


@pytest.mark.asyncio
async def test_queue_timeout_releases_waiter():
    gate = UploadGate(1, 1, 10, 20, 0.01)
    await gate.acquire("a")
    with pytest.raises(TimeoutError):
        await gate.acquire("b")
    assert [name for _, name in gate._recent] == ["a"]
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


@pytest.mark.asyncio
async def test_full_queue_retries_do_not_exhaust_video_budget():
    gate = UploadGate(1, 0, 4, 16, 1)
    await gate.acquire("a")
    for _ in range(5):
        with pytest.raises(RuntimeError, match="full"):
            await gate.acquire("b")
        with pytest.raises(RuntimeError, match="pending"):
            await gate.acquire("a")
    gate.release("a")
    for _ in range(4):
        await gate.acquire("b")
        gate.release("b")
    with pytest.raises(RuntimeError, match="rate"):
        await gate.acquire("b")
    assert len(gate._recent) == 5


@pytest.mark.asyncio
async def test_waiters_recheck_rate_at_admission(monkeypatch):
    now = 0
    monkeypatch.setattr(media_limits, "time", SimpleNamespace(monotonic=lambda: now))
    gate = UploadGate(1, 2, 2, 2, 1)
    await gate.acquire("a")
    first = asyncio.create_task(gate.acquire("b"))
    second = asyncio.create_task(gate.acquire("c"))
    await asyncio.sleep(0)
    now = 5
    gate.release("a")
    await first
    gate.release("b")
    with pytest.raises(RuntimeError, match="rate"):
        await second
    assert not gate._queue and not gate._owners
    assert list(gate._recent) == [(0, "a"), (5, "b")]
