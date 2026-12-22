"""The role's opening can expire while a local voice nudge waits for admission."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from main_logic.core.proactive import ProactiveMixin
from main_logic.proactive_chat import contracts, service
from main_logic.role_runtime import composition, runtime
from tests.unit.test_proactive_attention import _manager
from tests.unit.test_proactive_sm_integration import _make_voice_sess

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", ["same", "other", "disabled"])
async def test_voice_opening_rechecked_after_waiting_for_inject_lock(monkeypatch, interrupted):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0" if interrupted == "disabled" else "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_: None)
    monkeypatch.setattr(service, "_should_fetch_activity_snapshot", lambda *_: False)
    monkeypatch.setattr(service, "is_music_refusal_cooldown_active", lambda _: False)
    manager, peer = _manager(), _manager("B", "b")
    manager.session = _make_voice_sess()
    manager.session._proactive_inject_awaiting_outcome = False
    manager.session.prompt_ephemeral = AsyncMock(return_value=False)
    manager.is_active = True
    manager.is_goodbye_silent = lambda: False
    manager._takeover_active = manager.is_hot_swap_imminent = False
    manager._independent_asr_user_turn_active = lambda: False
    manager._voice_proactive_inject_lock = asyncio.Lock()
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
