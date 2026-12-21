"""Real role choices and the existing local badminton reaction, with a fake model."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_sys import normalize_sys_prompt_locale
from config.prompts.prompts_turn_context import TURN_CONTEXT_ROLE_HEADER
from main_logic import game_hint_preferences
from main_logic.role_runtime import composition, expression, install_game, install_life, runtime
from tests.unit.game_route_test_helpers import gr_patch_all
from tests.unit.test_game_library import answer
from utils import game_route_state

_HIDE = "这款游戏以后只陪我玩，不主动讲攻略"
_DEFAULT = "恢复这款游戏的默认提示"


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [False, True], ids=["default", "explicit"])
async def test_badminton_opt_out_and_match_mute_control_the_existing_reaction(tmp_path, monkeypatch, full):
    from main_routers.game_router import runtime as games

    if full:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    else:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    monkeypatch.setattr(composition, "install", install_game.install)
    manager = SimpleNamespace(
        lanlan_name="A", user_language="zh-CN", send_status=AsyncMock(),
        session=object(), websocket=Mock(send_json=AsyncMock(), _neko_action_scope="controller"),
        character_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}},
        _config_manager=SimpleNamespace(app_docs_dir=tmp_path),
    )
    owner = runtime.get_runtime(manager)
    profile = install_life.profile(owner)
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"A": manager})
    gr_patch_all(monkeypatch, "_refresh_game_session_instructions", AsyncMock())

    def game_fact(context):
        header = TURN_CONTEXT_ROLE_HEADER[normalize_sys_prompt_locale(manager.user_language)]
        lines = context.request_ephemeral().content.splitlines()
        assert header in lines
        return json.loads(lines[lines.index(header) + 1])

    records = []

    class FakeSession:
        async def stream_text(self, text, **kwargs):
            ctx = kwargs.get("turn_context")
            records.append((text, ctx))

        async def update_session(self, _config):
            pass

    match = {"lanlan_name": "A", "game_type": "badminton", "session_id": "m1"}
    state = dict(match, game_route_active=True, game_started=True, mode="duel",
                 _route_activation_id="first", last_heartbeat_at=time.time())
    key = game_route_state._route_state_key("A", "badminton")
    monkeypatch.setitem(game_route_state._game_route_states, key, state)
    entry = dict(match, session=FakeSession(), reply_chunks=[], character_prompt="", user_language="zh-CN",
                 last_activity=time.time(), lock=asyncio.Lock(), instructions="stub")
    monkeypatch.setitem(games._game_sessions, games._game_session_key("A", "badminton", "m1"), entry)

    def say(text):
        runtime.interrupt(manager)
        return expression.begin(owner, text, "text")

    async def command(text):
        runtime.interrupt(manager)
        return await install_game.try_local_read(owner, text)

    async def aim(duration=6.1, kind="long_aim"):
        before = len(records)
        event = {"kind": kind, "mode": "duel", "aim_duration": duration,
                 "currentState": {"game": "badminton", "mode": "duel"}}
        await games._run_game_chat("badminton", "m1", event, character_name="A")
        assert len(records) == before + 1
        text, ctx = records[-1]
        assert "======以上为游戏事件输入======" in text
        assert "gameTutorial" not in text and "game_reaction" not in text
        return ctx

    try:
        # The live game session can precede the optional role registry.
        from main_routers import shared_state

        with monkeypatch.context() as startup:
            startup.setitem(shared_state._state, "session_manager", shared_state._UNSET)
            startup.setattr(games, "get_session_manager", shared_state.get_session_manager)
            assert await aim() is None
            startup.setattr(games, "get_session_manager", Mock(side_effect=RuntimeError("invalid registry")))
            with pytest.raises(RuntimeError, match="invalid registry"):
                await aim()

        assert not await command(f"「{_HIDE}」")
        assert not await command(_HIDE + "？")
        assert not await command(_HIDE + "，换个游戏吧")
        assert say(_HIDE) is None
        assert owner.component("games").choice is None
        assert await command(_HIDE)
        assert owner.component("games").choice is None
        assert await answer(owner) == "applied"
        manager.send_status.assert_awaited_once()
        hidden = await aim()
        assert game_fact(hidden)["game_reaction"]["hints"] is False
        if write := owner.component("games").choice.pending:
            await write
        assert game_hint_preferences.read(profile, "badminton") is True

        state["_route_activation_id"] = "second"
        assert hidden.request_ephemeral() is None
        assert await command("恢复提示")
        assert '"hints":false' in (await aim()).request_ephemeral().content
        # A delayed frame can emit very_long_aim first, then catch up on long_aim.
        late = {kind: await aim(10.1, kind) for kind in ("very_long_aim", "long_aim")}
        assert all(late.values()), late
        for context in late.values():
            assert game_fact(context)["game_reaction"]["hints"] is False
        assert "badminton.startTutorial.charge" in say("怎么挥拍？")()
        state["last_state"] = {"score": {"player": 9, "ai": 6}}
        assert json.loads(say("这局比分是多少？")())["game_observation"]["score"] == {"player": 9, "ai": 6}
        assert await command("这局别剧透")
        assert await command(_DEFAULT)
        assert await answer(owner) == "applied"
        if write := owner.component("games").choice.pending:
            await write
        assert game_hint_preferences.read(profile, "badminton") is False
        assert '"hints":false' in (await aim()).request_ephemeral().content

        state["_route_activation_id"] = "third"
        assert await aim(5.9) is None
        assert await aim(10.0) is None
        assert await aim(10.1, "very_long_aim") is None
        with monkeypatch.context() as unknown:
            unknown.setattr(install_game.game_hint, "choice", lambda owner, state: None)
            assert game_fact(await aim())["game_reaction"] == {"hints": False, "spoilers": False}
        allowed = await aim()
        if full:
            page = game_fact(allowed)["gameTutorial"]
            assert "topic_only" in page and "text" not in page
        else:
            assert allowed is None  # The ordinary reaction ran without an automatic tutorial.
        assert await command("先别提示了")
        if full:
            assert '"hints":false' in allowed.request_ephemeral().content
        assert game_fact(await aim())["game_reaction"]["hints"] is False
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
        assert await aim() is None
    finally:
        await owner.aclose()
