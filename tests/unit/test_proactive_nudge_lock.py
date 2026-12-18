"""The role's opening can expire while a local voice nudge waits for admission."""

import asyncio
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.proactive import ProactiveMixin
from main_logic.proactive_chat import contracts, service
from main_logic.role_runtime import composition, expression, install_work, runtime
from tests.unit.test_installed_work import _say
from tests.unit.test_proactive_attention import _manager
from tests.unit.test_proactive_sm_integration import _make_voice_sess
from tests.unit.test_realtime_proactive_text import (
    DUMMY_IMAGE_B64,
    VisualDeliveryMode,
    _make_client,
    _prompt_and_complete,
    _sent_events,
)

pytestmark = pytest.mark.unit


def _voice_manager(monkeypatch, client):
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_: None)
    monkeypatch.setattr(service, "_should_fetch_activity_snapshot", lambda *_: False)
    monkeypatch.setattr(service, "is_music_refusal_cooldown_active", lambda _: False)
    manager = _manager()
    manager.session = client
    manager.is_active = True
    manager.is_goodbye_silent = lambda: False
    manager._takeover_active = manager.is_hot_swap_imminent = False
    manager._independent_asr_user_turn_active = lambda: False
    manager._voice_proactive_inject_lock = asyncio.Lock()
    manager.trigger_voice_proactive_nudge = partial(ProactiveMixin.trigger_voice_proactive_nudge, manager)
    return manager


async def _open(manager):
    return await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui", voice_mode=True),
        config_manager=object(), session_manager={"Yui": manager},
        character_data=("Local", "Yui", None, None, None, {}, None, None, None),
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=object,
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(), push_mini_game_invite_resolved=AsyncMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", ["same", "other", "disabled"])
async def test_voice_opening_rechecked_after_waiting_for_inject_lock(monkeypatch, interrupted):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0" if interrupted == "disabled" else "1")
    manager, peer = _voice_manager(monkeypatch, _make_voice_sess()), _manager("B", "b")
    manager.session._proactive_inject_awaiting_outcome = False
    manager.session.prompt_ephemeral = AsyncMock(return_value=False)
    waiting = asyncio.Event()

    async def nudge(**kwargs):
        waiting.set()
        if interrupted == "disabled":
            assert "still_allowed" not in kwargs
        return await ProactiveMixin.trigger_voice_proactive_nudge(manager, **kwargs)

    manager.trigger_voice_proactive_nudge = nudge
    runtime.get_runtime(peer)
    try:
        async with manager._voice_proactive_inject_lock:
            request = asyncio.create_task(service.handle_proactive_chat(
                contracts.ProactiveChatCommand(lanlan_name="Yui", voice_mode=True),
                config_manager=object(), session_manager={"Yui": manager},
                character_data=("Local", "Yui", None, None, None, {}, None, None, None),
                game_route_active_for=lambda _name: False,
                break_config_manager_provider=object,
                run_mini_game_invite_short_circuit=AsyncMock(),
                push_mini_game_invite_options=AsyncMock(), push_mini_game_invite_resolved=AsyncMock(),
            ))
            await asyncio.wait_for(waiting.wait(), 3)
            assert not request.done()
            # The user finished speaking before the lock became available.
            # No active speech or short cooldown remains to protect this turn.
            runtime.interrupt(peer if interrupted == "other" else manager)
        await asyncio.wait_for(request, 3)
        if interrupted == "same":
            manager.session.prompt_ephemeral.assert_not_awaited()
        else:
            manager.session.prompt_ephemeral.assert_awaited_once()
    finally:
        await runtime.close_all([manager, peer])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["feedback", "distress", "before_ack", "other", "gemini_wait"])
async def test_voice_opening_stays_current_until_response_dispatch(monkeypatch, change):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    delivered = AsyncMock()
    monkeypatch.setattr(service, "_increment_proactive_chat_total", delivered)
    monkeypatch.setattr(service, "_mini_game_invite_count_post_response_chat", Mock())
    gemini = change == "gemini_wait"
    client = _make_client(api_type="gemini", model="gemini-live") if gemini else _make_client()
    manager, peer = _voice_manager(monkeypatch, client), _manager("B", "b")

    def leisure(mgr):
        owner = runtime.get_runtime(mgr)
        expression.install(owner)
        install_work.install(owner)
        desk = owner.component("work")
        desk.select("leisure")
        return desk

    desk, other = leisure(manager), leisure(peer)

    async def rotate():
        if change == "feedback":
            _say(desk.owner, "please stay quiet for now")
        elif change == "distress":
            # No new input or revision. The existing opportunity must read the new mood.
            manager._master_emotion = SimpleNamespace(latest=SimpleNamespace(valence=-0.94, confidence=0.97))
        elif change == "other":
            other.control("quiet", True)

    async def send(raw):
        event = json.loads(raw)
        loop = asyncio.get_running_loop()
        arbiter = client._response_arbiter
        if event["type"] == "conversation.item.create":
            if change == "before_ack" and not desk.quiet:
                loop.call_soon(desk.control, "quiet", True)
            loop.call_soon(arbiter.notify_item_created, {"type": "conversation.item.created", "item": event["item"]})
        elif event["type"] == "conversation.item.delete":
            arbiter.notify_item_deleted({"type": "conversation.item.deleted", "item_id": event["item_id"]})
        elif event["type"] == "response.create":
            arbiter.notify_response_created({"type": "response.created", "response": {"id": "test"}})
            arbiter.notify_response_terminal({
                "type": "response.done", "response": {"id": "test", "status": "completed"},
            })

    client.on_sid_rotate = rotate
    client.ws.send.side_effect = send
    if gemini:
        client._gemini_session = AsyncMock()
        client._settle_tools_before_gemini_proactive = AsyncMock(side_effect=lambda: desk.control("quiet", True))
        client._gemini_session.send_client_content.side_effect = lambda **_: client._settle_gemini_proactive_inject()

    try:
        result = await asyncio.wait_for(_open(manager), 3)
        events = [event["type"] for event in _sent_events(client)]
        if change == "other":
            assert events == ["conversation.item.create", "response.create"]
            assert result.body["reason_code"] == contracts.PROACTIVE_REASON_CHAT_DELIVERED
            delivered.assert_awaited_once()
            return

        assert desk.read()["initiative"] == "quiet"
        assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_BUSY
        delivered.assert_not_awaited()
        if gemini:
            client._gemini_session.send_client_content.assert_not_awaited()
        if change == "before_ack":
            assert events == ["conversation.item.create", "conversation.item.delete"]
            # Quiet only suppresses optional speech. This same client must
            # still answer a user turn immediately after the withdrawal.
            ticket = await asyncio.wait_for(client.submit_external_text_turn("hello", turn_id="user"), 3)
            await asyncio.wait_for(ticket.done, 3)
            assert [event["type"] for event in _sent_events(client)[2:]] == [
                "conversation.item.create", "response.create",
            ]
            delivered.assert_not_awaited()
        else:
            assert not events
    finally:
        await client.close()
        await runtime.close_all([manager, peer])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["native", "cue", "newer", "rejected", "description", "gemini"])
async def test_final_quiet_gate_retires_only_the_raw_frame_already_sent(monkeypatch, mode):
    """Withdraw the opening after the image, while the text still awaits admission."""
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    delivered = AsyncMock()
    monkeypatch.setattr(service, "_increment_proactive_chat_total", delivered)
    monkeypatch.setattr(service, "_mini_game_invite_count_post_response_chat", Mock())
    if mode == "gemini":
        client = _make_client(api_type="gemini", model="gemini-live")
    elif mode == "description":
        client = _make_client(api_type="step", model="step-realtime")
        client._image_recognized_this_turn = True
        client._image_description = "a tree"
    else:
        client = _make_client()
    manager = _voice_manager(monkeypatch, client)
    owner = runtime.get_runtime(manager)
    expression.install(owner)
    install_work.install(owner)
    desk = owner.component("work")
    desk.select("leisure")
    client._latest_image_b64 = DUMMY_IMAGE_B64
    client._latest_image_generation = 1
    client._proactive_image_consumed = False
    if mode == "cue":
        client._visual_delivery_mode = VisualDeliveryMode.EXTERNAL_DESCRIPTION

    async def send(raw):
        event = json.loads(raw)
        arbiter = client._response_arbiter
        if event["type"] == "conversation.item.create":
            if mode == "newer":
                client._latest_image_generation = 2  # identical bytes, different frame
            if mode == "rejected":
                client._route_inject_rejection(_sent_events(client)[0]["event_id"], "image rejected")
            loop = asyncio.get_running_loop()
            loop.call_soon(desk.control, "quiet", True)
            loop.call_soon(arbiter.notify_item_created, {"type": "conversation.item.created", "item": event["item"]})
        elif event["type"] == "conversation.item.delete":
            arbiter.notify_item_deleted({"type": "conversation.item.deleted", "item_id": event["item_id"]})

    client.ws.send.side_effect = send
    if mode == "gemini":
        client._gemini_session = AsyncMock()
        client._settle_tools_before_gemini_proactive = AsyncMock(side_effect=lambda: desk.control("quiet", True))

    try:
        result = await asyncio.wait_for(_open(manager), 3)
        assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_BUSY
        delivered.assert_not_awaited()
        assert desk.quiet
        events = _sent_events(client)
        assert all(event["type"] != "response.create" for event in events)
        if mode == "gemini":
            client._gemini_session.send_realtime_input.assert_awaited_once()
            client._gemini_session.send_client_content.assert_not_awaited()
            assert client._proactive_image_consumed
        elif mode == "description":
            assert not any(event["type"] == "input_image_buffer.append" for event in events)
            assert client._image_recognized_this_turn and not client._proactive_image_consumed
        else:
            frames = [event for event in events if event["type"] == "input_image_buffer.append"]
            assert len(frames) == 1
            persisted = mode in {"native", "cue"}
            assert client._proactive_image_consumed is persisted

            # A later, permitted opening can only send a newer or rejected frame.
            desk.control("quiet", False)
            client.ws.send.reset_mock()
            client.ws.send.side_effect = None
            assert await _prompt_and_complete(client, "next opening")
            resent = [event for event in _sent_events(client) if event["type"] == "input_image_buffer.append"]
            assert len(resent) == (0 if persisted else 1)
            client._route_inject_rejection(frames[0]["event_id"], "late image rejection")
            assert client._proactive_image_consumed is not persisted
    finally:
        await client.close()
        await runtime.close_all([manager])
