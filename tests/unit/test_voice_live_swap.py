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


@pytest.fixture(autouse=True)
def _offline_counter(monkeypatch):
    # No vocabulary download in an otherwise offline transport test. The
    # cold-load case below installs its own controlled loader.
    from utils import tokenize

    monkeypatch.setitem(tokenize._ENCODERS, tokenize.PERSONA_RENDER_ENCODING, None)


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
    # An empty answer can still cost money. A later handoff must not
    # ask again. A genuinely different second picture can finish the cue.
    await prepare_passive_images(host, target, lambda: True)
    assert render() == ([], "")
    assert [c.args[0] for c in analyze.await_args_list] == ["alpha", "beta"]
    image["media_images"] = ["alpha", "gamma"]
    await prepare_passive_images(host, target, lambda: True)
    ready, payload = render()
    assert ready == [image, text] and ready[0] is image
    assert payload.index("front") < payload.index("back") < payload.index("next")
    # A connection which failed after priming returns its claim to the queue.
    host._release_swap_prime_passive_claims(ready)
    await prepare_passive_images(host, target, lambda: True)
    assert render() == (ready, payload)
    assert [c.args[0] for c in analyze.await_args_list] == ["alpha", "beta", "gamma"]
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
    # Include the worker dispatch in the batch deadline, but still require
    # a stalled image request to end well before the 3 s fixture watchdog.
    monkeypatch.setattr("main_logic.core.live_swap._PREVIEW_SECONDS", 0.25)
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
    monkeypatch.setattr("config.AGENT_CALLBACK_TOTAL_MAX_TOKENS", 220)
    monkeypatch.setattr("main_logic.proactive_delivery.CALLBACK_IMAGE_MAX_COUNT", 1)
    image[PASSIVE_MEDIA_BUDGET_DEFERRED_KEY] = (
        True  # left from a previous raw-media attempt
    )
    target._analyze_image_with_vision_model = AsyncMock(return_value=" flag" * 180)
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


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "speech", "callback", "continuation"])
async def test_gemini_live_swap_only_sends_real_changes(monkeypatch, change):
    import json
    from google.genai.live import AsyncSession
    from config.prompts.prompts_sys import (
        get_context_summary_ready,
        normalize_sys_prompt_locale,
    )
    from main_logic.omni_realtime_client import _gemini_support

    assert _gemini_support._ensure_gemini_sdk()
    monkeypatch.setattr(_gemini_support.genai, "Client", MagicMock())
    target = make_client("gemini-live-1", "gemini")
    host = _preparation(monkeypatch, target)
    original = host.session
    socket = AsyncMock()
    sdk = AsyncSession(SimpleNamespace(vertexai=False), socket)
    target._open_gemini_live_session = AsyncMock(return_value=sdk)
    target.handle_messages = AsyncMock(side_effect=asyncio.Event().wait)
    target.prime_context = AsyncMock(wraps=target.prime_context)
    ready = get_context_summary_ready(
        normalize_sys_prompt_locale(host.user_language), input_mode=host.input_mode
    ).format(name=host.lanlan_name, master=host.master_name)
    host.message_cache_for_new_session.append(
        {"role": "Master", "text": "earlier line"}
    )
    try:
        await _prepare(host, target)
        config = target._open_gemini_live_session.await_args.args[0]
        _gemini_support.types.LiveConnectConfig(**config)
        setup = config["system_instruction"]
        assert setup.count(ready) == 1 and setup.count("earlier line") == 1
        if change == "speech":
            host.message_cache_for_new_session.append(
                {"role": "Master", "text": "late remark"}
            )
        elif change == "callback":
            cb, ack = _enqueue(host, "silent score")
        elif change == "continuation":
            # Consecutive transcript chunks may grow the last entry in place.
            host.message_cache_for_new_session[-1]["text"] += " with another phrase"
        host.is_hot_swap_imminent = True
        await _run_swap_as_final_swap_task(host)
        if change == "none":
            assert host.session is target and original.closed
            target.prime_context.assert_not_awaited()
            socket.send.assert_not_awaited()
        elif change == "continuation" or not hasattr(sdk, "send_context_update"):
            assert host.session is original and not original.closed
            assert host.pending_session is None
            socket.send.assert_not_awaited()
            if change == "callback":
                assert not ack.done() and cb in host.pending_agent_callbacks
        else:
            assert host.session is target and original.closed
            socket.send.assert_awaited_once()
            wire = json.loads(socket.send.await_args.args[0])
            assert set(wire) <= {"contextUpdate", "context_update"}
            text = json.dumps(wire, ensure_ascii=False)
            assert (
                text.count("late remark" if change == "speech" else "silent score") == 1
            )
            assert target.instructions.count(ready) == 1
            assert target.instructions.count("earlier line") == 1
            if change == "callback":
                assert ack.result() is True and not host.pending_agent_callbacks
    finally:
        await _drain_task(host.message_handler_task)
        await target.close()


async def _waiting_handoff(monkeypatch, *, parked=False):
    from main_logic.voice_input.activation import ActivationState
    from tests.unit.test_voice_activation_lifecycle_swap import (
        _install_activation_handoff,
    )
    from tests.unit.test_voice_live_sessions import open_client

    target, first = await open_client(monkeypatch)
    host = _preparation(monkeypatch, target)
    host.pending_session = target
    host.is_active = host.is_hot_swap_imminent = True
    host._core_voice_session_swap_lock = asyncio.Lock()
    host._capture_voice_session_activation_generation = lambda: 1
    host._voice_session_activation_runtime = gate = SimpleNamespace(
        state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
    )
    host._voice_session_activation_degraded = False
    if parked:
        from main_logic.core.live_activation import defer_live_start

        host.session = make_client()
        host._voice_session_activation_required = True
        assert defer_live_start(host, host.session, "already parked", native_audio=True)
    _install_activation_handoff(host, host.session, target, [])
    host._capture_core_asr_operation_identity = lambda: 5
    host._core_asr_operation_identity_matches = lambda op: op == 5
    host._voice_input_accepts_pcm = lambda: True
    host._voice_lease_owner = "core"
    host._native_activation_reconnect_timeout_s = 2
    host._restart_message_handler_after_session_reconnect = AsyncMock(return_value=True)
    host.pending_context_appends = []
    original, ack = _enqueue(host, "unused result", coalesce_key="board")
    return host, target, first, gate, original, ack


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    ["accepted", "expired", "timeout", "replaced", "render_error", "encoding_error"],
)
async def test_reactivated_handoff_checks_cues_before_first_pcm(monkeypatch, outcome):
    from main_logic.proactive_delivery import (
        CALLBACK_EXPIRES_AT_KEY,
        SWAP_PRIME_DELIVERY_CLAIM_KEY,
    )
    from main_logic.voice_input.activation import ActivationState

    host, target, sock, gate, original, ack = await _waiting_handoff(monkeypatch)
    host._active_session_interception_required = False
    host._active_session_interception_bridge = None
    host._capture_ingress_token = lambda: "same ingress"
    host._record_omni_microphone_audio = MagicMock()
    if outcome == "timeout":
        monkeypatch.setattr(
            "main_logic.core.context_append._WAKE_CONTEXT_SECONDS", 0.05
        )
        send = sock.send

        async def no_receipt(raw):
            await send(raw)
            if "unused result" in sock.sent[-1].get("content", ""):
                sock.incoming.get_nowait()

        sock.send = no_receipt

    async def awaken():
        # The handoff has already committed. A check only before committing
        # would still miss this change; the first released frame must see it.
        gate.state = ActivationState.ACTIVE
        if outcome == "expired":
            original[CALLBACK_EXPIRES_AT_KEY] = 0.1

    host._flush_hot_swap_audio_cache = awaken
    connection = target.ws
    try:
        await _run_swap_as_final_swap_task(host)
        await asyncio.gather(*tuple(getattr(host, "_core_asr_cleanup_tasks", ())))
        assert host.session is target and not sock.closed
        assert not target.waiting_for_voice_activation

        async def frame():
            await host._route_microphone_audio_unfiltered(
                b"\0" * 8192,
                sample_rate_hz=16000,
                ingress_token="same ingress",
                require_output_commit=True,
            )

        if outcome == "render_error":
            fail = MagicMock(side_effect=ValueError("cannot format the cue"))
            host._render_claimed_passive_callbacks_for_swap_prime = fail
        if outcome == "encoding_error":
            fail = AsyncMock(side_effect=ValueError("cannot encode the cue"))
            target.prime_context = fail
        if outcome == "replaced":
            successor = AsyncMock()

            async def replaced(*args, **kwargs):
                target.ws = successor

            target.prime_context = replaced
            await frame()
            assert target.ws is successor and not ack.done()
            assert original in host.pending_agent_callbacks
            assert not original.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            successor.close.assert_not_awaited()
            assert all(e["type"] != "session.input_audio.append" for e in sock.sent)
            return

        await frame()
        await frame()
        host._restart_message_handler_after_session_reconnect.assert_not_awaited()
        assert len([e for e in sock.sent if e["type"] == "session.start"]) == 1
        sent = [
            i
            for i, e in enumerate(sock.sent)
            if "unused result" in e.get("content", "")
        ]
        audio = [
            i
            for i, e in enumerate(sock.sent)
            if e["type"] == "session.input_audio.append"
        ]
        assert len(audio) == 2
        if outcome == "expired":
            assert not sent and ack.result() is False
        elif outcome in {"render_error", "encoding_error"}:
            assert not sent and fail.call_count == 1
            assert not ack.done() and original in host.pending_agent_callbacks
            assert not original.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        else:
            assert len(sent) == 1 and sent[0] < audio[0]
            if outcome == "timeout":
                assert not ack.done() and original in host.pending_agent_callbacks
            else:
                assert (
                    ack.result() is True
                    and original not in host.pending_agent_callbacks
                )
    finally:
        target.ws = connection
        await _drain_task(host.message_handler_task)
        await target.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        "sent",
        "expired",
        "superseded",
        "refused",
        "timeout",
        "late_game",
        "park_first",
        "disconnect_after_receipt",
        "disconnect",
        "no_budget",
    ],
)
async def test_live_waiting_handoff_retains_original_until_valid_wake(
    monkeypatch, result
):
    from main_logic.core.live_activation import resume_live
    from main_logic.proactive_delivery import (
        CALLBACK_EXPIRES_AT_KEY,
        SWAP_PRIME_DELIVERY_CLAIM_KEY,
    )
    from main_logic.voice_input.activation import ActivationState

    host, target, first, gate, original, ack = await _waiting_handoff(
        monkeypatch, parked=result == "park_first"
    )
    try:
        await _run_swap_as_final_swap_task(host)
        await asyncio.gather(*tuple(getattr(host, "_core_asr_cleanup_tasks", ())))
        if result == "park_first":
            assert host.session is not target
            target = host.session
        assert (
            host.session is target
            and first.closed
            and target.waiting_for_voice_activation
        )
        assert not ack.done() and original in host.pending_agent_callbacks
        assert not original.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        assert "unused result" not in str(first.sent)
        gate.state = ActivationState.ACTIVE
        if result == "expired":
            original[CALLBACK_EXPIRES_AT_KEY] = 0.1
        if result == "superseded":
            _enqueue(host, "new result", coalesce_key="board")
        second = Socket()
        monkeypatch.setattr(
            _openai_live.websockets, "connect", AsyncMock(return_value=second)
        )
        if result in ("timeout", "no_budget"):
            monkeypatch.setattr(
                "main_logic.core.context_append._WAKE_CONTEXT_SECONDS",
                0.02 if result == "timeout" else 0,
            )
        send = second.send

        async def reply(raw):
            await send(raw)
            event = second.sent[-1]
            if (
                "new scoreboard" in event.get("content", "")
                and result == "disconnect_after_receipt"
            ):
                assert not ack.done()
                second.incoming.get_nowait()
                second.incoming.put_nowait(
                    {"type": "session.closed", "usage": {"seconds": 1}}
                )
            if "unused result" in event.get("content", ""):
                assert not ack.done()
                if result in ("late_game", "disconnect_after_receipt"):
                    await host.append_context(
                        source="game.postgame",
                        role="system",
                        text="new scoreboard",
                        request_id="score2",
                    )
                if result == "disconnect":
                    second.incoming.get_nowait()
                    second.incoming.put_nowait(
                        {"type": "session.closed", "usage": {"seconds": 1}}
                    )
                if result in ("refused", "timeout"):
                    second.incoming.get_nowait()
                    if result == "refused":
                        second.incoming.put_nowait(
                            {
                                "type": "error",
                                "error": {
                                    "type": "invalid_request_error",
                                    "client_event_id": event["event_id"],
                                },
                            }
                        )

        second.send = reply
        if result in ("disconnect", "disconnect_after_receipt"):
            assert not await asyncio.wait_for(resume_live(host, target, None), 1)
            assert not ack.done() and original in host.pending_agent_callbacks
            assert not original.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            second = Socket()
            monkeypatch.setattr(
                _openai_live.websockets, "connect", AsyncMock(return_value=second)
            )
        assert await asyncio.wait_for(resume_live(host, target, None), 1)
        assert not target.waiting_for_voice_activation
        assert not original.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        if result in ("expired", "superseded"):
            assert ack.result() is False and "unused result" not in str(second.sent)
        elif result in (
            "sent",
            "late_game",
            "disconnect",
            "disconnect_after_receipt",
            "park_first",
        ):
            assert ack.result() is True and original not in host.pending_agent_callbacks
            if result in ("late_game", "disconnect_after_receipt"):
                assert (
                    str(second.sent).count("new scoreboard") == 1
                    and not host.pending_context_appends
                )
            assert str(second.sent).count("unused result") == 1
            await target.close()
            target.waiting_for_voice_activation = True
            third = Socket()
            monkeypatch.setattr(
                _openai_live.websockets, "connect", AsyncMock(return_value=third)
            )
            assert await resume_live(host, target, None)
            assert "unused result" not in str(third.sent)
        else:
            assert ("unused result" in str(second.sent)) == (result != "no_budget")
            assert original in host.pending_agent_callbacks and not ack.done()
    finally:
        await _drain_task(host.message_handler_task)
        await target.close()


@pytest.mark.asyncio
async def test_gpt_live_slow_tokenizer_does_not_block_audio_or_retry_during_swap(
    monkeypatch,
):
    import threading
    import tiktoken
    from utils import tokenize

    target, socket = make_client(), Socket()
    host = _preparation(monkeypatch, target)
    image, ack = _enqueue(host, "cold start", "one frame")
    target._analyze_image_with_vision_model = AsyncMock(return_value="wrong")
    monkeypatch.setattr(
        _openai_live.websockets, "connect", AsyncMock(return_value=socket)
    )
    monkeypatch.setattr("main_logic.core.live_swap._PREVIEW_SECONDS", 0.25)
    event_loop_thread = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    timed_out = threading.Event()
    origins = []

    def cold_load(*args, **kwargs):
        origins.append(threading.get_ident())
        try:
            entered.set()
            if not release.wait(15):
                timed_out.set()
            return None
        finally:
            finished.set()

    monkeypatch.setattr(tokenize, "_ENCODERS", {})
    monkeypatch.setattr(tiktoken, "get_encoding", cold_load)
    try:
        preparing = asyncio.create_task(_prepare(host, target))
        assert await asyncio.to_thread(entered.wait, 3)
        await preparing
        host.is_hot_swap_imminent = True
        await _run_swap_as_final_swap_task(host)
        assert origins and event_loop_thread not in origins
        assert not timed_out.is_set(), "worker safety timeout, check runner health"
        assert not release.is_set()
        assert (
            host.session is target
            and image in host.pending_agent_callbacks
            and not ack.done()
        )
        target._analyze_image_with_vision_model.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(preparing, return_exceptions=True)
        if origins:
            assert await asyncio.to_thread(finished.wait, 3)
        await _drain_task(host.message_handler_task)
        await target.close()


@pytest.mark.asyncio
async def test_live_swap_leaves_active_notices_to_the_notification_owner(monkeypatch):
    from tests.unit.test_voice_live_sessions import open_client

    target, socket = await open_client(monkeypatch)
    host = _preparation(monkeypatch, target)
    host.pending_session = target
    host.is_hot_swap_imminent = True
    notice, ack = _enqueue(host, "the pending announcement", delivery_mode="proactive")
    try:
        assert host.pending_extra_replies
        await _run_swap_as_final_swap_task(host)
        assert host.session is target
        assert not ack.done() and notice in host.pending_agent_callbacks
        assert all(e["type"] != "session.commentary.append" for e in socket.sent)
        assert "the pending announcement" not in str(socket.sent)
    finally:
        await _drain_task(host.message_handler_task)
        await target.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["accepted", "rejected", "timeout", "wrong_receipt"]
)
async def test_live_announcement_needs_matching_server_receipt(monkeypatch, outcome):
    from main_logic.omni_realtime_client import _live_updates
    from tests.unit.test_voice_live_sessions import open_client, _live_receipt

    client, sock = await open_client(monkeypatch)
    monkeypatch.setattr(_live_updates, "_CONTEXT_TIMEOUT", 0.1)
    send = sock.send

    async def announce(raw):
        await send(raw)
        event = sock.sent[-1]
        if event["type"] != "session.commentary.append" or outcome == "timeout":
            return
        receipt = _live_receipt(event, 12)
        if outcome == "wrong_receipt":
            receipt["type"] = "session.thinking.appended"
        elif outcome == "rejected":
            receipt = {
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "client_event_id": event["event_id"],
                },
            }
        sock.incoming.put_nowait(receipt)

    sock.send = announce
    try:
        if outcome == "accepted":
            await client.prime_context("short announcement", skipped=False)
        else:
            with pytest.raises((RuntimeError, TimeoutError)):
                await client.prime_context("short announcement", skipped=False)
        assert not client.ws.updates._context_ids
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_gemini_replacing_updates_accumulate_in_submission_order():
    target = make_client("gemini-live-1", "gemini")
    target.instructions = "setup"
    entered, finish = asyncio.Event(), asyncio.Event()
    requests = []

    async def update(*, system_instruction):
        requests.append(system_instruction)
        if len(requests) == 1:
            entered.set()
            await finish.wait()

    target._gemini_session = SimpleNamespace(send_context_update=update)
    first = asyncio.create_task(target.prime_context("one", skipped=True))
    await asyncio.wait_for(entered.wait(), 1)
    second = asyncio.create_task(target.create_response("two", skipped=True))
    await asyncio.sleep(0)
    finish.set()
    await asyncio.wait_for(asyncio.gather(first, second), 1)
    assert requests == ["setup\none", "setup\none\ntwo"]
    assert target.instructions == requests[-1]


@pytest.mark.asyncio
async def test_live_manager_explicit_announcement_does_not_ack_rejection(monkeypatch):
    from tests.unit.test_voice_live_sessions import open_client

    target, socket = await open_client(monkeypatch)
    host = _preparation(monkeypatch, target)
    host.session = target
    host.is_preparing_new_session = False
    host.is_active = host.session_ready = True
    send = socket.send

    async def reject(raw):
        await send(raw)
        event = socket.sent[-1]
        if event["type"] == "session.commentary.append":
            socket.incoming.put_nowait(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "client_event_id": event["event_id"],
                    },
                }
            )

    socket.send = reject
    try:
        result = await host.append_context(
            source="proactive.callback",
            role="system",
            text="announcement",
            audience="user_and_model",
            request_id="test-announce",
        )
        assert not result.appended and not result.deduped
        assert result.reason == "realtime_prime_failed" and not result.targets
        socket.send = send
        socket.confirm_announcements = True
        retry = await host.append_context(
            source="proactive.callback",
            role="system",
            text="announcement",
            audience="user_and_model",
            request_id="test-announce",
        )
        assert retry.appended and retry.targets == ("realtime_prime",)
    finally:
        await target.close()


@pytest.mark.asyncio
async def test_gemini_update_cannot_overwrite_a_replacement_connection():
    target = make_client("gemini-live-1", "gemini")
    target.instructions = "first persona"
    entered, finish = asyncio.Event(), asyncio.Event()

    async def update(*, system_instruction):
        entered.set()
        await finish.wait()

    target._gemini_session = SimpleNamespace(send_context_update=update)
    first = asyncio.create_task(target.prime_context("first cue", skipped=True))
    await asyncio.wait_for(entered.wait(), 1)
    second = asyncio.create_task(target.prime_context("second cue", skipped=True))
    await asyncio.sleep(0)
    target._gemini_session = replacement = SimpleNamespace(
        send_context_update=AsyncMock()
    )
    target.instructions = "second persona"
    finish.set()
    results = await asyncio.wait_for(
        asyncio.gather(first, second, return_exceptions=True), 1
    )
    assert all(isinstance(r, RuntimeError) for r in results)
    assert target.instructions == "second persona"
    replacement.send_context_update.assert_not_awaited()


async def _active_host(monkeypatch):
    from tests.unit.test_voice_live_sessions import open_client

    client, socket = await open_client(monkeypatch)
    host = _preparation(monkeypatch, client)
    host.session = client
    host.is_active = host.session_ready = True
    host.is_preparing_new_session = False
    host.message_handler_task = asyncio.create_task(client.ws.run())
    return host, client, socket


@pytest.mark.asyncio
async def test_active_passive_arrival_is_silent_confirmed_and_coalesced(monkeypatch):
    host, client, socket = await _active_host(monkeypatch)
    try:
        before = client.instructions
        old, replaced = _enqueue(host, "old snapshot", coalesce_key="clock")
        latest, received = _enqueue(host, "current snapshot", coalesce_key="clock")
        assert replaced.result() is False
        assert await asyncio.wait_for(asyncio.shield(received), 1)
        assert old not in host.pending_agent_callbacks
        assert latest not in host.pending_agent_callbacks
        assert [e["type"] for e in socket.sent] == [
            "session.start",
            "session.thinking.append",
        ]
        assert "current snapshot" in socket.sent[1]["content"]
        assert "old snapshot" not in str(socket.sent)
        assert host.pending_extra_replies == []
        assert client.instructions == before
        assert (
            not client.on_response_done.called
            and not host.trigger_agent_callbacks.called
        )
        assert host.pending_session is None
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["awake", "parked"])
async def test_plugin_detail_over_limit_uses_whole_existing_summary(monkeypatch, when):
    from main_logic.core.live_activation import resume_live

    if when == "awake":
        host, client, socket = await _active_host(monkeypatch)
    else:
        host, client, first, gate, _, first_ack = await _waiting_handoff(monkeypatch)
        # The minimal swap fixture bypasses start_session, which normally
        # keeps this flag true across standby and physical reconnects.
        host.session_ready = True
        await _run_swap_as_final_swap_task(host)
        await asyncio.gather(*tuple(host._core_asr_cleanup_tasks))
        assert first.closed and client.waiting_for_voice_activation
        socket = Socket()
        connect = AsyncMock(return_value=socket)
        monkeypatch.setattr(_openai_live.websockets, "connect", connect)
    try:
        cb, ack = _enqueue(
            host,
            "cancelled in full",
            source_kind="plugin",
            source_name="calendar",
            detail="draft before cancellation " * 26,
        )
        if when == "parked":
            from main_logic.voice_input.activation import ActivationState

            await asyncio.sleep(0)
            connect.assert_not_called()
            assert not ack.done()
            gate.state = ActivationState.ACTIVE
            assert await resume_live(host, client, None)
            assert first_ack.result() is True
            assert host.session_ready and not host.is_hot_swap_imminent
            assert client._passive_delivery_task is not None
        assert await asyncio.wait_for(asyncio.shield(ack), 1)
        assert cb not in host.pending_agent_callbacks
        payloads = [
            e["content"] for e in socket.sent if e["type"] == "session.thinking.append"
        ]
        assert sum("cancelled in full" in p for p in payloads) == 1
        assert "draft before" not in "".join(payloads)
        assert not any(e["type"] == "session.commentary.append" for e in socket.sent)
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
async def test_wake_does_not_submit_a_prefix_or_ack_an_indivisible_cue(monkeypatch):
    from main_logic.core.live_activation import resume_live
    from main_logic.proactive_delivery import SWAP_PRIME_DELIVERY_CLAIM_KEY
    from main_logic.voice_input.activation import ActivationState

    host, target, first, gate, original, ack = await _waiting_handoff(monkeypatch)
    original["detail"] = original["summary"] = "partial risk " * 60
    tail, tail_ack = _enqueue(host, "later message")
    try:
        await _run_swap_as_final_swap_task(host)
        await asyncio.gather(*tuple(host._core_asr_cleanup_tasks))
        assert first.closed
        next_socket = Socket()
        monkeypatch.setattr(
            _openai_live.websockets, "connect", AsyncMock(return_value=next_socket)
        )
        gate.state = ActivationState.ACTIVE
        assert await resume_live(host, target, None)
        assert [event["type"] for event in next_socket.sent] == ["session.start"]
        assert host.pending_agent_callbacks == [original, tail]
        assert not ack.done() and not tail_ack.done()
        assert not any(cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY) for cb in (original, tail))
    finally:
        await target.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result", ["accepted", "refused", "timeout", "cancelled", "switched", "waiting"]
)
async def test_active_silent_delivery_cannot_hold_pcm_or_invent_receipts(
    monkeypatch, result
):
    import json

    from main_logic.proactive_delivery import SWAP_PRIME_DELIVERY_CLAIM_KEY
    from tests.unit.test_voice_live_sessions import _live_receipt

    host, client, socket = await _active_host(monkeypatch)
    written = asyncio.Event()
    send = socket.send
    if result == "timeout":
        monkeypatch.setattr(
            "main_logic.omni_realtime_client._live_updates._CONTEXT_TIMEOUT", 0.4
        )

    async def hold_first(raw):
        event = json.loads(raw)
        if event["type"] == "session.thinking.append" and not written.is_set():
            socket.sent.append(event)
            written.set()
        else:
            await send(raw)

    socket.send = hold_first
    try:
        first, accepted = _enqueue(host, "cue A")
        await asyncio.wait_for(written.wait(), 1)
        event = socket.sent[-1]
        task = client._passive_delivery_task
        second, later = _enqueue(host, "cue B")
        assert client._passive_delivery_task is task
        assert await asyncio.wait_for(
            client.stream_audio(b"\x00" * 8192, require_output_commit=True), 1
        )
        assert socket.sent[-1]["type"] == "session.input_audio.append"
        assert not accepted.done() and not later.done()
        if result == "switched":
            host.session = make_client()
        if result == "refused":
            socket.incoming.put_nowait(
                {
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "client_event_id": event["event_id"],
                    },
                }
            )
        if result == "waiting":
            from main_logic.voice_input.activation import ActivationState

            host._voice_session_activation_runtime = SimpleNamespace(
                state=ActivationState.WAITING
            )
        if result in ("accepted", "switched", "waiting"):
            socket.incoming.put_nowait(_live_receipt(event, 100))
        if result == "cancelled":
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
        assert not any(cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY) for cb in (first, second))
        if result == "waiting":
            # The socket accepted A before it closed. Only the unwritten
            # successor belongs on the next authorized audio boundary.
            assert accepted.result() and not later.done()
            assert host.pending_agent_callbacks == [second]
            assert "cue B" not in str(socket.sent)
            assert client.pending_passive_wake
        elif result == "accepted":
            assert accepted.result() and later.result()
            assert [e["type"] for e in socket.sent] == [
                "session.start",
                "session.thinking.append",
                "session.input_audio.append",
                "session.thinking.append",
            ]
            assert "cue B" in socket.sent[-1]["content"]
            assert not host.pending_agent_callbacks
        else:
            assert not accepted.done() and not later.done()
            assert host.pending_agent_callbacks == [first, second]
            assert "cue B" not in str(socket.sent)
            if result in ("timeout", "refused"):
                _enqueue(host, "cue C")
                await asyncio.wait_for(client._passive_delivery_task, 1)
                assert (
                    sum(e["type"] == "session.thinking.append" for e in socket.sent)
                    == 1
                )
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["reload", "expired", "switched", "waiting", "superseded"]
)
async def test_active_silent_guard_runs_after_the_writer_wait(monkeypatch, reason):
    from main_logic.proactive_delivery import (
        CALLBACK_EXPIRES_AT_KEY,
        SWAP_PRIME_DELIVERY_CLAIM_KEY,
    )
    from main_logic.voice_input.activation import ActivationState

    host, client, socket = await _active_host(monkeypatch)
    try:
        writing = asyncio.Event()
        prime = client.prime_context

        async def about_to_wait(*args, **kwargs):
            writing.set()
            return await prime(*args, **kwargs)

        client.prime_context = about_to_wait
        async with client.ws.updates.prime_lock:
            cb, ack = _enqueue(host, "stale status", coalesce_key="state")
            await asyncio.wait_for(writing.wait(), 1)
            assert not cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            if reason == "reload":
                host._reload_pending = True
            elif reason == "expired":
                cb[CALLBACK_EXPIRES_AT_KEY] = 0.1
            elif reason == "switched":
                host.session = make_client()
            elif reason == "superseded":
                _, new = _enqueue(host, "new status", coalesce_key="state")
            else:
                host._voice_session_activation_runtime = SimpleNamespace(
                    state=ActivationState.WAITING
                )
        await asyncio.wait_for(client._passive_delivery_task, 1)
        assert "stale status" not in str(socket.sent)
        assert not cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        if reason == "superseded":
            assert ack.result() is False and new.result() is True
        elif reason == "expired":
            assert ack.result() is False
        else:
            assert not ack.done()
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["legacy", "gemini", "text", "topic", "announce"])
async def test_only_native_silent_callbacks_are_accelerated(monkeypatch, where):
    client = (
        make_client("gemini-live-1", "gemini") if where == "gemini" else make_client()
    )
    host = _preparation(monkeypatch, client)
    host.session = client
    client.ws = object()
    client.prime_context = AsyncMock()
    host.is_active = host.session_ready = True
    if where == "legacy":
        client.silent_context_token_limit = None
    if where == "text":
        host.input_mode = "text"
    cb, ack = _enqueue(
        host,
        "keep original path",
        delivery_mode="proactive" if where == "announce" else "passive",
        channel="topic_hook" if where == "topic" else "plugin",
    )
    await asyncio.gather(*tuple(host._bg_tasks))
    assert cb in host.pending_agent_callbacks and not ack.done()
    client.prime_context.assert_not_called()


def _board(name="board"):
    return dict(source_kind="plugin", source_name=name, channel="plugin:" + name)


@pytest.mark.asyncio
async def test_active_images_coalesce_per_source_reuse_content_and_never_block_pcm(
    monkeypatch,
):
    host, client, socket = await _active_host(monkeypatch)
    started = asyncio.Event()
    finish = asyncio.Event()
    calls = []

    async def look(image, *, update_turn_state):
        assert update_turn_state is False
        calls.append(image)
        if image == "first-image":
            started.set()
            await finish.wait()
        return {
            "first-image": "stale caption",
            "last-image": "last caption",
            "separate-image": "different caption",
        }[image]

    client._analyze_image_with_vision_model = look
    try:
        _, old = _enqueue(host, "old board", "first-image", **_board())
        await asyncio.wait_for(started.wait(), 1)
        initial = client._passive_delivery_task
        _, middle = _enqueue(host, "middle board", "middle-image", **_board())
        _, other = _enqueue(host, "other event", "separate-image", **_board("calendar"))
        _, latest = _enqueue(host, "new board", "last-image", **_board())
        assert not old.result() and not middle.result()
        assert not other.done() and not latest.done()
        assert await asyncio.wait_for(
            client.stream_audio(b"\0" * 8192, require_output_commit=True), 1
        )
        assert not any(e["type"] == "session.thinking.append" for e in socket.sent)
        finish.set()
        await asyncio.wait_for(initial, 2)
        assert latest.result() and other.result()
        _, repeat = _enqueue(host, "new context", "last-image", **_board())
        assert await asyncio.wait_for(asyncio.shield(repeat), 1)
        assert calls == ["first-image", "separate-image", "last-image"]
        payloads = [
            e["content"] for e in socket.sent if e["type"] == "session.thinking.append"
        ]
        assert sum("last caption" in msg for msg in payloads) == 2
        assert any(
            "different caption" in msg and "other event" in msg for msg in payloads
        )
        assert "stale caption" not in str(payloads) and "first-image" not in str(
            payloads
        )
        assert not host.pending_agent_callbacks and not client.on_response_done.called
    finally:
        finish.set()
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
async def test_swap_and_direct_delivery_share_a_single_image_attempt(monkeypatch):
    from main_logic.core.live_swap import prepare_passive_images

    host, client, socket = await _active_host(monkeypatch)
    target = make_client()
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow(*args, **kwargs):
        started.set()
        await finish.wait()
        return "shared note"

    analyze = AsyncMock(side_effect=slow)
    target._analyze_image_with_vision_model = (
        client._analyze_image_with_vision_model
    ) = analyze
    try:
        cb, ack = _enqueue(host, "score", "duplicate", "duplicate", **_board())
        await asyncio.wait_for(started.wait(), 1)
        host.pending_session = target
        preparing = asyncio.create_task(
            prepare_passive_images(host, target, lambda: True)
        )
        await asyncio.sleep(0)
        finish.set()
        await asyncio.wait_for(preparing, 1)
        assert await asyncio.wait_for(asyncio.shield(ack), 1)
        analyze.assert_awaited_once()
        assert cb not in host.pending_agent_callbacks
        assert "shared note" in str(socket.sent)
    finally:
        finish.set()
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "empty", "error"])
async def test_failed_active_image_is_not_billed_again_during_renewal(
    monkeypatch, failure
):
    from main_logic.core.live_swap import prepare_passive_images

    host, client, socket = await _active_host(monkeypatch)
    target = make_client()

    async def fail(*args, **kwargs):
        if failure == "timeout":
            await asyncio.Event().wait()
        if failure == "error":
            raise ValueError("synthetic failure")
        return ""

    analyze = AsyncMock(side_effect=fail)
    target._analyze_image_with_vision_model = (
        client._analyze_image_with_vision_model
    ) = analyze
    monkeypatch.setattr("main_logic.core.live_swap._PREVIEW_SECONDS", 0.15)
    try:
        img, ack = _enqueue(host, "requires image", "same-file", **_board())
        await asyncio.wait_for(client._passive_delivery_task, 1)
        analyze.assert_awaited_once()
        host.pending_session = target
        await prepare_passive_images(host, target, lambda: True)
        await prepare_passive_images(host, target, lambda: True)
        analyze.assert_awaited_once()
        assert img in host.pending_agent_callbacks and not ack.done()
        assert "requires image" not in str(socket.sent)
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
async def test_sleeping_images_stay_local_until_wake_and_use_latest_only(monkeypatch):
    from main_logic.core.live_activation import resume_live
    from main_logic.voice_input.activation import ActivationState

    host, client, first, gate, _, first_ack = await _waiting_handoff(monkeypatch)
    host.session_ready = True
    client._analyze_image_with_vision_model = AsyncMock(return_value="last board note")
    try:
        await _run_swap_as_final_swap_task(host)
        await asyncio.gather(*tuple(host._core_asr_cleanup_tasks))
        assert first.closed and client.waiting_for_voice_activation
        next_socket = Socket()
        connect = AsyncMock(return_value=next_socket)
        monkeypatch.setattr(_openai_live.websockets, "connect", connect)
        receipts = [
            _enqueue(host, f"scene {i}", f"file-{i}", **_board())[1] for i in range(5)
        ]
        await asyncio.sleep(0)
        client._analyze_image_with_vision_model.assert_not_awaited()
        connect.assert_not_called()
        assert all(ack.result() is False for ack in receipts[:-1])
        assert not receipts[-1].done()
        gate.state = ActivationState.ACTIVE
        assert await resume_live(host, client, None)
        assert first_ack.result()
        assert await asyncio.wait_for(asyncio.shield(receipts[-1]), 1)
        client._analyze_image_with_vision_model.assert_awaited_once_with(
            "file-4", update_turn_state=False
        )
        assert "scene 4" in str(next_socket.sent) and "last board note" in str(
            next_socket.sent
        )
        assert all(f"scene {i}" not in str(next_socket.sent) for i in range(4))
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
async def test_image_memo_is_per_voice_session_not_global(monkeypatch):
    first, left, left_socket = await _active_host(monkeypatch)
    second, right, right_socket = await _active_host(monkeypatch)
    left._analyze_image_with_vision_model = AsyncMock(return_value="first role")
    right._analyze_image_with_vision_model = AsyncMock(return_value="second role")
    try:
        _, one = _enqueue(first, "event", "same bytes", **_board())
        _, two = _enqueue(second, "event", "same bytes", **_board())
        assert all(await asyncio.wait_for(asyncio.gather(one, two), 2))
        left._analyze_image_with_vision_model.assert_awaited_once()
        right._analyze_image_with_vision_model.assert_awaited_once()
        assert "second role" not in str(left_socket.sent)
        assert "first role" not in str(right_socket.sent)
    finally:
        for host, client in ((first, left), (second, right)):
            await client.close()
            await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["empty", "timeout", "error"])
async def test_failed_plugin_image_blocks_only_its_source_and_keeps_original_for_text(
    monkeypatch, failure
):
    from main_logic.core.live_swap import prepare_passive_images

    host, client, socket = await _active_host(monkeypatch)
    try:

        async def describe(*args, **kwargs):
            if failure == "timeout":
                await asyncio.Event().wait()
            if failure == "error":
                raise RuntimeError("synthetic")
            return ""

        monkeypatch.setattr("main_logic.core.live_swap._PREVIEW_SECONDS", 0.2)
        analyze = client._analyze_image_with_vision_model = AsyncMock(
            side_effect=describe
        )
        image, first = _enqueue(host, "clouds", "weather-pic", **_board("weather"))
        tail, second = _enqueue(host, "rain expected", **_board("weather"))
        _, other = _enqueue(host, "calendar entry", **_board("calendar"))
        await asyncio.wait_for(client._passive_delivery_task, 1)
        assert other.done() and other.result()
        assert not first.done() and not second.done()
        assert "clouds" not in str(socket.sent) and "rain expected" not in str(
            socket.sent
        )
        assert "calendar entry" in str(socket.sent)
        target = host.pending_session = make_client()
        target._analyze_image_with_vision_model = analyze
        await prepare_passive_images(host, target, lambda: True)
        assert host._select_passive_callbacks_for_swap_prime(
            require_media_ready=False
        ) == ([], "")
        analyze.assert_awaited_once()
        assert host.pending_agent_callbacks == [image, tail]
        host.input_mode = "text"
        snapshot = host._claim_agent_callbacks_for_llm()
        assert snapshot == [image, tail] and snapshot[0]["media_images"] == [
            "weather-pic"
        ]
        host._release_agent_callback_prompt_claims(snapshot)
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_text", [False, True])
async def test_plugin_push_read_routes_actual_normalized_picture_to_live_once(
    monkeypatch, with_text
):
    import base64

    from app import main_server
    from plugin.server.messaging.proactive_bridge import ProactiveBridge
    from tests.unit.test_plugin_image_delivery import _inline_png_base64

    host, client, socket = await _active_host(monkeypatch)
    host.websocket = None
    sent = []
    encoded = _inline_png_base64()
    monkeypatch.setattr(
        "app.main_server.character_runtime._get_session_manager",
        lambda name: host if name == host.lanlan_name else None,
    )
    vision = AsyncMock(return_value="blue card")
    monkeypatch.setattr(
        "utils.screenshot_utils.analyze_image_with_vision_model", vision
    )
    client.stream_image = AsyncMock()
    parts = [{"type": "image", "binary_base64": encoded, "mime": "image/png"}]
    if with_text:
        parts.append({"type": "text", "text": "board text"})
    ProactiveBridge()._dispatch(
        dict(
            plugin_id="board",
            target_lanlan=host.lanlan_name,
            schema="push_message.v2",
            ai_behavior="read",
            visibility=[],
            parts=parts,
        ),
        SimpleNamespace(send_json=lambda event, flags: sent.append(event)),
    )
    event = next(e for e in sent if e["event_type"] == "proactive_message")
    assert event["delivery_mode"] == "passive"
    try:
        await main_server._handle_agent_event(event)
        await asyncio.gather(*tuple(host._bg_tasks))
        vision.assert_awaited_once()
        assert base64.b64decode(vision.await_args.kwargs["image_b64"]).startswith(
            b"\xff\xd8"
        )
        client.stream_image.assert_not_called()
        updates = [
            e["content"] for e in socket.sent if e["type"] == "session.thinking.append"
        ]
        assert len(updates) == 1 and "blue card" in updates[0]
        assert ("board text" in updates[0]) is with_text
        assert encoded not in str(socket.sent)
        assert (
            not host.pending_agent_callbacks and not host.trigger_agent_callbacks.called
        )
    finally:
        await client.close()
        await _drain_task(host.message_handler_task)
