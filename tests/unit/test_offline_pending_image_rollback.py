"""An aborted offline turn restores only its own images, in queue order."""
import asyncio

import pytest

from main_logic.omni_offline_client import _streaming
from tests.unit.test_offline_provider_frame_publish import _make_client

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("stage", ["switch", "budget"])
async def test_partial_dequeue_restores_order_after_failure(monkeypatch, stage):
    client, _ = _make_client()
    reserved = "reserved"
    attachment = "attachment"
    pending = client._pending_images
    pending.extend([reserved, attachment])

    async def fail(*args, **kwargs):
        assert pending == [reserved]
        pending.append("new")
        raise RuntimeError("failed before commit")

    if stage == "switch":
        client.vision_model = "vision"
        client.switch_model = fail
    else:
        monkeypatch.setattr(_streaming, "fit_images_to_turn_budget", fail)

    with pytest.raises(RuntimeError, match="failed before commit"):
        await client.stream_text("look", reserved_image_ids=frozenset({id(reserved)}))

    assert client._pending_images is pending
    assert pending == [reserved, attachment, "new"]


async def test_cancelled_fit_skips_consumed_reservations_and_keeps_new_images(monkeypatch):
    client, _ = _make_client()
    first, second, third = (bytearray(b"same image").decode() for _ in range(3))
    pending = client._pending_images
    pending.extend([first, "a", second, "b", third])
    fitting = asyncio.Event()

    async def pause(images, budget):
        assert images == ["a", "b"]
        fitting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(_streaming, "fit_images_to_turn_budget", pause)
    reserved = frozenset(map(id, (first, second, third)))
    turn = asyncio.create_task(client.stream_text("look", reserved_image_ids=reserved))
    try:
        await asyncio.wait_for(fitting.wait(), timeout=2)
        removed = pending.pop(1)
        assert removed is second
        pending.append("new")
    finally:
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    assert pending == [first, "a", "b", third, "new"]
    assert pending[0] is first and pending[3] is third
