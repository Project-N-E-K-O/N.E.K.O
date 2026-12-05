"""The nekobox orchestrator with the page's features: a new user's first moments, cards, songs, presses.

The stand-ins of ``test_nekobox_engine`` (stack, page, her scripted model),
with the page's feature requests answered by the stand-in backend of
``test_nekobox_features``. What is checked is what the orchestrator does with
the features: what she is shown and can press, what goes into the
conversation, when the greeting and proactive chat are held back.
"""
from __future__ import annotations

import httpx
import pytest

from tests.nekobox.frontend.features import Features
from tests.nekobox.frontend.headless import Turn
from tests.unit.test_nekobox_engine import (
    OPEN,
    FakePage,
    _conversation,
    _engine,
    _events,
    _session,
    blocks,
    leave,
    results,
    say,
    wait,
)
from tests.unit.test_nekobox_features import ANSWER, CHARACTER, Backend


class FeaturePage(FakePage):
    """The stand-in page, with what the page's features need: requests, frames, the chat box's ids."""

    def __init__(self, backend: Backend, **kwargs) -> None:
        super().__init__(**kwargs)
        self.backend = backend
        self.character_name = CHARACTER
        self.main_url = "http://127.0.0.1:1"
        self._csrf_token = "token-1"
        self._ui_frames: list[dict] = []
        self._ids = 0
        self._http = httpx.AsyncClient(base_url=self.main_url, transport=httpx.MockTransport(backend))
        self.proactive_bodies: list[dict] = []
        #: What the next proactive request is answered with (the cards of ``ANSWER``, or none).
        self.proactive_answer = {"success": True, "action": "chat", "reason_code": "CHAT_DELIVERED", "source_mode": "chat"}
        #: Frames the next reply brings along, and the next reply's text.
        self.frames_with_reply: list[dict] = []
        self.reply_text = ""
        #: What NEKO says on its own with the next proactive request.
        self.proactive_text = "are you there?"
        #: The server dropped the socket: the page is still there, not connected.
        self.dropped = False

    @property
    def window_open(self) -> bool:
        return self.connected or self.dropped

    async def open(self) -> None:
        self.dropped = False
        await super().open()

    async def call(self, method, path, *, json_body=None, params=None, timeout=30.0):
        response = await self._http.request(method, path, json=json_body, params=params,
                                            headers={"Origin": self.main_url, "X-CSRF-Token": self._csrf_token})
        try:
            body = response.json()
        except ValueError:
            body = response.text
        return response.status_code, body

    def take_ui_frames(self) -> list[dict]:
        frames, self._ui_frames = self._ui_frames, []
        return frames

    def _next_request_id(self, prefix: str = "req") -> str:
        self._ids += 1
        return f"{prefix}-{self._ids}"

    async def close(self) -> list[Turn]:
        self._ui_frames = []
        self.dropped = False
        return await super().close()

    async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
        self._ui_frames.extend(self.frames_with_reply)
        self.frames_with_reply = []
        reply, self.reply_text = self.reply_text or f"reply to {text}", ""
        return Turn(kind="reply", request_id=f"r{len(self.sent)}", text=reply, real_seconds=1.0, end_marker="turn end")

    async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None, **fields) -> dict:
        self.log.append("proactive")
        self.proactive_bodies.append({"enabled_modes": list(enabled_modes), "base": base_interval_seconds, **fields})
        # A proactive message ends as the server ends one, with ``turn end agent_callback``.
        self._pushed.append(Turn(kind="unsolicited", text=self.proactive_text, end_marker="turn end agent_callback"))
        return {"status": 200, "body": dict(self.proactive_answer)}


def _with_features(tmp_path, steps, *, backend: Backend | None = None, max_requests: int | None = 3, **page_kwargs):
    backend = backend or Backend()
    page = FeaturePage(backend, **page_kwargs)
    engine = _engine(tmp_path, page=page, max_requests=max_requests, steps=steps)
    engine.features = Features(page, enabled_modes=engine.config.proactive.enabled_modes,
                               base_interval_seconds=engine.config.proactive.base_interval_seconds)
    return engine, page, backend


def press(label: str) -> list:
    return [("press", {"button": label})]


def _label(text: str, button: str) -> str | None:
    """The label of ``button`` in what she saw; None when it is not there to press."""
    import re

    found = re.search(r"\[(b\d+)\] " + re.escape(button), text)
    return found.group(1) if found else None


def _last_result(engine) -> str:
    return results(engine)[-1]


# ------------------------------------------------------------------ a new user


async def test_her_first_moment_is_the_install_the_tour_and_the_icebreaker_and_no_greeting_yet(tmp_path):
    seen: list[str] = []

    def then(items):
        seen.append(items[-1].get("output", ""))
        return leave("walk_away")

    engine, page, backend = _with_features(tmp_path, [OPEN], greeting="早呀")
    engine.simuser._call.then = then
    await engine._run_session(_session())
    first_block = blocks(engine)[0]
    assert "你刚把这个软件装好，还没打开过。" in first_block
    opened = results(engine)[0]
    assert "新手引导（第 1 天的）" in opened and "你想让我变成哪种陪着你的样子喵？" in opened
    assert "第1天的开场白" in opened and "可以点：" in opened
    # NEKO's icebreaker line is in the conversation as what it is; the page asked for no greeting.
    assert ("assistant", "icebreaker", "第1天的开场白") in _conversation(engine)
    assert "greeting_check" not in page.log and _events(engine, "greeting_held")
    # Her request carries the press tool.
    assert "press" in [tool["name"] for tool in engine.simuser._call.tools[-1]]


async def test_pressing_through_the_icebreaker_lets_the_greeting_come_and_proactive_chat_wait_until_then(tmp_path):
    # The window loads with the presets (b1 to b3) and the icebreaker's first answers (b4, b5); pressing
    # b5 brings the last node's answers (b6, b7). She waits ten minutes before she answers.
    steps = [OPEN, wait(10), press("b5"), press("b6"), wait(1), leave("walk_away")]
    engine, page, backend = _with_features(tmp_path, steps, greeting="早呀")
    await engine._run_session(_session())
    assert _label(results(engine)[0], "选乙") == "b5" and _label(results(engine)[2], "收尾甲") == "b6"
    # While the icebreaker ran, her ten minutes of waiting brought no proactive request.
    assert _events(engine, "proactive_held")
    conversation = _conversation(engine)
    assert ("user", "icebreaker_choice", "选乙") in conversation and ("user", "icebreaker_choice", "收尾甲") in conversation
    assert ("assistant", "icebreaker", "第1天说再见甲") in conversation
    # Once it was over, the page sent its greeting.
    assert "greeting_check" in page.log and ("assistant", "greeting", "早呀") in conversation
    assert engine.features.storage.icebreaker_days["1"]["completed"] is True
    whats = [event["what"] for event in _events(engine, "feature")]
    assert whats.count("icebreaker_choice") == 2
    # Speech is off in the sandbox (the owner's decision): no line went to be spoken, none failed to be.
    assert not backend.sent("/api/icebreaker/speak") and "icebreaker_speak_failed" not in whats


async def test_what_she_types_during_the_icebreaker_goes_to_it_and_not_to_the_conversation(tmp_path):
    backend = Backend()
    backend.interpretations = [{"action": "respond_and_keep_options", "reply": "嘿嘿", "topic_state": "on_topic"}]
    engine, page, _ = _with_features(tmp_path, [OPEN, say("你好呀", about=["p-name"]), leave("walk_away")], backend=backend)
    await engine._run_session(_session())
    assert page.sent == [], "nothing went over the websocket"
    rows = engine.recorder.read_stream("conversation")
    hers = [row for row in rows if row["role"] == "user" and row["kind"] == "message"]
    assert hers[0]["text"] == "你好呀" and hers[0]["to"] == "icebreaker" and hers[0]["request_id"] == "req-1"
    assert ("assistant", "icebreaker", "嘿嘿") in _conversation(engine)
    # What she told is told: it is in the ledger like any message of hers.
    assert "p-name" in engine.ledger.disclosed_ids()
    assert "嘿嘿" in results(engine)[1]


# ------------------------------------------------------------- cards and songs


def _done_with_the_icebreaker(engine) -> None:
    """She went through day 1's tour and icebreaker before; nothing of it is due now."""
    import datetime as dt

    day = dt.date.fromtimestamp(engine.sim_epoch())
    engine.features.storage.first_seen_date = day.isoformat()
    engine.features.storage.settle_round(1, day)
    engine.features.storage.mark_day(1, started=True, completed=True, completed_at=engine.sim_epoch())


async def test_a_song_card_from_a_proactive_answer_is_hers_to_press_and_holds_music_back_while_it_waits(tmp_path, monkeypatch):
    from tests.nekobox.frontend import features as features_module

    # Pressed within its ten seconds: here, as if she had all the time in the world to.
    monkeypatch.setattr(features_module, "MUSIC_COUNTDOWN_SECONDS", 10.0**6)

    def then(items):
        label = _label(items[-1].get("output", ""), "听听看")
        return press(label) if label else leave("walk_away")

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(3)], backend=backend, max_requests=1)
    engine.simuser._call.then = then
    _done_with_the_icebreaker(engine)
    page.proactive_answer = {**ANSWER, "proactive_recommendations": []}
    await engine._run_session(_session())
    assert page.proactive_bodies[0]["enabled_modes"] == ["video", "music", "meme"]
    assert page.proactive_bodies[0]["is_music_occupied"] is False
    assert page.proactive_bodies[0]["vision_chat_enabled"] is True
    assert page.proactive_bodies[0]["vision_interval_seconds"] == 10.0
    shown = results(engine)[1]
    assert "它推荐了一首歌：《晴天》— 周杰伦" in shown
    pressed = results(engine)[2]
    assert "选了《晴天》" in pressed and "没有放出来" in pressed
    decided = [item["body"]["kind"] for item in backend.sent("/api/proactive/recommendations/m-1/events")]
    assert decided == ["shown", "accepted"]
    assert backend.sent("/api/proactive/music_card_decision")


async def test_a_settings_card_after_a_reply_is_shown_with_it_and_pressed(tmp_path):
    from tests.unit.test_nekobox_features import _card

    def then(items):
        label = _label(items[-1].get("output", ""), "只这一次")
        return press(label) if label else leave("walk_away")

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, say("别主动给我推歌了")], backend=backend, max_requests=None)
    engine.simuser._call.then = then
    _done_with_the_icebreaker(engine)
    page.frames_with_reply = [_card()]
    await engine._run_session(_session())
    said = results(engine)[1]
    assert "reply to 别主动给我推歌了" in said and "「调整设置」：音乐推荐 开启 → 关闭" in said
    assert "改好了" in results(engine)[2]
    assert [item for item in backend.requests if item["path"].endswith("/answer")]


async def test_a_song_card_left_alone_while_she_waits_is_accepted_by_the_page_and_she_sees_it(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(3), leave("walk_away")], backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)
    page.proactive_answer = {**ANSWER, "proactive_recommendations": []}
    await engine._run_session(_session())
    waited = results(engine)[1]
    assert "它推荐了一首歌：《晴天》" in waited and "倒计时到了，自动选了「听听看」：《晴天》" in waited
    accepted = [item["body"] for item in backend.sent("/api/proactive/recommendations/m-1/events")][-1]
    assert accepted["kind"] == "accepted" and accepted["reason"] == "countdown_elapsed"
    assert not backend.sent("/api/proactive/music_card_decision")


async def test_a_song_named_in_a_reply_is_taken_out_of_it_and_searched_for(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    backend.search_results = [{"name": "晴天", "artist": "周杰伦", "url": "https://music.example/t.mp3"}]
    engine, page, _ = _with_features(tmp_path, [OPEN, say("放首歌"), leave("walk_away")], backend=backend, max_requests=None)
    _done_with_the_icebreaker(engine)
    page.reply_text = '好呀[play_music: {"name": "晴天", "artist": "周杰伦"}]'
    await engine._run_session(_session())
    reply = [row for row in engine.recorder.read_stream("conversation") if row["kind"] == "reply"][0]
    assert reply["text"] == "好呀" and "[play_music" in reply["raw_text"]
    assert "它给你选了一首《晴天》— 周杰伦要放" in results(engine)[1]


async def test_a_press_with_the_window_closed_or_no_label_does_nothing(tmp_path):
    engine, page, backend = _with_features(tmp_path, [press("b1"), [("press", {})], leave()])
    await engine._run_session(_session())
    assert "聊天窗口没开着" in results(engine)[0] and "没写要点哪个编号" in results(engine)[1]


async def test_the_page_storage_goes_into_the_checkpoint(tmp_path):
    engine, page, backend = _with_features(tmp_path, [OPEN, leave("walk_away")])
    await engine._run_session(_session())
    kept = engine._her_checkpoint()["features"]
    assert kept["storage"]["completed_rounds"] == [1] and kept["storage"]["icebreaker_days"]["1"]["started"] is True
    assert kept["pressables"]["next"] > 1



# ------------------------------------------------------------ third round


def _icebreaker_left_unfinished(engine, *, hold_left_seconds: float) -> None:
    """Day 1's round was watched and its icebreaker left unfinished: the page holds back for two hours from its
    last step, of which ``hold_left_seconds`` are left when she sits down (her moment begins at engine time)."""
    import datetime as dt

    from tests.nekobox.frontend.features import ICEBREAKER_BLOCKING_SECONDS

    day = dt.date.fromtimestamp(engine.sim_epoch())
    engine.features.storage.first_seen_date = day.isoformat()
    engine.features.storage.settle_round(1, day)
    last_step = engine.sim_epoch() - ICEBREAKER_BLOCKING_SECONDS + hold_left_seconds
    engine.features.storage.mark_day(1, started=True, completed=False, updated_at=last_step)


async def test_a_greeting_held_back_goes_once_the_hold_is_over_with_the_window_still_open(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(30), leave("walk_away")], backend=backend,
                                     max_requests=None, greeting="早呀")
    _icebreaker_left_unfinished(engine, hold_left_seconds=600)
    hold_ends = engine.sim_epoch() + 600
    await engine._run_session(_session(hours=0.0))
    assert len(_events(engine, "greeting_held")) == 1, "held once, not at every look"
    checks = _events(engine, "greeting_check")
    assert len(checks) == 1 and ("assistant", "greeting", "早呀") in _conversation(engine)
    # With proactive chat off, it goes as the hold lapses, not when her half hour of waiting is over.
    import datetime as dt

    greeted = dt.datetime.fromisoformat(checks[0]["sim_time"]).timestamp()
    assert hold_ends <= greeted <= hold_ends + 60


async def test_what_she_typed_that_the_icebreaker_did_not_write_is_said_but_not_told(tmp_path):
    backend = Backend()
    backend.refuse_user_context = True
    engine, page, _ = _with_features(tmp_path, [OPEN, say("我叫小满", about=["p-name"]), leave("walk_away")], backend=backend)
    await engine._run_session(_session())
    # The icebreaker asked about it and answered, as the page does: a message she sent, not one that failed.
    hers = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user" and row["kind"] == "message"]
    assert len(hers) == 1 and hers[0]["revealed"] == [] and hers[0]["ledger_entries"] == 0
    assert hers[0]["not_in_context"] == {"revealed": ["p-name"], "improvised": []}
    # NEKO's conversation never got it: nothing of it is in the ledger.
    assert "p-name" not in engine.ledger.disclosed_ids()
    assert not _events(engine, "send_failed") and "没发出去" not in results(engine)[1]


async def test_what_she_typed_into_an_icebreaker_the_server_says_is_over_was_not_sent(tmp_path):
    backend = Backend()
    engine, page, _ = _with_features(tmp_path, [OPEN, say("我叫小满", about=["p-name"]), leave("walk_away")], backend=backend)
    original = backend._icebreaker

    def stale_for_her(path, body, request):
        if path == "/context" and body.get("role") == "user":
            return httpx.Response(200, json={"ok": True, "skipped": "stale_session", "handled": False})
        return original(path, body, request)

    backend._icebreaker = stale_for_her
    await engine._run_session(_session())
    assert not [row for row in _conversation(engine) if row[:2] == ("user", "message")]
    assert "p-name" not in engine.ledger.disclosed_ids() and _events(engine, "send_failed")


async def test_a_press_her_time_runs_out_on_presses_nothing(tmp_path, monkeypatch):
    from tests.nekobox import engine as engine_module

    monkeypatch.setattr(engine_module, "PRESS_SECONDS", (10.0**6, 10.0**6))
    engine, page, backend = _with_features(tmp_path, [OPEN, press("b5")])
    await engine._run_session(_session())
    assert "没点成：你得走了" in results(engine)[1]
    assert not backend.sent("/api/icebreaker/choice")


async def test_a_press_after_the_window_went_while_she_reached_for_it_presses_nothing(tmp_path):
    engine, page, backend = _with_features(tmp_path, [OPEN, press("b5"), leave("walk_away")])

    async def window_goes(seconds, moment):
        page.connected = False
        return ""

    engine._reach_for = window_goes
    await engine._run_session(_session())
    assert "聊天窗口断开了，没点成" in results(engine)[1]
    assert not backend.sent("/api/icebreaker/choice")


async def test_a_request_after_a_reload_is_counted_on_the_new_windows_timer(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(3), leave("walk_away")], backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)
    original = engine._feature_news
    reloaded = {"done": False}

    async def reload_once(session):
        await original(session)
        # Inside the stretch (its next firing is worked out), as a reload does: the window's new timer, before
        # the request is sent.
        if not reloaded["done"] and engine._timer_due is not None and engine.front.connected:
            reloaded["done"] = True
            engine._new_timer()

    engine._feature_news = reload_once
    await engine._run_session(_session())
    assert reloaded["done"] and page.proactive_bodies
    assert engine._timer.level == 1, "the request went on the timer of the window that sent it"


async def test_a_changed_interval_keeps_the_stays_requests_and_its_cap(tmp_path, monkeypatch):
    from tests.nekobox.frontend import proactive as proactive_module

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(60), leave("walk_away")], backend=backend, max_requests=2)
    _done_with_the_icebreaker(engine)
    original = page.proactive_chat

    async def change_after_the_first(**kwargs):
        answer = await original(**kwargs)
        if len(page.proactive_bodies) == 1:
            # The extra wait of a window's first firing is behind it: one more of it would put the next past the stay.
            monkeypatch.setattr(proactive_module, "FIRST_FIRE_EXTRA_SECONDS", 10.0**6)
            backend.settings = {"proactiveChatInterval": 20}
            page._ui_frames.append({"type": "conversation_settings_changed", "revision": 2,
                                    "changed_keys": ["proactiveChatInterval"]})
        return answer

    page.proactive_chat = change_after_the_first
    await engine._run_session(_session())
    assert _events(engine, "proactive_interval_changed")
    assert len(page.proactive_bodies) == 2 and page.proactive_bodies[1]["base"] == 20.0
    # Both went on the window's timer, the one retimed to the new interval.
    assert engine._timer.base == 20.0 and engine._timer.level == 2


async def test_a_longer_interval_read_with_a_look_is_not_fired_on_the_old_one(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(10), leave("walk_away")], backend=backend, max_requests=2)
    _done_with_the_icebreaker(engine)
    original = page.proactive_chat

    async def change_after_the_first(**kwargs):
        answer = await original(**kwargs)
        if len(page.proactive_bodies) == 1:
            # Read with the page's next look, when the firing due on the old interval comes.
            backend.settings = {"proactiveChatInterval": 1000}
            page._ui_frames.append({"type": "conversation_settings_changed", "revision": 2,
                                    "changed_keys": ["proactiveChatInterval"]})
        return answer

    page.proactive_chat = change_after_the_first
    await engine._run_session(_session())
    assert _events(engine, "proactive_interval_changed")
    # Scheduled anew from it: ten minutes see no second request, neither at the old due time nor on the old interval.
    assert len(page.proactive_bodies) == 1 and engine._timer.base == 1000.0


# Thirty minutes: the next firing on ten minutes would still come in the stretch. Fifteen: it would come after it.
@pytest.mark.parametrize("minutes", [30, 15])
async def test_a_new_interval_read_at_a_song_cards_countdown_is_taken_up_then(tmp_path, minutes):
    import datetime as dt

    backend = Backend()
    backend.onboarding = "completed"
    backend.settings = {"proactiveChatInterval": 600}
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(minutes), leave("walk_away")], backend=backend,
                                     max_requests=2)
    _done_with_the_icebreaker(engine)
    page.proactive_answer = {**ANSWER, "proactive_recommendations": []}
    original = page.proactive_chat

    async def change_after_the_first(**kwargs):
        answer = await original(**kwargs)
        if len(page.proactive_bodies) == 1:
            # Read when the song card's ten seconds are up, long before the next firing on ten minutes.
            backend.settings = {"proactiveChatInterval": 15}
            page._ui_frames.append({"type": "conversation_settings_changed", "revision": 2,
                                    "changed_keys": ["proactiveChatInterval"]})
        return answer

    page.proactive_chat = change_after_the_first
    await engine._run_session(_session())
    features = {event["what"]: event for event in _events(engine, "feature")}
    assert features["song_decision"]["by"] == "countdown"
    sent = [dt.datetime.fromisoformat(event["sim_time"]) for event in _events(engine, "proactive_request")]
    assert len(sent) == 2 and (sent[1] - sent[0]).total_seconds() < 120


async def test_a_reload_at_a_song_cards_countdown_goes_on_with_the_new_windows_timer(tmp_path, monkeypatch):
    from tests.nekobox.frontend import proactive as proactive_module

    # The old window's next firing is past its stop: on that window's timer the stretch would end there.
    monkeypatch.setattr(proactive_module, "UNANSWERED_STOP_SECONDS", 1.0)
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(40), leave("walk_away")], backend=backend, max_requests=10)
    _done_with_the_icebreaker(engine)
    page.proactive_answer = {**ANSWER, "proactive_recommendations": []}
    original = page.proactive_chat

    async def reload_after_the_first(**kwargs):
        answer = await original(**kwargs)
        if len(page.proactive_bodies) == 1:
            # The server tells the page to reload (a persona chosen meanwhile): read when the song card's ten
            # seconds are up.
            page._ui_frames.append({"type": "reload_page", "message": "{}"})
        return answer

    page.proactive_chat = reload_after_the_first
    await engine._run_session(_session())
    assert _events(engine, "page_reload")
    # The new window's timer fired in the stretch; the one stop on record is its own, after its request.
    assert len(page.proactive_bodies) == 2
    stops = _events(engine, "proactive_stopped")
    assert len(stops) <= 1 and all(stop["sim_time"] >= _events(engine, "proactive_request")[1]["sim_time"] for stop in stops)


async def test_a_page_loaded_anew_has_not_looked_at_the_screen_yet(tmp_path):
    from tests.unit.test_nekobox_engine import NOTHING

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, NOTHING, leave("walk_away")], backend=backend, max_requests=3)
    _done_with_the_icebreaker(engine)
    original_idle = engine._idle

    async def look_then_reload(session, seconds, **kwargs):
        # The window looked at the screen; then the server tells the page to reload.
        page.last_screen_look = engine.sim_epoch()
        page._ui_frames.append({"type": "reload_page", "message": "{}"})
        return await original_idle(session, seconds, **kwargs)

    engine._idle = look_then_reload
    await engine._run_session(_session())
    assert _events(engine, "page_reload") and page.last_screen_look is None


async def test_a_reconnected_page_keeps_its_last_look_at_the_screen(tmp_path):
    engine, page, backend = _with_features(tmp_path, [OPEN, OPEN, leave("walk_away")])
    _drop_after_the_first_open(engine, page, backend)
    dropping = engine._tool_open_app

    async def open_app(call, moment):
        result = await dropping(call, moment)
        if page.dropped:
            # The window looked at the screen before the server dropped its socket.
            page.last_screen_look = 500.0
        return result

    engine._tool_open_app = open_app
    await engine._run_session(_session())
    assert any(event.get("reconnect") for event in _events(engine, "page_opened"))
    assert page.last_screen_look == 500.0


async def test_a_shorter_interval_read_with_a_reply_is_not_waited_for_on_the_old_one(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    backend.settings = {"proactiveChatInterval": 600}
    engine, page, _ = _with_features(tmp_path, [OPEN, say("多找我聊聊"), wait(2), leave("walk_away")],
                                     backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)
    original = page.reply_to

    async def change_with_the_reply(text, *, timeout=0.0):
        # NEKO changed the interval while it answered: the reply brings the notice along.
        backend.settings = {"proactiveChatInterval": 15}
        page.frames_with_reply = [{"type": "conversation_settings_changed", "revision": 2,
                                   "changed_keys": ["proactiveChatInterval"]}]
        return await original(text, timeout=timeout)

    page.reply_to = change_with_the_reply
    await engine._run_session(_session())
    # Two minutes of waiting: on ten minutes nothing would have come.
    assert _events(engine, "proactive_interval_changed")
    assert len(page.proactive_bodies) == 1 and page.proactive_bodies[0]["base"] == 15.0
    assert engine._timer.base == 15.0


async def test_a_song_cards_countdown_is_carried_out_at_its_time_in_a_long_stretch(tmp_path):
    import datetime as dt

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(40), leave("walk_away")], backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)
    page.proactive_answer = {**ANSWER, "proactive_recommendations": []}
    await engine._run_session(_session())
    features = {event["what"]: event for event in _events(engine, "feature")}
    offered = dt.datetime.fromisoformat(features["song_offered"]["sim_time"])
    decided = dt.datetime.fromisoformat(features["song_decision"]["sim_time"])
    assert features["song_decision"]["by"] == "countdown"
    assert abs((decided - offered).total_seconds() - 10) <= 1


async def test_a_song_cards_countdown_is_carried_out_before_the_timer_stop_moves_the_clock_on(tmp_path, monkeypatch):
    import datetime as dt

    from tests.nekobox.frontend import proactive as proactive_module

    # The next firing after the card is already past the stop: the stop moves the clock to that firing.
    monkeypatch.setattr(proactive_module, "UNANSWERED_STOP_SECONDS", 1.0)
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(40), leave("walk_away")], backend=backend, max_requests=10)
    _done_with_the_icebreaker(engine)
    page.proactive_answer = {**ANSWER, "proactive_recommendations": []}
    await engine._run_session(_session())
    assert len(page.proactive_bodies) == 1 and _events(engine, "proactive_stopped")
    features = {event["what"]: event for event in _events(engine, "feature")}
    offered = dt.datetime.fromisoformat(features["song_offered"]["sim_time"])
    decided = dt.datetime.fromisoformat(features["song_decision"]["sim_time"])
    stopped = dt.datetime.fromisoformat(_events(engine, "proactive_stopped")[0]["sim_time"])
    assert features["song_decision"]["by"] == "countdown"
    assert abs((decided - offered).total_seconds() - 10) <= 1 and stopped > decided


async def test_a_press_whose_seconds_ran_on_past_her_time_presses_nothing(tmp_path):
    import datetime as dt

    engine, page, backend = _with_features(tmp_path, [OPEN, press("b5")])
    original = engine._advance

    async def overshoot(*, to=None, by=None, why, at_once=False):
        if why == "press":
            # The clock goes on at real speed while it is moved: here, well past her time.
            to = to + dt.timedelta(hours=12)
        return await original(to=to, by=by, why=why, at_once=at_once)

    engine._advance = overshoot
    await engine._run_session(_session())
    assert "没点成" in results(engine)[1]
    assert not backend.sent("/api/icebreaker/choice")


async def test_songs_named_in_what_a_closed_window_got_are_not_searched_for_in_the_next(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(3), leave("walk_away")], backend=backend, max_requests=None)
    _done_with_the_icebreaker(engine)
    # A reply the last window got as it closed named a song.
    engine._visible('好呀 [play_music: {"name": "晴天", "artist": "周杰伦"}]', end_marker="turn end")
    await engine._run_session(_session())
    assert not backend.sent("/api/music/search")


async def test_a_new_windows_timer_starts_from_the_interval_the_page_has_just_read(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    backend.settings = {"proactiveChatInterval": 20}
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(5), leave("walk_away")], backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)
    await engine._run_session(_session())
    assert page.proactive_bodies and page.proactive_bodies[0]["base"] == 20.0
    assert not _events(engine, "proactive_interval_changed")


async def test_a_firing_the_page_sent_nothing_for_is_not_a_request_of_the_stay(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(5), leave("walk_away")], backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)

    async def nothing_left(**kwargs):
        return {"status": None, "skipped": "no_mode_left", "body": {}, "sent": {"enabled_modes": []}}

    page.proactive_chat = nothing_left
    await engine._run_session(_session())
    assert len(_events(engine, "proactive_skipped")) >= 2, "the timer went on after the first"
    assert not _events(engine, "proactive_request") and not _events(engine, "proactive_cap_reached")
    assert engine._timer.level == 0, "nothing sent: the level is as it was"


async def test_a_held_greeting_that_comes_while_she_says_nothing_ends_that_stretch(tmp_path):
    import datetime as dt

    from tests.unit.test_nekobox_engine import NOTHING

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, NOTHING, leave("walk_away")], backend=backend,
                                     max_requests=None, greeting="早呀")
    _icebreaker_left_unfinished(engine, hold_left_seconds=30)
    await engine._run_session(_session(hours=0.0))
    assert "早呀" in results(engine)[1], "she sees the greeting as what came while she said nothing"
    greeted = dt.datetime.fromisoformat(_events(engine, "greeting_check")[0]["sim_time"])
    left = dt.datetime.fromisoformat(_events(engine, "her_leave")[0]["sim_time"])
    assert (left - greeted).total_seconds() < 20, "the stretch ended when NEKO spoke, not ninety seconds in"


async def test_finishing_the_icebreaker_by_typing_while_the_socket_is_down_keeps_the_greeting_for_later(tmp_path):
    from tests.nekobox.frontend.headless import FrontendError

    backend = Backend()
    backend.interpretations = [{"action": "release", "reply": "那先聊到这儿", "topic_state": "off_topic"}]
    engine, page, _ = _with_features(tmp_path, [OPEN, say("我先去忙了"), leave("walk_away")], backend=backend,
                                     greeting="早呀")

    async def socket_gone_while_typing(message, moment):
        page.connected = False
        return ""

    async def greeting_check():
        if not page.connected:
            raise FrontendError("the page is not open")
        page.log.append("greeting_check")

    engine._type = socket_gone_while_typing
    page.greeting_check = greeting_check
    await engine._run_session(_session())
    assert any(event["what"] == "icebreaker_completed" for event in _events(engine, "feature"))
    assert engine.features.greeting_due, "kept for when the window is back"
    assert "greeting_check" not in page.log


async def test_a_fact_with_a_picture_typed_into_the_icebreaker_stays_hers_to_tell_with_it(tmp_path):
    from tests.nekobox.visuals.library import Library

    backend = Backend()
    backend.interpretations = [{"action": "respond_and_keep_options", "reply": "哇", "topic_state": "on_topic"}]
    engine, page, _ = _with_features(
        tmp_path, [OPEN, say("刚在玩星露谷", about=["d01-game-1", "p-name"]), leave("walk_away")], backend=backend,
    )
    engine.library = Library(engine.persona, directory=tmp_path / "library", samples_dir=tmp_path / "no-samples")
    engine.library.render_templates()
    await engine._run_session(_session(session_id="d01-evening", hours=12.0, kind="evening"))
    hers = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user" and row["kind"] == "message"]
    assert hers[0]["to"] == "icebreaker" and hers[0]["kept_for_picture"] == ["d01-game-1"]
    disclosed = engine.ledger.disclosed_ids()
    assert "d01-game-1" not in disclosed and "p-name" in disclosed
    assert page.images == [] or all(not images for images in page.images)


async def test_a_press_after_looking_at_what_came_took_her_time_presses_nothing(tmp_path):
    import datetime as dt

    engine, page, backend = _with_features(tmp_path, [OPEN, press("b5")])
    original_look, original_reach = engine._feature_news, engine._reach_for
    reached = {"now": False}

    async def reach_for(seconds, moment):
        reached["now"] = True
        return await original_reach(seconds, moment)

    async def slow_look(session):
        spoke = await original_look(session)
        if reached["now"]:
            # The look right after she reached for it: a held greeting going out with it can take her time.
            reached["now"] = False
            await engine._advance(to=dt.datetime.fromtimestamp(engine.sim_epoch() + 12 * 3600), why="test")
        return spoke

    engine._reach_for = reach_for
    engine._feature_news = slow_look
    await engine._run_session(_session())
    assert "没点成" in results(engine)[1]
    assert not backend.sent("/api/icebreaker/choice")


async def test_a_greeting_from_a_reload_ends_a_stretch_that_waits_for_neko_to_speak(tmp_path):
    from tests.unit.test_nekobox_engine import NOTHING

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, NOTHING, leave("walk_away")], backend=backend,
                                     max_requests=3, greeting="早呀")
    _done_with_the_icebreaker(engine)
    original_idle = engine._idle

    async def reload_comes(session, seconds, **kwargs):
        # The server tells the page to reload while she reads (a persona chosen in another window).
        page._ui_frames.append({"type": "reload_page", "message": "{}"})
        return await original_idle(session, seconds, **kwargs)

    engine._idle = reload_comes
    await engine._run_session(_session())
    assert page.log.count("greeting_check") == 2 and _events(engine, "page_reload")
    assert "早呀" in results(engine)[1]
    assert page.proactive_bodies == [], "the stretch ended with the greeting, before any request"


async def test_what_came_due_while_neko_spoke_happens_before_her_wait_ends(tmp_path):
    import datetime as dt

    from tests.nekobox.engine import _Moment

    engine, page, _ = _with_features(tmp_path, [], max_requests=None)
    page.connected = True
    now = engine.sim_epoch()
    fired: list[str] = []

    async def speaks_slowly(session, seconds, *, attended, until, until_it_speaks=False):
        # NEKO speaks, and saying it took until 45 seconds in.
        await engine._advance(to=dt.datetime.fromtimestamp(now + 45), why="test")
        return 1

    async def fire(item, *, present, moment):
        fired.append(item["downtime_id"])
        engine._timed.remove(item)
        return "（电脑重启了）"

    engine._idle, engine._fire_timed = speaks_slowly, fire
    for at, expected in ((40.0, ["d01-restart"]), (200.0, [])):
        fired.clear()
        now = engine.sim_epoch()
        moment = _Moment(session=_session(), started=now, deadline=now + 3600)
        engine._timed = [{"downtime_id": "d01-restart", "kind": "restart", "session_id": "d01-morning", "at": now + at}]
        told = await engine._let_time_pass(moment, 90.0, attended=True, until_it_speaks=True)
        # Due while NEKO spoke: it happens before she looks. Not due yet: it waits for its time.
        assert fired == expected and (("电脑重启了" in told) == bool(expected))


async def test_a_late_greeting_that_cannot_go_is_tried_once_a_look_not_over_and_over(tmp_path):
    from tests.nekobox.frontend.headless import FrontendError

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(5), leave("walk_away")], backend=backend,
                                     max_requests=None, greeting="早呀")
    _icebreaker_left_unfinished(engine, hold_left_seconds=30)
    tries = []

    async def socket_going():
        # The reader has not noticed yet: the window still looks connected.
        tries.append(1)
        raise FrontendError("sending on the websocket failed")

    page.greeting_check = socket_going
    await engine._run_session(_session(hours=0.0))
    assert _events(engine, "greeting_failed") and 1 <= len(tries) <= 6, "once a look, a handful of looks"


async def test_a_look_at_the_page_that_ran_past_the_stretch_sends_no_request_in_it(tmp_path):
    import datetime as dt

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(1), leave("walk_away")], backend=backend, max_requests=3)
    _done_with_the_icebreaker(engine)
    original_idle, original_look = engine._idle, engine._feature_news
    inside = {"stretch": False}

    async def idle(session, seconds, **kwargs):
        inside["stretch"] = True
        try:
            return await original_idle(session, seconds, **kwargs)
        finally:
            inside["stretch"] = False

    async def slow_look(session):
        spoke = await original_look(session)
        if inside["stretch"]:
            # A reload and its greeting, say: the clock went on past the end of her minute.
            inside["stretch"] = False
            await engine._advance(to=dt.datetime.fromtimestamp(engine.sim_epoch() + 3600), why="test")
        return spoke

    engine._idle, engine._feature_news = idle, slow_look
    await engine._run_session(_session())
    assert page.proactive_bodies == [], "the firing that was due belongs to no stretch any more"


async def test_a_song_named_in_a_proactive_message_is_taken_out_and_not_searched_for(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [OPEN, wait(3), leave("walk_away")], backend=backend, max_requests=1)
    _done_with_the_icebreaker(engine)
    page.proactive_text = '听这个 [play_music: {"name": "晴天", "artist": "周杰伦"}]'
    await engine._run_session(_session())
    # The page finishes a proactive turn with enableMusic false: the command is only taken out of the text.
    assert not backend.sent("/api/music/search")
    proactive = [row for row in engine.recorder.read_stream("conversation") if row["kind"] == "proactive"]
    assert proactive and proactive[0]["text"] == "听这个" and "[play_music:" in proactive[0]["raw_text"]
    assert not [event for event in _events(engine, "feature") if event["what"] == "music_command"]


def _drop_after_the_first_open(engine, page, backend) -> None:
    original = engine._tool_open_app
    opened = {"times": 0}

    async def open_app(call, moment):
        result = await original(call, moment)
        opened["times"] += 1
        if opened["times"] == 1:
            # The server drops the socket: the page stays loaded and connects again when she looks. The server
            # ends the icebreaker's route with the socket (``finalize_icebreaker_route``, websocket_disconnect).
            page.connected, page.dropped, page.closed_by_server = False, True, "1006"
            backend.route = None
        return result

    engine._tool_open_app = open_app


async def test_a_dropped_socket_reconnects_as_on_the_page_and_the_server_ended_route_shows_after(tmp_path):
    backend = Backend()
    backend.interpretations = [{"action": "respond_and_keep_options", "reply": "嘿嘿", "topic_state": "on_topic"}]
    engine, page, _ = _with_features(tmp_path, [OPEN, OPEN, say("你好呀"), leave("walk_away")], backend=backend)
    _drop_after_the_first_open(engine, page, backend)
    await engine._run_session(_session())
    assert _events(engine, "page_reconnecting") and "聊天窗口重新打开了" in results(engine)[1]
    # Not a page load: nothing shown twice, and the page did not end the icebreaker itself.
    assert all(item["body"]["reason"] != "icebreaker_page_exit" for item in backend.sent("/api/icebreaker/route/end"))
    whats = [event["what"] for event in _events(engine, "feature")]
    assert whats.count("persona_offered") == 1 and whats.count("icebreaker_started") == 1 and "icebreaker_left" not in whats
    # The server ended its route with the socket: what she types next is asked about to no avail, and the page
    # drops the icebreaker (route_not_active); what she typed went nowhere.
    failed = [event for event in _events(engine, "feature") if event["what"] == "icebreaker_failed"]
    assert failed and failed[0]["reason"] == "route_not_active" and not engine.features.icebreaker_active
    assert _events(engine, "send_failed")
    assert not [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user" and row["kind"] == "message"]


async def test_a_reconnect_that_fails_ends_the_icebreaker_with_the_page(tmp_path):
    from tests.nekobox.frontend.headless import FrontendError

    backend = Backend()
    engine, page, _ = _with_features(tmp_path, [OPEN, OPEN, leave("walk_away")], backend=backend)
    _drop_after_the_first_open(engine, page, backend)
    original_open = page.open
    opens = {"n": 0}

    async def open_once():
        opens["n"] += 1
        if opens["n"] > 1:
            raise FrontendError("the server would not take the socket")
        await original_open()

    page.open = open_once
    await engine._run_session(_session())
    assert not engine.features.icebreaker_active
    assert any(item["body"]["reason"] == "icebreaker_page_exit" for item in backend.sent("/api/icebreaker/route/end"))


async def test_what_came_over_the_socket_before_it_dropped_is_not_lost(tmp_path):
    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [], backend=backend)
    _done_with_the_icebreaker(engine)
    session = _session()
    await engine._open_page(session)
    assert engine.features.base_interval_seconds == 15.0
    # The settings changed and the page was told; the socket dropped before anything looked at the page again
    # (a send that failed on the drop goes straight to the reconnect).
    backend.settings = {"proactiveChatInterval": 20}
    page._ui_frames.append({"type": "conversation_settings_changed", "revision": 2, "changed_keys": ["proactiveChatInterval"]})
    page.connected, page.dropped, page.closed_by_server = False, True, "1006"
    assert await engine._reopen_after_drop(session)
    assert engine.features.base_interval_seconds == 20.0, "the page had read the new settings as they came"


async def test_a_reconnected_window_goes_on_with_its_timer_and_reads_what_waits_again(tmp_path):
    from tests.unit.test_nekobox_features import _card

    backend = Backend()
    backend.onboarding = "completed"
    engine, page, _ = _with_features(tmp_path, [], backend=backend)
    _done_with_the_icebreaker(engine)
    session = _session()
    await engine._open_page(session)
    page._ui_frames.append(_card("self-settings:Nana:old"))
    await engine._feature_news(session)
    assert "self-settings:Nana:old" in engine.features._settings_cards
    timer = engine._timer
    engine._stay_requests = 2
    # While the socket was gone the old card expired and a new one came.
    backend.questions = [{**_card("self-settings:Nana:new"), "title": "调整设置"}]
    page.connected, page.dropped, page.closed_by_server = False, True, "1006"
    assert await engine._reopen_after_drop(session)
    assert engine._timer is timer and engine._stay_requests == 2, "the same window, the same timer"
    cards = engine.features._settings_cards
    assert "self-settings:Nana:old" not in cards and "self-settings:Nana:new" in cards
