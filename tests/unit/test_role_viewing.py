"""Local player events and the ordinary role's text projection. No media source."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from main_logic.role_runtime import composition, expression, install_viewing, runtime


@pytest.fixture
def roles(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", install_viewing.install)
    managers = [
        SimpleNamespace(lanlan_name=name, lanlan_basic_config={
            name: {"_reserved": {"character_uid": key * 32}},
        })
        for name, key in (("Fern", "a"), ("Pine", "b"))
    ]
    owners = tuple(runtime.get_runtime(manager) for manager in managers)
    yield owners
    for owner in owners:
        owner.revoke()


def ask(owner, question="我们看到哪了？"):
    runtime.interrupt(owner.manager)
    return expression.begin(owner, question, "text")


def activity(reader):
    return json.loads(reader())["character_activity"]


def test_host_off(monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    manager = SimpleNamespace(lanlan_name="A", lanlan_basic_config={
        "A": {"_reserved": {"character_uid": "a" * 32}},
    })
    assert runtime.get_runtime(manager) is None
    assert expression.begin(None, "看到哪了？", "text") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["我们看到哪了？", "Where are we?"])
async def test_builtin_position_requires_a_successful_write_for_the_same_watch(roles, monkeypatch, question):
    from main_routers import shared_state
    from main_routers import watch_together_router as scene

    a, b = roles
    managers = {"Fern": a.manager, "Pine": b.manager}
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: managers)
    assert scene._viewing("unknown") is None
    view = scene._viewing("Pine")
    assert view is b.component("viewing")
    view.selected("watch")
    state = {"watch_together_id": "watch"}
    event = {"type": "progress", "cue": "ignored"}
    written = []

    def save(method, identifier, seconds, data):
        assert method == "record_watch"
        if seconds == 2:
            raise ValueError("save failed")
        if seconds == 5:
            state["watch_together_id"] = "next"
        written.append((identifier, seconds, data))

    monkeypatch.setattr(scene, "_library_call", save)
    with pytest.raises(ValueError, match="save failed"):
        await scene._record_watch(state, "Pine", "watch", 2, event)
    assert ask(b, question) is None
    await scene._record_watch(state, "Pine", "watch", 3, event)
    assert ask(a, question) is None
    read = ask(b, question)
    assert read is not None
    assert activity(read)["last_reported_video_position_s"] == 3
    assert "ignored" not in read()
    await scene._record_watch(state, "Pine", "watch", 5, event)
    assert activity(read)["last_reported_video_position_s"] == 3
    def not_ready():
        raise RuntimeError("No manager yet")

    monkeypatch.setattr(shared_state, "get_session_manager", not_ready)
    assert scene._viewing("Pine") is None
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: pytest.fail("unexpected lookup"))
    await scene._record_watch(state, "Pine", "next", 6, event)
    assert written == [("watch", 3, event), ("watch", 5, event), ("next", 6, event)]


def test_english_position_needs_a_whole_question_and_a_fresh_sample(roles):
    owner, _ = roles
    view = owner.component("viewing")
    now = 10.0
    view._clock = lambda: now
    assert ask(owner, "Where are we?") is None
    view.selected("current")
    assert ask(owner, "Where are we?") is None
    view.record("current", "progress", 12.5, now)
    for question in ("Where are we going?", "Where were we?", "She asked where are we?"):
        assert ask(owner, question) is None
    for question in ("Where are we in the video?", "Where were we in this video?"):
        read = ask(owner, question)
        assert read is not None
        assert activity(read)["last_reported_video_position_s"] == 12.5
    read = ask(owner, "Where are we?")
    assert read is not None and activity(read)["last_reported_video_position_s"] == 12.5
    now += 7.5
    assert read() is None
    view.record("current", "progress", 20, now)
    fresh = ask(owner, "Where are we?")
    assert fresh is not None and activity(fresh)["last_reported_video_position_s"] == 20
    view.selected("next")
    assert fresh() is None and ask(owner, "Where are we?") is None


def test_reports_do_not_cross_roles_or_selections(roles):
    a, b = roles
    va, vb = (owner.component("viewing") for owner in roles)
    install_viewing.install(a)
    assert a.component("viewing") is va
    va.selected("first")
    assert ask(a) is None
    va.record("first", "audio-started", 2.5, va._clock())
    assert ask(a) is None
    va.record("first", "progress", 21.5, va._clock())
    first = ask(a)
    assert activity(first) == {
        "last_reported_video_position_s": 21.5, "event": "progress",
        "scope": "last_reported_position_only", "plot_evidence": "unavailable",
    }
    assert ask(b) is None
    vb.selected("second")
    vb.record("second", "pause", 7.0, vb._clock())
    other = ask(b)
    assert activity(other)["last_reported_video_position_s"] == 7.0
    assert activity(first)["last_reported_video_position_s"] == 21.5
    va.selected("third")
    va.record("first", "progress", 42.0, va._clock())
    assert first() is None and ask(a) is None
    assert activity(other)["event"] == "pause"
    assert ask(b, "那段剧情讲了什么？") is None


@pytest.mark.parametrize("boundary", ["ended", "exit"])
def test_old_progress_and_ended_sessions_cannot_restore_position(roles, boundary):
    a, _ = roles
    view = a.component("viewing")
    view.selected("one")
    now = view._clock()
    view.record("one", "seek", 4, now)
    view.record("one", "progress", 71, now - 1)
    before = ask(a)
    assert activity(before)["last_reported_video_position_s"] == 4
    view.record("one", boundary, 10, now + 1)
    view.record("one", "progress", 42, now + 2)
    assert before() is None and ask(a) is None


def test_replay_requires_fresh_play_of_the_same_unexited_watch(roles):
    owner, _ = roles
    view = owner.component("viewing")
    now = 10.0
    view._clock = lambda: now
    view.selected("one")
    view.record("one", "progress", 41, 9.0)
    view.record("one", "ended", 42, now)
    view.record("one", "play", 32, 9.5)  # Delivered late from the first run.
    assert ask(owner) is None

    now = 20.0
    view.record("one", "play", 0, 11.0)  # This replay observation has expired.
    view.record("one", "progress", 42, 19.0)
    assert ask(owner) is None

    view.record("one", "play", 0, now)
    first = ask(owner)
    assert first is not None
    assert activity(first)["last_reported_video_position_s"] == 0
    view.record("one", "ended", 42, 10.0)  # Late duplicate.
    now = 22.0
    view.record("one", "progress", 2, now)
    assert activity(ask(owner))["last_reported_video_position_s"] == 2
    now = 26.0
    view.record("one", "ended", 42, 24.0)
    view.record("one", "exit", 42, 25.0)
    view.record("one", "play", 0, now)
    assert ask(owner) is None


@pytest.mark.asyncio
async def test_slow_replay_accepts_only_subsequent_progress_for_the_same_watch(roles, monkeypatch):
    from main_routers import shared_state
    from main_routers import watch_together_router as scene

    owner, _ = roles
    view = owner.component("viewing")
    now = 10.0
    view._clock = lambda: now
    monkeypatch.setattr(scene, "time", SimpleNamespace(monotonic=view._clock))
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"Fern": owner.manager})
    state = {"watch_together_id": "one"}

    def save(method, identifier, seconds, data):
        nonlocal now
        assert method == "record_watch" and identifier == "one"
        if data["type"] == "play":
            now += 7.5

    monkeypatch.setattr(scene, "_library_call", save)
    view.selected("one")
    await scene._record_watch(state, "Fern", "one", 42, {"type": "ended"})
    now += 1
    await scene._record_watch(state, "Fern", "one", 0, {"type": "play"})
    assert ask(owner) is None  # The play event's own position is already stale.
    view.record("one", "progress", 42, now - 0.5)  # In flight before confirmation.
    assert ask(owner) is None
    now += 1
    await scene._record_watch(state, "Fern", "one", 5, {"type": "progress"})
    read = ask(owner)
    assert read is not None
    assert activity(read)["last_reported_video_position_s"] == 5
    now += 7.5
    assert read() is None


def test_slow_record_does_not_renew_a_stale_report(roles):
    a, _ = roles
    view = a.component("viewing")
    view.selected("one")
    view.record("one", "play", 42.0, view._clock() - 8)
    reader = ask(a)
    assert not (reader and reader())


def offered(owner):
    view = owner.component("viewing")
    media = view.media
    video = view.captions()
    first = media.cue(video, "1", "你不是说吃不下？", start_s=0)
    assert media.progress(video, 0.1)
    result = media.cue(video, "2", "甜点有单独的胃。", start_s=0.1, end_s=0.2)
    ticket = media.prepare(video, first, result, until_s=2)
    assert not view.offer(video, ticket, "不能抢答")
    assert media.progress(video, 0.2)
    acknowledge = view.offer(video, ticket, "原来还有备用仓！")
    assert acknowledge
    return video, acknowledge


async def transcript_reader(owner, question):
    readers = []
    expression.observe_voice(owner.manager, question, on_role_advice=readers.append)
    assert len(readers) == 1 and readers[0]() is None
    await asyncio.sleep(0)
    return readers[0]


@pytest.mark.asyncio
async def test_transcript_position_needs_a_reader_and_rechecks_time_and_selection(roles):
    owner, _ = roles
    view = owner.component("viewing")
    now = 10.0
    view._clock = lambda: now
    view.selected("first")
    view.record("first", "progress", 8.25, now)
    question = "我们看到哪了？"
    native = expression.Turn(owner, question, "voice", owner.input_revision, can_read_advice=False)
    assert view.prepare(native) is None

    read = await transcript_reader(owner, question)
    assert read() is not None
    assert activity(read) == {
        "last_reported_video_position_s": 8.25, "event": "progress",
        "scope": "last_reported_position_only", "plot_evidence": "unavailable",
    }
    now += 7.5
    assert read() is None
    view.record("first", "pause", 12.5, now)
    paused = await transcript_reader(owner, question)
    assert activity(paused)["event"] == "pause"
    view.selected("second")
    assert paused() is None


@pytest.mark.asyncio
async def test_transcript_can_only_recall_a_displayed_quip_on_the_next_turn(roles):
    owner, _ = roles
    view = owner.component("viewing")
    question = "你刚才为什么这么说？"
    _, pending = offered(owner)
    assert (await transcript_reader(owner, question))() is None
    assert not pending()
    _, shown = offered(owner)
    assert shown()
    read = await transcript_reader(owner, question)
    native = expression.Turn(owner, question, "voice", owner.input_revision, can_read_advice=False)
    assert view.prepare(native) is None
    assert read() is not None
    assert activity(read) == {
        "last_displayed_video_quip": "原来还有备用仓！",
        "scope": "personal_reaction_only", "plot_evidence": "unavailable",
    }
    assert (await transcript_reader(owner, question))() is None
    assert read() is None


def test_only_a_displayed_quip_survives_for_the_next_text_question(roles):
    a, b = roles
    view = a.component("viewing")
    _, lost = offered(a)
    assert ask(a, "你刚才为什么这么说？") is None
    assert not lost()
    _, shown = offered(a)
    assert shown() and not shown()
    assert ask(b, "你刚才为什么这么说？") is None
    reader = ask(a, "你刚才为什么这么说？")
    assert activity(reader) == {
        "last_displayed_video_quip": "原来还有备用仓！",
        "scope": "personal_reaction_only", "plot_evidence": "unavailable",
    }
    assert "甜点" not in reader()
    view.selected("another")
    assert reader() is None


@pytest.mark.parametrize("boundary", ["pause", "seek", "switch", "expired", "retired", "new_turn"])
def test_ordinary_text_reader_rechecks_the_same_display(roles, boundary):
    a, _ = roles
    view = a.component("viewing")
    video, shown = offered(a)
    assert shown()
    reader = ask(a, "刚才那句吐槽是什么意思？")
    assert activity(reader)["scope"] == "personal_reaction_only"
    if boundary == "pause":
        view.media.pause(video)
    elif boundary == "seek":
        view.media.seek(video, 3)
    elif boundary == "switch":
        view.captions()
    elif boundary == "expired":
        now = view._clock()
        view._clock = lambda: now + 15.0
    elif boundary == "retired":
        a.revoke()
    else:
        assert ask(a, "今天天气如何？") is None
        assert ask(a, "你刚才为什么这么说？") is None
    assert reader() is None


def test_new_caption_prevents_a_late_presentation_and_a_false_callback(roles):
    a, _ = roles
    video, late = offered(a)
    media = a.component("viewing").media
    assert media.cue(video, "3", "刚才说错了。", start_s=0.2)
    assert not late()
    assert ask(a, "你刚才说了什么？") is None


def _decision(owner, text):
    from main_logic.role_runtime.intent_viewing import capture

    runtime.interrupt(owner.manager)
    turn = expression.Turn(owner, text, "text", owner.input_revision)
    return capture(turn), turn


@pytest.mark.asyncio
async def test_semantic_request_uses_live_report_even_without_local_projection(roles):
    owner, other = roles
    view = owner.component("viewing")
    view.selected("show")
    view.record("show", "progress", 65.25, view._clock())
    offer, turn = _decision(owner, "倒个水回来，给我报一下现在是第几分钟")
    assert view.prepare(turn) is None
    assert offer.options.keys() == {"viewing_position"}
    assert offer.focus and offer.event is None
    assert _decision(other, turn.text)[0] is None
    assert await offer.apply("viewing_position", {}, "context") is None
    assert await offer.apply("viewing_position", {"position": 12}, "request") is None
    assert await offer.apply("viewing_position", {}, "request") == "⏱ 01:05"
    assert await offer.apply("viewing_position", {}, "request") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["expired", "replace", "update", "input", "session"])
async def test_late_position_decision_cannot_rebind_to_a_new_report(roles, invalid):
    owner, _ = roles
    view = owner.component("viewing")
    view.selected("movie")
    now = view._clock()
    view.record("movie", "play", 65, now)
    offer, _ = _decision(owner, "进度报一下")
    if invalid == "expired":
        view._clock = lambda: now + 7.5
    elif invalid == "replace":
        view.selected("movie")
        view.record("movie", "play", 65, now)
    elif invalid == "update":
        view.record("movie", "seek", 9, now)
    elif invalid == "session":
        owner.manager.session = object()
    else:
        runtime.interrupt(owner.manager)
    assert await offer.apply("viewing_position", {}, "request") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fast", [True, False])
async def test_displayed_comment_has_one_consumer_and_is_absent_from_offer(roles, fast):
    owner, _ = roles
    _, shown = offered(owner)
    assert shown()
    offer, turn = _decision(owner, "你刚才说什么" if fast else "没听清那个梗，再讲一遍呀")
    assert "原来还有备用仓" not in str(offer)
    assert "单独的胃" not in str(offer)
    assert list(offer.options) == ["viewing_replay"]
    assert offer.focus and offer.event == (owner.component("viewing").selection, turn.revision - 1)
    read = owner.component("viewing").prepare(turn)
    if fast:
        assert activity(read)["last_displayed_video_quip"] == "原来还有备用仓！"
    else:
        assert read is None
    card = await offer.apply("viewing_replay", {}, "request")
    assert card == (None if fast else "“原来还有备用仓！”")
    assert await offer.apply("viewing_replay", {}, "request") is None
    assert _decision(owner, turn.text)[0] is None


def test_expired_receipt_does_not_offer_a_fresh_interaction(roles):
    owner, _ = roles
    view = owner.component("viewing")
    view._clock = lambda: 1.0
    _, shown = offered(owner)
    assert shown()
    view._clock = lambda: 17.0
    assert _decision(owner, "…")[0] is None


def test_explicit_replay_only_reads_a_receipted_comment(roles):
    owner, _ = roles
    _, shown = offered(owner)
    assert shown()
    assert activity(ask(owner, "/neko replay"))["last_displayed_video_quip"] == "原来还有备用仓！"
    assert ask(owner, "/neko replay") is None


@pytest.mark.asyncio
async def test_preview_that_did_not_fit_does_not_consume_the_semantic_receipt(roles):
    owner, _ = roles
    view = owner.component("viewing")
    view.selected("show")
    view.record("show", "progress", 43, view._clock())
    offer, turn = _decision(owner, "我们看到哪了？")
    prepared = owner.component("expression").prepare(turn)
    assert prepared.project(1) is None
    assert await offer.apply("viewing_position", {}, "request") == "⏱ 00:43"
    assert prepared.project(1536) is None
