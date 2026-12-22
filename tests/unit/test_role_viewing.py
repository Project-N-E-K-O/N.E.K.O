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
        SimpleNamespace(lanlan_name=name, character_basic_config={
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
    manager = SimpleNamespace(lanlan_name="A", character_basic_config={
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


@pytest.fixture
def movies(roles, monkeypatch):
    from unittest.mock import AsyncMock

    from main_routers import shared_state
    from main_routers import watch_together_router as scene
    from utils import game_route_state

    routes = {}
    managers = {owner.manager.lanlan_name: owner.manager for owner in roles}
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: managers)
    monkeypatch.setattr(game_route_state, "_get_active_game_route_state",
                        lambda name, game: routes.get(name) if game == "watch-together" else None)
    monkeypatch.setattr(scene, "count", lambda *args, **kwargs: None)
    monkeypatch.setattr(scene, "_schedule_watch_experience", lambda *args: None)
    monkeypatch.setattr(scene, "_library_call", lambda method, *args: args[0])

    def activate(name, instance):
        routes[name] = {
            "game_route_active": True, "session_id": "same",
            "_sdk_route_instance_id": instance, "_route_activation_id": instance,
        }

        async def watch(identifier, position=None, *, event="progress", report=True):
            data = {"lanlan_name": name, "session_id": "same", "sdk_route_instance_id": instance,
                    "render_language": "zh-CN"}
            if position is None:
                data.update(action="start", job=identifier, version="v", report_superseded=report)
            else:
                data.update(id=identifier, position=position, event={"type": event})
            return await scene.watch(SimpleNamespace(headers={}, json=AsyncMock(return_value=data)))

        return watch

    return SimpleNamespace(activate=activate, routes=routes, scene=scene)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["inactive", "removed", "exiting", "instance", "session", "restart", "other_movie"])
async def test_inactive_movie_retires_prepared_and_new_position_reads(roles, movies, change):
    a, b = roles
    watch = movies.activate("Fern", "first")
    other = movies.activate("Pine", "other")
    await watch("movie")
    await watch("movie", 8)
    await other("independent")
    await other("independent", 12)
    read, independent = ask(a), ask(b)
    assert activity(read)["last_reported_video_position_s"] == 8
    state = movies.routes["Fern"]
    # Passive runtime-inactive disposes the player without a final exit event.
    if change == "removed":
        del movies.routes["Fern"]
    else:
        state.update({
            "inactive": {"game_route_active": False}, "exiting": {"_exit_flow_started": True},
            "instance": {"_sdk_route_instance_id": "next"}, "session": {"session_id": "next"},
            "restart": {"_route_activation_id": "next"},
            "other_movie": {"watch_together_id": "next"},
        }[change])
    assert read() is None and ask(a) is None
    assert activity(independent)["last_reported_video_position_s"] == 12


@pytest.mark.asyncio
async def test_progress_saved_after_retirement_cannot_refresh_role_advice(roles, movies, monkeypatch):
    owner, _ = roles
    watch = movies.activate("Fern", "first")
    await watch("movie")
    await watch("movie", 8)
    read = await transcript_reader(owner, "我们看到哪了？")
    assert activity(read)["last_reported_video_position_s"] == 8

    def save(method, identifier, position, event):
        assert (method, identifier, position, event["type"]) == ("record_watch", "movie", 19, "progress")
        movies.routes["Fern"]["game_route_active"] = False

    monkeypatch.setattr(movies.scene, "_library_call", save)
    assert await watch("movie", 19) == {"ok": True}
    assert read() is None
    assert (await transcript_reader(owner, "我们看到哪了？"))() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("first,last,newer,case", [
    ("pause", "pause", 44, "late"),
    ("pause", "pause", 7, "late"),
    ("progress", "progress", 44, "off"),
    ("ended", "play", 7, "late"),
    ("pause", "ended", 44, "late"),
    ("pause", "pause", 44, "late_return"),
    ("pause", "pause", 44, "failed"),
])
async def test_one_watch_keeps_successful_reports_in_acceptance_order(
    roles, movies, monkeypatch, tmp_path, first, last, newer, case,
):
    from threading import Event

    from fastapi import HTTPException

    from main_logic.watch_together.library import Library

    owner, _ = roles
    owner.component("viewing")._clock = lambda: 100.0
    monkeypatch.setattr(movies.scene, "time", SimpleNamespace(monotonic=lambda: 100.0))
    if case == "off":
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    library = Library(tmp_path)
    monkeypatch.setattr(library, "manifest", lambda *_: {})
    loop, entered, release = asyncio.get_running_loop(), asyncio.Event(), Event()

    def save(method, *args):
        if method == "start_watch":
            return library.start_watch(*args)
        if args[1] == 19:
            if case == "late_return":
                library.record_watch(*args)
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)
            if case == "late_return":
                return None
        elif case == "failed":
            raise ValueError("save failed")
        library.record_watch(*args)
        return None

    monkeypatch.setattr(movies.scene, "_library_call", save)
    watch = movies.activate("Fern", "first")
    identifier = (await watch("movie"))["id"]
    library.record_watch(identifier, 1, {"type": "play"})  # Existing unnumbered event.
    pending = asyncio.create_task(watch(identifier, 19, event=first))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        if case == "failed":
            with pytest.raises(HTTPException):
                await watch(identifier, newer, event=last)
        else:
            await asyncio.wait_for(watch(identifier, newer, event=last), 3)
            assert library.watch_brief(identifier)["progress"] == newer
    finally:
        release.set()
        await pending

    expected = 19 if case == "failed" else newer
    if case != "off" and last != "ended":
        assert activity(ask(owner))["last_reported_video_position_s"] == expected
    with library.connect() as db:
        row = db.execute("SELECT * FROM watches WHERE id=?", (identifier,)).fetchone()
    assert row["progress"] == library.watch_brief(identifier)["progress"] == expected
    assert bool(row["completed"]) == ("ended" in (first, last))
    events = json.loads(row["events"])
    assert [item["position"] for item in events] == ([1, 19] if case == "failed" else [1, 19, newer])
    if first == "progress":
        assert row["last_watched"] == events[-1]["recorded_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["pause", "ended", "exit"])
async def test_saved_event_keeps_its_card_after_scene_retires(roles, movies, monkeypatch, event):
    owner, _ = roles
    watch = movies.activate("Fern", "first")
    await watch("movie")
    await watch("movie", 8)
    read = ask(owner)
    scheduled = []

    def save(*args):
        movies.routes["Fern"]["game_route_active"] = False

    monkeypatch.setattr(movies.scene, "_library_call", save)
    monkeypatch.setattr(movies.scene, "_schedule_watch_experience", lambda ident, data: scheduled.append((ident, data)))
    assert await watch("movie", 19, event=event) == {"ok": True}
    assert read() is None and ask(owner) is None
    [(identifier, fields)] = scheduled
    assert identifier == "movie" and fields["render_language"] == "zh-CN"
    assert set(fields) == {"render_language", "_order"}


@pytest.mark.asyncio
@pytest.mark.parametrize("name, job, outcome", [
    ("Fern", "movie", "ok"), ("Fern", "other", "ok"), ("Pine", "movie", "ok"),
    ("Fern", "movie", "failed"), ("Fern", "movie", "cancelled"),
])
async def test_late_exit_cannot_overwrite_a_newer_card(roles, movies, monkeypatch, name, job, outcome):
    from threading import Event

    from fastapi import HTTPException

    loop, started, release = asyncio.get_running_loop(), asyncio.Event(), Event()
    scheduled = []
    old = movies.activate("Fern", "first")
    await old("movie")
    await old("movie", 8)

    def save(method, identifier, *_):
        if method == "start_watch":
            return "new-id"
        if identifier == "movie":
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            if outcome == "failed":
                raise ValueError("save failed")
        return None

    monkeypatch.setattr(movies.scene, "_library_call", save)
    monkeypatch.setattr(movies.scene, "_schedule_watch_experience", lambda ident, data: scheduled.append(ident))
    late = asyncio.create_task(old("movie", 19, event="exit"))
    try:
        await asyncio.wait_for(started.wait(), 3)
        movies.routes["Fern"]["game_route_active"] = False
        new = movies.activate(name, "second")
        assert await new(job) == {"id": "new-id"}
        await new("new-id", 4)
        assert await new("new-id", 5, event="pause") == {"ok": True}
        assert scheduled == ["new-id"]
        if outcome == "cancelled":
            late.cancel()
    finally:
        release.set()
    if outcome != "ok":
        with pytest.raises(asyncio.CancelledError if outcome == "cancelled" else HTTPException):
            await late
        assert scheduled == ["new-id"]
    else:
        assert await late == {"ok": True}
        assert scheduled == ["new-id", "movie"]
    assert activity(ask(roles[0 if name == "Fern" else 1]))["last_reported_video_position_s"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("report", [True, False])
async def test_slow_builtin_start_cannot_displace_new_sdk_owner(roles, movies, monkeypatch, report):
    from threading import Event

    from fastapi import HTTPException

    owner, _ = roles
    old = movies.activate("Fern", "first")
    retired = movies.routes["Fern"]
    loop, started, release = asyncio.get_running_loop(), asyncio.Event(), Event()

    def save(method, identifier, *_):
        if method == "start_watch" and identifier == "old":
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
        return identifier

    monkeypatch.setattr(movies.scene, "_library_call", save)
    late = asyncio.create_task(old("old", report=report))
    try:
        await asyncio.wait_for(started.wait(), 3)
        new = movies.activate("Fern", "second")
        assert await new("current") == {"id": "current"}
        await new("current", 24)
        read = ask(owner)
        assert activity(read)["last_reported_video_position_s"] == 24
    finally:
        release.set()
    if report:
        assert await late == {"status": "superseded"}
    else:
        with pytest.raises(HTTPException) as error:
            await late
        assert error.value.status_code == 409
    assert "watch_together_id" not in retired
    assert activity(read)["last_reported_video_position_s"] == 24
    await new("current", 25)
    assert activity(ask(owner))["last_reported_video_position_s"] == 25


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
