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

    restored = []
    with pytest.raises(RuntimeError, match="failed before commit"):
        await client.stream_text(
            "look", reserved_image_ids=frozenset({id(reserved)}),
            on_attachments_restored=lambda: restored.append(list(pending)),
        )

    assert restored == [[reserved, attachment, "new"]]
    assert client._pending_images is pending
    assert pending == [reserved, attachment, "new"]


@pytest.mark.parametrize(("second", "reenter"), [("text", False), ("asr", False), ("asr", True)])
@pytest.mark.parametrize("first_failure", ["A", "B"])
async def test_overlapping_rollbacks_keep_the_original_attachment_order(first_failure, second, reenter):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    client = _client()
    client.script = [[_text("ok"), _text("", "stop")]]
    original, reserved, later = (_png_b64(size, size) for size in (16, 24, 32))
    await client.stream_image(original)
    await client.stream_image(reserved)
    switching = asyncio.Queue()

    async def fail_switch(*args, **kwargs):
        release = asyncio.Event()
        switching.put_nowait(release)
        await release.wait()
        raise RuntimeError("switch failed")

    async def submit(turn):
        with pytest.raises(RuntimeError, match="switch failed"):
            await turn

    client.vision_model = "vision"
    client.switch_model = fail_switch
    pending = client._pending_images
    expected = [original, reserved, later]
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        a = tasks.create_task(submit(client.stream_text("A", reserved_image_ids=frozenset({id(reserved)}))))
        release_a = await switching.get()
        assert pending == [reserved]
        turn = (client.stream_text("B") if second == "text" else
                client.submit_multimodal_turn("B", _png_b64(40, 40), turn_id="asr"))
        b = tasks.create_task(submit(turn))
        release_b = await switching.get()
        assert not pending
        client.vision_model = None
        if first_failure == "B":
            a, b = b, a
            release_a, release_b = release_b, release_a
        release_a.set()
        await a
        if reenter:
            # A successful third turn owns the image already returned to the queue.
            consumed = expected.pop(0 if first_failure == "A" else 1)
            await client.stream_text("C")
            assert [_decode(img).width for img in _attached_b64(client.requests)] == [_decode(consumed).width]
        await client.stream_image(later)
        release_b.set()
        await b

    assert client._pending_images is pending
    assert pending == expected
    await client.stream_text("retry")
    sent = _attached_b64(client.requests[-1:])
    assert [_decode(img).width for img in sent] == [_decode(img).width for img in expected]
    await client.stream_text("next")
    assert client.requests[-1][-1].content == "next" and not pending


@pytest.mark.parametrize("reuse", [False, True])
async def test_cancelled_fit_skips_consumed_reservations_and_keeps_new_images(monkeypatch, reuse):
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
        latest = removed if reuse else "new"
        await client.stream_image(latest)
    finally:
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    assert pending == [first, "a", "b", third, latest]
    assert pending[0] is first and pending[3] is third and pending[4] is latest


@pytest.mark.parametrize("shared_images", [False, True])
async def test_superseded_photo_cannot_reach_a_third_text_while_the_old_client_closes(monkeypatch, shared_images):
    from unittest.mock import AsyncMock, Mock

    from main_logic import core
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _wire_text_path
    from tests.unit.test_offline_vision_switch_live_reply import _Switch, _parked

    client, manager, _ = _wire_text_path(monkeypatch)
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    switch = _Switch(client, monkeypatch)
    switch.gate.set()
    switch.old.aclose, closing, finish_close = _parked()
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    fit = _streaming.fit_images_to_turn_budget
    pause, fitting, resume_fit = _parked()

    async def pause_first_fit(*args, **kwargs):
        if not fitting.is_set():
            await pause()
        return await fit(*args, **kwargs)

    monkeypatch.setattr(_streaming, "fit_images_to_turn_budget", pause_first_fit)

    async def submit(request):
        await manager.stream_data({"input_type": "text", "request_id": request, "data": request})

    await manager.stream_data({"input_type": "user_image", "request_id": "A", "data": _png_b64(16, 16)})
    if shared_images:
        # Same request id, but an image-only frame belongs to the next consumer.
        await manager.stream_data({
            "input_type": "user_image", "request_id": "A", "input_kind": "image_only", "data": _png_b64(24, 24),
        })
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(submit("A"))
        await fitting.wait()
        await submit("B")
        # B can prune A's reservation while the photo is out of the shared queue.
        assert not client._pending_images
        if shared_images:
            client.set_proactive_screenshot(_png_b64(32, 32))
        resume_fit.set()
        await closing.wait()
        await submit("C")
        finish_close.set()

    first, second = switch.vision_requests
    assert first[-1].content == "B"
    if shared_images:
        assert [_decode(img).size for img in _attached_b64([second])] == [(32, 32), (24, 24)]
        assert second[-1].content[-1] == {"type": "text", "text": "C"}
    else:
        assert second[-1].content == "C"
    assert not client._pending_images and not manager._request_staged_images
