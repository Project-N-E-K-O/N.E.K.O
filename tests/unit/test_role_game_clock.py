"""Local server guess transition → role's timed break → the ordinary text reader."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import (
    composition, expression, install_game, install_work, resources, runtime, settings,
)
from utils import game_route_state


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "early_finish", "late", "new_break", "replaced", "enough", "not_running", "disabled",
    "expired", "expired_reload", "expired_new_break",
])
async def test_server_guess_window_with_one_timed_break(monkeypatch, case):
    from main_routers import shared_state
    from main_routers.game_router import drawing_guess as game

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    release = asyncio.Event()
    started = asyncio.Event()

    async def reasoning(_question, facts):
        started.set()
        await release.wait()
        return json.dumps(dict(depends_on=list(facts), judgment="Two clocks", suggestion="Stop early",
                               tradeoff="Time", conditions="Same phase", uncertainty="Upper bound", ask_user=""))

    run = AsyncMock(side_effect=reasoning)
    monkeypatch.setattr(settings, "configured_reasoner", lambda: run)

    def install(owner):
        composition.install_reviews(owner)
        install_work.install(owner)
        install_game.install(owner)

    monkeypatch.setattr(composition, "install", install)
    manager = SimpleNamespace(lanlan_name="A", user_language="zh-CN",
                              lanlan_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}})
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"A": manager})
    base = {"lanlan_name": "A", "session_id": "match", "_sdk_route_instance_id": "match-a"}
    route = dict(base, game_type="drawing_guess", _route_activation_id="live", game_route_active=True,
                 game_started=True, last_heartbeat_at=time.time())
    key = game_route_state._route_state_key("A", "drawing_guess")
    monkeypatch.setattr(game_route_state, "_game_route_states", {key: route})
    session = dict(base, round_id="first", phase="word_picking")
    monkeypatch.setattr(game, "_drawing_guess_sessions", {game._session_key("A", "match"): session})
    owner = runtime.get_runtime(manager)
    work = owner.component("work")
    reviews = owner.component("reviews")

    def say(text):
        runtime.interrupt(manager)
        return expression.begin(owner, text, "text")

    def sync():
        game._sync_active_route_state(session, "zh-CN")

    try:
        # Both allowances are 300 s. A real minute of the break has already
        # elapsed by the time the player reaches the timed server phase.
        from main_logic.role_runtime import game_clock, game_issue

        now = time.monotonic()
        clock = SimpleNamespace(monotonic=lambda: now, time=time.time)
        monkeypatch.setattr(game_clock, "time", clock)
        monkeypatch.setattr(game_issue, "time", clock)
        monkeypatch.setattr(work.timer, "_clock", clock.monotonic)
        if case != "not_running":
            say("/neko rest")
            await work._pending
            if case != "enough":
                now += 60
        rest = work.timer.rest_window()
        sync()
        assert not reviews._tasks
        route["last_state"]["phase"] = "user_guessing"
        assert owner.component("games").guess is None
        session["phase"] = "user_guessing"
        if case == "disabled":
            monkeypatch.setenv("NEKO_DELIBERATION", "0")
            sync()
            assert route["last_state"]["phase"] == "user_guessing"
            assert owner.component("games").guess is None and not reviews._tasks
            run.assert_not_called()
            return
        sync()
        first = owner.component("games").guess
        assert first is not None
        sync()
        assert owner.component("games").guess is first
        if case in ("enough", "not_running"):
            assert not reviews._tasks
            run.assert_not_called()
            return
        assert len(reviews._tasks) == 1
        if case.startswith("expired"):
            from main_logic.role_runtime import issues

            release.set()
            await asyncio.wait_for(asyncio.gather(*tuple(reviews._tasks)), 1)
            original = reviews._reviews["game_time"]
            now += 30
            # Advance the original review's own expiry without changing asyncio's clock.
            with monkeypatch.context() as expired:
                expired.setattr(issues, "monotonic", lambda: original.issue._start + 30)
                reviews._expire(original)
            assert "game_time" not in reviews._reviews
            if case == "expired_reload":
                manager._reload_generation = 1
            elif case == "expired_new_break":
                work.timer.start("rest")
            sync()
            assert owner.component("games").guess is first
            assert not reviews._tasks
            run.assert_awaited_once()

            read = say("/neko time")
            if case != "expired":
                assert reviews.last is None and not reviews._tasks
                return
            fresh = reviews.last
            assert fresh is not None and fresh is not original
            assert fresh.sources == {"expression"}
            assert fresh.issue.matches(original.issue)
            assert fresh.issue.key[2:] == (rest.deadline, first.started, game.ROUND_GUESS_SECONDS)
            assert "advice" not in json.loads(read())
            await asyncio.wait_for(asyncio.gather(*tuple(reviews._tasks)), 1)
            assert json.loads(read())["advice"]["suggestion"] == "Stop early"
            sync()
            assert json.loads(say("/neko time")())["advice"]["suggestion"] == "Stop early"
            assert run.await_count == 2
            return

        from main_logic.role_runtime import intent_game

        runtime.interrupt(manager)
        turn = expression.Turn(owner, "现在还够猜完这一轮不", "text", owner.input_revision)
        decision = intent_game.capture(turn)
        assert "game_time" in decision.options
        assert await decision.apply("game_time", {}, "request") == "⏳ 240 s · 🎮 ≤ 300 s"
        read = say("/neko time")
        item = reviews.last
        assert item.sources == {"specialist", "expression"}
        assert {key: value for key, _, value in item.issue.facts}["break_at_start_s"] == "240"
        assert item.issue.key[2:] == (rest.deadline, first.started, game.ROUND_GUESS_SECONDS)
        assert "advice" not in json.loads(read())
        await asyncio.wait_for(started.wait(), 1)
        if case == "late":
            session["phase"] = "summary"
            sync()
        release.set()
        await asyncio.wait_for(asyncio.gather(*tuple(reviews._tasks)), 1)
        if case != "late":
            run.assert_awaited_once()
            assert json.loads(read())["advice"]["suggestion"] == "Stop early"
            read = say("/neko advice")
            assert json.loads(read())["advice"]["conditions"] == "Same phase"
            if case == "new_break":
                work.timer.start("rest")
            elif case == "replaced":
                # A new session can reuse the same key before the next publication.
                game._drawing_guess_sessions[game._session_key("A", "match")] = dict(session)
            else:
                session["phase"] = "summary"
                sync()
        # The active timer is still readable. The superseded game comparison is not.
        after = json.loads(read())
        assert after["mode"] == "work" and "advice" not in after and "role_observation" not in after
        assert not reviews.read(item)
        run.assert_awaited_once()
    finally:
        release.set()
        await owner.aclose()
