"""Live renewal with synthetic callbacks, the real renderer and fake transports."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from main_logic.omni_realtime_client import _openai_live
from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY
from tests.unit.test_chat_context_reinjection import _manager
from tests.unit.test_hot_swap_cancellation import (
    _drain_task,
    _passive_callback,
    _run_swap_as_final_swap_task,
)
from tests.unit.test_voice_live_sessions import Socket, make_client


def _preparation(monkeypatch, target):
    host, _ = _manager(monkeypatch)
    host.input_mode = "audio"
    host._queue_music_record_for_voice = MagicMock()
    host._bg_tasks = set()
    host.trigger_agent_callbacks = AsyncMock(return_value=False)
    monkeypatch.setattr(
        "main_logic.core.aload_global_conversation_settings",
        AsyncMock(return_value={"noiseReductionEnabled": False}),
    )
    monkeypatch.setattr(
        "main_logic.core.lifecycle.ClientBootstrapCoordinator.create_realtime_client",
        lambda *args, **kwargs: target,
    )
    get = AsyncMock(return_value=SimpleNamespace(is_success=True, text="SAVED\n"))
    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: SimpleNamespace(get=get),
    )
    return host


def _enqueue(host, text, *images, **extra):
    ack = asyncio.get_running_loop().create_future()
    cb = dict(_passive_callback(text), media_images=list(images), **extra)
    cb[DELIVERY_ACK_FUTURE_KEY] = ack
    host.enqueue_agent_callback(cb)
    return cb, ack


async def _prepare(host, target):
    await asyncio.wait_for(host._background_prepare_pending_session(), 3)
    assert (
        host.pending_session is target and host.pending_session_warmed_up_event.is_set()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", ["match replay", ""])
async def test_passive_gpt_live_images_join_their_text_at_promotion(
    monkeypatch, summary
):
    target, socket = make_client(), Socket()
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(return_value=socket)
    )
    host = _preparation(monkeypatch, target)
    image, first = _enqueue(host, summary, "image-1", "image-2")
    _, second = _enqueue(host, "score received")
    analyze = AsyncMock(side_effect=["blue flag", "green ball"])
    monkeypatch.setattr(
        "utils.screenshot_utils.analyze_image_with_vision_model", analyze
    )
    describe = AsyncMock(wraps=target._analyze_image_with_vision_model)
    target._analyze_image_with_vision_model = describe
    try:
        await _prepare(host, target)
        assert [c.kwargs["image_b64"] for c in analyze.await_args_list] == [
            "image-1",
            "image-2",
        ]
        assert not first.done() and not second.done()
        assert all(
            c.kwargs["update_turn_state"] is False for c in describe.await_args_list
        )
        assert image["media_images"] == ["image-1", "image-2"]
        assert "blue flag" not in target.instructions
        host.is_hot_swap_imminent = True
        await _run_swap_as_final_swap_task(host)
        assert host.session is target and not host.pending_agent_callbacks
        assert first.result() and second.result()
        text = "".join(e.get("content", "") for e in socket.sent)
        assert (
            text.index("blue flag")
            < text.index("green ball")
            < text.index("score received")
        )
        assert summary in text and "image-1" not in text
        assert analyze.await_count == 2
    finally:
        await _drain_task(host.message_handler_task)
        await target.close()


@pytest.mark.asyncio
async def test_gpt_live_partial_preview_preserves_fifo_and_reuses_completed_images(
    monkeypatch,
):
    from main_logic.core.live_swap import prepare_passive_images
    from main_logic.proactive_delivery import SWAP_PRIME_DELIVERY_CLAIM_KEY

    target = make_client()
    host = _preparation(monkeypatch, target)
    host.pending_session = target
    image, first = _enqueue(host, "scene", "alpha", "beta")
    text, second = _enqueue(host, "next")
    analyze = AsyncMock(side_effect=["front", "", "back"])
    target._analyze_image_with_vision_model = analyze

    def render():
        selected, _ = host._select_passive_callbacks_for_swap_prime(
            require_media_ready=False,
            render=False,
        )
        return host._render_claimed_passive_callbacks_for_swap_prime(selected)

    await prepare_passive_images(host, target, lambda: True)
    assert render() == ([], "")
    assert not any(cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY) for cb in (image, text))
    assert not first.done() and not second.done()
    await prepare_passive_images(host, target, lambda: True)
    ready, payload = render()
    assert ready == [image, text] and ready[0] is image
    assert payload.index("front") < payload.index("back") < payload.index("next")
    # A connection which failed after priming returns its claim to the queue.
    host._release_swap_prime_passive_claims(ready)
    await prepare_passive_images(host, target, lambda: True)
    assert render() == (ready, payload)
    assert [c.args[0] for c in analyze.await_args_list] == ["alpha", "beta", "beta"]
    assert not first.done() and not second.done()


@pytest.mark.asyncio
async def test_gpt_live_preview_does_not_claim_a_replaced_cue(monkeypatch):
    from main_logic.core.live_swap import prepare_passive_images
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY

    target = make_client()
    host = _preparation(monkeypatch, target)
    host.pending_session = target
    _enqueue(host, "topic", "secret-topic", channel="topic_hook")
    _enqueue(host, "announce", "other", delivery_mode="proactive")
    _enqueue(host, "expired", "old", **{CALLBACK_EXPIRES_AT_KEY: 0.1})
    old, ack = _enqueue(host, "old one", "one", "two", coalesce_key="board")

    async def replace(*args, **kwargs):
        _enqueue(host, "updated", coalesce_key="board")
        return "stale note"

    target._analyze_image_with_vision_model = AsyncMock(side_effect=replace)
    await prepare_passive_images(host, target, lambda: True)
    target._analyze_image_with_vision_model.assert_awaited_once_with(
        "one", update_turn_state=False
    )
    assert old not in host.pending_agent_callbacks and ack.result() is False
    batch, _ = host._select_passive_callbacks_for_swap_prime(
        require_media_ready=False, render=False
    )
    ready, rendered = host._render_claimed_passive_callbacks_for_swap_prime(batch)
    assert [e["summary"] for e in ready] == ["updated"]
    assert "stale note" not in rendered


@pytest.mark.asyncio
async def test_gpt_live_preparation_times_out_without_audio_or_early_receipts(
    monkeypatch,
):
    target, socket = make_client(), Socket()
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(return_value=socket)
    )
    monkeypatch.setattr("main_logic.core.live_swap._PREVIEW_SECONDS", 0.01)
    host = _preparation(monkeypatch, target)
    image, first = _enqueue(host, "still pending", "pic")
    tail, second = _enqueue(host, "later fact")

    async def slow(*args, **kwargs):
        await asyncio.Event().wait()

    target._analyze_image_with_vision_model = AsyncMock(side_effect=slow)
    try:
        await _prepare(host, target)
        host.is_hot_swap_imminent = True
        await _run_swap_as_final_swap_task(host)
        assert host.session is target and host.pending_agent_callbacks == [image, tail]
        assert not first.done() and not second.done()
        assert "later fact" not in str(socket.sent) and "still pending" not in str(
            socket.sent
        )
        target._analyze_image_with_vision_model.assert_awaited_once()
    finally:
        await _drain_task(host.message_handler_task)
        await target.close()


@pytest.mark.asyncio
async def test_gpt_live_caption_uses_existing_token_and_image_budgets(monkeypatch):
    from main_logic.core.live_swap import prepare_passive_images
    from main_logic.proactive_delivery import PASSIVE_MEDIA_BUDGET_DEFERRED_KEY

    target = make_client()
    host = _preparation(monkeypatch, target)
    host.pending_session = target
    image, first = _enqueue(host, "photo", "one")
    _enqueue(host, "news")
    _enqueue(host, "next photo", "two")
    monkeypatch.setattr("config.AGENT_CALLBACK_TOTAL_MAX_TOKENS", 180)
    monkeypatch.setattr("main_logic.proactive_delivery.CALLBACK_IMAGE_MAX_COUNT", 1)
    image[PASSIVE_MEDIA_BUDGET_DEFERRED_KEY] = (
        True  # left from a previous raw-media attempt
    )
    target._analyze_image_with_vision_model = AsyncMock(return_value=" flag" * 100)
    await prepare_passive_images(host, target, lambda: True)
    target._analyze_image_with_vision_model.assert_awaited_once_with(
        "one", update_turn_state=False
    )
    batch, _ = host._select_passive_callbacks_for_swap_prime(
        require_media_ready=False, render=False
    )
    assert len(batch) == 3
    ready, text = host._render_claimed_passive_callbacks_for_swap_prime(batch)
    assert ready == [image] and not first.done()
    assert "flag" in text and "news" not in text


@pytest.mark.asyncio
async def test_gpt_live_image_replacement_and_standby_do_not_spend_on_stale_images(
    monkeypatch,
):
    from main_logic.core.live_swap import prepare_passive_images
    from main_logic.voice_input.activation import ActivationState

    target = make_client()
    host = _preparation(monkeypatch, target)
    host.pending_session = target
    cb, ack = _enqueue(host, "board", "earlier")
    gate = SimpleNamespace(state=ActivationState.WAITING)
    host._voice_session_activation_runtime = gate
    target._analyze_image_with_vision_model = AsyncMock(
        side_effect=["old grid", "new grid"]
    )
    await prepare_passive_images(host, target, lambda: True)
    target._analyze_image_with_vision_model.assert_not_awaited()
    gate.state = ActivationState.ACTIVE
    await prepare_passive_images(host, target, lambda: True)
    cb["media_images"] = ["later"]
    assert host._render_claimed_passive_callbacks_for_swap_prime([cb]) == ([], "")
    await prepare_passive_images(host, target, lambda: True)
    ready, text = host._render_claimed_passive_callbacks_for_swap_prime([cb])
    assert ready == [cb] and not ack.done()
    assert "new grid" in text and "old grid" not in text
    assert [
        c.args[0] for c in target._analyze_image_with_vision_model.await_args_list
    ] == ["earlier", "later"]
