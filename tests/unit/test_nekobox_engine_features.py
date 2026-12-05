"""The nekobox orchestrator with the page's features: a new user's first moments, cards, songs, presses.

The stand-ins of ``test_nekobox_engine`` (stack, page, her scripted model),
with the page's feature requests answered by the stand-in backend of
``test_nekobox_features``. What is checked is what the orchestrator does with
the features: what she is shown and can press, what goes into the
conversation, when the greeting and proactive chat are held back.
"""
from __future__ import annotations

import httpx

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
        return await super().close()

    async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
        self._ui_frames.extend(self.frames_with_reply)
        self.frames_with_reply = []
        reply, self.reply_text = self.reply_text or f"reply to {text}", ""
        return Turn(kind="reply", request_id=f"r{len(self.sent)}", text=reply, real_seconds=1.0)

    async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None, **fields) -> dict:
        self.log.append("proactive")
        self.proactive_bodies.append({"enabled_modes": list(enabled_modes), "base": base_interval_seconds, **fields})
        self._pushed.append(Turn(kind="unsolicited", text="are you there?", end_marker="turn end"))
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
    assert [event["what"] for event in _events(engine, "feature")].count("icebreaker_choice") == 2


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


def test_how_much_she_wants_to_come_back_is_gathered_by_day():
    from tests.nekobox.engine import want_by_day

    moments = [{"day": 2, "want_to_come_back": 2}, {"day": 1, "want_to_come_back": 3}, {"day": 1, "want_to_come_back": 4},
               {"day": 1, "want_to_come_back": None}, {"day": 10, "want_to_come_back": 5}]
    assert want_by_day(moments) == {
        "1": {"values": [3, 4], "mean": 3.5}, "2": {"values": [2], "mean": 2.0}, "10": {"values": [5], "mean": 5.0},
    }
    assert list(want_by_day(moments)) == ["1", "2", "10"]
